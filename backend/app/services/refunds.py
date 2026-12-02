from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from fastapi import status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models import (
    CommissionLedger,
    Order,
    OrderStatus,
    OrderStatusHistory,
    Payment,
    PaymentStatus,
    Refund,
    RefundStatus,
)
from app.services.razorpay_client import (
    RazorpayClient,
    RazorpayOutcomeUnknown,
    RazorpayRefund,
    RazorpayRequestRejected,
    RazorpayResourceNotFound,
)


class RefundServiceError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class RefundOperationResult:
    refund: Refund
    status_code: int


def finalize_processed_refund(
    db: Session,
    refund: Refund,
    payment: Payment,
    order: Order,
    *,
    provider_refund_id: str,
    now: datetime,
) -> tuple[bool, str | None]:
    if refund.status == RefundStatus.PROCESSED.value:
        return True, None
    if (
        refund.payment_id != payment.id
        or refund.order_id != order.id
        or payment.order_id != order.id
        or order.order_status != OrderStatus.REJECTED.value
        or payment.status not in {
            PaymentStatus.SUCCESS.value,
            PaymentStatus.REFUNDED.value,
        }
        or order.payment_status not in {
            PaymentStatus.SUCCESS.value,
            PaymentStatus.REFUNDED.value,
        }
    ):
        return False, "refund_state_mismatch"

    commission = db.scalar(
        select(CommissionLedger)
        .where(
            CommissionLedger.payment_id == payment.id,
            CommissionLedger.order_id == order.id,
            CommissionLedger.entry_type == "commission",
        )
        .with_for_update()
    )
    if (
        commission is None
        or commission.restaurant_id != order.restaurant_id
        or commission.amount != order.commission_amount
    ):
        return False, "commission_entry_mismatch"

    reversal = db.scalar(
        select(CommissionLedger)
        .where(CommissionLedger.refund_id == refund.id)
        .with_for_update()
    )
    if reversal is None:
        db.add(
            CommissionLedger(
                order_id=order.id,
                restaurant_id=order.restaurant_id,
                entry_type="commission_reversal",
                amount=commission.amount,
                description="Commission reversal for processed full refund",
                refund_id=refund.id,
            )
        )
    elif (
        reversal.entry_type != "commission_reversal"
        or reversal.order_id != order.id
        or reversal.restaurant_id != order.restaurant_id
        or reversal.payment_id is not None
        or reversal.amount != commission.amount
    ):
        return False, "commission_reversal_mismatch"

    refund.provider_refund_id = provider_refund_id
    refund.provider_status = "processed"
    refund.status = RefundStatus.PROCESSED.value
    refund.processed_at = now
    payment.status = PaymentStatus.REFUNDED.value
    order.payment_status = PaymentStatus.REFUNDED.value
    return True, None


def amount_to_paise(amount: Decimal) -> int | None:
    if not amount.is_finite() or amount <= 0:
        return None
    amount_paise = amount * Decimal("100")
    if amount_paise != amount_paise.to_integral_value():
        return None
    return int(amount_paise)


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
        raise RefundServiceError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Refund status is temporarily unavailable.",
        ) from None


def _persist_refund_result(
    db: Session,
    refund_id: UUID,
    result: RazorpayRefund,
) -> Refund:
    scope = _lock_refund_scope(db, refund_id)
    if scope is None:
        db.rollback()
        raise RefundServiceError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Refund status is temporarily unavailable.",
        )
    order, payment, refund = scope
    if refund.status in {
        RefundStatus.PROCESSED.value,
        RefundStatus.RECONCILIATION_REQUIRED.value,
    }:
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


