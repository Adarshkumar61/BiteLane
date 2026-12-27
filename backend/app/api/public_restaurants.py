from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.headers import set_public_cache_headers
from app.db.session import get_db
from app.models import MenuCategory, MenuItem, Restaurant, RestaurantStatus, VendorType
from app.services.fssai import public_fssai_display
from app.services.restaurant_schedule import (
    DEFAULT_CAMPUS_TIMEZONE,
    evaluate_restaurant_schedule,
)

router = APIRouter(prefix="/public/restaurants", tags=["public-restaurants"])


class PublicRestaurantSummary(BaseModel):
    name: str
    slug: str
    vendor_type: str = "restaurant"
    description: Optional[str]
    address: Optional[str]
    logo_url: Optional[str]
    is_closed: bool = False
    opening_time: Optional[str] = None
    closing_time: Optional[str] = None
    closed_days: list[str] = Field(default_factory=list)
    timezone: str = DEFAULT_CAMPUS_TIMEZONE
    is_open_now: bool = True
    next_open_at: Optional[datetime] = None
    fssai_number: Optional[str] = None
    fssai_public_label: Optional[str] = None


class PublicMenuItem(BaseModel):
    id: UUID
    name: str
    description: Optional[str]
    price: Decimal
    image_url: Optional[str]
    is_available: bool = True


class PublicMenuCategory(BaseModel):
    name: str
    display_order: int
    items: list[PublicMenuItem]


class PublicRestaurantDetail(BaseModel):
    restaurant: PublicRestaurantSummary
    categories: list[PublicMenuCategory]
    uncategorized_items: list[PublicMenuItem]


def _public_restaurant_summary(restaurant: Restaurant, *, now: datetime) -> PublicRestaurantSummary:
    schedule = evaluate_restaurant_schedule(
        is_closed=restaurant.is_closed,
        opening_time=restaurant.opening_time,
        closing_time=restaurant.closing_time,
        closed_days=restaurant.closed_days,
        timezone_name=restaurant.timezone,
        now=now,
    )
    fssai_number, fssai_public_label = public_fssai_display(
        fssai_mode=restaurant.fssai_mode,
        fssai_status=restaurant.fssai_status,
        fssai_number=restaurant.fssai_number,
    )
    return PublicRestaurantSummary(
        name=restaurant.name,
        slug=restaurant.slug,
        vendor_type=restaurant.vendor_type,
        description=restaurant.description,
        address=restaurant.address,
        logo_url=restaurant.logo_url,
        is_closed=schedule.is_closed,
        opening_time=schedule.opening_time,
        closing_time=schedule.closing_time,
        closed_days=schedule.closed_days,
        timezone=schedule.timezone,
        is_open_now=schedule.is_open_now,
        next_open_at=schedule.next_open_at,
        fssai_number=fssai_number,
        fssai_public_label=fssai_public_label,
    )


@router.get("", response_model=list[PublicRestaurantSummary])
def list_public_restaurants(
    response: Response,
    vendor_type: Optional[VendorType] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[PublicRestaurantSummary]:
    set_public_cache_headers(response, max_age_seconds=30, stale_while_revalidate_seconds=180)
    statement = select(Restaurant).where(
        Restaurant.status == RestaurantStatus.APPROVED.value
    )
    if vendor_type is not None:
        statement = statement.where(Restaurant.vendor_type == vendor_type.value)
    statement = (
        statement.order_by(
            func.lower(Restaurant.name),
            Restaurant.name,
            Restaurant.slug,
        )
        .offset(offset)
        .limit(limit)
    )
    now = datetime.now(timezone.utc)
    return [
        _public_restaurant_summary(restaurant, now=now)
        for restaurant in db.scalars(statement).all()
    ]


@router.get("/{slug}", response_model=PublicRestaurantDetail)
def read_public_restaurant(
    slug: str,
    response: Response,
    include_unavailable: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> PublicRestaurantDetail:
    set_public_cache_headers(response, max_age_seconds=30, stale_while_revalidate_seconds=180)
    restaurant = db.scalar(
        select(Restaurant).where(
            Restaurant.slug == slug,
            Restaurant.status == RestaurantStatus.APPROVED.value,
        )
    )
    if restaurant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Restaurant not found.",
        )

    categories = list(
        db.scalars(
            select(MenuCategory)
            .where(
                MenuCategory.restaurant_id == restaurant.id,
                MenuCategory.is_active.is_(True),
            )
            .order_by(
                MenuCategory.display_order,
                MenuCategory.name,
                MenuCategory.id,
            )
        ).all()
    )
    item_statement = select(MenuItem).where(MenuItem.restaurant_id == restaurant.id)
    if not include_unavailable:
        item_statement = item_statement.where(MenuItem.is_available.is_(True))
    items = list(
        db.scalars(
            item_statement.order_by(MenuItem.is_available.desc(), MenuItem.name, MenuItem.id)
        ).all()
    )

    items_by_category: dict[UUID, list[PublicMenuItem]] = {
        category.id: [] for category in categories
    }
    uncategorized_items: list[PublicMenuItem] = []
    for item in items:
        public_item = PublicMenuItem(
            id=item.id,
            name=item.name,
            description=item.description,
            price=item.price,
            image_url=item.image_url,
            is_available=item.is_available,
        )
        if item.category_id is None:
            uncategorized_items.append(public_item)
        elif item.category_id in items_by_category:
            items_by_category[item.category_id].append(public_item)

    public_categories = [
        PublicMenuCategory(
            name=category.name,
            display_order=category.display_order,
            items=items_by_category[category.id],
        )
        for category in categories
    ]
    now = datetime.now(timezone.utc)
    return PublicRestaurantDetail(
        restaurant=_public_restaurant_summary(restaurant, now=now),
        categories=public_categories,
        uncategorized_items=uncategorized_items,
    )
