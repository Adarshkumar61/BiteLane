import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Literal
from uuid import UUID, uuid4

from fastapi import BackgroundTasks, status
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.models import (
    CommissionLedger,
    Order,
    OrderStatus,
    OrderStatusHistory,
    Payment,
    PaymentStatus,
    Refund,
    RefundSource,
    RefundStatus,
)
from app.services.admin_audit import record_admin_audit_event
from app.services.db_concurrency import run_with_concurrency_retry
from app.services.notifications import (
    capture_realtime_envelope,
    enqueue_order_rejected_event,
    schedule_order_outbox_realtime_best_effort,
    session_factory_for_session,
)
from app.services.order_deadlines import as_utc
from app.services.payouts import record_refund_adjustment_if_eligible
from app.services.razorpay_client import (
    RazorpayClient,
    RazorpayOutcomeUnknown,
    RazorpayRefund,
    RazorpayRequestRejected,
    RazorpayResourceNotFound,
)

logger = logging.getLogger("bitelane.refunds")


class RefundServiceError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class RefundOperationResult:
    refund: Refund
    status_code: int


def _validate_pending_refund_invariants(
    db: Session,
    order: Order,
    payment: Payment,
    refund: Refund,
    *,
    require_verified_capture: bool,
    with_for_update: bool = True,
) -> str | None:
    if payment.provider_payment_id is None:
        return "provider_payment_id_missing"
    amount_paise = amount_to_paise(refund.amount)
    if (
        order.order_status
        not in {OrderStatus.REJECTED.value, OrderStatus.CANCELLED.value}
        or order.payment_status != PaymentStatus.SUCCESS.value
        or payment.status != PaymentStatus.SUCCESS.value
        or payment.provider != "razorpay"
        or payment.currency != "INR"
        or refund.currency != "INR"
        or refund.amount != payment.amount
        or amount_paise is None
        or amount_paise < 100
        or (
            require_verified_capture
            and (
                payment.provider_order_id is None
                or payment.provider_amount != payment.amount
                or payment.provider_currency != "INR"
            )
        )
    ):
        return "refund_state_mismatch"

    commission_stmt = select(CommissionLedger).where(
        CommissionLedger.payment_id == payment.id,
        CommissionLedger.order_id == order.id,
        CommissionLedger.entry_type == "commission",
    )
    if with_for_update:
        commission_stmt = commission_stmt.with_for_update()
    commission = db.scalar(commission_stmt)
    if (
        commission is None
        or commission.restaurant_id != order.restaurant_id
        or commission.amount != order.commission_amount
    ):
        return "commission_entry_mismatch"
    return None


def assess_retry_eligibility(
    order: Order,
    payment: Payment | None,
    refund: Refund,
    commission: CommissionLedger | None,
    *,
    now: datetime | None = None,
) -> tuple[bool, str | None]:
    resolved_now = as_utc(now or datetime.now(timezone.utc))
    if refund.status == RefundStatus.PROCESSED.value:
        return False, "Refund has already been processed."
    if refund.status == RefundStatus.RECONCILIATION_REQUIRED.value:
        return False, "Refund requires manual reconciliation."
    if refund.status == RefundStatus.FAILED.value:
        return False, "Failed refund cannot be retried automatically."
    if refund.status != RefundStatus.PENDING.value:
        return False, "Only pending refunds can be retried."
    if (
        refund.lease_token is not None
        and refund.lease_expires_at is not None
        and as_utc(refund.lease_expires_at) > resolved_now
    ):
        return False, "Refund is currently being processed."
    if payment is None or payment.provider_payment_id is None:
        return False, "Missing provider payment details; manual reconciliation required."
    amount_paise = amount_to_paise(refund.amount)
    if (
        order.order_status
        not in {OrderStatus.REJECTED.value, OrderStatus.CANCELLED.value}
        or order.payment_status != PaymentStatus.SUCCESS.value
        or payment.status != PaymentStatus.SUCCESS.value
        or payment.provider != "razorpay"
        or payment.currency != "INR"
        or refund.currency != "INR"
        or refund.amount != payment.amount
        or amount_paise is None
        or amount_paise < 100
    ):
        return False, "Order or payment state mismatch; manual reconciliation required."
    if (
        commission is None
        or commission.restaurant_id != order.restaurant_id
        or commission.amount != order.commission_amount
    ):
        return False, "Commission ledger mismatch; manual reconciliation required."
    return True, None


