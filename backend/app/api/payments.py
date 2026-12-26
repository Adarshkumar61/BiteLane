import hashlib
import hmac
import json
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Iterator, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_customer_profile
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models import (
    CommissionLedger,
    Order,
    OrderStatus,
    OrderStatusHistory,
    Payment,
    PaymentStatus,
    Profile,
)
from app.services.notifications import (
    capture_realtime_envelope,
    enqueue_order_paid_event,
    schedule_order_outbox_realtime_best_effort,
    session_factory_for_session,
)
from app.services.razorpay_client import (
    RazorpayClient,
    RazorpayOutcomeUnknown,
    RazorpayRequestRejected,
    RazorpayResourceNotFound,
)


router = APIRouter(tags=["payments"])

_ORDER_EXPIRY = timedelta(minutes=10)
_MONEY_QUANTUM = Decimal("0.01")


class RazorpayCheckoutConfig(BaseModel):
    key: str
    order_id: str
    amount: int
    currency: str


class PaymentAttemptResponse(BaseModel):
    id: UUID
    order_id: UUID
    attempt_status: str
    order_status: str
    order_payment_status: str
    amount: Decimal
    currency: str
    expires_at: datetime
    checkout: Optional[RazorpayCheckoutConfig]
    requires_reconciliation: bool
    message: Optional[str]


class CheckoutVerificationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    razorpay_order_id: str = Field(min_length=1, max_length=128)
    razorpay_payment_id: str = Field(
        min_length=5,
        max_length=128,
        pattern=r"^pay_[A-Za-z0-9_]{1,124}$",
    )
    razorpay_signature: Optional[str] = Field(default=None, max_length=256)


def get_razorpay_client(
    settings: Settings = Depends(get_settings),
) -> Iterator[RazorpayClient]:
    if not settings.razorpay_key_id or not settings.razorpay_key_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Payment service is not configured.",
        )
    client = RazorpayClient(
        settings.razorpay_key_id,
        settings.razorpay_key_secret,
    )
    try:
        yield client
    finally:
        client.close()


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _expires_at(order: Order) -> datetime:
    return _as_utc(order.created_at) + _ORDER_EXPIRY


def _amount_to_paise(amount: Decimal) -> int:
    if not amount.is_finite() or amount <= 0:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This order cannot be paid.",
        )
    paise = amount * 100
    if paise != paise.to_integral_value():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This order has an invalid payment amount.",
        )
    return int(paise)


