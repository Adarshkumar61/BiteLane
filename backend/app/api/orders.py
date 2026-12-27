import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
from uuid import UUID, uuid4

from fastapi import (
    APIRouter,
    Depends,
    Header,
    HTTPException,
    Query,
    Request,
    Response,
    status,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.auth.dependencies import get_customer_profile
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.services.commission import (
    calculate_order_commission_paise,
    decimal_to_paise,
    get_commission_bps_for_restaurant,
    paise_to_decimal,
)
from app.services.fssai import FssaiStatus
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
from app.models.business import OrderItem as _OrderItemModel
from app.services.order_deadlines import acceptance_deadline
from app.services.pickup_verification import (
    PickupCodeCryptoError,
    as_utc,
    decrypt_pickup_code,
    order_requires_pickup_otp,
)
from app.services.restaurant_schedule import evaluate_restaurant_schedule
from app.services.rate_limit import (
    client_ip_from_request,
    pickup_code_read_rate_limiter,
)

router = APIRouter(prefix="/orders", tags=["orders"])

_MONEY_QUANTUM = Decimal("0.01")
_IDEMPOTENCY_CONFLICT = (
    "Idempotency-Key was already used with a different order request."
)
_MENU_UNAVAILABLE = (
    "One or more items are unavailable for this restaurant. Review your cart."
)
CAMPUS_FIXED_PICKUP_LOCATION = "Main Gate"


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
    def validate_order_create(self) -> "OrderCreate":
        item_ids = [item.menu_item_id for item in self.items]
        if len(item_ids) != len(set(item_ids)):
            raise ValueError("Each menu item may appear once; combine its quantity.")
        # Always enforce the fixed Campus pickup point on the server rather than
        # trusting any alternative client-supplied campus spot.
        if self.order_location_type == OrderLocationType.CAMPUS:
            self.customer_location = CAMPUS_FIXED_PICKUP_LOCATION
        return self


class OrderItemSnapshotResponse(BaseModel):
    menu_item_id: Optional[UUID]
    item_name: str
    image_url: Optional[str] = None
    unit_price: Decimal
    quantity: int
    line_total: Decimal


class OrderRestaurantResponse(BaseModel):
    name: str
    slug: str
    vendor_type: str = "restaurant"
    logo_url: Optional[str] = None


class OrderRefundResponse(BaseModel):
    status: str
    source: Optional[str] = None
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
    commission_bps: int = 500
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
    paid_at: Optional[datetime] = None
    acceptance_deadline_at: Optional[datetime] = None
    cancellation_reason: Optional[str] = None
    items: list[OrderItemSnapshotResponse]
    refund: Optional[OrderRefundResponse]
    pickup_code: Optional[str] = None
    pickup_code_expires_at: Optional[datetime] = None
    pickup_code_redeemed_at: Optional[datetime] = None
    pickup_code_disabled: bool = False
    pickup_code_reissued_at: Optional[datetime] = None
    pickup_otp_required: bool = True


class CustomerPickupCodeResponse(BaseModel):
    order_id: UUID
    order_number: str
    order_status: str
    pickup_code: Optional[str]
    expires_at: Optional[datetime]
    redeemed_at: Optional[datetime]
    disabled: bool = False
    reissued_at: Optional[datetime] = None
    pickup_otp_required: bool = True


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
            joinedload(Order.restaurant),
            selectinload(Order.items).selectinload(_OrderItemModel.menu_item),
            selectinload(Order.refunds),
            selectinload(Order.pickup_verification),
        )
        .where(Order.id == order_id, Order.customer_id == customer_id)
    )


def _set_no_store_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"


def _find_idempotent_order(
    db: Session,
    customer_id: UUID,
    idempotency_key: str,
) -> Optional[Order]:
    return db.scalar(
        select(Order)
        .options(
            joinedload(Order.restaurant),
            selectinload(Order.items).selectinload(_OrderItemModel.menu_item),
            selectinload(Order.refunds),
            selectinload(Order.pickup_verification),
        )
        .where(
            Order.customer_id == customer_id,
            Order.idempotency_key == idempotency_key,
        )
    )