def assess_manual_refund_eligibility(
    order: Order,
    payments: list[Payment],
    refunds: list[Refund],
    commission_entries: list[CommissionLedger],
    *,
    now: datetime | None = None,
) -> tuple[bool, Literal["none", "initiate", "retry"], str | None]:
    resolved_now = as_utc(now or datetime.now(timezone.utc))
    successful_payments = [
        payment for payment in payments if payment.status == PaymentStatus.SUCCESS.value
    ]
    latest_refund = (
        max(refunds, key=lambda entry: (entry.created_at, entry.id))
        if refunds
        else None
    )
    if latest_refund is not None:
        payment = next(
            (entry for entry in payments if entry.id == latest_refund.payment_id),
            None,
        )
        commission = (
            next(
                (
                    entry
                    for entry in commission_entries
                    if entry.payment_id == payment.id
                    and entry.order_id == order.id
                    and entry.entry_type == "commission"
                ),
                None,
            )
            if payment is not None
            else None
        )
        retry_eligible, retry_reason = assess_retry_eligibility(
            order,
            payment,
            latest_refund,
            commission,
            now=resolved_now,
        )
        if retry_eligible:
            return True, "retry", None
        return False, "none", retry_reason

    if order.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value:
        return False, "none", "Payment requires manual reconciliation."
    if order.payment_status == PaymentStatus.REFUNDED.value:
        return False, "none", "Order payment has already been refunded."
    if order.payment_status != PaymentStatus.SUCCESS.value:
        return False, "none", "Only successfully paid orders can be refunded."

    if order.order_status == OrderStatus.COMPLETED.value:
        return False, "none", "Completed orders are not eligible for manual refund."
    if order.order_status in {
        OrderStatus.ACCEPTED.value,
        OrderStatus.PREPARING.value,
        OrderStatus.READY_FOR_PICKUP.value,
    }:
        return (
            False,
            "none",
            "Active orders in preparation or ready for pickup cannot be manually refunded.",
        )
    if order.order_status not in {
        OrderStatus.PENDING_ACCEPTANCE.value,
        OrderStatus.REJECTED.value,
    }:
        return (
            False,
            "none",
            f"Orders in status {order.order_status} cannot initiate a manual refund.",
        )

    if len(successful_payments) != 1:
        return False, "none", "Order does not have a single successful payment."
    payment = successful_payments[0]
    amount_paise = amount_to_paise(payment.amount)
    if (
        payment.provider != "razorpay"
        or payment.provider_payment_id is None
        or amount_paise is None
        or amount_paise < 100
    ):
        return False, "none", "This payment cannot be refunded automatically."

    commission = next(
        (
            entry
            for entry in commission_entries
            if entry.payment_id == payment.id
            and entry.order_id == order.id
            and entry.entry_type == "commission"
        ),
        None,
    )
    if (
        commission is None
        or commission.amount != order.commission_amount
        or commission.restaurant_id != order.restaurant_id
    ):
        return False, "none", "Payment requires manual reconciliation."

    return True, "initiate", None


@dataclass(frozen=True)
class ClaimedRefundJob:
    refund_id: UUID
    provider_payment_id: str
    amount: Decimal
    provider_idempotency_key: str
    lease_token: UUID


