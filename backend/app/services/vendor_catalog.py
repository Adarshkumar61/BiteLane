"""Idempotent default catalog seeding for newly approved campus vendors."""

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import MenuCategory, MenuItem, VendorType

_IMG_MAGGI = "https://commons.wikimedia.org/wiki/Special:FilePath/Maggi_Bowl.jpg?width=240"
_IMG_CHAI = "https://commons.wikimedia.org/wiki/Special:FilePath/Masala_Chai.jpg?width=240"
_IMG_COFFEE = (
    "https://commons.wikimedia.org/wiki/Special:FilePath/A_small_cup_of_coffee.JPG?width=240"
)
_IMG_COLA = (
    "https://commons.wikimedia.org/wiki/Special:FilePath/Coca-Cola_Bottle.jpeg?width=240"
)
_IMG_DIET_COKE = (
    "https://commons.wikimedia.org/wiki/Special:FilePath/Diet-Coke-Can.jpg?width=240"
)
_IMG_MILK = "https://commons.wikimedia.org/wiki/Special:FilePath/Milk_glass.jpg?width=240"
_IMG_LAYS_KURKURE = (
    "https://commons.wikimedia.org/wiki/Special:FilePath/"
    "Potato_Chips,_Lays_and_Kurkure.jpg?width=240"
)
_IMG_CHIPS = "https://commons.wikimedia.org/wiki/Special:FilePath/Potato-Chips.jpg?width=240"
_IMG_BISCUITS = (
    "https://commons.wikimedia.org/wiki/Special:FilePath/Digestive_biscuits.jpg?width=240"
)
_IMG_CHOCOLATE = (
    "https://commons.wikimedia.org/wiki/Special:FilePath/Cadbury_Dairy_Milk.jpg?width=240"
)
_IMG_DETTOL = (
    "https://commons.wikimedia.org/wiki/Special:FilePath/Dettol_products_to_review.jpg?width=240"
)
_IMG_SOAP = "https://commons.wikimedia.org/wiki/Special:FilePath/Sabonete_Dove.jpg?width=240"


@dataclass(frozen=True)
class SeedItemSpec:
    name: str
    price: Decimal
    description: Optional[str] = None
    image_url: Optional[str] = None


@dataclass(frozen=True)
class SeedCategorySpec:
    name: str
    display_order: int
    items: tuple[SeedItemSpec, ...] = ()


def _beverage_variants(
    brand: str,
    variants: tuple[tuple[str, str], ...],
    *,
    image_url: str = _IMG_COLA,
) -> tuple[SeedItemSpec, ...]:
    return tuple(
        SeedItemSpec(
            name=f"{brand} ({label})",
            price=Decimal(price),
            description=f"Chilled {brand} {label} pack.",
            image_url=image_url,
        )
        for label, price in variants
    )


