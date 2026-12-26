import hashlib
import hmac
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models import (
    CommissionLedger,
    Order,
    OrderStatus,
    OrderStatusHistory,
    Payment,
    PaymentStatus,
    Refund,
    RefundStatus,
    RazorpayWebhookEvent,
    RazorpayWebhookOutcome,
)
from app.services.notifications import (
    RealtimeDispatchEnvelope,
    capture_realtime_envelope,
    enqueue_order_paid_event,
    schedule_order_outbox_realtime_best_effort,
    session_factory_for_session,
)
from app.services.refunds import amount_to_paise, finalize_processed_refund


router = APIRouter(tags=["webhooks"])

_EVENT_ID_PATTERN = re.compile(r"evt_[A-Za-z0-9_]{1,124}\Z")
_EVENT_TYPE_PATTERN = re.compile(r"[a-z][a-z0-9_.]{0,99}\Z")
_PAYMENT_ID_PATTERN = re.compile(r"pay_[A-Za-z0-9_]{1,124}\Z")
_REFUND_ID_PATTERN = re.compile(r"rfnd_[A-Za-z0-9_]{1,123}\Z")
_PROVIDER_ORDER_ID_PATTERN = re.compile(r"order_[A-Za-z0-9_]{1,122}\Z")
_SIGNATURE_PATTERN = re.compile(r"[a-fA-F0-9]{64}\Z")
_ORDER_EXPIRY = timedelta(minutes=10)
_MONEY_QUANTUM = Decimal("0.01")
_SUPPORTED_EVENTS = {
    "payment.authorized",
    "payment.captured",
    "payment.failed",
    "order.paid",
}
_CAPTURE_PAYMENT_EVENTS = {"payment.captured", "order.paid"}
_SUPPORTED_REFUND_EVENTS = {
    "refund.created",
    "refund.processed",
    "refund.failed",
    "refund.speed_changed",
}


@dataclass(frozen=True)
class PaymentEventDetails:
    payment_id: Optional[str]
    order_id: Optional[str]
    amount_paise: Optional[int]
    currency: Optional[str]
    payment_status: Optional[str]
    structurally_valid: bool


@dataclass(frozen=True)
class RefundEventDetails:
    refund_id: Optional[str]
    payment_id: Optional[str]
    amount_paise: Optional[int]
    currency: Optional[str]
    refund_status: Optional[str]
    structurally_valid: bool


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _payment_event_details(document: dict[str, object]) -> PaymentEventDetails:
    payload = document.get("payload")
    payment_wrapper = payload.get("payment") if isinstance(payload, dict) else None
    entity = (
        payment_wrapper.get("entity")
        if isinstance(payment_wrapper, dict)
        else None
    )
    if not isinstance(entity, dict):
        return PaymentEventDetails(None, None, None, None, None, False)

    raw_payment_id = entity.get("id")
    payment_id = (
        raw_payment_id
        if isinstance(raw_payment_id, str)
        and _PAYMENT_ID_PATTERN.fullmatch(raw_payment_id)
        else None
    )
    raw_order_id = entity.get("order_id")
    order_id = (
        raw_order_id
        if isinstance(raw_order_id, str)
        and _PROVIDER_ORDER_ID_PATTERN.fullmatch(raw_order_id)
        else None
    )
    raw_amount = entity.get("amount")
    amount_paise = (
        raw_amount
        if type(raw_amount) is int and 0 <= raw_amount <= 2**63 - 1
        else None
    )
    raw_currency = entity.get("currency")
    currency_is_valid = raw_currency is None or (
        isinstance(raw_currency, str) and len(raw_currency) == 3
    )
    currency = raw_currency if isinstance(raw_currency, str) else None
    raw_status = entity.get("status")
    payment_status = (
        raw_status
        if isinstance(raw_status, str) and 0 < len(raw_status) <= 32
        else None
    )
    return PaymentEventDetails(
        payment_id=payment_id,
        order_id=order_id,
        amount_paise=amount_paise,
        currency=currency,
        payment_status=payment_status,
        structurally_valid=(
            payment_id is not None
            and order_id is not None
            and amount_paise is not None
            and currency_is_valid
            and payment_status is not None
        ),
    )