def _extract_customer_pickup_details(
    order: Order,
    settings: Settings,
    now: datetime,
) -> tuple[
    Optional[str],
    Optional[datetime],
    Optional[datetime],
    bool,
    Optional[datetime],
]:
    verification = order.pickup_verification
    if verification is None:
        return None, None, None, False, None

    expires_at = as_utc(verification.expires_at)
    redeemed_at = (
        as_utc(verification.redeemed_at)
        if verification.redeemed_at is not None
        else None
    )
    is_disabled = (
        verification.disabled_at is not None
        or verification.failed_attempts >= settings.pickup_code_max_attempts
    )
    is_active = (
        order.order_status == OrderStatus.READY_FOR_PICKUP.value
        and redeemed_at is None
        and not is_disabled
        and expires_at > now
    )
    if not is_active:
        return (
            None,
            verification.expires_at,
            verification.redeemed_at,
            is_disabled,
            verification.reissued_at,
        )

    try:
        pickup_code = decrypt_pickup_code(
            order.id,
            verification.code_ciphertext,
            settings,
        )
    except PickupCodeCryptoError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Pickup verification is temporarily unavailable.",
        ) from error
    return (
        pickup_code,
        verification.expires_at,
        verification.redeemed_at,
        False,
        verification.reissued_at,
    )


def _order_response(order: Order, settings: Settings) -> OrderResponse:
    refund = next(iter(order.refunds), None)
    now = datetime.now(timezone.utc)
    (
        pickup_code,
        pickup_code_expires_at,
        pickup_code_redeemed_at,
        pickup_code_disabled,
        pickup_code_reissued_at,
    ) = _extract_customer_pickup_details(order, settings, now)
    return OrderResponse(
        id=order.id,
        order_number=order.order_number,
        restaurant=OrderRestaurantResponse(
            name=order.restaurant.name,
            slug=order.restaurant.slug,
            vendor_type=order.restaurant.vendor_type,
            logo_url=order.restaurant.logo_url,
        ),
        subtotal=order.subtotal,
        commission_bps=order.commission_bps,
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
        paid_at=order.paid_at,
        acceptance_deadline_at=acceptance_deadline(order, settings),
        cancellation_reason=order.cancellation_reason,
        items=[
            OrderItemSnapshotResponse(
                menu_item_id=item.menu_item_id,
                item_name=item.item_name,
                image_url=item.menu_item.image_url if item.menu_item is not None else None,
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
                source=refund.source,
                amount=refund.amount,
                currency=refund.currency,
                reason=refund.reason,
                created_at=refund.created_at,
                processed_at=refund.processed_at,
            )
            if refund is not None
            else None
        ),
        pickup_code=pickup_code,
        pickup_code_expires_at=pickup_code_expires_at,
        pickup_code_redeemed_at=pickup_code_redeemed_at,
        pickup_code_disabled=pickup_code_disabled,
        pickup_code_reissued_at=pickup_code_reissued_at,
        pickup_otp_required=order_requires_pickup_otp(order.total_amount),
    )


