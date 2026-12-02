from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.payments import get_razorpay_client
from app.auth.dependencies import get_admin_profile
from app.db.session import get_db
from app.models import (
    CommissionLedger,
    Order,
    OrderStatus,
    OrderStatusHistory,
    Payment,
    PaymentStatus,
    Profile,
    Refund,
    RefundStatus,
)
from app.services.refunds import amount_to_paise, finalize_processed_refund
from app.services.razorpay_client import (
    RazorpayClient,
    RazorpayOutcomeUnknown,
    RazorpayRefund,
    RazorpayRequestRejected,
    RazorpayResourceNotFound,
)


router = APIRouter(tags=["admin refunds"])


class RefundCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(
        min_length=1,
        max_length=500,
        description="Customer-visible reason; exclude internal or sensitive notes.",
    )


class RefundResponse(BaseModel):
    id: UUID
    order_id: UUID
    payment_id: UUID
    amount: Decimal
    currency: str
    status: str
    reason: str
    provider_status: str | None
    created_at: datetime
    processed_at: datetime | None


def _refund_response(refund: Refund) -> RefundResponse:
    return RefundResponse(
        id=refund.id,
        order_id=refund.order_id,
        payment_id=refund.payment_id,
        amount=refund.amount,
        currency=refund.currency,
        status=refund.status,
        reason=refund.reason,
        provider_status=refund.provider_status,
        created_at=refund.created_at,
        processed_at=refund.processed_at,
    )


def _lock_refund_scope(
    db: Session,
    refund_id: UUID,
) -> tuple[Order, Payment, Refund] | None:
    scope = db.execute(
        select(Refund.order_id, Refund.payment_id).where(Refund.id == refund_id)
    ).one_or_none()
    if scope is None:
        return None

    order = db.scalar(
        select(Order).where(Order.id == scope.order_id).with_for_update()
    )
    payment = db.scalar(
        select(Payment)
        .where(Payment.id == scope.payment_id)
        .with_for_update()
    )
    refund = db.scalar(
        select(Refund).where(Refund.id == refund_id).with_for_update()
    )
    if (
        order is None
        or payment is None
        or refund is None
        or payment.order_id != order.id
        or refund.order_id != order.id
        or refund.payment_id != payment.id
    ):
        return None
    return order, payment, refund


def _commit_or_unavailable(db: Session) -> None:
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Refund status is temporarily unavailable.",
        ) from None


def _persist_refund_result(
    db: Session,
    refund_id: UUID,
    result: RazorpayRefund,
) -> Refund:
    scope = _lock_refund_scope(db, refund_id)
    if scope is None:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Refund status is temporarily unavailable.",
        )
    order, payment, refund = scope
    if refund.status == RefundStatus.PROCESSED.value:
        db.commit()
        return refund
    if refund.status == RefundStatus.RECONCILIATION_REQUIRED.value:
        db.commit()
        return refund
    if refund.status == RefundStatus.FAILED.value and result.status != "processed":
        db.commit()
        return refund
    if (
        refund.provider_refund_id is not None
        and refund.provider_refund_id != result.id
    ):
        refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
        refund.provider_error_code = "provider_refund_id_conflict"
    else:
        refund.provider_refund_id = result.id
        refund.provider_status = result.status
        if result.status == "processed":
            completed, reason = finalize_processed_refund(
                db,
                refund,
                payment,
                order,
                provider_refund_id=result.id,
                now=datetime.now(timezone.utc),
            )
            if not completed:
                refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
                refund.provider_error_code = reason
        elif (
            result.status == "failed"
            and refund.status == RefundStatus.PENDING.value
        ):
            refund.status = RefundStatus.FAILED.value
            refund.provider_error_code = "provider_refund_failed"
    _commit_or_unavailable(db)
    return refund


def _persist_refund_failure(
    db: Session,
    refund_id: UUID,
) -> Refund:
    scope = _lock_refund_scope(db, refund_id)
    if scope is None:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Refund status is temporarily unavailable.",
        )
    _order, _payment, refund = scope
    if refund.status == RefundStatus.PENDING.value:
        refund.status = RefundStatus.FAILED.value
        refund.provider_error_code = "provider_rejected"
    _commit_or_unavailable(db)
    return refund