def compute_refund_retry_delay_seconds(
    attempt_count: int,
    settings: Settings,
) -> float:
    exponent = max(0, attempt_count - 1)
    raw = min(
        float(settings.refund_retry_max_delay_seconds),
        float(settings.refund_retry_base_delay_seconds) * (2**exponent),
    )
    jitter = random.uniform(0.0, min(1.0, raw * 0.25))
    return min(float(settings.refund_retry_max_delay_seconds), raw + jitter)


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
        refund.lease_token = None
        refund.lease_expires_at = None
        refund.next_attempt_at = None
        return True, None
    if (
        refund.payment_id != payment.id
        or refund.order_id != order.id
        or payment.order_id != order.id
        or order.order_status
        not in {OrderStatus.REJECTED.value, OrderStatus.CANCELLED.value}
        or payment.status
        not in {
            PaymentStatus.SUCCESS.value,
            PaymentStatus.REFUNDED.value,
        }
        or order.payment_status
        not in {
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
    refund.lease_token = None
    refund.lease_expires_at = None
    refund.next_attempt_at = None
    payment.status = PaymentStatus.REFUNDED.value
    order.payment_status = PaymentStatus.REFUNDED.value
    record_refund_adjustment_if_eligible(
        db,
        refund.id,
        source_event="refund.processed",
    )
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
    *,
    skip_locked: bool = False,
) -> tuple[Order, Payment, Refund] | None:
    scope = db.execute(
        select(Refund.order_id, Refund.payment_id).where(Refund.id == refund_id)
    ).one_or_none()
    if scope is None:
        return None

    order = db.scalar(
        select(Order)
        .execution_options(populate_existing=True)
        .where(Order.id == scope.order_id)
        .with_for_update(skip_locked=skip_locked)
    )
    if order is None:
        return None
    payment = db.scalar(
        select(Payment)
        .execution_options(populate_existing=True)
        .where(Payment.id == scope.payment_id)
        .with_for_update()
    )
    refund = db.scalar(
        select(Refund)
        .execution_options(populate_existing=True)
        .where(Refund.id == refund_id)
        .with_for_update(skip_locked=skip_locked)
    )
    if (
        payment is None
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


def _clear_lease(refund: Refund) -> None:
    refund.lease_token = None
    refund.lease_expires_at = None


def _persist_refund_result(
    db: Session,
    refund_id: UUID,
    result: RazorpayRefund,
    *,
    lease_token: UUID | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> Refund:
    resolved_now = as_utc(now or datetime.now(timezone.utc))

    def _attempt() -> Refund:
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
            if lease_token is not None and refund.lease_token == lease_token:
                _clear_lease(refund)
                refund.next_attempt_at = None
            db.commit()
            return refund
        if refund.status == RefundStatus.FAILED.value and result.status != "processed":
            if lease_token is not None and refund.lease_token == lease_token:
                _clear_lease(refund)
                refund.next_attempt_at = None
            db.commit()
            return refund
        if (
            lease_token is not None
            and refund.lease_token not in (None, lease_token)
            and result.status != "processed"
        ):
            db.commit()
            return refund

        if (
            refund.provider_refund_id is not None
            and refund.provider_refund_id != result.id
        ):
            refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
            refund.provider_error_code = "provider_refund_id_conflict"
            _clear_lease(refund)
            refund.next_attempt_at = None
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
                    now=resolved_now,
                )
                if not completed:
                    refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
                    refund.provider_error_code = reason
                    _clear_lease(refund)
                    refund.next_attempt_at = None
            elif (
                result.status == "failed"
                and refund.status == RefundStatus.PENDING.value
            ):
                refund.status = RefundStatus.FAILED.value
                refund.provider_error_code = "provider_refund_failed"
                _clear_lease(refund)
                refund.next_attempt_at = None
            elif refund.status == RefundStatus.PENDING.value:
                _clear_lease(refund)
                if settings is not None:
                    if refund.attempt_count >= settings.refund_retry_max_attempts:
                        refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
                        refund.provider_error_code = "refund_max_attempts_exceeded"
                        refund.next_attempt_at = None
                    else:
                        delay = compute_refund_retry_delay_seconds(
                            refund.attempt_count, settings
                        )
                        refund.next_attempt_at = resolved_now + timedelta(seconds=delay)
        db.commit()
        return refund

    try:
        return run_with_concurrency_retry(db, _attempt)
    except SQLAlchemyError:
        db.rollback()
        raise RefundServiceError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Refund status is temporarily unavailable.",
        ) from None


def _persist_refund_failure(
    db: Session,
    refund_id: UUID,
    *,
    lease_token: UUID | None = None,
) -> Refund:
    def _attempt() -> Refund:
        scope = _lock_refund_scope(db, refund_id)
        if scope is None:
            db.rollback()
            raise RefundServiceError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Refund status is temporarily unavailable.",
            )
        _order, _payment, refund = scope
        if refund.status == RefundStatus.PENDING.value and (
            lease_token is None or refund.lease_token in (None, lease_token)
        ):
            refund.status = RefundStatus.FAILED.value
            refund.provider_error_code = "provider_rejected"
            _clear_lease(refund)
            refund.next_attempt_at = None
        db.commit()
        return refund

    try:
        return run_with_concurrency_retry(db, _attempt)
    except SQLAlchemyError:
        db.rollback()
        raise RefundServiceError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Refund status is temporarily unavailable.",
        ) from None