def _persist_refund_failure(db: Session, refund_id: UUID) -> Refund:
    scope = _lock_refund_scope(db, refund_id)
    if scope is None:
        db.rollback()
        raise RefundServiceError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Refund status is temporarily unavailable.",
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
) -> RefundOperationResult:
    amount_paise = amount_to_paise(amount)
    if amount_paise is None:
        raise RefundServiceError(
            status.HTTP_409_CONFLICT,
            "This payment cannot be refunded automatically.",
        )
    try:
        provider_refund = razorpay.create_refund(
            payment_id=payment_id,
            amount_paise=amount_paise,
            idempotency_key=idempotency_key,
        )
    except (RazorpayRequestRejected, RazorpayResourceNotFound):
        refund = _persist_refund_failure(db, refund_id)
        return RefundOperationResult(refund, status.HTTP_502_BAD_GATEWAY)
    except RazorpayOutcomeUnknown:
        db.rollback()
        refund = db.get(Refund, refund_id)
        if refund is None:
            raise RefundServiceError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Refund status is temporarily unavailable.",
            )
        return RefundOperationResult(refund, status.HTTP_202_ACCEPTED)

    refund = _persist_refund_result(db, refund_id, provider_refund)
    if refund.status in {
        RefundStatus.PENDING.value,
        RefundStatus.RECONCILIATION_REQUIRED.value,
    }:
        response_status = status.HTTP_202_ACCEPTED
    elif refund.status == RefundStatus.FAILED.value:
        response_status = status.HTTP_502_BAD_GATEWAY
    else:
        response_status = status.HTTP_201_CREATED
    return RefundOperationResult(refund, response_status)


def initiate_full_refund(
    db: Session,
    razorpay: RazorpayClient,
    *,
    order_id: UUID,
    initiated_by: UUID,
    reason: str,
    restaurant_id: UUID | None = None,
    pending_acceptance_only: bool = False,
    require_verified_capture: bool = False,
) -> RefundOperationResult:
    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None or (
        restaurant_id is not None and order.restaurant_id != restaurant_id
    ):
        raise RefundServiceError(status.HTTP_404_NOT_FOUND, "Order not found.")

    eligible_order_statuses = {OrderStatus.PENDING_ACCEPTANCE.value}
    if not pending_acceptance_only:
        eligible_order_statuses.add(OrderStatus.REJECTED.value)
    if (
        order.order_status not in eligible_order_statuses
        or order.payment_status != PaymentStatus.SUCCESS.value
    ):
        raise RefundServiceError(
            status.HTTP_409_CONFLICT,
            "This order is not eligible for a refund.",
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
        raise RefundServiceError(
            status.HTTP_409_CONFLICT,
            "This order is not eligible for a refund.",
        )
    payment = successful_payments[0]
    amount_paise = amount_to_paise(payment.amount)
    if (
        payment.provider != "razorpay"
        or payment.provider_payment_id is None
        or amount_paise is None
        or amount_paise < 100
        or (
            require_verified_capture
            and (
                payment.provider_order_id is None
                or payment.provider_amount != payment.amount
                or payment.provider_currency != "INR"
                or payment.currency != "INR"
            )
        )
    ):
        raise RefundServiceError(
            status.HTTP_409_CONFLICT,
            "This payment cannot be refunded automatically.",
        )

    existing_refund = db.scalar(
        select(Refund).where(Refund.payment_id == payment.id)
    )
    if existing_refund is not None:
        raise RefundServiceError(
            status.HTTP_409_CONFLICT,
            "A refund already exists for this payment.",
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
        raise RefundServiceError(
            status.HTTP_409_CONFLICT,
            "This payment requires manual reconciliation.",
        )

    if order.order_status == OrderStatus.PENDING_ACCEPTANCE.value:
        old_status = order.order_status
        order.order_status = OrderStatus.REJECTED.value
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=old_status,
                new_status=OrderStatus.REJECTED.value,
                changed_by=initiated_by,
            )
        )

    refund = Refund(
        payment_id=payment.id,
        order_id=order.id,
        amount=payment.amount,
        reason=reason,
        initiated_by=initiated_by,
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
        raise RefundServiceError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Refund could not be started.",
        ) from None

    return _send_refund_request(
        db,
        razorpay,
        refund_id=refund_id,
        payment_id=provider_payment_id,
        amount=amount,
        idempotency_key=idempotency_key,
    )


def retry_pending_refund(
    db: Session,
    razorpay: RazorpayClient,
    refund_id: UUID,
) -> RefundOperationResult:
    scope = _lock_refund_scope(db, refund_id)
    if scope is None:
        raise RefundServiceError(status.HTTP_404_NOT_FOUND, "Refund not found.")
    _order, payment, refund = scope
    if refund.status != RefundStatus.PENDING.value:
        raise RefundServiceError(
            status.HTTP_409_CONFLICT,
            "Only a pending refund can be retried.",
        )
    if payment.provider_payment_id is None:
        refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
        refund.provider_error_code = "provider_payment_id_missing"
        _commit_or_unavailable(db)
        return RefundOperationResult(refund, status.HTTP_202_ACCEPTED)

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
    )