def _return_existing_order(
    existing: Order,
    request_hash: str,
    response: Response,
    settings: Settings,
) -> OrderResponse:
    if existing.idempotency_payload_hash != request_hash:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=_IDEMPOTENCY_CONFLICT,
        )
    response.status_code = status.HTTP_200_OK
    return _order_response(existing, settings)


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
    settings: Settings = Depends(get_settings),
) -> OrderResponse:
    _set_no_store_headers(response)
    customer_id = profile.id
    request_hash = _payload_hash(order_request)
    existing = _find_idempotent_order(db, customer_id, idempotency_key)
    if existing is not None:
        return _return_existing_order(existing, request_hash, response, settings)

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

    if (
        settings.require_fssai_verified_for_orders
        and restaurant.fssai_status != FssaiStatus.VERIFIED.value
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This vendor is not yet FSSAI-verified to receive orders.",
        )

    schedule_status = evaluate_restaurant_schedule(
        is_closed=restaurant.is_closed,
        opening_time=restaurant.opening_time,
        closing_time=restaurant.closing_time,
        closed_days=restaurant.closed_days,
        timezone_name=restaurant.timezone,
    )
    if not schedule_status.is_open_now:
        detail = (
            f"This vendor is currently closed. Opens at "
            f"{schedule_status.next_open_at.strftime('%d %b, %I:%M %p')} ({schedule_status.timezone})."
            if schedule_status.next_open_at is not None
            else "This vendor is currently closed and not accepting orders."
        )
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=detail,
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
    subtotal_paise = decimal_to_paise(subtotal)
    commission_bps = get_commission_bps_for_restaurant(
        restaurant.vendor_type,
        restaurant.vendor_type_verified_at,
    )
    commission_paise, restaurant_amount_paise = calculate_order_commission_paise(
        subtotal_paise,
        commission_bps,
    )
    commission_amount = paise_to_decimal(commission_paise)
    restaurant_amount = paise_to_decimal(restaurant_amount_paise)
    order = Order(
        customer_id=customer_id,
        restaurant_id=restaurant.id,
        idempotency_key=idempotency_key,
        idempotency_payload_hash=request_hash,
        order_number=f"BL-{uuid4().hex.upper()}",
        subtotal=subtotal,
        commission_bps=commission_bps,
        commission_amount=commission_amount,
        restaurant_amount=restaurant_amount,
        total_amount=subtotal,
        subtotal_paise=subtotal_paise,
        commission_paise=commission_paise,
        restaurant_amount_paise=restaurant_amount_paise,
        total_paise=subtotal_paise,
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
            return _return_existing_order(existing, request_hash, response, settings)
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
    return _order_response(created_order, settings)


@router.get("/mine", response_model=list[OrderResponse])
def list_my_orders(
    response: Response,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    profile: Profile = Depends(get_customer_profile),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[OrderResponse]:
    _set_no_store_headers(response)
    orders = db.scalars(
        select(Order)
        .options(
            joinedload(Order.restaurant),
            selectinload(Order.items).selectinload(_OrderItemModel.menu_item),
            selectinload(Order.refunds),
            selectinload(Order.pickup_verification),
        )
        .where(Order.customer_id == profile.id)
        .order_by(Order.created_at.desc(), Order.id)
        .limit(limit)
        .offset(offset)
    ).all()
    return [_order_response(order, settings) for order in orders]


@router.get("/{order_id}", response_model=OrderResponse)
def get_my_order(
    order_id: UUID,
    response: Response,
    profile: Profile = Depends(get_customer_profile),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> OrderResponse:
    _set_no_store_headers(response)
    order = _load_order(db, order_id, profile.id)
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        )
    return _order_response(order, settings)


@router.get("/{order_id}/pickup-code", response_model=CustomerPickupCodeResponse)
def get_my_order_pickup_code(
    order_id: UUID,
    request: Request,
    response: Response,
    profile: Profile = Depends(get_customer_profile),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> CustomerPickupCodeResponse:
    _set_no_store_headers(response)
    pickup_code_read_rate_limiter.check(
        f"pickup-code:{profile.id}:{client_ip_from_request(request)}",
        max_requests=settings.pickup_code_read_rate_limit_max,
        window_seconds=60,
        detail="Too many pickup code requests. Please wait before trying again.",
    )
    order = _load_order(db, order_id, profile.id)
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        )
    (
        pickup_code,
        expires_at,
        redeemed_at,
        disabled,
        reissued_at,
    ) = _extract_customer_pickup_details(
        order,
        settings,
        datetime.now(timezone.utc),
    )
    return CustomerPickupCodeResponse(
        order_id=order.id,
        order_number=order.order_number,
        order_status=order.order_status,
        pickup_code=pickup_code,
        expires_at=expires_at,
        redeemed_at=redeemed_at,
        disabled=disabled,
        reissued_at=reissued_at,
        pickup_otp_required=order_requires_pickup_otp(order.total_amount),
    )