def _persist_refund_outcome_unknown(
    db: Session,
    refund_id: UUID,
    *,
    lease_token: UUID | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
) -> Refund:
    resolved_now = as_utc(now or datetime.now(timezone.utc))

    def _attempt() -> Refund:
        scope = _lock_refund_scope(db, refund_id)
        if scope is None:
            db.rollback()
            raise RefundServiceError(
                status.HTTP_503_SERVICE_UNAVAILABLE,
                "Refund status is temporarily unavailable.",
            )
        _order, _payment, refund = scope
        if refund.status == RefundStatus.PENDING.value and (
            lease_token is None or refund.lease_token in (None, lease_token)
        ):
            _clear_lease(refund)
            if settings is not None:
                if refund.attempt_count >= settings.refund_retry_max_attempts:
                    refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
                    refund.provider_error_code = "refund_max_attempts_exceeded"
                    refund.next_attempt_at = None
                else:
                    delay = compute_refund_retry_delay_seconds(
                        refund.attempt_count, settings
                    )
                    refund.next_attempt_at = resolved_now + timedelta(seconds=delay)
        db.commit()
        return refund

    try:
        return run_with_concurrency_retry(db, _attempt)
    except SQLAlchemyError:
        db.rollback()
        raise RefundServiceError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Refund status is temporarily unavailable.",
        ) from None


def _send_refund_request(
    db: Session,
    razorpay: RazorpayClient,
    *,
    refund_id: UUID,
    payment_id: str,
    amount: Decimal,
    idempotency_key: str,
    lease_token: UUID | None = None,
    settings: Settings | None = None,
    now: datetime | None = None,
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
        refund = _persist_refund_failure(db, refund_id, lease_token=lease_token)
        return RefundOperationResult(refund, status.HTTP_502_BAD_GATEWAY)
    except RazorpayOutcomeUnknown:
        db.rollback()
        refund = _persist_refund_outcome_unknown(
            db,
            refund_id,
            lease_token=lease_token,
            settings=settings,
            now=now,
        )
        return RefundOperationResult(refund, status.HTTP_202_ACCEPTED)

    refund = _persist_refund_result(
        db,
        refund_id,
        provider_refund,
        lease_token=lease_token,
        settings=settings,
        now=now,
    )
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
    source: RefundSource = RefundSource.RESTAURANT_REJECTION,
    background_tasks: BackgroundTasks | None = None,
) -> RefundOperationResult:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    order = db.scalar(
        select(Order)
        .execution_options(populate_existing=True)
        .where(Order.id == order_id)
        .with_for_update()
    )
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
        .execution_options(populate_existing=True)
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
        select(Refund)
        .execution_options(populate_existing=True)
        .where(Refund.payment_id == payment.id)
        .with_for_update()
    )
    if existing_refund is not None:
        raise RefundServiceError(
            status.HTTP_409_CONFLICT,
            "A refund already exists for this payment.",
        )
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
        or commission.amount != order.commission_amount
        or commission.restaurant_id != order.restaurant_id
    ):
        raise RefundServiceError(
            status.HTTP_409_CONFLICT,
            "This payment requires manual reconciliation.",
        )

    previous_order_status = order.order_status
    if order.order_status == OrderStatus.PENDING_ACCEPTANCE.value:
        old_status = order.order_status
        order.order_status = OrderStatus.REJECTED.value
        order.cancellation_reason = reason
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=old_status,
                new_status=OrderStatus.REJECTED.value,
                changed_by=initiated_by,
            )
        )

    lease_token = uuid4()
    refund = Refund(
        payment_id=payment.id,
        order_id=order.id,
        amount=payment.amount,
        reason=reason,
        source=source.value,
        initiated_by=initiated_by,
        provider_idempotency_key=f"blref_{uuid4().hex}",
        attempt_count=1,
        last_attempt_at=now,
        lease_token=lease_token,
        lease_expires_at=now + timedelta(seconds=settings.worker_lease_seconds),
    )
    db.add(refund)
    rejected_envelope = None
    try:
        db.flush()
        refund_id = refund.id
        provider_payment_id = payment.provider_payment_id
        amount = refund.amount
        idempotency_key = refund.provider_idempotency_key
        if order.order_status == OrderStatus.REJECTED.value:
            rejected_outbox = enqueue_order_rejected_event(db, order, now=now)
            rejected_envelope = capture_realtime_envelope(rejected_outbox)
        if source == RefundSource.ADMIN_MANUAL:
            record_admin_audit_event(
                db,
                actor_id=initiated_by,
                action_type="refund.initiate",
                target_type="order",
                target_id=order.id,
                target_label=order.order_number,
                previous_state=previous_order_status,
                new_state=order.order_status,
                reason=reason,
                details={
                    "refund_id": str(refund_id),
                    "amount": str(amount),
                    "currency": refund.currency,
                    "provider_idempotency_key": idempotency_key,
                },
            )
        _commit_or_unavailable(db)
    except SQLAlchemyError:
        db.rollback()
        raise RefundServiceError(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Refund could not be started.",
        ) from None

    schedule_order_outbox_realtime_best_effort(
        background_tasks,
        settings,
        rejected_envelope,
        session_factory=session_factory_for_session(db),
    )

    return _send_refund_request(
        db,
        razorpay,
        refund_id=refund_id,
        payment_id=provider_payment_id,
        amount=amount,
        idempotency_key=idempotency_key,
        lease_token=lease_token,
        settings=settings,
        now=now,
    )


