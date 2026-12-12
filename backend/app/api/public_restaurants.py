from decimal import Decimal
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.headers import set_public_cache_headers
from app.db.session import get_db
from app.models import MenuCategory, MenuItem, Restaurant, RestaurantStatus, VendorType

router = APIRouter(prefix="/public/restaurants", tags=["public-restaurants"])


class PublicRestaurantSummary(BaseModel):
    name: str
    slug: str
    vendor_type: str = "restaurant"
    description: Optional[str]
    address: Optional[str]
    logo_url: Optional[str]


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


@router.get("", response_model=list[PublicRestaurantSummary])
def list_public_restaurants(
    response: Response,
    vendor_type: Optional[VendorType] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
) -> list[PublicRestaurantSummary]:
    set_public_cache_headers(response, max_age_seconds=30, stale_while_revalidate_seconds=180)
    statement = select(
        Restaurant.name,
        Restaurant.slug,
        Restaurant.vendor_type,
        Restaurant.description,
        Restaurant.address,
        Restaurant.logo_url,
    ).where(Restaurant.status == RestaurantStatus.APPROVED.value)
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
    return [
        PublicRestaurantSummary(
            name=name,
            slug=slug,
            vendor_type=row_vendor_type,
            description=description,
            address=address,
            logo_url=logo_url,
        )
        for name, slug, row_vendor_type, description, address, logo_url in db.execute(statement)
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
    return PublicRestaurantDetail(
        restaurant=PublicRestaurantSummary(
            name=restaurant.name,
            slug=restaurant.slug,
            vendor_type=restaurant.vendor_type,
            description=restaurant.description,
            address=restaurant.address,
            logo_url=restaurant.logo_url,
        ),
        categories=public_categories,
        uncategorized_items=uncategorized_items,
    )
