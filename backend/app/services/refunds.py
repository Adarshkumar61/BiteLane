from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import (
    CommissionLedger,
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    Refund,
    RefundStatus,
)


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
