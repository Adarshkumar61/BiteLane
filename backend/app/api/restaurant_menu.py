from decimal import Decimal
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.auth.dependencies import (
    get_approved_restaurant_member,
    get_approved_restaurant_owner_or_manager,
)
from app.db.session import get_db
from app.models import MenuCategory, MenuItem, RestaurantMember

router = APIRouter(prefix="/restaurants/{restaurant_id}/menu", tags=["restaurant-menu"])


class CategoryCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    display_order: int = Field(default=0, ge=0)


class CategoryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    display_order: Optional[int] = Field(default=None, ge=0)
    is_active: Optional[bool] = None


class CategoryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    restaurant_id: UUID
    name: str
    display_order: int
    is_active: bool


class MenuItemCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    description: Optional[str] = None
    price: Decimal = Field(ge=Decimal("0"), max_digits=12, decimal_places=2)
    image_url: Optional[AnyHttpUrl] = None
    category_id: Optional[UUID] = None


class MenuItemUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = None
    price: Optional[Decimal] = Field(
        default=None,
        ge=Decimal("0"),
        max_digits=12,
        decimal_places=2,
    )
    image_url: Optional[AnyHttpUrl] = None
    category_id: Optional[UUID] = None


class AvailabilityUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_available: bool


class MenuItemResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    restaurant_id: UUID
    category_id: Optional[UUID]
    name: str
    description: Optional[str]
    price: Decimal
    image_url: Optional[str]
    is_available: bool


def _get_category(
    db: Session,
    restaurant_id: UUID,
    category_id: UUID,
) -> MenuCategory:
    category = db.scalar(
        select(MenuCategory).where(
            MenuCategory.id == category_id,
            MenuCategory.restaurant_id == restaurant_id,
        )
    )
    if category is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Category not found for this restaurant.",
        )
    return category


def _get_menu_item(
    db: Session,
    restaurant_id: UUID,
    item_id: UUID,
) -> MenuItem:
    item = db.scalar(
        select(MenuItem).where(
            MenuItem.id == item_id,
            MenuItem.restaurant_id == restaurant_id,
        )
    )
    if item is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Menu item not found for this restaurant.",
        )
    return item


def _commit_write(db: Session, conflict_detail: str) -> None:
    try:
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=conflict_detail,
        ) from error
    except SQLAlchemyError:
        db.rollback()
        raise


def _reject_null_patch_values(
    changes: dict[str, object],
    required_fields: set[str],
) -> None:
    if not changes:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="At least one editable field is required.",
        )
    if any(changes.get(field, object()) is None for field in required_fields):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Required fields cannot be null.",
        )


@router.get("/categories", response_model=list[CategoryResponse])
def list_categories(
    restaurant_id: UUID,
    response: Response,
    _membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> list[MenuCategory]:
    set_no_store_headers(response)
    statement = (
        select(MenuCategory)
        .where(MenuCategory.restaurant_id == restaurant_id)
        .order_by(MenuCategory.display_order, MenuCategory.name, MenuCategory.id)
    )
    return list(db.scalars(statement).all())


@router.post(
    "/categories",
    response_model=CategoryResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_category(
    restaurant_id: UUID,
    category: CategoryCreate,
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
) -> MenuCategory:
    record = MenuCategory(
        restaurant_id=restaurant_id,
        name=category.name,
        display_order=category.display_order,
    )
    db.add(record)
    _commit_write(db, "The category could not be saved.")
    db.refresh(record)
    return record


@router.patch("/categories/{category_id}", response_model=CategoryResponse)
def update_category(
    restaurant_id: UUID,
    category_id: UUID,
    changes: CategoryUpdate,
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
) -> MenuCategory:
    values = changes.model_dump(exclude_unset=True)
    _reject_null_patch_values(values, {"name", "display_order", "is_active"})
    category = _get_category(db, restaurant_id, category_id)
    for field, value in values.items():
        setattr(category, field, value)
    _commit_write(db, "The category could not be updated.")
    db.refresh(category)
    return category


@router.delete("/categories/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_category(
    restaurant_id: UUID,
    category_id: UUID,
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
) -> None:
    has_items = db.scalar(
        select(MenuItem.id)
        .where(
            MenuItem.restaurant_id == restaurant_id,
            MenuItem.category_id == category_id,
        )
        .limit(1)
    )
    if has_items is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The category still contains menu items. "
                "Reassign or uncategorize them first."
            ),
        )

    try:
        result = db.execute(
            delete(MenuCategory)
            .where(
                MenuCategory.id == category_id,
                MenuCategory.restaurant_id == restaurant_id,
            )
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Category not found for this restaurant.",
            )
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                "The category still contains menu items. "
                "Reassign or uncategorize them first."
            ),
        ) from error
    except SQLAlchemyError:
        db.rollback()
        raise


@router.get("/items", response_model=list[MenuItemResponse])
def list_menu_items(
    restaurant_id: UUID,
    response: Response,
    _membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> list[MenuItem]:
    set_no_store_headers(response)
    statement = (
        select(MenuItem)
        .where(MenuItem.restaurant_id == restaurant_id)
        .order_by(MenuItem.name, MenuItem.id)
    )
    return list(db.scalars(statement).all())


@router.post(
    "/items",
    response_model=MenuItemResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_menu_item(
    restaurant_id: UUID,
    item: MenuItemCreate,
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
) -> MenuItem:
    if item.category_id is not None:
        _get_category(db, restaurant_id, item.category_id)
    record = MenuItem(
        restaurant_id=restaurant_id,
        category_id=item.category_id,
        name=item.name,
        description=item.description,
        price=item.price,
        image_url=str(item.image_url) if item.image_url is not None else None,
    )
    db.add(record)
    _commit_write(db, "The menu item could not be saved.")
    db.refresh(record)
    return record


@router.patch("/items/{item_id}", response_model=MenuItemResponse)
def update_menu_item(
    restaurant_id: UUID,
    item_id: UUID,
    changes: MenuItemUpdate,
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
) -> MenuItem:
    values = changes.model_dump(exclude_unset=True)
    _reject_null_patch_values(values, {"name", "price"})
    if values.get("category_id") is not None:
        _get_category(db, restaurant_id, values["category_id"])
    item = _get_menu_item(db, restaurant_id, item_id)
    for field, value in values.items():
        if field == "image_url" and value is not None:
            value = str(value)
        setattr(item, field, value)
    _commit_write(db, "The menu item could not be updated.")
    db.refresh(item)
    return item


@router.delete("/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_menu_item(
    restaurant_id: UUID,
    item_id: UUID,
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
) -> None:
    item = _get_menu_item(db, restaurant_id, item_id)
    db.delete(item)
    _commit_write(db, "The menu item could not be deleted.")


@router.patch(
    "/items/{item_id}/availability",
    response_model=MenuItemResponse,
)
def update_menu_item_availability(
    restaurant_id: UUID,
    item_id: UUID,
    changes: AvailabilityUpdate,
    _membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> MenuItem:
    item = _get_menu_item(db, restaurant_id, item_id)
    item.is_available = changes.is_available
    _commit_write(db, "Menu item availability could not be updated.")
    db.refresh(item)
    return item