_SHOP_CATALOG: tuple[SeedCategorySpec, ...] = (
    SeedCategorySpec(
        name="Beverages",
        display_order=1,
        items=(
            *_beverage_variants("Coca-Cola", (("250ml", "20.00"), ("Bottle", "40.00"))),
            *_beverage_variants("Sprite", (("250ml", "20.00"), ("Bottle", "40.00"))),
            *_beverage_variants("Thums Up", (("250ml", "20.00"), ("Bottle", "40.00"))),
            *_beverage_variants("Mountain Dew", (("250ml", "20.00"), ("Bottle", "40.00"))),
            *_beverage_variants("Fanta", (("250ml", "20.00"), ("Bottle", "40.00"))),
            SeedItemSpec(
                name="Sting Energy Drink (250ml)",
                price=Decimal("20.00"),
                description="Chilled Sting energy drink 250ml bottle.",
                image_url=_IMG_COLA,
            ),
            SeedItemSpec(
                name="Campa Energy (250ml)",
                price=Decimal("20.00"),
                description="Chilled Campa Energy drink 250ml.",
                image_url=_IMG_COLA,
            ),
            SeedItemSpec(
                name="Campa Cola (250ml)",
                price=Decimal("20.00"),
                description="Chilled Campa Cola 250ml.",
                image_url=_IMG_COLA,
            ),
            SeedItemSpec(
                name="Diet Coke Can (300ml)",
                price=Decimal("35.00"),
                description="Sugar-free Diet Coke chilled can 300ml.",
                image_url=_IMG_DIET_COKE,
            ),
            SeedItemSpec(
                name="Amul Taaza Milk (500ml)",
                price=Decimal("38.00"),
                description="Amul Taaza toned milk 500ml pouch.",
                image_url=_IMG_MILK,
            ),
            SeedItemSpec(
                name="Mother Dairy Milk (Small Pack)",
                price=Decimal("10.00"),
                description="Mother Dairy fresh milk small pack.",
                image_url=_IMG_MILK,
            ),
        ),
    ),
    SeedCategorySpec(
        name="Maggi, Chai & Hot Snacks",
        display_order=2,
        items=(
            SeedItemSpec(
                name="Hot Prepared Masala Maggi",
                price=Decimal("40.00"),
                description="Freshly cooked steaming hot masala Maggi bowl.",
                image_url=_IMG_MAGGI,
            ),
            SeedItemSpec(
                name="Masala Chai",
                price=Decimal("10.00"),
                description="Fresh brewed Indian spiced tea.",
                image_url=_IMG_CHAI,
            ),
            SeedItemSpec(
                name="Hot Coffee",
                price=Decimal("20.00"),
                description="Hot brewed campus coffee cup.",
                image_url=_IMG_COFFEE,
            ),
            SeedItemSpec(
                name="Veg Patties",
                price=Decimal("20.00"),
                description="Warm flaky baked masala veg patties.",
                image_url=_IMG_MAGGI,
            ),
        ),
    ),
    SeedCategorySpec(
        name="Chips & Namkeen",
        display_order=3,
        items=(
            SeedItemSpec(
                name="Lay's Classic Salted (Small)",
                price=Decimal("5.00"),
                description="Lay's Classic Salted ₹5 pack.",
                image_url=_IMG_CHIPS,
            ),
            SeedItemSpec(
                name="Lay's Classic Salted (Regular)",
                price=Decimal("10.00"),
                description="Lay's Classic Salted ₹10 pack.",
                image_url=_IMG_CHIPS,
            ),
            SeedItemSpec(
                name="Lay's Magic Masala (Small)",
                price=Decimal("5.00"),
                description="Lay's India's Magic Masala ₹5 pack.",
                image_url=_IMG_LAYS_KURKURE,
            ),
            SeedItemSpec(
                name="Lay's Magic Masala (Regular)",
                price=Decimal("10.00"),
                description="Lay's India's Magic Masala ₹10 pack.",
                image_url=_IMG_LAYS_KURKURE,
            ),
            SeedItemSpec(
                name="Kurkure Masala Munch (Small)",
                price=Decimal("5.00"),
                description="Kurkure Masala Munch ₹5 pack.",
                image_url=_IMG_LAYS_KURKURE,
            ),
            SeedItemSpec(
                name="Kurkure Masala Munch (Regular)",
                price=Decimal("10.00"),
                description="Kurkure Masala Munch ₹10 pack.",
                image_url=_IMG_LAYS_KURKURE,
            ),
            SeedItemSpec(
                name="Aloo Bhujia / Sev Bhujia Pack",
                price=Decimal("10.00"),
                description="Crunchy spiced bhujia ₹10 snack pouch.",
                image_url=_IMG_CHIPS,
            ),
            SeedItemSpec(
                name="Salted Peanuts (Sing Bhujia)",
                price=Decimal("10.00"),
                description="Roasted salted peanuts snack pack.",
                image_url=_IMG_CHIPS,
            ),
        ),
    ),
    SeedCategorySpec(
        name="Biscuits & Chocolates",
        display_order=4,
        items=(
            SeedItemSpec(
                name="Britannia Good Day (Small)",
                price=Decimal("5.00"),
                description="Britannia Good Day ₹5 biscuit pack.",
                image_url=_IMG_BISCUITS,
            ),
            SeedItemSpec(
                name="Britannia Good Day (Regular)",
                price=Decimal("10.00"),
                description="Britannia Good Day ₹10 biscuit pack.",
                image_url=_IMG_BISCUITS,
            ),
            SeedItemSpec(
                name="Parle Happy Happy (Small)",
                price=Decimal("5.00"),
                description="Parle Happy Happy choco-chip ₹5 pack.",
                image_url=_IMG_BISCUITS,
            ),
            SeedItemSpec(
                name="Parle Happy Happy (Regular)",
                price=Decimal("10.00"),
                description="Parle Happy Happy choco-chip ₹10 pack.",
                image_url=_IMG_BISCUITS,
            ),
            SeedItemSpec(
                name="Sri Sri / Digestive Biscuits",
                price=Decimal("10.00"),
                description="Whole wheat digestive biscuit pack.",
                image_url=_IMG_BISCUITS,
            ),
            SeedItemSpec(
                name="Dairy Milk (Small)",
                price=Decimal("10.00"),
                description="Cadbury Dairy Milk chocolate ₹10 bar.",
                image_url=_IMG_CHOCOLATE,
            ),
            SeedItemSpec(
                name="Dairy Milk (Regular)",
                price=Decimal("20.00"),
                description="Cadbury Dairy Milk chocolate ₹20 bar.",
                image_url=_IMG_CHOCOLATE,
            ),
            SeedItemSpec(
                name="Munch (Small)",
                price=Decimal("10.00"),
                description="Crunchy wafer chocolate ₹10 bar.",
                image_url=_IMG_CHOCOLATE,
            ),
            SeedItemSpec(
                name="Munch (Regular)",
                price=Decimal("20.00"),
                description="Crunchy wafer chocolate ₹20 bar.",
                image_url=_IMG_CHOCOLATE,
            ),
            SeedItemSpec(
                name="Perk (Small)",
                price=Decimal("10.00"),
                description="Light wafer chocolate ₹10 bar.",
                image_url=_IMG_CHOCOLATE,
            ),
            SeedItemSpec(
                name="Perk (Regular)",
                price=Decimal("20.00"),
                description="Light wafer chocolate ₹20 bar.",
                image_url=_IMG_CHOCOLATE,
            ),
        ),
    ),
    SeedCategorySpec(
        name="Soaps & Daily Essentials",
        display_order=5,
        items=(
            SeedItemSpec(
                name="Dettol Soap (Small)",
                price=Decimal("10.00"),
                description="Dettol bathing soap bar small pack.",
                image_url=_IMG_DETTOL,
            ),
            SeedItemSpec(
                name="Lifebuoy Soap (Small)",
                price=Decimal("10.00"),
                description="Lifebuoy bathing soap bar small pack.",
                image_url=_IMG_DETTOL,
            ),
            SeedItemSpec(
                name="Pears Soap (Small)",
                price=Decimal("10.00"),
                description="Pears gentle bathing soap small pack.",
                image_url=_IMG_SOAP,
            ),
            SeedItemSpec(
                name="Dove Soap (Small)",
                price=Decimal("10.00"),
                description="Dove cream beauty bathing bar small pack.",
                image_url=_IMG_SOAP,
            ),
        ),
    ),
    SeedCategorySpec(name="Other", display_order=99, items=()),
)