def _refund_event_details(document: dict[str, object]) -> RefundEventDetails:
    payload = document.get("payload")
    refund_wrapper = payload.get("refund") if isinstance(payload, dict) else None
    entity = (
        refund_wrapper.get("entity")
        if isinstance(refund_wrapper, dict)
        else None
    )
    if not isinstance(entity, dict):
        return RefundEventDetails(None, None, None, None, None, False)

    raw_refund_id = entity.get("id")
    refund_id = (
        raw_refund_id
        if isinstance(raw_refund_id, str)
        and _REFUND_ID_PATTERN.fullmatch(raw_refund_id)
        else None
    )
    raw_payment_id = entity.get("payment_id")
    payment_id = (
        raw_payment_id
        if isinstance(raw_payment_id, str)
        and _PAYMENT_ID_PATTERN.fullmatch(raw_payment_id)
        else None
    )
    raw_amount = entity.get("amount")
    amount_paise = (
        raw_amount
        if type(raw_amount) is int and 0 < raw_amount <= 2**63 - 1
        else None
    )
    raw_currency = entity.get("currency")
    currency = (
        raw_currency
        if isinstance(raw_currency, str) and len(raw_currency) == 3
        else None
    )
    raw_status = entity.get("status")
    refund_status = (
        raw_status
        if isinstance(raw_status, str) and 0 < len(raw_status) <= 32
        else None
    )
    return RefundEventDetails(
        refund_id=refund_id,
        payment_id=payment_id,
        amount_paise=amount_paise,
        currency=currency,
        refund_status=refund_status,
        structurally_valid=(
            refund_id is not None
            and payment_id is not None
            and amount_paise is not None
            and currency is not None
            and refund_status is not None
        ),
    )


def _payment_amount_paise(payment: Payment) -> Optional[int]:
    amount_paise = payment.amount * 100
    if amount_paise != amount_paise.to_integral_value():
        return None
    return int(amount_paise)


def _amount_in_rupees(amount_paise: int) -> Decimal:
    return (Decimal(amount_paise) / Decimal("100")).quantize(_MONEY_QUANTUM)


def _set_event_result(
    event: RazorpayWebhookEvent,
    outcome: RazorpayWebhookOutcome,
    reason: Optional[str] = None,
) -> None:
    event.outcome = outcome.value
    event.error_reason = reason
    event.processed_at = _utc_now()


def _expire_order_for_capture(
    db: Session,
    order: Order,
    attempts: list[Payment],
    now: datetime,
) -> bool:
    if order.order_status == OrderStatus.EXPIRED.value:
        return True
    if (
        order.order_status != OrderStatus.PENDING_ACCEPTANCE.value
        or order.payment_status == PaymentStatus.SUCCESS.value
        or _as_utc(now) < _as_utc(order.created_at) + _ORDER_EXPIRY
    ):
        return False

    old_status = order.order_status
    order.order_status = OrderStatus.EXPIRED.value
    if order.payment_status != PaymentStatus.SUCCESS.value:
        order.payment_status = PaymentStatus.RECONCILIATION_REQUIRED.value
    for attempt in attempts:
        if attempt.status == PaymentStatus.PENDING.value:
            attempt.status = PaymentStatus.EXPIRED.value
    db.add(
        OrderStatusHistory(
            order_id=order.id,
            old_status=old_status,
            new_status=OrderStatus.EXPIRED.value,
            changed_by=None,
        )
    )
    return True


def _mark_late_capture(
    order: Order,
    payment: Payment,
    details: PaymentEventDetails,
) -> None:
    if (
        payment.provider_payment_id is not None
        and payment.provider_payment_id != details.payment_id
    ):
        if order.payment_status != PaymentStatus.SUCCESS.value:
            order.payment_status = PaymentStatus.RECONCILIATION_REQUIRED.value
        return

    payment.provider_payment_id = details.payment_id
    payment.provider_amount = _amount_in_rupees(details.amount_paise or 0)
    if details.currency is not None:
        payment.provider_currency = details.currency
    payment.status = PaymentStatus.LATE_CAPTURED.value
    if order.payment_status != PaymentStatus.SUCCESS.value:
        order.payment_status = PaymentStatus.RECONCILIATION_REQUIRED.value