def _send_refund_request(
    db: Session,
    razorpay: RazorpayClient,
    *,
    refund_id: UUID,
    payment_id: str,
    amount: Decimal,
    idempotency_key: str,
    response: Response,
) -> RefundResponse:
    amount_paise = amount_to_paise(amount)
    if amount_paise is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This payment cannot be refunded automatically.",
        )
    try:
        provider_refund = razorpay.create_refund(
            payment_id=payment_id,
            amount_paise=amount_paise,
            idempotency_key=idempotency_key,
        )
    except (RazorpayRequestRejected, RazorpayResourceNotFound):
        refund = _persist_refund_failure(
            db,
            refund_id,
        )
        response.status_code = status.HTTP_502_BAD_GATEWAY
        return _refund_response(refund)
    except RazorpayOutcomeUnknown:
        db.rollback()
        refund = db.get(Refund, refund_id)
        if refund is None:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Refund status is temporarily unavailable.",
            )
        response.status_code = status.HTTP_202_ACCEPTED
        return _refund_response(refund)

    refund = _persist_refund_result(db, refund_id, provider_refund)
    if refund.status in {
        RefundStatus.PENDING.value,
        RefundStatus.RECONCILIATION_REQUIRED.value,
    }:
        response.status_code = status.HTTP_202_ACCEPTED
    elif refund.status == RefundStatus.FAILED.value:
        response.status_code = status.HTTP_502_BAD_GATEWAY
    return _refund_response(refund)


@router.post(
    "/admin/orders/{order_id}/refund",
    response_model=RefundResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_order_refund(
    order_id: UUID,
    refund_request: RefundCreateRequest,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
    razorpay: RazorpayClient = Depends(get_razorpay_client),
) -> RefundResponse:
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        )
    if (
        order.order_status
        not in {
            OrderStatus.PENDING_ACCEPTANCE.value,
            OrderStatus.REJECTED.value,
        }
        or order.payment_status != PaymentStatus.SUCCESS.value
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This order is not eligible for a refund.",
        )

    payments = db.scalars(
        select(Payment)
        .where(Payment.order_id == order.id)
        .order_by(Payment.id)
        .with_for_update()
    ).all()
    successful_payments = [
        payment
        for payment in payments
        if payment.status == PaymentStatus.SUCCESS.value
    ]
    if len(successful_payments) != 1:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This order is not eligible for a refund.",
        )
    payment = successful_payments[0]
    amount_paise = amount_to_paise(payment.amount)
    if (
        payment.provider != "razorpay"
        or payment.provider_payment_id is None
        or amount_paise is None
        or amount_paise < 100
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This payment cannot be refunded automatically.",
        )

    existing_refund = db.scalar(
        select(Refund).where(Refund.payment_id == payment.id)
    )
    if existing_refund is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A refund already exists for this payment.",
        )
    commission = db.scalar(
        select(CommissionLedger).where(
            CommissionLedger.payment_id == payment.id,
            CommissionLedger.order_id == order.id,
            CommissionLedger.entry_type == "commission",
        )
    )
    if (
        commission is None
        or commission.amount != order.commission_amount
        or commission.restaurant_id != order.restaurant_id
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This payment requires manual reconciliation.",
        )

    if order.order_status == OrderStatus.PENDING_ACCEPTANCE.value:
        old_status = order.order_status
        order.order_status = OrderStatus.REJECTED.value
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=old_status,
                new_status=OrderStatus.REJECTED.value,
                changed_by=admin.id,
            )
        )

    refund = Refund(
        payment_id=payment.id,
        order_id=order.id,
        amount=payment.amount,
        reason=refund_request.reason,
        initiated_by=admin.id,
        provider_idempotency_key=f"blref_{uuid4().hex}",
    )
    db.add(refund)
    try:
        db.flush()
        refund_id = refund.id
        provider_payment_id = payment.provider_payment_id
        amount = refund.amount
        idempotency_key = refund.provider_idempotency_key
        _commit_or_unavailable(db)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Refund could not be started.",
        ) from None

    return _send_refund_request(
        db,
        razorpay,
        refund_id=refund_id,
        payment_id=provider_payment_id,
        amount=amount,
        idempotency_key=idempotency_key,
        response=response,
    )


@router.post(
    "/admin/refunds/{refund_id}/retry",
    response_model=RefundResponse,
)
def retry_pending_refund(
    refund_id: UUID,
    response: Response,
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
    razorpay: RazorpayClient = Depends(get_razorpay_client),
) -> RefundResponse:
    scope = _lock_refund_scope(db, refund_id)
    if scope is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Refund not found.",
        )
    _order, payment, refund = scope
    if refund.status != RefundStatus.PENDING.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only a pending refund can be retried.",
        )
    if payment.provider_payment_id is None:
        refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
        refund.provider_error_code = "provider_payment_id_missing"
        _commit_or_unavailable(db)
        response.status_code = status.HTTP_202_ACCEPTED
        return _refund_response(refund)

    payment_id = payment.provider_payment_id
    amount = refund.amount
    idempotency_key = refund.provider_idempotency_key
    db.commit()
    return _send_refund_request(
        db,
        razorpay,
        refund_id=refund.id,
        payment_id=payment_id,
        amount=amount,
        idempotency_key=idempotency_key,
        response=response,
    )


@router.get(
    "/admin/refunds/{refund_id}",
    response_model=RefundResponse,
)
def get_admin_refund(
    refund_id: UUID,
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> RefundResponse:
    refund = db.get(Refund, refund_id)
    if refund is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Refund not found.",
        )
    return _refund_response(refund)
