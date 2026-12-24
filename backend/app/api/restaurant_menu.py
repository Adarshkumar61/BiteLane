import logging
from decimal import Decimal
from typing import Iterator, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, TypeAdapter, field_validator
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.auth.dependencies import (
    get_approved_restaurant_member,
    get_approved_restaurant_owner_or_manager,
)
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models import (
    MenuCategory,
    MenuItem,
    MenuSeedTombstone,
    Restaurant,
    RestaurantMember,
    RestaurantStatus,
)
from app.services.default_menu_images import (
    is_default_menu_image,
    match_default_menu_image,
)
from app.services.vendor_catalog import get_seeded_default_image
from app.services.menu_images import (
    MENU_IMAGES_BUCKET,
    HttpSupabaseMenuImageStorageClient,
    MenuImageStorageClient,
    build_menu_image_object_path,
    build_public_menu_image_url,
    extract_managed_menu_image_path,
    is_valid_managed_object_path_for_restaurant,
    validate_uploaded_menu_image,
)
from app.services.notifications import broadcast_public_menu_event

logger = logging.getLogger("bitelane.restaurant_menu")
_HTTP_URL_ADAPTER = TypeAdapter(AnyHttpUrl)

router = APIRouter(prefix="/restaurants/{restaurant_id}/menu", tags=["restaurant-menu"])


def _validate_menu_item_image_url(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    cleaned = value.strip()
    if not cleaned:
        return None
    if is_default_menu_image(cleaned):
        return cleaned
    validated = _HTTP_URL_ADAPTER.validate_python(cleaned)
    return str(validated)


def get_menu_image_storage_client(
    settings: Settings = Depends(get_settings),
) -> Iterator[MenuImageStorageClient]:
    if not settings.supabase_url or not settings.supabase_service_role_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Image storage service is not configured.",
        )
    client = HttpSupabaseMenuImageStorageClient(
        supabase_url=settings.supabase_url,
        service_role_key=settings.supabase_service_role_key,
    )
    try:
        yield client
    finally:
        client.close()


def _cleanup_orphaned_menu_image(
    db: Session,
    *,
    image_url: Optional[str],
    restaurant_id: UUID,
    settings: Settings,
    storage: MenuImageStorageClient,
) -> None:
    object_path = extract_managed_menu_image_path(image_url, restaurant_id, settings)
    if object_path is None:
        return
    still_referenced = db.scalar(
        select(MenuItem.id)
        .where(
            MenuItem.restaurant_id == restaurant_id,
            MenuItem.image_url == image_url,
        )
        .limit(1)
    )
    if still_referenced is not None:
        return
    try:
        storage.delete_object(bucket=MENU_IMAGES_BUCKET, object_path=object_path)
    except Exception as error:
        logger.warning(
            "Best-effort cleanup of replaced/deleted menu image failed",
            extra={
                "restaurant_id": str(restaurant_id),
                "object_path": object_path,
                "error_type": type(error).__name__,
            },
        )


def _emit_menu_update(
    db: Session,
    *,
    restaurant_id: UUID,
    settings: Settings,
    event_name: str,
    item_id: Optional[UUID] = None,
    is_available: Optional[bool] = None,
) -> None:
    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None or restaurant.status != RestaurantStatus.APPROVED.value:
        return
    broadcast_public_menu_event(
        settings,
        restaurant_slug=restaurant.slug,
        event_name=event_name,
        item_id=item_id,
        is_available=is_available,
    )


def _best_effort_storage_client(settings: Settings) -> Optional[HttpSupabaseMenuImageStorageClient]:
    if not settings.supabase_url or not settings.supabase_service_role_key:
        return None
    return HttpSupabaseMenuImageStorageClient(
        supabase_url=settings.supabase_url,
        service_role_key=settings.supabase_service_role_key,
    )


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
    image_url: Optional[str] = Field(default=None, max_length=2048)
    category_id: Optional[UUID] = None

    @field_validator("image_url")
    @classmethod
    def _validate_image_url(cls, value: Optional[str]) -> Optional[str]:
        return _validate_menu_item_image_url(value)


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
    image_url: Optional[str] = Field(default=None, max_length=2048)
    category_id: Optional[UUID] = None
    is_available: Optional[bool] = None

    @field_validator("image_url")
    @classmethod
    def _validate_image_url(cls, value: Optional[str]) -> Optional[str]:
        return _validate_menu_item_image_url(value)