def _process_payment_event(
    db: Session,
    event: RazorpayWebhookEvent,
    details: Optional[PaymentEventDetails],
    now: datetime,
    realtime_envelopes: Optional[list[RealtimeDispatchEnvelope]] = None,
) -> tuple[RazorpayWebhookOutcome, Optional[str]]:
    if event.event_type not in _SUPPORTED_EVENTS:
        return RazorpayWebhookOutcome.IGNORED, None
    if details is None or not details.structurally_valid:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "invalid_payment_entity",
        )

    expected_status = {
        "payment.authorized": "authorized",
        "payment.captured": "captured",
        "order.paid": "captured",
        "payment.failed": "failed",
    }[event.event_type]
    if details.payment_status != expected_status:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "event_status_mismatch",
        )
    if event.event_type == "payment.failed":
        if details.currency not in (None, "INR"):
            return (
                RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
                "provider_currency_mismatch",
            )
    elif (
        event.event_type == "payment.authorized"
        and details.currency != "INR"
    ):
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "provider_currency_mismatch",
        )

    order_id = db.scalar(
        select(Payment.order_id).where(
            Payment.provider_order_id == details.order_id,
            Payment.provider == "razorpay",
        )
    )
    if order_id is None:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "payment_attempt_not_found",
        )

    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "order_not_found",
        )
    attempts = db.scalars(
        select(Payment)
        .where(Payment.order_id == order.id)
        .order_by(Payment.id)
        .with_for_update()
    ).all()
    payment = next(
        (
            attempt
            for attempt in attempts
            if attempt.provider_order_id == details.order_id
        ),
        None,
    )
    if payment is None or payment.order_id != order.id:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "payment_attempt_not_found",
        )

    event.provider_payment_id = details.payment_id
    event.provider_order_id = details.order_id
    event.provider_amount_paise = details.amount_paise
    event.provider_currency = details.currency

    if payment.status == PaymentStatus.SUCCESS.value:
        if payment.provider_payment_id != details.payment_id:
            return (
                RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
                "provider_payment_id_mismatch",
            )
        expected_amount = _payment_amount_paise(payment)
        if (
            expected_amount is None
            or details.amount_paise != expected_amount
        ):
            return (
                RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
                "provider_amount_mismatch",
            )
        if details.currency != payment.currency:
            return (
                RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
                "provider_currency_mismatch",
            )
        if event.event_type in _CAPTURE_PAYMENT_EVENTS:
            return RazorpayWebhookOutcome.PROCESSED, None
        return RazorpayWebhookOutcome.IGNORED, "payment_attempt_already_successful"

    existing_payment_id = db.scalar(
        select(Payment.id)
        .where(
            Payment.provider_payment_id == details.payment_id,
            Payment.id != payment.id,
        )
        .limit(1)
    )
    if existing_payment_id is not None:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "provider_payment_id_conflict",
        )

    expected_amount = _payment_amount_paise(payment)
    amount_matches = (
        expected_amount is not None
        and details.amount_paise == expected_amount
    )
    if not amount_matches:
        if event.event_type in _CAPTURE_PAYMENT_EVENTS:
            expired = _expire_order_for_capture(db, order, attempts, now)
            _mark_late_capture(order, payment, details)
            if expired:
                order.payment_status = PaymentStatus.RECONCILIATION_REQUIRED.value
            return (
                RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
                "provider_amount_mismatch",
            )
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "provider_amount_mismatch",
        )

    if event.event_type in _CAPTURE_PAYMENT_EVENTS and details.currency != "INR":
        expired = _expire_order_for_capture(db, order, attempts, now)
        _mark_late_capture(order, payment, details)
        if expired:
            order.payment_status = PaymentStatus.RECONCILIATION_REQUIRED.value
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "provider_currency_mismatch",
        )

    if (
        payment.provider_payment_id is not None
        and payment.provider_payment_id != details.payment_id
    ):
        if event.event_type in _CAPTURE_PAYMENT_EVENTS:
            order.payment_status = (
                order.payment_status
                if order.payment_status == PaymentStatus.SUCCESS.value
                else PaymentStatus.RECONCILIATION_REQUIRED.value
            )
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "provider_payment_id_mismatch",
        )

    if event.event_type == "payment.authorized":
        if payment.status == PaymentStatus.PENDING.value:
            payment.provider_payment_id = details.payment_id
            payment.provider_amount = _amount_in_rupees(details.amount_paise or 0)
            payment.provider_currency = details.currency
            return RazorpayWebhookOutcome.PROCESSED, None
        return RazorpayWebhookOutcome.IGNORED, "payment_attempt_not_pending"

    if event.event_type == "payment.failed":
        if payment.status == PaymentStatus.PENDING.value:
            payment.provider_payment_id = details.payment_id
            payment.provider_amount = _amount_in_rupees(details.amount_paise or 0)
            if details.currency is not None:
                payment.provider_currency = details.currency
            payment.status = PaymentStatus.FAILED.value
            return RazorpayWebhookOutcome.PROCESSED, None
        if (
            payment.status == PaymentStatus.FAILED.value
            and payment.provider_payment_id == details.payment_id
        ):
            return RazorpayWebhookOutcome.PROCESSED, None
        return RazorpayWebhookOutcome.IGNORED, "payment_attempt_not_pending"

    expired = _expire_order_for_capture(db, order, attempts, now)
    if payment.status == PaymentStatus.LATE_CAPTURED.value:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "payment_already_requires_reconciliation",
        )

    competing_attempt = any(
        attempt.id != payment.id
        and (
            attempt.status
            in {
                PaymentStatus.PENDING.value,
                PaymentStatus.SUCCESS.value,
                PaymentStatus.LATE_CAPTURED.value,
            }
            or (
                attempt.status == PaymentStatus.EXPIRED.value
                and attempt.provider_order_id is not None
            )
        )
        for attempt in attempts
    )
    existing_ledger = db.scalar(
        select(CommissionLedger.id)
        .where(CommissionLedger.order_id == order.id)
        .limit(1)
    )
    order_is_eligible = (
        not expired
        and not competing_attempt
        and existing_ledger is None
        and order.order_status == OrderStatus.PENDING_ACCEPTANCE.value
        and order.payment_status == PaymentStatus.PENDING.value
        and payment.status
        in {PaymentStatus.PENDING.value, PaymentStatus.FAILED.value}
    )
    if not order_is_eligible:
        _mark_late_capture(order, payment, details)
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "capture_requires_reconciliation",
        )

    payment.provider_payment_id = details.payment_id
    payment.provider_amount = _amount_in_rupees(details.amount_paise or 0)
    payment.provider_currency = details.currency
    payment.status = PaymentStatus.SUCCESS.value
    order.payment_status = PaymentStatus.SUCCESS.value
    if order.paid_at is None:
        order.paid_at = _as_utc(now)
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
    paid_outbox = enqueue_order_paid_event(db, order, now=order.paid_at)
    envelope = capture_realtime_envelope(paid_outbox)
    if realtime_envelopes is not None and envelope is not None:
        realtime_envelopes.append(envelope)
    return RazorpayWebhookOutcome.PROCESSED, None


