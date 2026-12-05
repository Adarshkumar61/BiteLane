import hashlib
import json
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.auth.dependencies import get_customer_profile
from app.core.config import PLATFORM_COMMISSION_RATE
from app.db.session import get_db
from app.models import (
    MenuCategory,
    MenuItem,
    Order,
    OrderItem,
    OrderLocationType,
    OrderStatus,
    OrderStatusHistory,
    PaymentStatus,
    Profile,
    Restaurant,
    RestaurantStatus,
)

router = APIRouter(prefix="/orders", tags=["orders"])

_MONEY_QUANTUM = Decimal("0.01")
_IDEMPOTENCY_CONFLICT = (
    "Idempotency-Key was already used with a different order request."
)
_MENU_UNAVAILABLE = (
    "One or more items are unavailable for this restaurant. Review your cart."
)


class OrderItemCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    menu_item_id: UUID
    quantity: int = Field(ge=1, le=99)


class OrderCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    restaurant_slug: str = Field(min_length=1, max_length=200)
    items: list[OrderItemCreate] = Field(min_length=1)
    order_location_type: OrderLocationType
    customer_location: str = Field(min_length=1, max_length=500)
    special_instructions: Optional[str] = Field(default=None, max_length=1000)

    @field_validator("customer_location")
    @classmethod
    def validate_customer_location(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Customer location cannot be blank.")
        if len(trimmed) > 500:
            raise ValueError("Customer location cannot exceed 500 characters.")
        return trimmed

    @model_validator(mode="after")
    def reject_duplicate_items(self) -> "OrderCreate":
        item_ids = [item.menu_item_id for item in self.items]
        if len(item_ids) != len(set(item_ids)):
            raise ValueError("Each menu item may appear once; combine its quantity.")
        return self


class OrderItemSnapshotResponse(BaseModel):
    menu_item_id: Optional[UUID]
    item_name: str
    unit_price: Decimal
    quantity: int
    line_total: Decimal


class OrderRestaurantResponse(BaseModel):
    name: str
    slug: str


class OrderRefundResponse(BaseModel):
    status: str
    amount: Decimal
    currency: str
    reason: str
    created_at: datetime
    processed_at: Optional[datetime]


class OrderResponse(BaseModel):
    id: UUID
    order_number: str
    restaurant: OrderRestaurantResponse
    subtotal: Decimal
    commission_amount: Decimal
    restaurant_amount: Decimal
    total_amount: Decimal
    order_status: str
    payment_status: str
    order_location_type: Optional[str]
    customer_location: Optional[str]
    special_instructions: Optional[str]
    created_at: datetime
    updated_at: datetime
    items: list[OrderItemSnapshotResponse]
    refund: Optional[OrderRefundResponse]


def _payload_hash(order_request: OrderCreate) -> str:
    effective_payload = {
        "restaurant_slug": order_request.restaurant_slug,
        "items": sorted(
            (
                {
                    "menu_item_id": str(item.menu_item_id),
                    "quantity": item.quantity,
                }
                for item in order_request.items
            ),
            key=lambda item: item["menu_item_id"],
        ),
        "order_location_type": order_request.order_location_type.value,
        "customer_location": order_request.customer_location,
        "special_instructions": order_request.special_instructions or None,
    }
    canonical = json.dumps(
        effective_payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _load_order(
    db: Session,
    order_id: UUID,
    customer_id: UUID,
) -> Optional[Order]:
    return db.scalar(
        select(Order)
        .options(
            selectinload(Order.restaurant),
            selectinload(Order.items),
            selectinload(Order.refunds),
        )
        .where(Order.id == order_id, Order.customer_id == customer_id)
    )


def _find_idempotent_order(
    db: Session,
    customer_id: UUID,
    idempotency_key: str,
) -> Optional[Order]:
    return db.scalar(
        select(Order)
        .options(
            selectinload(Order.restaurant),
            selectinload(Order.items),
            selectinload(Order.refunds),
        )
        .where(
            Order.customer_id == customer_id,
            Order.idempotency_key == idempotency_key,
        )
    )


def _order_response(order: Order) -> OrderResponse:
    refund = next(iter(order.refunds), None)
    return OrderResponse(
        id=order.id,
        order_number=order.order_number,
        restaurant=OrderRestaurantResponse(
            name=order.restaurant.name,
            slug=order.restaurant.slug,
        ),
        subtotal=order.subtotal,
        commission_amount=order.commission_amount,
        restaurant_amount=order.restaurant_amount,
        total_amount=order.total_amount,
        order_status=order.order_status,
        payment_status=order.payment_status,
        order_location_type=order.order_location_type,
        customer_location=order.customer_location,
        special_instructions=order.special_instructions,
        created_at=order.created_at,
        updated_at=order.updated_at,
        items=[
            OrderItemSnapshotResponse(
                menu_item_id=item.menu_item_id,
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
        refund=(
            OrderRefundResponse(
                status=refund.status,
                amount=refund.amount,
                currency=refund.currency,
                reason=refund.reason,
                created_at=refund.created_at,
                processed_at=refund.processed_at,
            )
            if refund is not None
            else None
        ),
    )


def _return_existing_order(
    existing: Order,
    request_hash: str,
    response: Response,
) -> OrderResponse:
    if existing.idempotency_payload_hash != request_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_IDEMPOTENCY_CONFLICT,
        )
    response.status_code = status.HTTP_200_OK
    return _order_response(existing)


@router.post(
    "",
    response_model=OrderResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_order(
    order_request: OrderCreate,
    response: Response,
    idempotency_key: str = Header(
        alias="Idempotency-Key",
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9._:-]+$",
    ),
    profile: Profile = Depends(get_customer_profile),
    db: Session = Depends(get_db),
) -> OrderResponse:
    customer_id = profile.id
    request_hash = _payload_hash(order_request)
    existing = _find_idempotent_order(db, customer_id, idempotency_key)
    if existing is not None:
        return _return_existing_order(existing, request_hash, response)

    restaurant = db.scalar(
        select(Restaurant)
        .where(
            Restaurant.slug == order_request.restaurant_slug,
            Restaurant.status == RestaurantStatus.APPROVED.value,
        )
        .with_for_update()
    )
    if restaurant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Restaurant not found or not accepting orders.",
        )

    requested_ids = [item.menu_item_id for item in order_request.items]
    menu_items = list(
        db.scalars(
            select(MenuItem)
            .where(
                MenuItem.restaurant_id == restaurant.id,
                MenuItem.id.in_(requested_ids),
            )
            .order_by(MenuItem.id)
            .with_for_update()
        ).all()
    )
    if len(menu_items) != len(requested_ids):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_MENU_UNAVAILABLE,
        )

    requested_categories = {
        item.category_id for item in menu_items if item.category_id is not None
    }
    categories = {}
    if requested_categories:
        categories = {
            category.id: category
            for category in db.scalars(
                select(MenuCategory)
                .where(MenuCategory.id.in_(requested_categories))
                .with_for_update()
            ).all()
        }
    if any(
        not item.is_available
        or (
            item.category_id is not None
            and (
                item.category_id not in categories
                or not categories[item.category_id].is_active
            )
        )
        for item in menu_items
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_MENU_UNAVAILABLE,
        )

    quantities = {item.menu_item_id: item.quantity for item in order_request.items}
    line_totals = {
        item.id: (item.price * quantities[item.id]).quantize(
            _MONEY_QUANTUM,
            rounding=ROUND_HALF_UP,
        )
        for item in menu_items
    }
    subtotal = sum(line_totals.values(), Decimal("0.00")).quantize(
        _MONEY_QUANTUM,
        rounding=ROUND_HALF_UP,
    )
    commission_amount = (subtotal * PLATFORM_COMMISSION_RATE).quantize(
        _MONEY_QUANTUM,
        rounding=ROUND_HALF_UP,
    )
    restaurant_amount = (subtotal - commission_amount).quantize(
        _MONEY_QUANTUM,
        rounding=ROUND_HALF_UP,
    )
    order = Order(
        customer_id=customer_id,
        restaurant_id=restaurant.id,
        idempotency_key=idempotency_key,
        idempotency_payload_hash=request_hash,
        order_number=f"BL-{uuid4().hex.upper()}",
        subtotal=subtotal,
        commission_amount=commission_amount,
        restaurant_amount=restaurant_amount,
        total_amount=subtotal,
        order_status=OrderStatus.PENDING_ACCEPTANCE.value,
        payment_status=PaymentStatus.PENDING.value,
        order_location_type=order_request.order_location_type.value,
        customer_location=order_request.customer_location,
        special_instructions=order_request.special_instructions or None,
    )

    try:
        db.add(order)
        db.flush()
        db.add_all(
            [
                OrderItem(
                    order_id=order.id,
                    menu_item_id=menu_item.id,
                    item_name=menu_item.name,
                    unit_price=menu_item.price,
                    quantity=quantities[menu_item.id],
                    line_total=line_totals[menu_item.id],
                )
                for menu_item in menu_items
            ]
        )
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=None,
                new_status=OrderStatus.PENDING_ACCEPTANCE.value,
                changed_by=customer_id,
            )
        )
        db.flush()
        db.commit()
    except IntegrityError as error:
        db.rollback()
        existing = _find_idempotent_order(db, customer_id, idempotency_key)
        if existing is not None:
            return _return_existing_order(existing, request_hash, response)
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The order conflicts with existing data. Review your cart and retry.",
        ) from error
    except SQLAlchemyError:
        db.rollback()
        raise

    created_order = _load_order(db, order.id, customer_id)
    if created_order is None:
        raise RuntimeError("The created order could not be loaded.")
    return _order_response(created_order)


@router.get("/mine", response_model=list[OrderResponse])
def list_my_orders(
    profile: Profile = Depends(get_customer_profile),
    db: Session = Depends(get_db),
) -> list[OrderResponse]:
    orders = db.scalars(
        select(Order)
        .options(
            selectinload(Order.restaurant),
            selectinload(Order.items),
            selectinload(Order.refunds),
        )
        .where(Order.customer_id == profile.id)
        .order_by(Order.created_at.desc(), Order.id)
    ).all()
    return [_order_response(order) for order in orders]


@router.get("/{order_id}", response_model=OrderResponse)
def get_my_order(
    order_id: UUID,
    profile: Profile = Depends(get_customer_profile),
    db: Session = Depends(get_db),
) -> OrderResponse:
    order = _load_order(db, order_id, profile.id)
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        )
    return _order_response(order)