class MenuItemImageUploadResponse(BaseModel):
    image_url: str
    object_path: str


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
    settings: Settings = Depends(get_settings),
) -> MenuCategory:
    values = changes.model_dump(exclude_unset=True)
    _reject_null_patch_values(values, {"name", "display_order", "is_active"})
    category = _get_category(db, restaurant_id, category_id)
    for field, value in values.items():
        setattr(category, field, value)
    _commit_write(db, "The category could not be updated.")
    db.refresh(category)
    _emit_menu_update(
        db,
        restaurant_id=restaurant_id,
        settings=settings,
        event_name="menu.updated",
    )
    return category


def _record_seed_tombstone(
    db: Session,
    *,
    restaurant_id: UUID,
    entity_type: str,
    seed_key: Optional[str],
) -> None:
    if not seed_key:
        return
    if db.bind is not None and db.bind.dialect.name == "postgresql":
        db.execute(
            pg_insert(MenuSeedTombstone)
            .values(
                restaurant_id=restaurant_id,
                entity_type=entity_type,
                seed_key=seed_key,
            )
            .on_conflict_do_nothing(
                index_elements=["restaurant_id", "entity_type", "seed_key"]
            )
        )
        return
    existing = db.scalar(
        select(MenuSeedTombstone.id).where(
            MenuSeedTombstone.restaurant_id == restaurant_id,
            MenuSeedTombstone.entity_type == entity_type,
            MenuSeedTombstone.seed_key == seed_key,
        )
    )
    if existing is None:
        db.add(
            MenuSeedTombstone(
                restaurant_id=restaurant_id,
                entity_type=entity_type,
                seed_key=seed_key,
            )
        )


@router.delete("/categories/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_category(
    restaurant_id: UUID,
    category_id: UUID,
    reassign_to_category_id: Optional[UUID] = Query(default=None),
    uncategorize_items: bool = Query(default=False),
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> None:
    if reassign_to_category_id is not None and uncategorize_items:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Choose either a target category or uncategorize_items, not both.",
        )
    if reassign_to_category_id is not None and reassign_to_category_id == category_id:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Cannot reassign items to the category being deleted.",
        )

    category = _get_category(db, restaurant_id, category_id)
    if reassign_to_category_id is not None:
        _get_category(db, restaurant_id, reassign_to_category_id)
        db.execute(
            update(MenuItem)
            .where(
                MenuItem.restaurant_id == restaurant_id,
                MenuItem.category_id == category_id,
            )
            .values(category_id=reassign_to_category_id)
            .execution_options(synchronize_session=False)
        )
    elif uncategorize_items:
        db.execute(
            update(MenuItem)
            .where(
                MenuItem.restaurant_id == restaurant_id,
                MenuItem.category_id == category_id,
            )
            .values(category_id=None)
            .execution_options(synchronize_session=False)
        )
    else:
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
        _record_seed_tombstone(
            db,
            restaurant_id=restaurant_id,
            entity_type="category",
            seed_key=category.seed_key,
        )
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

    _emit_menu_update(
        db,
        restaurant_id=restaurant_id,
        settings=settings,
        event_name="menu.updated",
    )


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
    "/images",
    response_model=MenuItemImageUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_menu_item_image(
    restaurant_id: UUID,
    request: Request,
    response: Response,
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    settings: Settings = Depends(get_settings),
    storage: MenuImageStorageClient = Depends(get_menu_image_storage_client),
) -> MenuItemImageUploadResponse:
    set_no_store_headers(response)
    content = await request.body()
    validated = validate_uploaded_menu_image(
        content=content,
        declared_content_type=request.headers.get("content-type"),
    )
    object_path = build_menu_image_object_path(restaurant_id, validated.extension)
    storage.upload_object(
        bucket=MENU_IMAGES_BUCKET,
        object_path=object_path,
        content=validated.content,
        content_type=validated.content_type,
    )
    return MenuItemImageUploadResponse(
        image_url=build_public_menu_image_url(settings, object_path),
        object_path=object_path,
    )