def _process_refund_event(
    db: Session,
    event: RazorpayWebhookEvent,
    details: Optional[RefundEventDetails],
    now: datetime,
) -> tuple[RazorpayWebhookOutcome, Optional[str]]:
    if event.event_type == "refund.speed_changed":
        return RazorpayWebhookOutcome.IGNORED, None
    if details is None or not details.structurally_valid:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "invalid_refund_entity",
        )

    expected_status = {
        "refund.created": {"created", "pending"},
        "refund.processed": {"processed"},
        "refund.failed": {"failed"},
    }[event.event_type]
    if details.refund_status not in expected_status:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "refund_event_status_mismatch",
        )
    if details.currency != "INR":
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "provider_currency_mismatch",
        )

    payment_id = db.scalar(
        select(Payment.id).where(
            Payment.provider_payment_id == details.payment_id,
            Payment.provider == "razorpay",
        )
    )
    if payment_id is None:
        payment_id = db.scalar(
            select(Refund.payment_id).where(
                Refund.provider_refund_id == details.refund_id
            )
        )
    if payment_id is None:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "refund_attempt_not_found",
        )
    order_id = db.scalar(
        select(Payment.order_id).where(Payment.id == payment_id)
    )
    if order_id is None:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "refund_attempt_not_found",
        )

    order = db.scalar(select(Order).where(Order.id == order_id).with_for_update())
    if order is None:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "order_not_found",
        )
    payment = db.scalar(
        select(Payment).where(Payment.id == payment_id).with_for_update()
    )
    refund = db.scalar(
        select(Refund)
        .where(Refund.payment_id == payment_id)
        .with_for_update()
    )
    if (
        payment is None
        or refund is None
        or payment.order_id != order.id
        or refund.order_id != order.id
        or payment.provider_payment_id != details.payment_id
    ):
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "refund_attempt_mismatch",
        )

    event.provider_payment_id = details.payment_id
    event.provider_refund_id = details.refund_id
    event.provider_refund_amount_paise = details.amount_paise
    event.provider_refund_currency = details.currency
    event.provider_refund_status = details.refund_status

    expected_amount = amount_to_paise(refund.amount)
    if (
        expected_amount is None
        or details.amount_paise != expected_amount
        or refund.currency != details.currency
    ):
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "provider_refund_amount_mismatch",
        )
    if (
        refund.provider_refund_id is not None
        and refund.provider_refund_id != details.refund_id
    ):
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "provider_refund_id_mismatch",
        )
    conflicting_refund = db.scalar(
        select(Refund.id).where(
            Refund.provider_refund_id == details.refund_id,
            Refund.id != refund.id,
        )
    )
    if conflicting_refund is not None:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "provider_refund_id_conflict",
        )

    if refund.status == RefundStatus.PROCESSED.value:
        if event.event_type == "refund.processed":
            return RazorpayWebhookOutcome.PROCESSED, None
        return RazorpayWebhookOutcome.IGNORED, "refund_already_processed"
    if refund.status == RefundStatus.RECONCILIATION_REQUIRED.value:
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "refund_requires_manual_reconciliation",
        )
    if (
        refund.status == RefundStatus.FAILED.value
        and event.event_type == "refund.created"
    ):
        return RazorpayWebhookOutcome.IGNORED, "refund_already_failed"
    if (
        order.order_status
        not in {OrderStatus.REJECTED.value, OrderStatus.CANCELLED.value}
        or payment.status
        not in {PaymentStatus.SUCCESS.value, PaymentStatus.REFUNDED.value}
        or order.payment_status
        not in {PaymentStatus.SUCCESS.value, PaymentStatus.REFUNDED.value}
    ):
        refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
        refund.provider_error_code = "refund_state_mismatch"
        refund.lease_token = None
        refund.lease_expires_at = None
        refund.next_attempt_at = None
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            "refund_state_mismatch",
        )

    refund.provider_refund_id = details.refund_id
    refund.provider_status = details.refund_status
    if event.event_type == "refund.created":
        return RazorpayWebhookOutcome.PROCESSED, None
    if event.event_type == "refund.failed":
        if refund.status == RefundStatus.FAILED.value:
            return RazorpayWebhookOutcome.PROCESSED, None
        refund.status = RefundStatus.FAILED.value
        refund.provider_error_code = "provider_refund_failed"
        refund.lease_token = None
        refund.lease_expires_at = None
        refund.next_attempt_at = None
        return RazorpayWebhookOutcome.PROCESSED, None

    completed, reason = finalize_processed_refund(
        db,
        refund,
        payment,
        order,
        provider_refund_id=details.refund_id,
        now=now,
    )
    if not completed:
        refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
        refund.provider_error_code = reason
        refund.lease_token = None
        refund.lease_expires_at = None
        refund.next_attempt_at = None
        return (
            RazorpayWebhookOutcome.RECONCILIATION_REQUIRED,
            reason,
        )
    return RazorpayWebhookOutcome.PROCESSED, None


