"""Authoritative vendor earnings ledger, refund adjustment, and manual payout service."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from typing import Optional
from uuid import UUID, uuid4

from fastapi import status
from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.services.commission import (
    LEGACY_COMMISSION_BPS,
    calculate_order_commission_paise,
    decimal_to_paise,
    paise_to_decimal,
    round_half_up_bps,
)
from app.models import (
    Order,
    OrderStatus,
    Payment,
    PaymentProvider,
    PaymentStatus,
    PayoutAuditLog,
    PayoutBatch,
    PayoutBatchItem,
    PayoutBatchStatus,
    PayoutPaymentMethod,
    Profile,
    Refund,
    RefundStatus,
    Restaurant,
    VendorLedgerEntry,
    VendorLedgerEntryType,
)

_MONEY_QUANTUM = Decimal("0.01")
_ZERO = Decimal("0.00")
# Allow up to 5 minutes of clock skew between client and server on manual payment timestamps.
_MAX_FUTURE_PAID_AT_TOLERANCE = timedelta(minutes=5)
_BLOCKING_REFUND_STATUSES = (
    RefundStatus.PENDING.value,
    RefundStatus.RECONCILIATION_REQUIRED.value,
)
_ACTIVE_BATCH_STATUSES = (
    PayoutBatchStatus.DRAFT.value,
    PayoutBatchStatus.PENDING_PAYMENT.value,
)


class PayoutServiceError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


@dataclass(frozen=True)
class VendorBalanceSummary:
    restaurant_id: UUID
    available_to_receive: Decimal
    pending_payout: Decimal
    total_earned: Decimal
    total_paid: Decimal
    total_gross_earned: Decimal
    total_commission_deducted: Decimal
    total_refund_adjustments: Decimal
    total_manual_adjustments: Decimal
    total_adjustments: Decimal
    blocked_amount: Decimal
    carry_forward_deficit: Decimal
    eligible_entry_count: int
    eligible_order_count: int
    last_payout_at: Optional[datetime]
    reconciliation_discrepancy: Decimal
    reconciliation_ok: bool


def _quantize(value: Decimal) -> Decimal:
    return value.quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)


def calculate_order_earning_amounts(
    subtotal: Decimal,
    commission_bps: int = LEGACY_COMMISSION_BPS,
) -> tuple[Decimal, Decimal, Decimal]:
    """Return (gross_amount, commission_amount, net_amount) for the given basis-point rate."""
    gross_paise = decimal_to_paise(subtotal)
    commission_paise, net_paise = calculate_order_commission_paise(
        gross_paise,
        commission_bps,
    )
    return (
        paise_to_decimal(gross_paise),
        paise_to_decimal(commission_paise),
        paise_to_decimal(net_paise),
    )


def calculate_refund_adjustment_amounts(
    order: Order,
    refund: Refund,
) -> tuple[Decimal, Decimal, Decimal]:
    """Return signed negative (gross_rev, commission_rev, net_rev) for a processed refund."""
    if refund.amount >= order.total_amount:
        gross_rev = -_quantize(order.subtotal)
        comm_rev = -_quantize(order.commission_amount)
        net_rev = _quantize(gross_rev - comm_rev)
        return gross_rev, comm_rev, net_rev

    commission_bps = order.commission_bps or LEGACY_COMMISSION_BPS
    ratio = refund.amount / order.total_amount
    gross_abs = _quantize(order.subtotal * ratio)
    gross_abs_paise = decimal_to_paise(gross_abs)
    comm_abs = paise_to_decimal(round_half_up_bps(gross_abs_paise, commission_bps))
    gross_rev = -gross_abs
    comm_rev = -comm_abs
    net_rev = _quantize(gross_rev - comm_rev)
    return gross_rev, comm_rev, net_rev


def _has_verified_captured_payment(db: Session, order: Order) -> bool:
    """Verify exactly one captured Razorpay payment matches the order amount and INR currency."""
    successful_payments = db.scalars(
        select(Payment)
        .execution_options(populate_existing=True)
        .where(
            Payment.order_id == order.id,
            Payment.status == PaymentStatus.SUCCESS.value,
        )
        .order_by(Payment.id)
        .with_for_update()
    ).all()
    if len(successful_payments) != 1:
        return False

    payment = successful_payments[0]
    if payment.provider != PaymentProvider.RAZORPAY.value:
        return False
    if not (payment.provider_payment_id or "").strip():
        return False
    if not (payment.provider_order_id or "").strip():
        return False
    if payment.amount is None or payment.amount <= _ZERO:
        return False
    if payment.amount != order.total_amount:
        return False
    if payment.provider_amount is None or payment.provider_amount != payment.amount:
        return False
    if payment.currency != "INR" or payment.provider_currency != "INR":
        return False
    return True


def _order_has_blocking_financial_state(db: Session, order: Order) -> bool:
    if order.payment_status != PaymentStatus.SUCCESS.value:
        return True
    blocking_refund = db.scalar(
        select(Refund.id)
        .where(
            Refund.order_id == order.id,
            Refund.status.in_(_BLOCKING_REFUND_STATUSES),
        )
        .limit(1)
    )
    return blocking_refund is not None


def record_order_earning_if_eligible(
    db: Session,
    order_id: UUID,
    *,
    source_event: str = "order.completed",
) -> Optional[VendorLedgerEntry]:
    """Idempotently credit vendor ledger once for a completed, payment-captured order."""
    order = db.scalar(
        select(Order)
        .where(Order.id == order_id)
        .with_for_update()
    )
    if order is None or order.order_status != OrderStatus.COMPLETED.value:
        return None
    if order.payment_status != PaymentStatus.SUCCESS.value:
        return None
    if not _has_verified_captured_payment(db, order):
        return None

    blocking_refund = db.scalar(
        select(Refund.id)
        .where(
            Refund.order_id == order.id,
            Refund.status.in_(_BLOCKING_REFUND_STATUSES),
        )
        .limit(1)
    )
    if blocking_refund is not None:
        return None

    processed_refund_total = db.scalar(
        select(func.coalesce(func.sum(Refund.amount), _ZERO)).where(
            Refund.order_id == order.id,
            Refund.status == RefundStatus.PROCESSED.value,
        )
    ) or _ZERO
    if processed_refund_total >= order.total_amount:
        return None

    existing = db.scalar(
        select(VendorLedgerEntry).where(
            VendorLedgerEntry.order_id == order.id,
            VendorLedgerEntry.entry_type == VendorLedgerEntryType.ORDER_EARNING.value,
        )
    )
    if existing is not None:
        return existing

    gross, commission, net = calculate_order_earning_amounts(
        order.subtotal,
        commission_bps=order.commission_bps or LEGACY_COMMISSION_BPS,
    )
    entry = VendorLedgerEntry(
        restaurant_id=order.restaurant_id,
        order_id=order.id,
        refund_id=None,
        entry_type=VendorLedgerEntryType.ORDER_EARNING.value,
        gross_amount=gross,
        commission_amount=commission,
        net_amount=net,
        currency="INR",
        source_event=source_event,
        description=f"Completed order #{order.order_number}",
        reason=None,
        created_by=None,
    )
    try:
        with db.begin_nested():
            db.add(entry)
            db.flush()
        return entry
    except IntegrityError:
        return db.scalar(
            select(VendorLedgerEntry).where(
                VendorLedgerEntry.order_id == order.id,
                VendorLedgerEntry.entry_type == VendorLedgerEntryType.ORDER_EARNING.value,
            )
        )


def record_refund_adjustment_if_eligible(
    db: Session,
    refund_id: UUID,
    *,
    source_event: str = "refund.processed",
) -> Optional[VendorLedgerEntry]:
    """Idempotently record a negative vendor adjustment when a credited order is refunded."""
    refund = db.scalar(
        select(Refund)
        .where(Refund.id == refund_id)
        .with_for_update()
    )
    if refund is None or refund.status != RefundStatus.PROCESSED.value:
        return None

    existing = db.scalar(
        select(VendorLedgerEntry).where(
            VendorLedgerEntry.refund_id == refund.id,
            VendorLedgerEntry.entry_type == VendorLedgerEntryType.REFUND_ADJUSTMENT.value,
        )
    )
    if existing is not None:
        return existing

    order = db.scalar(
        select(Order)
        .where(Order.id == refund.order_id)
        .with_for_update()
    )
    if order is None:
        return None

    original_earning = db.scalar(
        select(VendorLedgerEntry).where(
            VendorLedgerEntry.order_id == order.id,
            VendorLedgerEntry.entry_type == VendorLedgerEntryType.ORDER_EARNING.value,
        )
    )
    if original_earning is None:
        # Order was rejected/cancelled before earning was ever credited.
        return None

    existing_reversal_net = db.scalar(
        select(func.coalesce(func.sum(VendorLedgerEntry.net_amount), _ZERO)).where(
            VendorLedgerEntry.order_id == order.id,
            VendorLedgerEntry.entry_type == VendorLedgerEntryType.REFUND_ADJUSTMENT.value,
        )
    ) or _ZERO

    gross_rev, comm_rev, net_rev = calculate_refund_adjustment_amounts(order, refund)
    remaining_reversible = original_earning.net_amount + existing_reversal_net
    if remaining_reversible <= _ZERO:
        return None
    if abs(net_rev) > remaining_reversible:
        net_rev = -_quantize(remaining_reversible)
        order_rate = Decimal(order.commission_bps or LEGACY_COMMISSION_BPS) / Decimal("10000")
        gross_rev = -_quantize(
            min(original_earning.gross_amount, abs(net_rev) / (Decimal("1.00") - order_rate))
        )
        comm_rev = _quantize(gross_rev - net_rev)

    reason_text = (refund.reason or "").strip() or f"Refund processed for order #{order.order_number}"
    entry = VendorLedgerEntry(
        restaurant_id=order.restaurant_id,
        order_id=order.id,
        refund_id=refund.id,
        entry_type=VendorLedgerEntryType.REFUND_ADJUSTMENT.value,
        gross_amount=gross_rev,
        commission_amount=comm_rev,
        net_amount=net_rev,
        currency="INR",
        source_event=source_event,
        description=f"Refund adjustment for order #{order.order_number}",
        reason=reason_text[:500],
        created_by=refund.initiated_by,
    )
    try:
        with db.begin_nested():
            db.add(entry)
            db.flush()
        return entry
    except IntegrityError:
        return db.scalar(
            select(VendorLedgerEntry).where(
                VendorLedgerEntry.refund_id == refund.id,
                VendorLedgerEntry.entry_type == VendorLedgerEntryType.REFUND_ADJUSTMENT.value,
            )
        )


def sync_vendor_financial_ledger(
    db: Session,
    *,
    restaurant_id: Optional[UUID] = None,
) -> None:
    """Backfill/sync any eligible completed orders and processed refunds into the ledger."""
    has_earning = exists(
        select(VendorLedgerEntry.id).where(
            VendorLedgerEntry.order_id == Order.id,
            VendorLedgerEntry.entry_type == VendorLedgerEntryType.ORDER_EARNING.value,
        )
    )
    has_success_payment = exists(
        select(Payment.id).where(
            Payment.order_id == Order.id,
            Payment.status == PaymentStatus.SUCCESS.value,
        )
    )
    order_stmt = select(Order.id).where(
        Order.order_status == OrderStatus.COMPLETED.value,
        Order.payment_status == PaymentStatus.SUCCESS.value,
        has_success_payment,
        ~has_earning,
    )
    if restaurant_id is not None:
        order_stmt = order_stmt.where(Order.restaurant_id == restaurant_id)

    for order_id in db.scalars(order_stmt).all():
        record_order_earning_if_eligible(db, order_id, source_event="order.completed.sync")

    has_adjustment = exists(
        select(VendorLedgerEntry.id).where(
            VendorLedgerEntry.refund_id == Refund.id,
            VendorLedgerEntry.entry_type == VendorLedgerEntryType.REFUND_ADJUSTMENT.value,
        )
    )
    refund_stmt = (
        select(Refund.id)
        .join(Order, Order.id == Refund.order_id)
        .where(
            Refund.status == RefundStatus.PROCESSED.value,
            ~has_adjustment,
        )
    )
    if restaurant_id is not None:
        refund_stmt = refund_stmt.where(Order.restaurant_id == restaurant_id)

    for refund_id in db.scalars(refund_stmt).all():
        record_refund_adjustment_if_eligible(db, refund_id, source_event="refund.processed.sync")


def _active_reservation_exists_clause():
    return exists(
        select(PayoutBatchItem.id).where(
            PayoutBatchItem.ledger_entry_id == VendorLedgerEntry.id,
            PayoutBatchItem.is_active_reservation.is_(True),
        )
    )


def _blocked_order_ids_for_restaurant(db: Session, restaurant_id: UUID) -> set[UUID]:
    blocked_reconciliation = set(
        db.scalars(
            select(Order.id).where(
                Order.restaurant_id == restaurant_id,
                Order.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value,
            )
        ).all()
    )
    blocked_refunds = set(
        db.scalars(
            select(Refund.order_id)
            .join(Order, Order.id == Refund.order_id)
            .where(
                Order.restaurant_id == restaurant_id,
                Refund.status.in_(_BLOCKING_REFUND_STATUSES),
            )
        ).all()
    )
    return blocked_reconciliation | blocked_refunds


def _unreserved_eligible_entries(
    db: Session,
    restaurant_id: UUID,
    *,
    for_update: bool = False,
) -> tuple[list[VendorLedgerEntry], Decimal]:
    blocked_order_ids = _blocked_order_ids_for_restaurant(db, restaurant_id)
    stmt = (
        select(VendorLedgerEntry)
        .where(
            VendorLedgerEntry.restaurant_id == restaurant_id,
            ~_active_reservation_exists_clause(),
        )
        .order_by(VendorLedgerEntry.created_at, VendorLedgerEntry.id)
    )
    if for_update:
        stmt = stmt.with_for_update()

    all_unreserved = list(db.scalars(stmt).all())
    eligible: list[VendorLedgerEntry] = []
    blocked_amount = _ZERO
    for entry in all_unreserved:
        if (
            entry.order_id is not None
            and entry.order_id in blocked_order_ids
            and entry.entry_type == VendorLedgerEntryType.ORDER_EARNING.value
        ):
            blocked_amount += entry.net_amount
            continue
        eligible.append(entry)
    return eligible, _quantize(blocked_amount)


def compute_vendor_balance_summary(
    db: Session,
    restaurant_id: UUID,
) -> VendorBalanceSummary:
    """Compute authoritative server-side balances and reconciliation check for a restaurant."""
    totals_rows = db.execute(
        select(
            VendorLedgerEntry.entry_type,
            func.coalesce(func.sum(VendorLedgerEntry.gross_amount), _ZERO),
            func.coalesce(func.sum(VendorLedgerEntry.commission_amount), _ZERO),
            func.coalesce(func.sum(VendorLedgerEntry.net_amount), _ZERO),
        )
        .where(VendorLedgerEntry.restaurant_id == restaurant_id)
        .group_by(VendorLedgerEntry.entry_type)
    ).all()

    total_earned = _ZERO
    total_gross_earned = _ZERO
    total_commission_deducted = _ZERO
    total_refund_adjustments = _ZERO
    total_manual_adjustments = _ZERO

    for entry_type, gross_sum, comm_sum, net_sum in totals_rows:
        if entry_type == VendorLedgerEntryType.ORDER_EARNING.value:
            total_gross_earned = _quantize(Decimal(str(gross_sum or _ZERO)))
            total_commission_deducted = _quantize(Decimal(str(comm_sum or _ZERO)))
            total_earned = _quantize(Decimal(str(net_sum or _ZERO)))
        elif entry_type == VendorLedgerEntryType.REFUND_ADJUSTMENT.value:
            total_refund_adjustments = _quantize(Decimal(str(net_sum or _ZERO)))
        elif entry_type == VendorLedgerEntryType.MANUAL_ADJUSTMENT.value:
            total_manual_adjustments = _quantize(Decimal(str(net_sum or _ZERO)))

    total_adjustments = _quantize(total_refund_adjustments + total_manual_adjustments)

    total_paid = _quantize(
        Decimal(
            str(
                db.scalar(
                    select(func.coalesce(func.sum(PayoutBatch.total_amount), _ZERO)).where(
                        PayoutBatch.restaurant_id == restaurant_id,
                        PayoutBatch.status == PayoutBatchStatus.PAID.value,
                    )
                )
                or _ZERO
            )
        )
    )
    pending_payout = _quantize(
        Decimal(
            str(
                db.scalar(
                    select(func.coalesce(func.sum(PayoutBatch.total_amount), _ZERO)).where(
                        PayoutBatch.restaurant_id == restaurant_id,
                        PayoutBatch.status.in_(_ACTIVE_BATCH_STATUSES),
                    )
                )
                or _ZERO
            )
        )
    )
    last_payout_at = db.scalar(
        select(func.max(PayoutBatch.paid_at)).where(
            PayoutBatch.restaurant_id == restaurant_id,
            PayoutBatch.status == PayoutBatchStatus.PAID.value,
        )
    )

    eligible_entries, blocked_amount = _unreserved_eligible_entries(db, restaurant_id)
    unreserved_net = _quantize(sum((e.net_amount for e in eligible_entries), _ZERO))
    available_to_receive = max(_ZERO, unreserved_net)
    carry_forward_deficit = abs(min(_ZERO, unreserved_net))
    eligible_order_count = len(
        {
            e.order_id
            for e in eligible_entries
            if e.entry_type == VendorLedgerEntryType.ORDER_EARNING.value and e.order_id is not None
        }
    )

    expected_unreserved = _quantize(
        total_earned + total_adjustments - total_paid - pending_payout - blocked_amount
    )
    actual_unreserved = _quantize(available_to_receive - carry_forward_deficit)
    discrepancy = _quantize(expected_unreserved - actual_unreserved)

    return VendorBalanceSummary(
        restaurant_id=restaurant_id,
        available_to_receive=available_to_receive,
        pending_payout=pending_payout,
        total_earned=total_earned,
        total_paid=total_paid,
        total_gross_earned=total_gross_earned,
        total_commission_deducted=total_commission_deducted,
        total_refund_adjustments=total_refund_adjustments,
        total_manual_adjustments=total_manual_adjustments,
        total_adjustments=total_adjustments,
        blocked_amount=blocked_amount,
        carry_forward_deficit=carry_forward_deficit,
        eligible_entry_count=len(eligible_entries),
        eligible_order_count=eligible_order_count,
        last_payout_at=last_payout_at,
        reconciliation_discrepancy=discrepancy,
        reconciliation_ok=(discrepancy == _ZERO),
    )


def _generate_batch_reference() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return f"BLPAY-{stamp}-{uuid4().hex[:6].upper()}"


def create_payout_batch(
    db: Session,
    *,
    restaurant_id: UUID,
    admin_id: UUID,
    idempotency_key: str,
    initial_status: PayoutBatchStatus = PayoutBatchStatus.PENDING_PAYMENT,
    admin_note: Optional[str] = None,
) -> tuple[PayoutBatch, bool]:
    """Atomically reserve eligible unreserved vendor ledger entries into a payout batch."""
    cleaned_key = idempotency_key.strip()
    if not cleaned_key:
        raise PayoutServiceError(status.HTTP_400_BAD_REQUEST, "Idempotency-Key is required.")
    if initial_status not in (PayoutBatchStatus.DRAFT, PayoutBatchStatus.PENDING_PAYMENT):
        raise PayoutServiceError(
            status.HTTP_400_BAD_REQUEST,
            "Initial batch status must be draft or pending_payment.",
        )

    existing_by_key = db.scalar(
        select(PayoutBatch).where(PayoutBatch.idempotency_key == cleaned_key)
    )
    if existing_by_key is not None:
        if existing_by_key.restaurant_id != restaurant_id:
            raise PayoutServiceError(
                status.HTTP_409_CONFLICT,
                "Idempotency-Key is already associated with another vendor payout batch.",
            )
        return existing_by_key, True

    restaurant = db.scalar(
        select(Restaurant)
        .execution_options(populate_existing=True)
        .where(Restaurant.id == restaurant_id)
        .with_for_update()
    )
    if restaurant is None:
        raise PayoutServiceError(status.HTTP_404_NOT_FOUND, "Restaurant not found.")

    sync_vendor_financial_ledger(db, restaurant_id=restaurant_id)
    eligible_entries, _blocked = _unreserved_eligible_entries(
        db,
        restaurant_id,
        for_update=True,
    )
    summary = compute_vendor_balance_summary(db, restaurant_id)
    if not summary.reconciliation_ok or summary.reconciliation_discrepancy != _ZERO:
        raise PayoutServiceError(
            status.HTTP_409_CONFLICT,
            "Vendor financial ledger reconciliation discrepancy detected. Resolve reconciliation before creating a payout batch.",
        )
    if not eligible_entries:
        raise PayoutServiceError(
            status.HTTP_409_CONFLICT,
            "No eligible unreserved earnings are available for payout.",
        )

    total_amount = _quantize(sum((e.net_amount for e in eligible_entries), _ZERO))
    if total_amount <= _ZERO:
        raise PayoutServiceError(
            status.HTTP_409_CONFLICT,
            "Available payout balance is zero or negative after adjustments and cannot be batched.",
        )

    gross_amount = _quantize(
        sum(
            (
                e.gross_amount
                for e in eligible_entries
                if e.entry_type == VendorLedgerEntryType.ORDER_EARNING.value
            ),
            _ZERO,
        )
    )
    commission_amount = _quantize(
        sum(
            (
                e.commission_amount
                for e in eligible_entries
                if e.entry_type == VendorLedgerEntryType.ORDER_EARNING.value
            ),
            _ZERO,
        )
    )
    adjustment_amount = _quantize(
        sum(
            (
                e.net_amount
                for e in eligible_entries
                if e.entry_type != VendorLedgerEntryType.ORDER_EARNING.value
            ),
            _ZERO,
        )
    )
    order_count = len(
        {
            e.order_id
            for e in eligible_entries
            if e.entry_type == VendorLedgerEntryType.ORDER_EARNING.value and e.order_id is not None
        }
    )

    batch = PayoutBatch(
        batch_reference=_generate_batch_reference(),
        restaurant_id=restaurant_id,
        status=initial_status.value,
        gross_amount=gross_amount,
        commission_amount=commission_amount,
        adjustment_amount=adjustment_amount,
        total_amount=total_amount,
        currency="INR",
        order_count=order_count,
        entry_count=len(eligible_entries),
        admin_note=(admin_note or "").strip()[:500] or None,
        idempotency_key=cleaned_key,
        created_by=admin_id,
    )

    try:
        db.add(batch)
        db.flush()
        for entry in eligible_entries:
            db.add(
                PayoutBatchItem(
                    payout_batch_id=batch.id,
                    ledger_entry_id=entry.id,
                    restaurant_id=restaurant_id,
                    amount=entry.net_amount,
                    is_active_reservation=True,
                )
            )
        db.add(
            PayoutAuditLog(
                payout_batch_id=batch.id,
                restaurant_id=restaurant_id,
                actor_id=admin_id,
                action="batch_created",
                previous_status=None,
                new_status=batch.status,
                amount=batch.total_amount,
                reason=batch.admin_note,
                details_json=json.dumps(
                    {
                        "batch_reference": batch.batch_reference,
                        "order_count": order_count,
                        "entry_count": len(eligible_entries),
                    },
                    sort_keys=True,
                ),
            )
        )
        db.commit()
        db.refresh(batch)
        return batch, False
    except IntegrityError:
        db.rollback()
        existing_retry = db.scalar(
            select(PayoutBatch).where(PayoutBatch.idempotency_key == cleaned_key)
        )
        if existing_retry is not None and existing_retry.restaurant_id == restaurant_id:
            return existing_retry, True
        raise PayoutServiceError(
            status.HTTP_409_CONFLICT,
            "Earnings were already reserved by a concurrent payout operation. Refresh and try again.",
        ) from None


def mark_batch_pending_payment(
    db: Session,
    *,
    batch_id: UUID,
    admin_id: UUID,
) -> PayoutBatch:
    batch = db.scalar(
        select(PayoutBatch)
        .execution_options(populate_existing=True)
        .where(PayoutBatch.id == batch_id)
        .with_for_update()
    )
    if batch is None:
        raise PayoutServiceError(status.HTTP_404_NOT_FOUND, "Payout batch not found.")
    if batch.status == PayoutBatchStatus.PENDING_PAYMENT.value:
        return batch
    if batch.status != PayoutBatchStatus.DRAFT.value:
        raise PayoutServiceError(
            status.HTTP_409_CONFLICT,
            f"Cannot move a {batch.status} batch to pending_payment.",
        )
    prev = batch.status
    batch.status = PayoutBatchStatus.PENDING_PAYMENT.value
    db.add(
        PayoutAuditLog(
            payout_batch_id=batch.id,
            restaurant_id=batch.restaurant_id,
            actor_id=admin_id,
            action="batch_marked_pending_payment",
            previous_status=prev,
            new_status=batch.status,
            amount=batch.total_amount,
        )
    )
    db.commit()
    db.refresh(batch)
    return batch


def confirm_payout_batch_payment(
    db: Session,
    *,
    batch_id: UUID,
    admin_id: UUID,
    payment_method: PayoutPaymentMethod,
    payment_reference: str,
    paid_at: datetime,
    admin_note: Optional[str] = None,
) -> tuple[PayoutBatch, bool]:
    """Confirm an external UPI/bank transfer and lock the payout batch as immutable Paid."""
    cleaned_ref = payment_reference.strip()
    if len(cleaned_ref) < 4 or len(cleaned_ref) > 128:
        raise PayoutServiceError(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Enter a valid UTR/RRN or bank transfer reference (4-128 characters).",
        )

    batch = db.scalar(
        select(PayoutBatch)
        .execution_options(populate_existing=True)
        .where(PayoutBatch.id == batch_id)
        .with_for_update()
    )
    if batch is None:
        raise PayoutServiceError(status.HTTP_404_NOT_FOUND, "Payout batch not found.")

    if batch.status == PayoutBatchStatus.PAID.value:
        if (
            (batch.payment_reference or "").strip().lower() == cleaned_ref.lower()
            and batch.payment_method == payment_method.value
        ):
            return batch, True
        raise PayoutServiceError(
            status.HTTP_409_CONFLICT,
            "This payout batch is already paid and cannot be modified.",
        )

    if batch.status not in _ACTIVE_BATCH_STATUSES:
        raise PayoutServiceError(
            status.HTTP_409_CONFLICT,
            f"Cannot confirm payment for a {batch.status} payout batch.",
        )

    duplicate_ref_batch = db.scalar(
        select(PayoutBatch.id).where(
            PayoutBatch.id != batch.id,
            PayoutBatch.status == PayoutBatchStatus.PAID.value,
            func.lower(PayoutBatch.payment_reference) == cleaned_ref.lower(),
        )
    )
    if duplicate_ref_batch is not None:
        raise PayoutServiceError(
            status.HTTP_409_CONFLICT,
            "This payment reference (UTR/RRN) has already been recorded for another payout batch.",
        )

    paid_at_utc = paid_at if paid_at.tzinfo is not None else paid_at.replace(tzinfo=timezone.utc)
    paid_at_utc = paid_at_utc.astimezone(timezone.utc)
    if paid_at_utc > datetime.now(timezone.utc) + _MAX_FUTURE_PAID_AT_TOLERANCE:
        raise PayoutServiceError(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Payment date cannot be in the future.",
        )

    prev = batch.status
    batch.status = PayoutBatchStatus.PAID.value
    batch.payment_method = payment_method.value
    batch.payment_reference = cleaned_ref
    batch.paid_at = paid_at_utc
    batch.confirmed_by = admin_id
    if admin_note is not None and admin_note.strip():
        batch.admin_note = admin_note.strip()[:500]

    db.add(
        PayoutAuditLog(
            payout_batch_id=batch.id,
            restaurant_id=batch.restaurant_id,
            actor_id=admin_id,
            action="payment_confirmed",
            previous_status=prev,
            new_status=batch.status,
            amount=batch.total_amount,
            payment_reference=cleaned_ref,
            reason=batch.admin_note,
            details_json=json.dumps(
                {
                    "payment_method": payment_method.value,
                    "paid_at": paid_at_utc.isoformat(),
                },
                sort_keys=True,
            ),
        )
    )

    try:
        db.commit()
        db.refresh(batch)
        return batch, False
    except IntegrityError:
        db.rollback()
        raise PayoutServiceError(
            status.HTTP_409_CONFLICT,
            "This payment reference (UTR/RRN) has already been recorded for another payout batch.",
        ) from None


def fail_or_cancel_payout_batch(
    db: Session,
    *,
    batch_id: UUID,
    admin_id: UUID,
    target_status: PayoutBatchStatus,
    reason: str,
) -> PayoutBatch:
    """Transition a draft/pending_payment batch to failed or cancelled and release reservations."""
    if target_status not in (PayoutBatchStatus.FAILED, PayoutBatchStatus.CANCELLED):
        raise PayoutServiceError(
            status.HTTP_400_BAD_REQUEST,
            "Target status must be failed or cancelled.",
        )
    cleaned_reason = reason.strip()
    if not cleaned_reason:
        raise PayoutServiceError(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "A non-empty reason is required.",
        )

    batch = db.scalar(
        select(PayoutBatch)
        .execution_options(populate_existing=True)
        .where(PayoutBatch.id == batch_id)
        .with_for_update()
    )
    if batch is None:
        raise PayoutServiceError(status.HTTP_404_NOT_FOUND, "Payout batch not found.")
    if batch.status == PayoutBatchStatus.PAID.value:
        raise PayoutServiceError(
            status.HTTP_409_CONFLICT,
            "Paid payout batches are immutable and cannot be cancelled or failed.",
        )
    if batch.status not in _ACTIVE_BATCH_STATUSES:
        raise PayoutServiceError(
            status.HTTP_409_CONFLICT,
            f"Payout batch is already {batch.status}.",
        )

    prev = batch.status
    batch.status = target_status.value
    batch.failure_reason = cleaned_reason[:500]

    db.execute(
        update(PayoutBatchItem)
        .where(
            PayoutBatchItem.payout_batch_id == batch.id,
            PayoutBatchItem.is_active_reservation.is_(True),
        )
        .values(is_active_reservation=False)
    )
    db.add(
        PayoutAuditLog(
            payout_batch_id=batch.id,
            restaurant_id=batch.restaurant_id,
            actor_id=admin_id,
            action=f"batch_{target_status.value}",
            previous_status=prev,
            new_status=batch.status,
            amount=batch.total_amount,
            reason=batch.failure_reason,
        )
    )
    db.commit()
    db.refresh(batch)
    return batch


def create_manual_vendor_adjustment(
    db: Session,
    *,
    restaurant_id: UUID,
    admin_id: UUID,
    amount: Decimal,
    reason: str,
) -> VendorLedgerEntry:
    """Create an audited manual credit or debit adjustment in the vendor ledger."""
    net = _quantize(amount)
    if net == _ZERO:
        raise PayoutServiceError(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Adjustment amount must be non-zero.",
        )
    cleaned_reason = reason.strip()
    if not cleaned_reason:
        raise PayoutServiceError(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "A non-empty audit reason is required for manual adjustments.",
        )

    restaurant = db.scalar(select(Restaurant).where(Restaurant.id == restaurant_id))
    if restaurant is None:
        raise PayoutServiceError(status.HTTP_404_NOT_FOUND, "Restaurant not found.")

    entry = VendorLedgerEntry(
        restaurant_id=restaurant_id,
        order_id=None,
        refund_id=None,
        entry_type=VendorLedgerEntryType.MANUAL_ADJUSTMENT.value,
        gross_amount=net,
        commission_amount=_ZERO,
        net_amount=net,
        currency="INR",
        source_event="admin.manual_adjustment",
        description="Admin manual adjustment",
        reason=cleaned_reason[:500],
        created_by=admin_id,
    )
    db.add(entry)
    db.flush()
    db.add(
        PayoutAuditLog(
            payout_batch_id=None,
            restaurant_id=restaurant_id,
            actor_id=admin_id,
            action="manual_adjustment_created",
            previous_status=None,
            new_status=None,
            amount=net,
            reason=cleaned_reason[:500],
            details_json=json.dumps({"ledger_entry_id": str(entry.id)}, sort_keys=True),
        )
    )
    db.commit()
    db.refresh(entry)
    return entry
