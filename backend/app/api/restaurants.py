import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import case, func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.api.order_filters import paid_restaurant_order_clause, verified_successful_payment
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
    PaymentStatus,
    Profile,
    Refund,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
)
from app.services.fssai import FssaiMode, FssaiStatus, apply_fssai_update
from app.services.notifications import broadcast_public_menu_event
from app.services.restaurant_schedule import (
    DEFAULT_CAMPUS_TIMEZONE,
    evaluate_restaurant_schedule,
    normalize_closed_days,
    parse_schedule_time,
    validate_timezone_name,
)
from app.services.vendor_documents import (
    VendorDocumentStorageClient,
    build_vendor_document_object_path,
    build_vendor_document_storage_client,
    validate_uploaded_vendor_document,
)

router = APIRouter(prefix="/restaurants", tags=["restaurants"])
_FSSAI_PATTERN = re.compile(r"^[0-9]{14}$")


def _get_document_storage_client(
    settings: Settings = Depends(get_settings),
) -> VendorDocumentStorageClient:
    return build_vendor_document_storage_client(settings)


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
    today_net_income: Optional[Decimal] = None
    lifetime_net_income: Optional[Decimal] = None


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
    fssai_mode: Optional[str] = None
    fssai_status: str = FssaiStatus.NOT_STARTED.value
    fssai_number: Optional[str] = None
    fssai_holder_name: Optional[str] = None
    fssai_doc_path: Optional[str] = None
    fssai_verified_at: Optional[datetime] = None
    created_at: datetime
    updated_at: datetime


class ApprovedVendorFssaiSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    fssai_mode: FssaiMode
    fssai_number: Optional[str] = Field(default=None, max_length=32)
    fssai_holder_name: Optional[str] = Field(default=None, max_length=200)

    @field_validator("fssai_number")
    @classmethod
    def _validate_fssai(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value:
            return None
        normalized = value.replace(" ", "")
        if not _FSSAI_PATTERN.match(normalized):
            raise ValueError("Enter a valid 14-digit FSSAI license number.")
        return normalized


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
        fssai_mode=restaurant.fssai_mode,
        fssai_status=restaurant.fssai_status,
        fssai_number=restaurant.fssai_number,
        fssai_holder_name=restaurant.fssai_holder_name,
        fssai_doc_path=restaurant.fssai_doc_path,
        fssai_verified_at=restaurant.fssai_verified_at,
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
    financial_approved_ids = {
        restaurant.id
        for restaurant, role in memberships
        if restaurant.status == RestaurantStatus.APPROVED.value
        and role in {RestaurantMemberRole.OWNER.value, RestaurantMemberRole.MANAGER.value}
    }

    order_counts: dict[tuple[UUID, str], int] = {}
    menu_counts: dict[UUID, tuple[int, int]] = {}
    income_totals: dict[UUID, tuple[Decimal, Decimal]] = {}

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

        if financial_approved_ids:
            ist_now = datetime.now(ZoneInfo(DEFAULT_CAMPUS_TIMEZONE))
            today_start_utc = ist_now.replace(
                hour=0, minute=0, second=0, microsecond=0
            ).astimezone(timezone.utc)
            if db.bind is not None and db.bind.dialect.name == "sqlite":
                today_start_utc = today_start_utc.replace(tzinfo=None)
            refund_exists = select(Refund.id).where(Refund.order_id == Order.id).exists()
            for rest_id, today_total, lifetime_total in db.execute(
                select(
                    Order.restaurant_id,
                    func.coalesce(
                        func.sum(
                            case(
                                (
                                    func.coalesce(Order.paid_at, Order.created_at)
                                    >= today_start_utc,
                                    Order.restaurant_amount,
                                ),
                                else_=0,
                            )
                        ),
                        0,
                    ),
                    func.coalesce(func.sum(Order.restaurant_amount), 0),
                )
                .where(
                    Order.restaurant_id.in_(financial_approved_ids),
                    Order.payment_status == PaymentStatus.SUCCESS.value,
                    verified_successful_payment,
                    Order.order_status.notin_(
                        (
                            OrderStatus.CANCELLED.value,
                            OrderStatus.REJECTED.value,
                            OrderStatus.EXPIRED.value,
                        )
                    ),
                    ~refund_exists,
                )
                .group_by(Order.restaurant_id)
            ):
                income_totals[rest_id] = (
                    Decimal(str(today_total or "0.00")),
                    Decimal(str(lifetime_total or "0.00")),
                )

    summaries: list[RestaurantDashboardSummary] = []
    for restaurant, role in memberships:
        total_items, available_items = menu_counts.get(restaurant.id, (0, 0))
        can_view_financials = role in {
            RestaurantMemberRole.OWNER.value,
            RestaurantMemberRole.MANAGER.value,
        }
        today_income, lifetime_income = income_totals.get(
            restaurant.id, (Decimal("0.00"), Decimal("0.00"))
        )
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
                today_net_income=today_income if can_view_financials else None,
                lifetime_net_income=lifetime_income if can_view_financials else None,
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


@router.post(
    "/{restaurant_id}/fssai/document",
    response_model=RestaurantProfileResponse,
)
async def upload_approved_vendor_fssai_document(
    restaurant_id: UUID,
    request: Request,
    response: Response,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    settings: Settings = Depends(get_settings),
    storage_client: VendorDocumentStorageClient = Depends(_get_document_storage_client),
    db: Session = Depends(get_db),
) -> RestaurantProfileResponse:
    set_no_store_headers(response)
    if membership.role != RestaurantMemberRole.OWNER.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the restaurant owner can upload FSSAI documents.",
        )
    restaurant = db.scalar(
        select(Restaurant).where(Restaurant.id == restaurant_id).with_for_update()
    )
    if restaurant is None or restaurant.status != RestaurantStatus.APPROVED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only approved vendors can upload FSSAI documents here.",
        )

    raw_bytes = await request.body()
    validated = validate_uploaded_vendor_document(raw_bytes)
    object_path = build_vendor_document_object_path(restaurant.id, validated.extension)
    storage_client.upload_object(
        bucket=settings.vendor_documents_bucket,
        object_path=object_path,
        content=validated.content,
        content_type=validated.content_type,
    )
    old_path = restaurant.fssai_doc_path
    restaurant.fssai_doc_path = object_path
    if restaurant.fssai_mode in {
        FssaiMode.FSSAI_NUMBER.value,
        FssaiMode.STREET_VENDING_CERT.value,
    }:
        apply_fssai_update(restaurant, force_reset=True)

    db.commit()
    db.refresh(restaurant)
    if old_path and old_path != object_path:
        storage_client.delete_object(
            bucket=settings.vendor_documents_bucket,
            object_path=old_path,
        )
    return _profile_response(restaurant)


@router.post(
    "/{restaurant_id}/fssai",
    response_model=RestaurantProfileResponse,
)
def submit_approved_vendor_fssai(
    restaurant_id: UUID,
    payload: ApprovedVendorFssaiSubmit,
    response: Response,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> RestaurantProfileResponse:
    set_no_store_headers(response)
    if membership.role != RestaurantMemberRole.OWNER.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the restaurant owner can submit FSSAI verification details.",
        )
    restaurant = db.scalar(
        select(Restaurant).where(Restaurant.id == restaurant_id).with_for_update()
    )
    if restaurant is None or restaurant.status != RestaurantStatus.APPROVED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Only approved vendors can submit FSSAI verification details here.",
        )

    apply_fssai_update(
        restaurant,
        fssai_mode=payload.fssai_mode.value,
        fssai_number=payload.fssai_number,
        fssai_holder_name=payload.fssai_holder_name,
        force_reset=True,
    )
    db.commit()
    db.refresh(restaurant)
    return _profile_response(restaurant)
