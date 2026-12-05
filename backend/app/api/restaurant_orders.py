from datetime import datetime
from decimal import Decimal
from typing import NoReturn, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.api.payments import get_razorpay_client
from app.auth.dependencies import get_approved_restaurant_member
from app.db.session import get_db
from app.models import (
    Order,
    OrderStatus,
    OrderStatusHistory,
    Payment,
    PaymentStatus,
    Restaurant,
    RestaurantMember,
    RestaurantStatus,
)
from app.services.refunds import RefundServiceError, initiate_full_refund
from app.services.razorpay_client import RazorpayClient


router = APIRouter(
    prefix="/restaurants/{restaurant_id}/orders",
    tags=["restaurant orders"],
)


class RestaurantOrderItemResponse(BaseModel):
    item_name: str
    unit_price: Decimal
    quantity: int
    line_total: Decimal


class RestaurantOrderResponse(BaseModel):
    id: UUID
    order_number: str
    restaurant_id: UUID
    total_amount: Decimal
    order_status: str
    payment_status: str
    order_location_type: Optional[str]
    customer_location: Optional[str]
    special_instructions: Optional[str]
    created_at: datetime
    updated_at: datetime
    items: list[RestaurantOrderItemResponse]


class RestaurantOrderRejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(
        min_length=1,
        max_length=500,
        description="Customer-visible reason for rejecting the order.",
    )


_verified_successful_payment = (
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


def _paid_order_statement(restaurant_id: UUID):
    return (
        select(Order)
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .options(selectinload(Order.items))
        .where(
            Order.restaurant_id == restaurant_id,
            Restaurant.status == RestaurantStatus.APPROVED.value,
            Order.payment_status == PaymentStatus.SUCCESS.value,
            _verified_successful_payment,
        )
    )


def _order_response(order: Order) -> RestaurantOrderResponse:
    return RestaurantOrderResponse(
        id=order.id,
        order_number=order.order_number,
        restaurant_id=order.restaurant_id,
        total_amount=order.total_amount,
        order_status=order.order_status,
        payment_status=order.payment_status,
        order_location_type=order.order_location_type,
        customer_location=order.customer_location,
        special_instructions=order.special_instructions,
        created_at=order.created_at,
        updated_at=order.updated_at,
        items=[
            RestaurantOrderItemResponse(
                item_name=item.item_name,
                unit_price=item.unit_price,
                quantity=item.quantity,
                line_total=item.line_total,
            )
            for item in sorted(
                order.items,
                key=lambda order_item: (
                    order_item.item_name.casefold(),
                    str(order_item.id),
                ),
            )
        ],
    )


def _has_verified_successful_payment(db: Session, order_id: UUID) -> bool:
    return (
        db.scalar(
            select(Payment.id)
            .where(
                Payment.order_id == order_id,
                Payment.provider == "razorpay",
                Payment.status == PaymentStatus.SUCCESS.value,
                Payment.provider_order_id.is_not(None),
                Payment.provider_payment_id.is_not(None),
                Payment.provider_amount == Payment.amount,
                Payment.provider_currency == "INR",
                Payment.currency == "INR",
            )
            .limit(1)
        )
        is not None
    )


def _locked_order_for_restaurant(
    db: Session,
    restaurant_id: UUID,
    order_id: UUID,
) -> Order:
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(
            Order.id == order_id,
            Order.restaurant_id == restaurant_id,
        )
        .with_for_update()
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        )
    restaurant_is_approved = db.scalar(
        select(Restaurant.id).where(
            Restaurant.id == restaurant_id,
            Restaurant.status == RestaurantStatus.APPROVED.value,
        )
    )
    if restaurant_is_approved is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Restaurant operations are unavailable.",
        )
    return order