def retry_pending_refund(
    db: Session,
    razorpay: RazorpayClient,
    refund_id: UUID,
    *,
    actor_id: UUID | None = None,
    settings: Settings | None = None,
) -> RefundOperationResult:
    resolved_settings = settings or get_settings()
    now = datetime.now(timezone.utc)
    scope = _lock_refund_scope(db, refund_id)
    if scope is None:
        raise RefundServiceError(status.HTTP_404_NOT_FOUND, "Refund not found.")
    order, payment, refund = scope
    if refund.status != RefundStatus.PENDING.value:
        raise RefundServiceError(
            status.HTTP_409_CONFLICT,
            "Only a pending refund can be retried.",
        )
    if (
        refund.lease_token is not None
        and refund.lease_expires_at is not None
        and as_utc(refund.lease_expires_at) > now
    ):
        raise RefundServiceError(
            status.HTTP_409_CONFLICT,
            "Refund is currently being processed.",
        )
    invariant_error = _validate_pending_refund_invariants(
        db,
        order,
        payment,
        refund,
        require_verified_capture=False,
    )
    if invariant_error is not None:
        previous_refund_status = refund.status
        refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
        refund.provider_error_code = invariant_error
        _clear_lease(refund)
        refund.next_attempt_at = None
        if actor_id is not None:
            record_admin_audit_event(
                db,
                actor_id=actor_id,
                action_type="refund.retry",
                target_type="refund",
                target_id=refund.id,
                target_label=order.order_number,
                previous_state=previous_refund_status,
                new_state=refund.status,
                details={
                    "order_id": str(order.id),
                    "outcome": "reconciliation_required",
                    "error_code": invariant_error,
                },
            )
        _commit_or_unavailable(db)
        return RefundOperationResult(refund, status.HTTP_202_ACCEPTED)

    previous_refund_status = refund.status
    lease_token = uuid4()
    refund.lease_token = lease_token
    refund.lease_expires_at = now + timedelta(seconds=resolved_settings.worker_lease_seconds)
    refund.attempt_count += 1
    refund.last_attempt_at = now

    payment_id = payment.provider_payment_id
    amount = refund.amount
    idempotency_key = refund.provider_idempotency_key
    if actor_id is not None:
        record_admin_audit_event(
            db,
            actor_id=actor_id,
            action_type="refund.retry",
            target_type="refund",
            target_id=refund.id,
            target_label=order.order_number,
            previous_state=previous_refund_status,
            new_state=refund.status,
            details={
                "order_id": str(order.id),
                "attempt_count": refund.attempt_count,
                "provider_idempotency_key": idempotency_key,
            },
        )
    _commit_or_unavailable(db)
    return _send_refund_request(
        db,
        razorpay,
        refund_id=refund.id,
        payment_id=payment_id,
        amount=amount,
        idempotency_key=idempotency_key,
        lease_token=lease_token,
        settings=resolved_settings,
        now=now,
    )


