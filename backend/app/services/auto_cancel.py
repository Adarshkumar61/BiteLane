import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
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
from app.services.db_concurrency import run_with_concurrency_retry
from app.services.notifications import (
    RealtimeDispatchEnvelope,
    capture_realtime_envelope,
    dispatch_order_outbox_realtime_best_effort,
    enqueue_order_cancelled_event,
    session_factory_for_session,
)
from app.services.order_deadlines import acceptance_deadline, as_utc
from app.services.refunds import amount_to_paise

logger = logging.getLogger("bitelane.auto_cancel")

AUTO_CANCEL_REASON = (
    "Order automatically cancelled because the restaurant did not accept within the time limit."
)


@dataclass(frozen=True)
class AutoCancelBatchSummary:
    scanned_count: int
    cancelled_count: int
    reconciliation_count: int
    skipped_count: int


def _verify_order_financial_integrity(
    db: Session,
    order: Order,
) -> tuple[Payment | None, str | None]:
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
        return None, "missing_or_ambiguous_successful_payment"

    payment = successful_payments[0]
    amount_paise = amount_to_paise(payment.amount)
    if (
        payment.provider != "razorpay"
        or payment.provider_payment_id is None
        or payment.provider_order_id is None
        or amount_paise is None
        or amount_paise < 100
        or payment.amount != order.total_amount
        or payment.provider_amount != payment.amount
        or payment.currency != "INR"
        or payment.provider_currency != "INR"
    ):
        return payment, "invalid_captured_payment_details"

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
        return payment, "commission_entry_mismatch"

    return payment, None


def cancel_overdue_order_by_id(
    db: Session,
    order_id: UUID,
    settings: Settings,
    *,
    now: datetime,
) -> str:
    """Lock and cancel one overdue pending-acceptance order.

    Returns 'cancelled', 'reconciliation_required', or 'skipped'.
    """
    current_time = as_utc(now)

    def _attempt() -> str:
        order = db.scalar(
            select(Order)
            .execution_options(populate_existing=True)
            .where(Order.id == order_id)
            .with_for_update(skip_locked=True)
        )
        if order is None:
            return "skipped"

        if (
            order.order_status != OrderStatus.PENDING_ACCEPTANCE.value
            or order.payment_status != PaymentStatus.SUCCESS.value
            or order.paid_at is None
        ):
            return "skipped"

        deadline = acceptance_deadline(order, settings)
        if deadline is None or current_time < deadline:
            return "skipped"

        payment, integrity_error = _verify_order_financial_integrity(db, order)
        existing_refund = (
            db.scalar(
                select(Refund)
                .execution_options(populate_existing=True)
                .where(Refund.payment_id == payment.id)
                .with_for_update()
            )
            if payment is not None
            else None
        )

        old_status = order.order_status
        order.order_status = OrderStatus.CANCELLED.value
        order.cancellation_reason = AUTO_CANCEL_REASON
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=old_status,
                new_status=OrderStatus.CANCELLED.value,
                changed_by=None,
            )
        )

        if integrity_error is not None:
            order.payment_status = PaymentStatus.RECONCILIATION_REQUIRED.value
            order.reconciliation_reason = integrity_error
            db.commit()
            return "reconciliation_required"

        assert payment is not None
        if existing_refund is None:
            db.add(
                Refund(
                    payment_id=payment.id,
                    order_id=order.id,
                    amount=payment.amount,
                    reason=AUTO_CANCEL_REASON,
                    source=RefundSource.AUTO_CANCEL_TIMEOUT.value,
                    initiated_by=None,
                    provider_idempotency_key=f"blref_{uuid4().hex}",
                    status=RefundStatus.PENDING.value,
                    attempt_count=0,
                    next_attempt_at=current_time,
                )
            )
        cancelled_outbox = enqueue_order_cancelled_event(db, order, now=current_time)
        cancelled_envelope = capture_realtime_envelope(cancelled_outbox)
        db.commit()
        return ("cancelled", cancelled_envelope)

    outcome = run_with_concurrency_retry(db, _attempt)
    if isinstance(outcome, tuple):
        status_label, cancelled_envelope = outcome
        dispatch_order_outbox_realtime_best_effort(
            settings,
            cancelled_envelope,
            session_factory=session_factory_for_session(db),
        )
        return status_label
    return outcome


def process_due_order_cancellations(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    now: datetime | None = None,
) -> AutoCancelBatchSummary:
    current_time = as_utc(now or datetime.now(timezone.utc))
    cutoff = current_time - timedelta(
        seconds=settings.order_acceptance_timeout_seconds
    )

    with session_factory() as db:
        candidate_ids = list(
            db.scalars(
                select(Order.id)
                .where(
                    Order.order_status == OrderStatus.PENDING_ACCEPTANCE.value,
                    Order.payment_status == PaymentStatus.SUCCESS.value,
                    Order.paid_at.is_not(None),
                    Order.paid_at <= cutoff,
                )
                .order_by(Order.paid_at.asc(), Order.id)
                .limit(settings.worker_batch_size)
            ).all()
        )

    cancelled = 0
    reconciliation = 0
    skipped = 0
    for order_id in candidate_ids:
        try:
            with session_factory() as db:
                outcome = cancel_overdue_order_by_id(
                    db, order_id, settings, now=current_time
                )
            if outcome == "cancelled":
                cancelled += 1
            elif outcome == "reconciliation_required":
                reconciliation += 1
            else:
                skipped += 1
        except Exception as error:
            skipped += 1
            logger.warning(
                "Auto-cancel worker failed for candidate order",
                extra={"order_id": str(order_id), "error_type": type(error).__name__},
            )

    return AutoCancelBatchSummary(
        scanned_count=len(candidate_ids),
        cancelled_count=cancelled,
        reconciliation_count=reconciliation,
        skipped_count=skipped,
    )