_RESTAURANT_BEVERAGE_PACKS: tuple[tuple[str, str], ...] = (
    ("250ml", "20.00"),
    ("500ml", "40.00"),
    ("750ml", "50.00"),
    ("2L", "100.00"),
)

_RESTAURANT_CATALOG: tuple[SeedCategorySpec, ...] = (
    SeedCategorySpec(name="Starters", display_order=1, items=()),
    SeedCategorySpec(name="Main Course", display_order=2, items=()),
    SeedCategorySpec(name="Breads & Rice", display_order=3, items=()),
    SeedCategorySpec(name="Combos", display_order=4, items=()),
    SeedCategorySpec(
        name="Beverages",
        display_order=5,
        items=(
            *_beverage_variants("Coca-Cola", _RESTAURANT_BEVERAGE_PACKS),
            *_beverage_variants("Mountain Dew", _RESTAURANT_BEVERAGE_PACKS),
            *_beverage_variants("Sprite", _RESTAURANT_BEVERAGE_PACKS),
            *_beverage_variants("Fanta", _RESTAURANT_BEVERAGE_PACKS),
            *_beverage_variants("Thums Up", _RESTAURANT_BEVERAGE_PACKS),
            SeedItemSpec(
                name="Diet Coke Can",
                price=Decimal("35.00"),
                description="Chilled Diet Coke 300ml can.",
                image_url=_IMG_DIET_COKE,
            ),
            SeedItemSpec(
                name="Campa Energy Drink",
                price=Decimal("20.00"),
                description="Chilled Campa Energy drink.",
                image_url=_IMG_COLA,
            ),
        ),
    ),
    SeedCategorySpec(name="Other", display_order=99, items=()),
)

