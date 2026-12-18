from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.api.order_filters import paid_restaurant_order_clause
from app.auth.dependencies import (
    get_approved_restaurant_member,
    get_current_profile,
)
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models import (
    MenuItem,
    Order,
    OrderStatus,
    Profile,
    Restaurant,
    RestaurantMember,
    RestaurantStatus,
)
from app.services.notifications import broadcast_public_menu_event
from app.services.restaurant_schedule import (
    DEFAULT_CAMPUS_TIMEZONE,
    evaluate_restaurant_schedule,
    normalize_closed_days,
    parse_schedule_time,
    validate_timezone_name,
)

router = APIRouter(prefix="/restaurants", tags=["restaurants"])


class RestaurantMembershipResponse(BaseModel):
    id: UUID
    name: str
    vendor_type: str = "restaurant"
    status: str
    role: str


class RestaurantDashboardSummary(BaseModel):
    id: UUID
    name: str
    slug: str
    vendor_type: str = "restaurant"
    status: str
    role: str
    pending_acceptance_count: int = 0
    accepted_count: int = 0
    preparing_count: int = 0
    ready_for_pickup_count: int = 0
    completed_count: int = 0
    total_menu_items: int = 0
    available_menu_items: int = 0


class RestaurantProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    vendor_type: str
    description: Optional[str]
    address: Optional[str]
    phone: Optional[str]
    logo_url: Optional[str]
    status: str
    is_closed: bool = False
    opening_time: Optional[str] = None
    closing_time: Optional[str] = None
    closed_days: list[str] = Field(default_factory=list)
    timezone: str = DEFAULT_CAMPUS_TIMEZONE
    is_open_now: bool = True
    next_open_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class RestaurantProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=32)
    is_closed: Optional[bool] = None
    opening_time: Optional[str] = Field(default=None, max_length=16)
    closing_time: Optional[str] = Field(default=None, max_length=16)
    closed_days: Optional[list[str]] = Field(default=None, max_length=7)
    timezone: Optional[str] = Field(default=None, min_length=1, max_length=64)

    @field_validator("opening_time", "closing_time")
    @classmethod
    def _validate_schedule_time_format(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        parsed = parse_schedule_time(value)
        return parsed.strftime("%H:%M") if parsed is not None else None

    @field_validator("closed_days")
    @classmethod
    def _validate_closed_days(cls, value: Optional[list[str]]) -> Optional[list[str]]:
        if value is None:
            return None
        return normalize_closed_days(value)

    @field_validator("timezone")
    @classmethod
    def _validate_timezone(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return validate_timezone_name(value)


def _profile_response(restaurant: Restaurant) -> RestaurantProfileResponse:
    schedule = evaluate_restaurant_schedule(
        is_closed=restaurant.is_closed,
        opening_time=restaurant.opening_time,
        closing_time=restaurant.closing_time,
        closed_days=restaurant.closed_days,
        timezone_name=restaurant.timezone,
        now=datetime.now(timezone.utc),
    )
    return RestaurantProfileResponse(
        id=restaurant.id,
        name=restaurant.name,
        slug=restaurant.slug,
        vendor_type=restaurant.vendor_type,
        description=restaurant.description,
        address=restaurant.address,
        phone=restaurant.phone,
        logo_url=restaurant.logo_url,
        status=restaurant.status,
        is_closed=schedule.is_closed,
        opening_time=schedule.opening_time,
        closing_time=schedule.closing_time,
        closed_days=schedule.closed_days,
        timezone=schedule.timezone,
        is_open_now=schedule.is_open_now,
        next_open_at=schedule.next_open_at,
        created_at=restaurant.created_at,
        updated_at=restaurant.updated_at,
    )


@router.get("/mine", response_model=list[RestaurantMembershipResponse])
def list_my_restaurants(
    response: Response,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
) -> list[RestaurantMembershipResponse]:
    set_no_store_headers(response)
    statement = (
        select(Restaurant, RestaurantMember.role)
        .join(RestaurantMember, RestaurantMember.restaurant_id == Restaurant.id)
        .where(RestaurantMember.user_id == profile.id)
        .order_by(Restaurant.name, Restaurant.id)
    )
    return [
        RestaurantMembershipResponse(
            id=restaurant.id,
            name=restaurant.name,
            vendor_type=restaurant.vendor_type,
            status=restaurant.status,
            role=role,
        )
        for restaurant, role in db.execute(statement)
    ]


@router.get("/mine/summary", response_model=list[RestaurantDashboardSummary])
def list_my_restaurant_summaries(
    response: Response,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
) -> list[RestaurantDashboardSummary]:
    set_no_store_headers(response)
    memberships = list(
        db.execute(
            select(Restaurant, RestaurantMember.role)
            .join(RestaurantMember, RestaurantMember.restaurant_id == Restaurant.id)
            .where(RestaurantMember.user_id == profile.id)
            .order_by(Restaurant.name, Restaurant.id)
        )
    )
    if not memberships:
        return []

    approved_ids = [
        restaurant.id
        for restaurant, _role in memberships
        if restaurant.status == RestaurantStatus.APPROVED.value
    ]

    order_counts: dict[tuple[UUID, str], int] = {}
    menu_counts: dict[UUID, tuple[int, int]] = {}

    if approved_ids:
        for rest_id, order_status, count in db.execute(
            select(Order.restaurant_id, Order.order_status, func.count(Order.id))
            .where(
                Order.restaurant_id.in_(approved_ids),
                paid_restaurant_order_clause(),
            )
            .group_by(Order.restaurant_id, Order.order_status)
        ):
            order_counts[(rest_id, order_status)] = int(count)

        for rest_id, total_items, available_items in db.execute(
            select(
                MenuItem.restaurant_id,
                func.count(MenuItem.id),
                func.coalesce(
                    func.sum(case((MenuItem.is_available.is_(True), 1), else_=0)),
                    0,
                ),
            )
            .where(MenuItem.restaurant_id.in_(approved_ids))
            .group_by(MenuItem.restaurant_id)
        ):
            menu_counts[rest_id] = (int(total_items), int(available_items))

    summaries: list[RestaurantDashboardSummary] = []
    for restaurant, role in memberships:
        total_items, available_items = menu_counts.get(restaurant.id, (0, 0))
        summaries.append(
            RestaurantDashboardSummary(
                id=restaurant.id,
                name=restaurant.name,
                slug=restaurant.slug,
                vendor_type=restaurant.vendor_type,
                status=restaurant.status,
                role=role,
                pending_acceptance_count=order_counts.get(
                    (restaurant.id, OrderStatus.PENDING_ACCEPTANCE.value), 0
                ),
                accepted_count=order_counts.get(
                    (restaurant.id, OrderStatus.ACCEPTED.value), 0
                ),
                preparing_count=order_counts.get(
                    (restaurant.id, OrderStatus.PREPARING.value), 0
                ),
                ready_for_pickup_count=order_counts.get(
                    (restaurant.id, OrderStatus.READY_FOR_PICKUP.value), 0
                ),
                completed_count=order_counts.get(
                    (restaurant.id, OrderStatus.COMPLETED.value), 0
                ),
                total_menu_items=total_items,
                available_menu_items=available_items,
            )
        )
    return summaries


@router.get(
    "/{restaurant_id}",
    response_model=RestaurantProfileResponse,
)
def read_restaurant_profile(
    restaurant_id: UUID,
    response: Response,
    _membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> RestaurantProfileResponse:
    set_no_store_headers(response)
    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Restaurant not found.",
        )
    return _profile_response(restaurant)


@router.patch(
    "/{restaurant_id}",
    response_model=RestaurantProfileResponse,
)
def update_restaurant_profile(
    restaurant_id: UUID,
    changes: RestaurantProfileUpdate,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RestaurantProfileResponse:
    fields = changes.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="At least one permitted profile field is required.",
        )
    if membership.role == "staff":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Restaurant staff cannot edit the profile.",
        )
    if "name" in fields and fields["name"] is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Restaurant name cannot be empty.",
        )
    if "name" in fields and membership.role != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the restaurant owner can change its name.",
        )
    for non_nullable_schedule_field in ("is_closed", "closed_days", "timezone"):
        if non_nullable_schedule_field in fields and fields[non_nullable_schedule_field] is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"{non_nullable_schedule_field} cannot be null.",
            )

    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Restaurant not found.",
        )

    next_opening = (
        parse_schedule_time(fields["opening_time"])
        if "opening_time" in fields
        else restaurant.opening_time
    )
    next_closing = (
        parse_schedule_time(fields["closing_time"])
        if "closing_time" in fields
        else restaurant.closing_time
    )
    if (next_opening is None) != (next_closing is None):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Both opening_time and closing_time must be set together, or both cleared.",
        )
    if next_opening is not None and next_opening == next_closing:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Opening time and closing time must be different.",
        )

    for field, value in fields.items():
        if field == "opening_time":
            restaurant.opening_time = next_opening
        elif field == "closing_time":
            restaurant.closing_time = next_closing
        else:
            setattr(restaurant, field, value)

    try:
        db.commit()
        db.refresh(restaurant)
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The restaurant profile conflicts with an existing record.",
        ) from error
    except SQLAlchemyError:
        db.rollback()
        raise
    response_payload = _profile_response(restaurant)
    if restaurant.status == RestaurantStatus.APPROVED.value and any(
        key in fields
        for key in ("is_closed", "opening_time", "closing_time", "closed_days", "timezone")
    ):
        broadcast_public_menu_event(
            settings,
            restaurant_slug=restaurant.slug,
            event_name="menu.updated",
            is_open_now=response_payload.is_open_now,
            next_open_at=response_payload.next_open_at,
        )
    return response_payload