def _attempt_request_hash(order_id: UUID) -> str:
    payload = json.dumps(
        {"order_id": str(order_id)},
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _load_owned_order(
    db: Session,
    order_id: UUID,
    customer_id: UUID,
    *,
    lock: bool,
) -> Optional[Order]:
    statement = select(Order).where(
        Order.id == order_id,
        Order.customer_id == customer_id,
    )
    if lock:
        statement = statement.with_for_update()
    return db.scalar(statement)


def _load_attempt(
    db: Session,
    order_id: UUID,
    payment_id: UUID,
    *,
    lock: bool,
) -> Optional[Payment]:
    statement = select(Payment).where(
        Payment.id == payment_id,
        Payment.order_id == order_id,
    )
    if lock:
        statement = statement.with_for_update()
    return db.scalar(statement)


def _expire_order_if_due(db: Session, order: Order, now: datetime) -> bool:
    if order.order_status == OrderStatus.EXPIRED.value:
        return True
    if (
        order.order_status != OrderStatus.PENDING_ACCEPTANCE.value
        or order.payment_status == PaymentStatus.SUCCESS.value
        or _as_utc(now) < _expires_at(order)
    ):
        return False

    old_status = order.order_status
    pending_attempts = db.scalars(
        select(Payment)
        .where(
            Payment.order_id == order.id,
            Payment.status == PaymentStatus.PENDING.value,
        )
        .with_for_update()
    ).all()
    order.order_status = OrderStatus.EXPIRED.value
    if order.payment_status != PaymentStatus.RECONCILIATION_REQUIRED.value:
        order.payment_status = (
            PaymentStatus.RECONCILIATION_REQUIRED.value
            if pending_attempts
            else PaymentStatus.FAILED.value
        )
    for payment in pending_attempts:
        payment.status = PaymentStatus.EXPIRED.value
    db.add(
        OrderStatusHistory(
            order_id=order.id,
            old_status=old_status,
            new_status=OrderStatus.EXPIRED.value,
            changed_by=None,
        )
    )
    db.commit()
    return True


def _attempt_response(
    payment: Payment,
    order: Order,
    settings: Settings,
    *,
    message: Optional[str] = None,
) -> PaymentAttemptResponse:
    is_checkout_ready = (
        payment.status == PaymentStatus.PENDING.value
        and payment.provider_order_id is not None
        and order.order_status == OrderStatus.PENDING_ACCEPTANCE.value
        and order.payment_status == PaymentStatus.PENDING.value
    )
    checkout = None
    if is_checkout_ready:
        checkout = RazorpayCheckoutConfig(
            key=settings.razorpay_key_id or "",
            order_id=payment.provider_order_id or "",
            amount=_amount_to_paise(payment.amount),
            currency=payment.currency,
        )
    requires_reconciliation = (
        payment.status == PaymentStatus.LATE_CAPTURED.value
        or order.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value
        or (
            payment.status == PaymentStatus.PENDING.value
            and payment.provider_order_id is None
        )
    )
    return PaymentAttemptResponse(
        id=payment.id,
        order_id=order.id,
        attempt_status=payment.status,
        order_status=order.order_status,
        order_payment_status=order.payment_status,
        amount=payment.amount,
        currency=payment.currency,
        expires_at=_expires_at(order),
        checkout=checkout,
        requires_reconciliation=requires_reconciliation,
        message=message,
    )


def _get_or_404(
    db: Session,
    order_id: UUID,
    customer_id: UUID,
    payment_id: UUID,
    *,
    lock: bool,
) -> tuple[Order, Payment]:
    order = _load_owned_order(db, order_id, customer_id, lock=lock)
    if order is None:
        raise HTTPException(status_code=404, detail="Payment attempt not found.")
    payment = _load_attempt(db, order_id, payment_id, lock=lock)
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment attempt not found.")
    return order, payment


def _signature_is_valid(
    key_secret: str,
    stored_order_id: str,
    supplied_payment_id: str,
    supplied_signature: str,
) -> bool:
    message = f"{stored_order_id}|{supplied_payment_id}".encode("utf-8")
    expected = hmac.new(
        key_secret.encode("utf-8"),
        message,
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected, supplied_signature)


def _provider_amount_to_decimal(amount_paise: int) -> Decimal:
    return (Decimal(amount_paise) / Decimal("100")).quantize(_MONEY_QUANTUM)


@router.post(
    "/orders/{order_id}/payments",
    response_model=PaymentAttemptResponse,
    status_code=status.HTTP_201_CREATED,
)
def start_payment_attempt(
    order_id: UUID,
    response: Response,
    idempotency_key: str = Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9._:-]+$",
    ),
    profile: Profile = Depends(get_customer_profile),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    razorpay: RazorpayClient = Depends(get_razorpay_client),
) -> PaymentAttemptResponse:
    customer_id = profile.id
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    order = _load_owned_order(db, order_id, customer_id, lock=True)
    if order is None:
        raise HTTPException(status_code=404, detail="Order not found.")

    expired = _expire_order_if_due(db, order, utc_now())
    if expired:
        order = _load_owned_order(db, order_id, customer_id, lock=False)
        if order is None:
            raise HTTPException(status_code=404, detail="Order not found.")
    request_hash = _attempt_request_hash(order.id)
    existing = db.scalar(
        select(Payment)
        .where(Payment.idempotency_key == idempotency_key)
        .with_for_update()
    )
    if existing is not None:
        if (
            existing.order_id != order.id
            or (
                existing.idempotency_payload_hash is not None
                and existing.idempotency_payload_hash != request_hash
            )
        ):
            raise HTTPException(
                status_code=409,
                detail="Idempotency-Key was already used for another payment request.",
            )
        response.status_code = status.HTTP_200_OK
        message = (
            "Payment initialization is awaiting reconciliation."
            if existing.status == PaymentStatus.PENDING.value
            and existing.provider_order_id is None
            else None
        )
        return _attempt_response(existing, order, settings, message=message)

    if expired:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This order has expired and cannot be paid.",
        )
    if (
        order.order_status != OrderStatus.PENDING_ACCEPTANCE.value
        or order.payment_status != PaymentStatus.PENDING.value
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This order is not eligible for payment.",
        )

    amount_paise = _amount_to_paise(order.total_amount)
    late_capture = db.scalar(
        select(Payment.id).where(
            Payment.order_id == order.id,
            Payment.status == PaymentStatus.LATE_CAPTURED.value,
        )
    )
    if late_capture is not None:
        order.payment_status = PaymentStatus.RECONCILIATION_REQUIRED.value
        db.commit()
        raise HTTPException(
            status_code=409,
            detail="This order requires payment reconciliation before another attempt.",
        )

    active_attempt = db.scalar(
        select(Payment)
        .where(
            Payment.order_id == order.id,
            Payment.status == PaymentStatus.PENDING.value,
        )
        .with_for_update()
    )
    if active_attempt is not None:
        raise HTTPException(
            status_code=409,
            detail="A payment attempt is still pending. Check its status before retrying.",
        )

    payment = Payment(
        order_id=order.id,
        amount=order.total_amount,
        idempotency_key=idempotency_key,
        idempotency_payload_hash=request_hash,
    )
    db.add(payment)
    try:
        db.flush()
        payment.provider_receipt = f"bl-{payment.id.hex}"
        db.commit()
    except IntegrityError as error:
        db.rollback()
        concurrent_attempt = db.scalar(
            select(Payment).where(Payment.idempotency_key == idempotency_key)
        )
        if (
            concurrent_attempt is not None
            and concurrent_attempt.order_id == order_id
            and (
                concurrent_attempt.idempotency_payload_hash is None
                or concurrent_attempt.idempotency_payload_hash == request_hash
            )
        ):
            current_order = _load_owned_order(
                db,
                order_id,
                customer_id,
                lock=False,
            )
            if current_order is not None:
                response.status_code = status.HTTP_200_OK
                return _attempt_response(
                    concurrent_attempt,
                    current_order,
                    settings,
                    message=(
                        "Payment initialization is awaiting reconciliation."
                        if concurrent_attempt.status == PaymentStatus.PENDING.value
                        and concurrent_attempt.provider_order_id is None
                        else None
                    ),
                )
        raise HTTPException(
            status_code=409,
            detail="A payment attempt already exists for this order.",
        ) from error
    except SQLAlchemyError:
        db.rollback()
        raise

    # Commit the attempt first; never hold a database lock during provider I/O.
    order, payment = _get_or_404(
        db,
        order_id,
        customer_id,
        payment.id,
        lock=True,
    )
    if _expire_order_if_due(db, order, utc_now()):
        db.refresh(order)
        db.refresh(payment)
        payment.status = PaymentStatus.FAILED.value
        order.payment_status = PaymentStatus.FAILED.value
        db.commit()
        order, payment = _get_or_404(
            db,
            order_id,
            customer_id,
            payment.id,
            lock=False,
        )
        response.status_code = status.HTTP_202_ACCEPTED
        return _attempt_response(
            payment,
            order,
            settings,
            message="The order expired before payment could be initialized.",
        )
    db.commit()

    try:
        provider_order = razorpay.create_order(
            amount_paise=amount_paise,
            receipt=payment.provider_receipt or "",
        )
    except (RazorpayRequestRejected, RazorpayResourceNotFound):
        order, payment = _get_or_404(
            db,
            order_id,
            customer_id,
            payment.id,
            lock=True,
        )
        expired = _expire_order_if_due(db, order, utc_now())
        if not expired:
            order, payment = _get_or_404(
                db,
                order_id,
                customer_id,
                payment.id,
                lock=True,
            )
            payment.status = PaymentStatus.FAILED.value
            db.commit()
        else:
            order, payment = _get_or_404(
                db,
                order_id,
                customer_id,
                payment.id,
                lock=False,
            )
        return _attempt_response(
            payment,
            order,
            settings,
            message=(
                "The order expired before payment could be initialized."
                if expired
                else "The payment provider rejected this attempt. You may retry."
            ),
        )
    except RazorpayOutcomeUnknown:
        order, payment = _get_or_404(
            db,
            order_id,
            customer_id,
            payment.id,
            lock=True,
        )
        expired = _expire_order_if_due(db, order, utc_now())
        if expired:
            order, payment = _get_or_404(
                db,
                order_id,
                customer_id,
                payment.id,
                lock=False,
            )
            order.payment_status = PaymentStatus.RECONCILIATION_REQUIRED.value
            db.commit()
            order, payment = _get_or_404(
                db,
                order_id,
                customer_id,
                payment.id,
                lock=False,
            )
        response.status_code = status.HTTP_202_ACCEPTED
        return _attempt_response(
            payment,
            order,
            settings,
            message="Payment initialization is awaiting reconciliation.",
        )

    order, payment = _get_or_404(
        db,
        order_id,
        customer_id,
        payment.id,
        lock=True,
    )
    expired = _expire_order_if_due(db, order, utc_now())
    order, payment = _get_or_404(
        db,
        order_id,
        customer_id,
        payment.id,
        lock=True,
    )
    payment.provider_order_id = provider_order.id
    if expired or order.order_status == OrderStatus.EXPIRED.value:
        payment.status = PaymentStatus.EXPIRED.value
        order.payment_status = PaymentStatus.RECONCILIATION_REQUIRED.value
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=503,
            detail="Payment setup is awaiting reconciliation.",
        )
    if payment.status == PaymentStatus.EXPIRED.value:
        response.status_code = status.HTTP_202_ACCEPTED
        return _attempt_response(
            payment,
            order,
            settings,
            message="The order expired before checkout could be opened.",
        )
    return _attempt_response(payment, order, settings)