def _service_unavailable(db: Session) -> None:
    db.rollback()
    raise HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Webhook processing is temporarily unavailable.",
    ) from None


@router.post("/webhooks/razorpay")
async def receive_razorpay_webhook(
    request: Request,
    background_tasks: BackgroundTasks,
    x_razorpay_signature: Optional[str] = Header(
        default=None,
        alias="X-Razorpay-Signature",
    ),
    event_id: Optional[str] = Header(
        default=None,
        alias="x-razorpay-event-id",
    ),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, str]:
    secret = settings.razorpay_webhook_secret
    if not secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook processing is not configured.",
        )
    if (
        x_razorpay_signature is None
        or _SIGNATURE_PATTERN.fullmatch(x_razorpay_signature) is None
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook verification failed.",
        )

    raw_body = await request.body()
    expected_signature = hmac.new(
        secret.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(expected_signature, x_razorpay_signature):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook verification failed.",
        )

    if event_id is None or _EVENT_ID_PATTERN.fullmatch(event_id) is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook event ID is invalid.",
        )
    try:
        document = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook payload is invalid.",
        ) from None
    if not isinstance(document, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook payload is invalid.",
        )
    event_type = document.get("event")
    if (
        not isinstance(event_type, str)
        or _EVENT_TYPE_PATTERN.fullmatch(event_type) is None
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook event type is invalid.",
        )

    payment_details = (
        _payment_event_details(document)
        if event_type in _SUPPORTED_EVENTS
        else None
    )
    refund_details = (
        _refund_event_details(document)
        if event_type in _SUPPORTED_REFUND_EVENTS
        else None
    )
    details = payment_details or refund_details
    event = RazorpayWebhookEvent(
        event_id=event_id,
        event_type=event_type,
        payload_sha256=hashlib.sha256(raw_body).hexdigest(),
        provider_payment_id=details.payment_id if details else None,
        provider_order_id=(
            payment_details.order_id if payment_details else None
        ),
        provider_amount_paise=(
            payment_details.amount_paise if payment_details else None
        ),
        provider_currency=payment_details.currency if payment_details else None,
        provider_refund_id=refund_details.refund_id if refund_details else None,
        provider_refund_amount_paise=(
            refund_details.amount_paise if refund_details else None
        ),
        provider_refund_currency=(
            refund_details.currency if refund_details else None
        ),
        provider_refund_status=(
            refund_details.refund_status if refund_details else None
        ),
        outcome=RazorpayWebhookOutcome.RECONCILIATION_REQUIRED.value,
    )
    db.add(event)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        try:
            existing = db.scalar(
                select(RazorpayWebhookEvent)
                .where(RazorpayWebhookEvent.event_id == event_id)
                .with_for_update()
            )
            if existing is None:
                _service_unavailable(db)
            if existing.payload_sha256 == event.payload_sha256:
                if existing.processed_at is None:
                    _service_unavailable(db)
                return {"status": "accepted"}
            existing.outcome = RazorpayWebhookOutcome.RECONCILIATION_REQUIRED.value
            existing.error_reason = "event_id_payload_conflict"
            if existing.processed_at is None:
                existing.processed_at = _utc_now()
            db.commit()
            return {"status": "accepted"}
        except SQLAlchemyError:
            _service_unavailable(db)
    except SQLAlchemyError:
        _service_unavailable(db)

    realtime_envelopes: list[RealtimeDispatchEnvelope] = []
    try:
        now = _utc_now()
        if event_type in _SUPPORTED_EVENTS:
            outcome, reason = _process_payment_event(
                db,
                event,
                payment_details,
                now,
                realtime_envelopes=realtime_envelopes,
            )
        elif event_type in _SUPPORTED_REFUND_EVENTS:
            outcome, reason = _process_refund_event(
                db,
                event,
                refund_details,
                now,
            )
        else:
            outcome, reason = RazorpayWebhookOutcome.IGNORED, None
        _set_event_result(event, outcome, reason)
        db.commit()
    except SQLAlchemyError:
        _service_unavailable(db)

    sf = session_factory_for_session(db)
    for envelope in realtime_envelopes:
        schedule_order_outbox_realtime_best_effort(
            background_tasks,
            settings,
            envelope,
            session_factory=sf,
        )

    return {"status": "accepted"}