def _transition_order(
    db: Session,
    *,
    restaurant_id: UUID,
    order_id: UUID,
    membership: RestaurantMember,
    old_status: OrderStatus | tuple[OrderStatus, ...],
    new_status: OrderStatus,
) -> RestaurantOrderResponse:
    order = _locked_order_for_restaurant(db, restaurant_id, order_id)
    allowed_old_statuses = (
        (old_status,) if isinstance(old_status, OrderStatus) else old_status
    )
    if order.order_status not in {state.value for state in allowed_old_statuses}:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This order cannot be changed from its current state.",
        )
    if (
        order.payment_status != PaymentStatus.SUCCESS.value
        or not _has_verified_successful_payment(db, order.id)
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This order is not eligible for restaurant operations.",
        )

    previous_status = order.order_status
    order.order_status = new_status.value
    db.add(
        OrderStatusHistory(
            order_id=order.id,
            old_status=previous_status,
            new_status=new_status.value,
            changed_by=membership.user_id,
        )
    )
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The order could not be updated.",
        ) from None
    return _order_response(order)


def _raise_refund_service_error(error: RefundServiceError) -> NoReturn:
    raise HTTPException(
        status_code=error.status_code,
        detail=error.detail,
    ) from None


@router.get("", response_model=list[RestaurantOrderResponse])
def list_restaurant_orders(
    restaurant_id: UUID,
    _membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> list[RestaurantOrderResponse]:
    orders = db.scalars(
        _paid_order_statement(restaurant_id).order_by(
            Order.created_at,
            Order.id,
        )
    ).all()
    return [_order_response(order) for order in orders]


@router.get("/{order_id}", response_model=RestaurantOrderResponse)
def get_restaurant_order(
    restaurant_id: UUID,
    order_id: UUID,
    _membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> RestaurantOrderResponse:
    order = db.scalar(
        _paid_order_statement(restaurant_id).where(Order.id == order_id)
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        )
    return _order_response(order)


@router.post("/{order_id}/accept", response_model=RestaurantOrderResponse)
def accept_restaurant_order(
    restaurant_id: UUID,
    order_id: UUID,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> RestaurantOrderResponse:
    return _transition_order(
        db,
        restaurant_id=restaurant_id,
        order_id=order_id,
        membership=membership,
        old_status=OrderStatus.PENDING_ACCEPTANCE,
        new_status=OrderStatus.ACCEPTED,
    )


@router.post("/{order_id}/preparing", response_model=RestaurantOrderResponse)
def start_restaurant_order_preparation(
    restaurant_id: UUID,
    order_id: UUID,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> RestaurantOrderResponse:
    return _transition_order(
        db,
        restaurant_id=restaurant_id,
        order_id=order_id,
        membership=membership,
        old_status=OrderStatus.ACCEPTED,
        new_status=OrderStatus.PREPARING,
    )


@router.post("/{order_id}/ready", response_model=RestaurantOrderResponse)
def mark_restaurant_order_ready(
    restaurant_id: UUID,
    order_id: UUID,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> RestaurantOrderResponse:
    return _transition_order(
        db,
        restaurant_id=restaurant_id,
        order_id=order_id,
        membership=membership,
        old_status=(
            OrderStatus.ACCEPTED,
            OrderStatus.PREPARING,
        ),
        new_status=OrderStatus.READY_FOR_PICKUP,
    )


@router.post(
    "/{order_id}/reject",
    response_model=RestaurantOrderResponse,
)
def reject_restaurant_order(
    restaurant_id: UUID,
    order_id: UUID,
    rejection: RestaurantOrderRejectRequest,
    response: Response,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
    razorpay: RazorpayClient = Depends(get_razorpay_client),
) -> RestaurantOrderResponse:
    try:
        result = initiate_full_refund(
            db,
            razorpay,
            order_id=order_id,
            initiated_by=membership.user_id,
            reason=rejection.reason,
            restaurant_id=restaurant_id,
            pending_acceptance_only=True,
            require_verified_capture=True,
        )
    except RefundServiceError as error:
        _raise_refund_service_error(error)

    response.status_code = result.status_code
    order = db.scalar(
        select(Order)
        .options(selectinload(Order.items))
        .where(
            Order.id == result.refund.order_id,
            Order.restaurant_id == restaurant_id,
        )
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The order status is temporarily unavailable.",
        )
    return _order_response(order)