@router.delete(
    "/images",
    status_code=status.HTTP_204_NO_CONTENT,
)
def delete_unused_menu_item_image(
    restaurant_id: UUID,
    object_path: str = Query(min_length=1, max_length=512),
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
    storage: MenuImageStorageClient = Depends(get_menu_image_storage_client),
) -> None:
    if not is_valid_managed_object_path_for_restaurant(object_path, restaurant_id):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid menu image object path.",
        )
    image_url = build_public_menu_image_url(settings, object_path)
    in_use = db.scalar(
        select(MenuItem.id)
        .where(
            MenuItem.restaurant_id == restaurant_id,
            MenuItem.image_url == image_url,
        )
        .limit(1)
    )
    if in_use is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cannot delete an image currently referenced by a menu item.",
        )
    storage.delete_object(bucket=MENU_IMAGES_BUCKET, object_path=object_path)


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
    settings: Settings = Depends(get_settings),
) -> MenuItem:
    category = (
        _get_category(db, restaurant_id, item.category_id)
        if item.category_id is not None
        else None
    )
    restaurant = db.get(Restaurant, restaurant_id)
    resolved_image_url = item.image_url or match_default_menu_image(
        item.name,
        category_name=category.name if category is not None else None,
        vendor_type=restaurant.vendor_type if restaurant is not None else None,
    )
    record = MenuItem(
        restaurant_id=restaurant_id,
        category_id=item.category_id,
        name=item.name,
        description=item.description,
        price=item.price,
        image_url=resolved_image_url,
    )
    db.add(record)
    _commit_write(db, "The menu item could not be saved.")
    db.refresh(record)
    _emit_menu_update(
        db,
        restaurant_id=restaurant_id,
        settings=settings,
        event_name="menu.updated",
        item_id=record.id,
        is_available=record.is_available,
    )
    return record


@router.patch("/items/{item_id}", response_model=MenuItemResponse)
def update_menu_item(
    restaurant_id: UUID,
    item_id: UUID,
    changes: MenuItemUpdate,
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> MenuItem:
    values = changes.model_dump(exclude_unset=True)
    _reject_null_patch_values(values, {"name", "price", "is_available"})
    category: Optional[MenuCategory] = None
    if "category_id" in values and values["category_id"] is not None:
        category = _get_category(db, restaurant_id, values["category_id"])
    item = _get_menu_item(db, restaurant_id, item_id)
    previous_image_url = item.image_url

    for field, value in values.items():
        if field == "image_url":
            continue
        setattr(item, field, value)

    if "image_url" in values:
        new_image = values["image_url"]
        if new_image is None:
            if category is None and item.category_id is not None:
                category = db.scalar(
                    select(MenuCategory).where(
                        MenuCategory.id == item.category_id,
                        MenuCategory.restaurant_id == restaurant_id,
                    )
                )
            restaurant = db.get(Restaurant, restaurant_id)
            item.image_url = get_seeded_default_image(item.seed_key) or match_default_menu_image(
                item.name,
                category_name=category.name if category is not None else None,
                vendor_type=restaurant.vendor_type if restaurant is not None else None,
            )
        else:
            item.image_url = new_image

    _commit_write(db, "The menu item could not be updated.")
    db.refresh(item)
    if previous_image_url and previous_image_url != item.image_url:
        storage = _best_effort_storage_client(settings)
        if storage is not None:
            try:
                _cleanup_orphaned_menu_image(
                    db,
                    image_url=previous_image_url,
                    restaurant_id=restaurant_id,
                    settings=settings,
                    storage=storage,
                )
            finally:
                storage.close()
    _emit_menu_update(
        db,
        restaurant_id=restaurant_id,
        settings=settings,
        event_name="menu.updated",
        item_id=item.id,
        is_available=item.is_available,
    )
    return item


@router.delete("/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_menu_item(
    restaurant_id: UUID,
    item_id: UUID,
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> None:
    item = _get_menu_item(db, restaurant_id, item_id)
    previous_image_url = item.image_url
    deleted_item_id = item.id
    _record_seed_tombstone(
        db,
        restaurant_id=restaurant_id,
        entity_type="item",
        seed_key=item.seed_key,
    )
    db.delete(item)
    _commit_write(db, "The menu item could not be deleted.")
    if previous_image_url:
        storage = _best_effort_storage_client(settings)
        if storage is not None:
            try:
                _cleanup_orphaned_menu_image(
                    db,
                    image_url=previous_image_url,
                    restaurant_id=restaurant_id,
                    settings=settings,
                    storage=storage,
                )
            finally:
                storage.close()
    _emit_menu_update(
        db,
        restaurant_id=restaurant_id,
        settings=settings,
        event_name="menu.updated",
        item_id=deleted_item_id,
        is_available=False,
    )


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
    settings: Settings = Depends(get_settings),
) -> MenuItem:
    item = _get_menu_item(db, restaurant_id, item_id)
    item.is_available = changes.is_available
    _commit_write(db, "Menu item availability could not be updated.")
    db.refresh(item)
    _emit_menu_update(
        db,
        restaurant_id=restaurant_id,
        settings=settings,
        event_name="menu.availability_updated",
        item_id=item.id,
        is_available=item.is_available,
    )
    return item
