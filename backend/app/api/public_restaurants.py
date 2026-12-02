from decimal import Decimal
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models import MenuCategory, MenuItem, Restaurant, RestaurantStatus

router = APIRouter(prefix="/public/restaurants", tags=["public-restaurants"])


class PublicRestaurantSummary(BaseModel):
    name: str
    slug: str
    description: Optional[str]
    address: Optional[str]
    logo_url: Optional[str]


class PublicMenuItem(BaseModel):
    id: UUID
    name: str
    description: Optional[str]
    price: Decimal
    image_url: Optional[str]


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
    db: Session = Depends(get_db),
) -> list[PublicRestaurantSummary]:
    statement = (
        select(
            Restaurant.name,
            Restaurant.slug,
            Restaurant.description,
            Restaurant.address,
            Restaurant.logo_url,
        )
        .where(Restaurant.status == RestaurantStatus.APPROVED.value)
        .order_by(
            func.lower(Restaurant.name),
            Restaurant.name,
            Restaurant.slug,
        )
    )
    return [
        PublicRestaurantSummary(
            name=name,
            slug=slug,
            description=description,
            address=address,
            logo_url=logo_url,
        )
        for name, slug, description, address, logo_url in db.execute(statement)
    ]


@router.get("/{slug}", response_model=PublicRestaurantDetail)
def read_public_restaurant(
    slug: str,
    db: Session = Depends(get_db),
) -> PublicRestaurantDetail:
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
    items = list(
        db.scalars(
            select(MenuItem)
            .where(
                MenuItem.restaurant_id == restaurant.id,
                MenuItem.is_available.is_(True),
            )
            .order_by(MenuItem.name, MenuItem.id)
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
            description=restaurant.description,
            address=restaurant.address,
            logo_url=restaurant.logo_url,
        ),
        categories=public_categories,
        uncategorized_items=uncategorized_items,
    )