_STREET_FOOD_CATALOG: tuple[SeedCategorySpec, ...] = (
    SeedCategorySpec(name="Chaat & Snacks", display_order=1, items=()),
    SeedCategorySpec(name="Momos & Rolls", display_order=2, items=()),
    SeedCategorySpec(name="Fast Food", display_order=3, items=()),
    SeedCategorySpec(name="Other", display_order=99, items=()),
)

_CATALOG_BY_VENDOR_TYPE: dict[str, tuple[SeedCategorySpec, ...]] = {
    VendorType.SHOP.value: _SHOP_CATALOG,
    VendorType.RESTAURANT.value: _RESTAURANT_CATALOG,
    VendorType.STREET_FOOD.value: _STREET_FOOD_CATALOG,
}


def seed_vendor_catalog(
    db: Session,
    restaurant_id: UUID,
    vendor_type: str,
) -> tuple[int, int]:
    """Create default categories and menu items idempotently for a vendor.

    Returns (created_categories_count, created_items_count). Safe to invoke
    repeatedly: existing categories and items (matched case-insensitively by name)
    are reused without creating duplicates.
    """
    catalog = _CATALOG_BY_VENDOR_TYPE.get(vendor_type, _RESTAURANT_CATALOG)

    existing_categories = {
        cat.name.strip().lower(): cat
        for cat in db.scalars(
            select(MenuCategory).where(MenuCategory.restaurant_id == restaurant_id)
        ).all()
    }

    created_categories = 0
    category_map: dict[str, MenuCategory] = {}
    for cat_spec in catalog:
        key = cat_spec.name.strip().lower()
        existing_cat = existing_categories.get(key)
        if existing_cat is None:
            existing_cat = MenuCategory(
                restaurant_id=restaurant_id,
                name=cat_spec.name,
                display_order=cat_spec.display_order,
                is_active=True,
            )
            db.add(existing_cat)
            existing_categories[key] = existing_cat
            created_categories += 1
        category_map[cat_spec.name] = existing_cat

    if created_categories > 0:
        db.flush()

    existing_items_by_category: dict[Optional[UUID], set[str]] = {}
    for item in db.scalars(
        select(MenuItem).where(MenuItem.restaurant_id == restaurant_id)
    ).all():
        existing_items_by_category.setdefault(item.category_id, set()).add(
            item.name.strip().lower()
        )

    created_items = 0
    for cat_spec in catalog:
        category = category_map[cat_spec.name]
        existing_names = existing_items_by_category.setdefault(category.id, set())
        for item_spec in cat_spec.items:
            normalized_name = item_spec.name.strip().lower()
            if normalized_name in existing_names:
                continue
            db.add(
                MenuItem(
                    restaurant_id=restaurant_id,
                    category_id=category.id,
                    name=item_spec.name,
                    description=item_spec.description,
                    price=item_spec.price,
                    image_url=item_spec.image_url,
                    is_available=False,
                )
            )
            existing_names.add(normalized_name)
            created_items += 1

    if created_items > 0:
        db.flush()

    return created_categories, created_items