def claim_due_refund(
    db: Session,
    refund_id: UUID,
    settings: Settings,
    *,
    now: datetime,
) -> ClaimedRefundJob | None:
    current_time = as_utc(now)

    def _attempt() -> ClaimedRefundJob | None:
        scope = _lock_refund_scope(db, refund_id, skip_locked=True)
        if scope is None:
            return None
        order, payment, refund = scope
        if refund.status != RefundStatus.PENDING.value:
            return None
        if (
            refund.next_attempt_at is not None
            and as_utc(refund.next_attempt_at) > current_time
        ):
            return None
        if (
            refund.lease_token is not None
            and refund.lease_expires_at is not None
            and as_utc(refund.lease_expires_at) > current_time
        ):
            return None

        if refund.attempt_count >= settings.refund_retry_max_attempts:
            refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
            refund.provider_error_code = "refund_max_attempts_exceeded"
            _clear_lease(refund)
            refund.next_attempt_at = None
            db.commit()
            return None

        invariant_error = _validate_pending_refund_invariants(
            db,
            order,
            payment,
            refund,
            require_verified_capture=True,
        )
        if invariant_error is not None:
            refund.status = RefundStatus.RECONCILIATION_REQUIRED.value
            refund.provider_error_code = invariant_error
            _clear_lease(refund)
            refund.next_attempt_at = None
            db.commit()
            return None

        lease_token = uuid4()
        refund.lease_token = lease_token
        refund.lease_expires_at = current_time + timedelta(
            seconds=settings.worker_lease_seconds
        )
        refund.attempt_count += 1
        refund.last_attempt_at = current_time
        db.commit()
        return ClaimedRefundJob(
            refund_id=refund.id,
            provider_payment_id=payment.provider_payment_id,
            amount=refund.amount,
            provider_idempotency_key=refund.provider_idempotency_key,
            lease_token=lease_token,
        )

    return run_with_concurrency_retry(db, _attempt)


def process_due_refunds(
    session_factory: sessionmaker[Session],
    settings: Settings,
    razorpay_factory: Callable[[], RazorpayClient],
    *,
    now: datetime | None = None,
) -> int:
    current_time = as_utc(now or datetime.now(timezone.utc))
    with session_factory() as db:
        candidate_ids = list(
            db.scalars(
                select(Refund.id)
                .where(
                    Refund.status == RefundStatus.PENDING.value,
                    or_(
                        Refund.next_attempt_at.is_(None),
                        Refund.next_attempt_at <= current_time,
                    ),
                    or_(
                        Refund.lease_expires_at.is_(None),
                        Refund.lease_expires_at <= current_time,
                    ),
                )
                .order_by(
                    Refund.next_attempt_at.asc().nullsfirst(),
                    Refund.id,
                )
                .limit(settings.worker_batch_size)
            ).all()
        )

    processed_count = 0
    if not candidate_ids:
        return 0

    client = razorpay_factory()
    try:
        for refund_id in candidate_ids:
            try:
                with session_factory() as db:
                    job = claim_due_refund(db, refund_id, settings, now=current_time)
                if job is None:
                    continue

                with session_factory() as db:
                    _send_refund_request(
                        db,
                        client,
                        refund_id=job.refund_id,
                        payment_id=job.provider_payment_id,
                        amount=job.amount,
                        idempotency_key=job.provider_idempotency_key,
                        lease_token=job.lease_token,
                        settings=settings,
                        now=current_time,
                    )
                processed_count += 1
            except Exception as error:
                logger.warning(
                    "Refund worker failed while processing due refund",
                    extra={"refund_id": str(refund_id), "error_type": type(error).__name__},
                )
    finally:
        client.close()
    return processed_count
