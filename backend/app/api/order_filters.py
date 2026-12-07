from sqlalchemy import and_, or_, select

from app.models import Order, OrderStatus, Payment, PaymentStatus

verified_successful_payment = (
    select(Payment.id)
    .where(
        Payment.order_id == Order.id,
        Payment.provider == "razorpay",
        Payment.status == PaymentStatus.SUCCESS.value,
        Payment.provider_order_id.is_not(None),
        Payment.provider_payment_id.is_not(None),
        Payment.provider_amount == Payment.amount,
        Payment.provider_currency == "INR",
        Payment.currency == "INR",
    )
    .exists()
)

verified_refunded_payment = (
    select(Payment.id)
    .where(
        Payment.order_id == Order.id,
        Payment.provider == "razorpay",
        Payment.status == PaymentStatus.REFUNDED.value,
        Payment.provider_order_id.is_not(None),
        Payment.provider_payment_id.is_not(None),
        Payment.provider_amount == Payment.amount,
        Payment.provider_currency == "INR",
        Payment.currency == "INR",
    )
    .exists()
)


def paid_restaurant_order_clause():
    """Return SQL predicate restricting restaurant order visibility to verified paid/refunded orders."""
    return or_(
        and_(
            Order.payment_status == PaymentStatus.SUCCESS.value,
            verified_successful_payment,
        ),
        and_(
            Order.order_status == OrderStatus.CANCELLED.value,
            Order.payment_status == PaymentStatus.REFUNDED.value,
            verified_refunded_payment,
        ),
    )