@router.get(
    "/orders/{order_id}/payments/{payment_id}",
    response_model=PaymentAttemptResponse,
)
def get_payment_attempt(
    order_id: UUID,
    payment_id: UUID,
    response: Response,
    profile: Profile = Depends(get_customer_profile),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PaymentAttemptResponse:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    customer_id = profile.id
    order, payment = _get_or_404(
        db,
        order_id,
        customer_id,
        payment_id,
        lock=True,
    )
    expired = _expire_order_if_due(db, order, utc_now())
    if expired:
        order, payment = _get_or_404(
            db,
            order_id,
            customer_id,
            payment_id,
            lock=False,
        )
    return _attempt_response(payment, order, settings)


@router.post(
    "/orders/{order_id}/payments/{payment_id}/verify",
    response_model=PaymentAttemptResponse,
)
def verify_payment_attempt(
    order_id: UUID,
    payment_id: UUID,
    verification: CheckoutVerificationRequest,
    response: Response,
    background_tasks: BackgroundTasks,
    profile: Profile = Depends(get_customer_profile),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    razorpay: RazorpayClient = Depends(get_razorpay_client),
) -> PaymentAttemptResponse:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    customer_id = profile.id
    order, payment = _get_or_404(
        db,
        order_id,
        customer_id,
        payment_id,
        lock=True,
    )
    provider_order_id = payment.provider_order_id
    if provider_order_id is None or provider_order_id != verification.razorpay_order_id:
        raise HTTPException(
            status_code=400,
            detail="Payment verification failed.",
        )
    signature = verification.razorpay_signature
    signature_is_well_formed = bool(
        signature and re.fullmatch(r"[a-fA-F0-9]{64}", signature)
    )
    signature_is_valid = bool(
        signature_is_well_formed
        and settings.razorpay_key_secret
        and _signature_is_valid(
            settings.razorpay_key_secret,
            provider_order_id,
            verification.razorpay_payment_id,
            signature or "",
        )
    )
    if not signature_is_valid and payment.status in {
        PaymentStatus.SUCCESS.value,
        PaymentStatus.FAILED.value,
        PaymentStatus.LATE_CAPTURED.value,
    } and payment.provider_payment_id == verification.razorpay_payment_id:
        raise HTTPException(
            status_code=400,
            detail="Payment verification failed.",
        )

    if signature_is_valid and payment.status in {
        PaymentStatus.SUCCESS.value,
        PaymentStatus.FAILED.value,
        PaymentStatus.LATE_CAPTURED.value,
    } and payment.provider_payment_id == verification.razorpay_payment_id:
        return _attempt_response(payment, order, settings)

    db.commit()
    try:
        provider_payment = razorpay.fetch_payment(
            verification.razorpay_payment_id,
        )
    except (RazorpayOutcomeUnknown, RazorpayResourceNotFound):
        if not signature_is_valid:
            raise HTTPException(
                status_code=400,
                detail="Payment verification failed.",
            )
        response.status_code = status.HTTP_202_ACCEPTED
        return _attempt_response(
            payment,
            order,
            settings,
            message="Payment verification is pending confirmation.",
        )

    if (
        provider_payment.id != verification.razorpay_payment_id
        or provider_payment.order_id != provider_order_id
    ):
        raise HTTPException(
            status_code=400,
            detail="Payment verification failed.",
        )

    order, payment = _get_or_404(
        db,
        order_id,
        customer_id,
        payment_id,
        lock=True,
    )
    expired = _expire_order_if_due(db, order, utc_now())
    order, payment = _get_or_404(
        db,
        order_id,
        customer_id,
        payment_id,
        lock=True,
    )
    if not signature_is_valid and provider_payment.status == "captured":
        provider_amount = _provider_amount_to_decimal(provider_payment.amount)
        capture_matches_order = (
            provider_payment.amount == _amount_to_paise(payment.amount)
            and provider_payment.currency == "INR"
            and payment.currency == "INR"
        )
        already_reconciled = (
            payment.status == PaymentStatus.LATE_CAPTURED.value
            and payment.provider_payment_id == provider_payment.id
        )
        payment_id_already_recorded = (
            payment.provider_payment_id is not None
            and payment.provider_payment_id != provider_payment.id
            and payment.status == PaymentStatus.LATE_CAPTURED.value
        )
        if (
            capture_matches_order
            and not already_reconciled
            and not payment_id_already_recorded
            and payment.status != PaymentStatus.SUCCESS.value
        ):
            payment.provider_amount = provider_amount
            payment.provider_currency = provider_payment.currency
            payment.provider_payment_id = provider_payment.id
            payment.status = PaymentStatus.LATE_CAPTURED.value
            if order.payment_status != PaymentStatus.SUCCESS.value:
                order.payment_status = PaymentStatus.RECONCILIATION_REQUIRED.value
            try:
                db.commit()
            except IntegrityError:
                db.rollback()
        raise HTTPException(
            status_code=400,
            detail="Payment verification failed.",
        )

    if payment.status == PaymentStatus.SUCCESS.value:
        if payment.provider_payment_id == provider_payment.id:
            return _attempt_response(payment, order, settings)
        raise HTTPException(
            status_code=409,
            detail="This payment attempt has already been completed.",
        )
    provider_amount = _provider_amount_to_decimal(provider_payment.amount)
    payment.provider_amount = provider_amount
    payment.provider_currency = provider_payment.currency
    payment.provider_payment_id = provider_payment.id

    if provider_payment.status == "failed":
        if payment.status == PaymentStatus.EXPIRED.value or expired:
            payment.status = PaymentStatus.FAILED.value
        elif payment.status == PaymentStatus.PENDING.value:
            payment.status = PaymentStatus.FAILED.value
        if (
            order.order_status == OrderStatus.EXPIRED.value
            and order.payment_status != PaymentStatus.SUCCESS.value
        ):
            unresolved_attempt = db.scalar(
                select(Payment.id).where(
                    Payment.order_id == order.id,
                    Payment.id != payment.id,
                    or_(
                        Payment.status.in_(
                            [
                                PaymentStatus.PENDING.value,
                                PaymentStatus.LATE_CAPTURED.value,
                            ]
                        ),
                        and_(
                            Payment.status == PaymentStatus.EXPIRED.value,
                            Payment.provider_order_id.is_not(None),
                        ),
                    ),
                )
            )
            if unresolved_attempt is None:
                order.payment_status = PaymentStatus.FAILED.value
        db.commit()
        if not signature_is_valid:
            raise HTTPException(
                status_code=400,
                detail="Payment verification failed.",
            )
        return _attempt_response(
            payment,
            order,
            settings,
            message="The provider confirmed that this payment attempt failed.",
        )

    if provider_payment.status != "captured":
        if expired and payment.status == PaymentStatus.PENDING.value:
            payment.status = PaymentStatus.EXPIRED.value
            db.commit()
        else:
            db.commit()
        if not signature_is_valid:
            raise HTTPException(
                status_code=400,
                detail="Payment verification failed.",
            )
        response.status_code = status.HTTP_202_ACCEPTED
        return _attempt_response(
            payment,
            order,
            settings,
            message="Payment is not captured yet. Fulfilment remains locked.",
        )

    expected_amount_paise = _amount_to_paise(payment.amount)
    payment_matches_order = (
        signature_is_valid
        and provider_payment.amount == expected_amount_paise
        and provider_payment.currency == "INR"
        and payment.currency == "INR"
    )
    order_is_eligible = (
        not expired
        and order.order_status == OrderStatus.PENDING_ACCEPTANCE.value
        and order.payment_status == PaymentStatus.PENDING.value
    )

    if not payment_matches_order or not order_is_eligible:
        payment.status = PaymentStatus.LATE_CAPTURED.value
        if order.payment_status != PaymentStatus.SUCCESS.value:
            order.payment_status = PaymentStatus.RECONCILIATION_REQUIRED.value
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            order, payment = _get_or_404(
                db,
                order_id,
                customer_id,
                payment_id,
                lock=True,
            )
        return _attempt_response(
            payment,
            order,
            settings,
            message=(
                "A captured payment requires manual reconciliation. "
                "The order will not be fulfilled automatically."
            ),
        )

    payment.status = PaymentStatus.SUCCESS.value
    order.payment_status = PaymentStatus.SUCCESS.value
    if order.paid_at is None:
        order.paid_at = utc_now()
    db.add(
        CommissionLedger(
            order_id=order.id,
            restaurant_id=order.restaurant_id,
            payment_id=payment.id,
            entry_type="commission",
            amount=order.commission_amount,
            description=f"Platform commission ({order.commission_bps} bps) after verified captured payment",
        )
    )
    try:
        paid_outbox = enqueue_order_paid_event(db, order, now=order.paid_at)
        realtime_envelope = capture_realtime_envelope(paid_outbox)
        db.commit()
    except IntegrityError:
        db.rollback()
        order, payment = _get_or_404(
            db,
            order_id,
            customer_id,
            payment_id,
            lock=True,
        )
        if payment.status == PaymentStatus.SUCCESS.value:
            return _attempt_response(payment, order, settings)
        payment.status = PaymentStatus.LATE_CAPTURED.value
        if order.payment_status != PaymentStatus.SUCCESS.value:
            order.payment_status = PaymentStatus.RECONCILIATION_REQUIRED.value
        db.commit()
        return _attempt_response(
            payment,
            order,
            settings,
            message=(
                "A captured payment requires manual reconciliation. "
                "The order will not be fulfilled automatically."
            ),
        )
    except SQLAlchemyError:
        db.rollback()
        raise

    schedule_order_outbox_realtime_best_effort(
        background_tasks,
        settings,
        realtime_envelope,
        session_factory=session_factory_for_session(db),
    )
    return _attempt_response(payment, order, settings)
