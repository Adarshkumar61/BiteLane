"""Idempotent default catalog seeding for newly approved campus vendors."""

from dataclasses import dataclass
from decimal import Decimal
import re
from typing import Optional
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import MenuCategory, MenuItem, MenuSeedTombstone, Restaurant, VendorType
from app.services.default_menu_images import match_default_menu_image


def _slug_token(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", raw.strip().lower()).strip("_")


@dataclass(frozen=True)
class SeedItemSpec:
    name: str
    price: Decimal
    description: Optional[str] = None
    image_url: Optional[str] = None
    seed_key: Optional[str] = None


@dataclass(frozen=True)
class SeedCategorySpec:
    name: str
    display_order: int
    items: tuple[SeedItemSpec, ...] = ()
    seed_key: Optional[str] = None


def _beverage_variants(
    brand: str,
    variants: tuple[tuple[str, str], ...],
    *,
    image_url: str,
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
            # Existing 16 Beverages (preserved)
            *_beverage_variants("Coca-Cola", (("250ml", "20.00"), ("Bottle", "40.00")), image_url="/catalog/cola-bottle.webp"),
            *_beverage_variants("Sprite", (("250ml", "20.00"), ("Bottle", "40.00")), image_url="/catalog/lemon-soda.webp"),
            *_beverage_variants("Thums Up", (("250ml", "20.00"), ("Bottle", "40.00")), image_url="/catalog/cola-bottle.webp"),
            *_beverage_variants("Mountain Dew", (("250ml", "20.00"), ("Bottle", "40.00")), image_url="/catalog/lemon-soda.webp"),
            *_beverage_variants("Fanta", (("250ml", "20.00"), ("Bottle", "40.00")), image_url="/catalog/lemon-soda.webp"),
            SeedItemSpec(
                name="Sting Energy Drink (250ml)",
                price=Decimal("20.00"),
                description="Chilled Sting energy drink 250ml bottle.",
                image_url="/catalog/energy-drink.webp",
            ),
            SeedItemSpec(
                name="Campa Energy (250ml)",
                price=Decimal("20.00"),
                description="Chilled Campa Energy drink 250ml.",
                image_url="/catalog/energy-drink.webp",
            ),
            SeedItemSpec(
                name="Campa Cola (250ml)",
                price=Decimal("20.00"),
                description="Chilled Campa Cola 250ml.",
                image_url="/catalog/cola-bottle.webp",
            ),
            SeedItemSpec(
                name="Diet Coke Can (300ml)",
                price=Decimal("35.00"),
                description="Sugar-free Diet Coke chilled can 300ml.",
                image_url="/catalog/diet-coke.webp",
            ),
            SeedItemSpec(
                name="Amul Taaza Milk (500ml)",
                price=Decimal("38.00"),
                description="Amul Taaza toned milk 500ml pouch.",
                image_url="/catalog/milk-38.webp",
            ),
            SeedItemSpec(
                name="Mother Dairy Milk (Small Pack)",
                price=Decimal("10.00"),
                description="Mother Dairy fresh milk small pack.",
                image_url="/catalog/milk-10.webp",
            ),
            # Newly appended Beverages
            SeedItemSpec(
                name="Milk Packet (500ml)",
                price=Decimal("38.00"),
                description="Fresh 500ml milk packet.",
                image_url="/catalog/milk-38.webp",
            ),
            SeedItemSpec(
                name="Milk Small Pack",
                price=Decimal("10.00"),
                description="Fresh small pack milk pouch.",
                image_url="/catalog/milk-10.webp",
            ),
            SeedItemSpec(
                name="Instant Coffee Sachet",
                price=Decimal("2.00"),
                description="Single-serve instant coffee sachet.",
                image_url="/catalog/coffee-sachet-2.webp",
            ),
        ),
    ),
    SeedCategorySpec(
        name="Maggi, Chai & Hot Snacks",
        display_order=2,
        items=(
            # Existing 4 hot snacks intact; no duplicate Chai entries
            SeedItemSpec(
                name="Hot Prepared Masala Maggi",
                price=Decimal("40.00"),
                description="Freshly cooked steaming hot masala Maggi bowl.",
                image_url="/catalog/masala-maggi.webp",
            ),
            SeedItemSpec(
                name="Masala Chai",
                price=Decimal("10.00"),
                description="Fresh brewed Indian spiced tea.",
                image_url="/catalog/masala-chai.webp",
            ),
            SeedItemSpec(
                name="Hot Coffee",
                price=Decimal("20.00"),
                description="Hot brewed campus coffee cup.",
                image_url="/catalog/hot-coffee.webp",
            ),
            SeedItemSpec(
                name="Veg Patties",
                price=Decimal("20.00"),
                description="Warm flaky baked masala veg patties.",
                image_url="/catalog/veg-patties.webp",
            ),
        ),
    ),
    SeedCategorySpec(
        name="Chips & Namkeen",
        display_order=3,
        items=(
            # Existing 8 Chips & Namkeen (preserved)
            SeedItemSpec(
                name="Lay's Classic Salted (Small)",
                price=Decimal("5.00"),
                description="Lay's Classic Salted ₹5 pack.",
                image_url="/catalog/classic-chips.webp",
            ),
            SeedItemSpec(
                name="Lay's Classic Salted (Regular)",
                price=Decimal("10.00"),
                description="Lay's Classic Salted ₹10 pack.",
                image_url="/catalog/classic-chips.webp",
            ),
            SeedItemSpec(
                name="Lay's Magic Masala (Small)",
                price=Decimal("5.00"),
                description="Lay's India's Magic Masala ₹5 pack.",
                image_url="/catalog/lays-magic-masala.webp",
            ),
            SeedItemSpec(
                name="Lay's Magic Masala (Regular)",
                price=Decimal("10.00"),
                description="Lay's India's Magic Masala ₹10 pack.",
                image_url="/catalog/lays-magic-masala.webp",
            ),
            SeedItemSpec(
                name="Kurkure Masala Munch (Small)",
                price=Decimal("5.00"),
                description="Kurkure Masala Munch ₹5 pack.",
                image_url="/catalog/taka-tak-5.webp",
            ),
            SeedItemSpec(
                name="Kurkure Masala Munch (Regular)",
                price=Decimal("10.00"),
                description="Kurkure Masala Munch ₹10 pack.",
                image_url="/catalog/taka-tak-10.webp",
            ),
            SeedItemSpec(
                name="Aloo Bhujia / Sev Bhujia Pack",
                price=Decimal("10.00"),
                description="Crunchy spiced bhujia ₹10 snack pouch.",
                image_url="/catalog/taka-tak-10.webp",
            ),
            SeedItemSpec(
                name="Salted Peanuts (Sing Bhujia)",
                price=Decimal("10.00"),
                description="Roasted salted peanuts snack pack.",
                image_url="/catalog/roasted-chana.webp",
            ),
            # Newly appended Chips & Namkeen
            SeedItemSpec(
                name="Roasted Chana Pack",
                price=Decimal("10.00"),
                description="Crunchy roasted spiced chickpeas pack.",
                image_url="/catalog/roasted-chana.webp",
            ),
            SeedItemSpec(
                name="Lay's India's Magic Masala",
                price=Decimal("10.00"),
                description="Lay's India's Magic Masala crispy chips pack.",
                image_url="/catalog/lays-magic-masala.webp",
            ),
            SeedItemSpec(
                name="Lay's American Style Cream & Onion",
                price=Decimal("10.00"),
                description="Lay's American Style Cream & Onion chips pack.",
                image_url="/catalog/lays-cream-onion.webp",
            ),
            SeedItemSpec(
                name="Kurkure Puffcorn",
                price=Decimal("10.00"),
                description="Light cheesy puffed corn snack pack.",
                image_url="/catalog/kurkure-puffcorn.webp",
            ),
            SeedItemSpec(
                name="Haldiram's Taka Tak (Chatpata Masala)",
                price=Decimal("5.00"),
                description="Haldiram's Taka Tak Chatpata Masala ₹5 pack.",
                image_url="/catalog/taka-tak-5.webp",
            ),
            SeedItemSpec(
                name="Haldiram's Taka Tak (Regular Pack)",
                price=Decimal("10.00"),
                description="Haldiram's Taka Tak regular ₹10 snack pack.",
                image_url="/catalog/taka-tak-10.webp",
            ),
        ),
    ),
    SeedCategorySpec(
        name="Biscuits & Chocolates",
        display_order=4,
        items=(
            # Existing 11 items (preserved)
            SeedItemSpec(
                name="Britannia Good Day (Small)",
                price=Decimal("5.00"),
                description="Britannia Good Day ₹5 biscuit pack.",
                image_url="/catalog/biscuit-pack.webp",
            ),
            SeedItemSpec(
                name="Britannia Good Day (Regular)",
                price=Decimal("10.00"),
                description="Britannia Good Day ₹10 biscuit pack.",
                image_url="/catalog/biscuit-pack.webp",
            ),
            SeedItemSpec(
                name="Parle Happy Happy (Small)",
                price=Decimal("5.00"),
                description="Parle Happy Happy choco-chip ₹5 pack.",
                image_url="/catalog/biscuit-pack.webp",
            ),
            SeedItemSpec(
                name="Parle Happy Happy (Regular)",
                price=Decimal("10.00"),
                description="Parle Happy Happy choco-chip ₹10 pack.",
                image_url="/catalog/biscuit-pack.webp",
            ),
            SeedItemSpec(
                name="Sri Sri / Digestive Biscuits",
                price=Decimal("10.00"),
                description="Whole wheat digestive biscuit pack.",
                image_url="/catalog/biscuit-pack.webp",
            ),
            SeedItemSpec(
                name="Dairy Milk (Small)",
                price=Decimal("10.00"),
                description="Cadbury Dairy Milk chocolate ₹10 bar.",
                image_url="/catalog/chocolate-bar.webp",
            ),
            SeedItemSpec(
                name="Dairy Milk (Regular)",
                price=Decimal("20.00"),
                description="Cadbury Dairy Milk chocolate ₹20 bar.",
                image_url="/catalog/chocolate-bar.webp",
            ),
            SeedItemSpec(
                name="Munch (Small)",
                price=Decimal("10.00"),
                description="Crunchy wafer chocolate ₹10 bar.",
                image_url="/catalog/chocolate-bar.webp",
            ),
            SeedItemSpec(
                name="Munch (Regular)",
                price=Decimal("20.00"),
                description="Crunchy wafer chocolate ₹20 bar.",
                image_url="/catalog/chocolate-bar.webp",
            ),
            SeedItemSpec(
                name="Perk (Small)",
                price=Decimal("10.00"),
                description="Light wafer chocolate ₹10 bar.",
                image_url="/catalog/chocolate-bar.webp",
            ),
            SeedItemSpec(
                name="Perk (Regular)",
                price=Decimal("20.00"),
                description="Light wafer chocolate ₹20 bar.",
                image_url="/catalog/chocolate-bar.webp",
            ),
        ),
    ),
    SeedCategorySpec(
        name="Soaps & Daily Essentials",
        display_order=5,
        items=(
            # Existing 4 soaps (preserved)
            SeedItemSpec(
                name="Dettol Soap (Small)",
                price=Decimal("10.00"),
                description="Dettol bathing soap bar small pack.",
                image_url="/catalog/bath-soap.webp",
            ),
            SeedItemSpec(
                name="Lifebuoy Soap (Small)",
                price=Decimal("10.00"),
                description="Lifebuoy bathing soap bar small pack.",
                image_url="/catalog/bath-soap.webp",
            ),
            SeedItemSpec(
                name="Pears Soap (Small)",
                price=Decimal("10.00"),
                description="Pears gentle bathing soap small pack.",
                image_url="/catalog/bath-soap.webp",
            ),
            SeedItemSpec(
                name="Dove Soap (Small)",
                price=Decimal("10.00"),
                description="Dove cream beauty bathing bar small pack.",
                image_url="/catalog/bath-soap.webp",
            ),
            # Newly appended Daily Essentials
            SeedItemSpec(
                name="Dove Shampoo Sachet",
                price=Decimal("5.00"),
                description="Dove hair care shampoo ₹5 sachet.",
                image_url="/catalog/dove-shampoo-5.webp",
            ),
            SeedItemSpec(
                name="Clinic Plus / Sunsilk Shampoo Sachet",
                price=Decimal("5.00"),
                description="Clinic Plus / Sunsilk shampoo ₹5 sachet.",
                image_url="/catalog/shampoo-sachet-5.webp",
            ),
            SeedItemSpec(
                name="Surf Excel Sachet",
                price=Decimal("10.00"),
                description="Surf Excel laundry detergent ₹10 sachet.",
                image_url="/catalog/surf-excel-10.webp",
            ),
        ),
    ),
    SeedCategorySpec(
        name="Fruits & Fresh",
        display_order=6,
        items=(
            SeedItemSpec(
                name="Banana (Kela — 1 kg)",
                price=Decimal("60.00"),
                description="Fresh ripe bananas (approx. 1 kg bunch).",
                image_url="/catalog/banana-1kg.webp",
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
    SeedCategorySpec(
        name="Cafe & Coffee",
        display_order=1,
        items=(
            SeedItemSpec(
                name="Hot Cafe Coffee (Cappuccino / Latte)",
                price=Decimal("60.00"),
                description="Freshly brewed espresso with steamed milk foam.",
                image_url="/catalog/cappuccino-latte.webp",
            ),
            SeedItemSpec(
                name="Classic Cold Coffee",
                price=Decimal("80.00"),
                description="Chilled blended iced cafe coffee.",
                image_url="/catalog/cold-coffee.webp",
            ),
            SeedItemSpec(
                name="Cold Coffee with Ice Cream",
                price=Decimal("110.00"),
                description="Iced cold coffee topped with creamy vanilla ice cream.",
                image_url="/catalog/cold-coffee-icecream.webp",
            ),
            SeedItemSpec(
                name="Chocolate Shake",
                price=Decimal("100.00"),
                description="Thick chilled chocolate milkshake.",
                image_url="/catalog/chocolate-shake.webp",
            ),
            SeedItemSpec(
                name="Veg Grilled Cheese Sandwich",
                price=Decimal("80.00"),
                description="Crisp toasted veg sandwich layered with melted cheese.",
                image_url="/catalog/veg-grilled-sandwich.webp",
            ),
        ),
    ),
    SeedCategorySpec(
        name="Starters",
        display_order=2,
        items=(
            SeedItemSpec(
                name="Corn Pizza (Small)",
                price=Decimal("110.00"),
                description="Baked small personal pizza with sweet golden corn & cheese.",
                image_url="/catalog/corn-pizza.webp",
            ),
            SeedItemSpec(
                name="Capsicum Cheese Pizza",
                price=Decimal("120.00"),
                description="Crisp green capsicum baked with mozzarella cheese.",
                image_url="/catalog/capsicum-pizza.webp",
            ),
            SeedItemSpec(
                name="Margherita Pizza (Small)",
                price=Decimal("110.00"),
                description="Classic tomato, basil, and mozzarella Margherita pizza.",
                image_url="/catalog/margherita-pizza.webp",
            ),
            SeedItemSpec(
                name="Paneer Tikka Pizza",
                price=Decimal("190.00"),
                description="Spiced roasted paneer tikka cubes, onions, and cheese.",
                image_url="/catalog/paneer-tikka-pizza.webp",
            ),
            SeedItemSpec(
                name="Crispy Chilli Potato",
                price=Decimal("110.00"),
                description="Crispy tossed honey-chilli potato fingers with sesame.",
                image_url="/catalog/chilli-potato.webp",
            ),
            SeedItemSpec(
                name="Paneer Chilli Dry",
                price=Decimal("160.00"),
                description="Wok-tossed cottage cheese cubes with capsicum & chillies.",
                image_url="/catalog/paneer-chilli.webp",
            ),
            SeedItemSpec(
                name="French Fries (Salted / Peri Peri)",
                price=Decimal("70.00"),
                description="Golden crispy french fries with choice of seasoning.",
                image_url="/catalog/french-fries.webp",
            ),
        ),
    ),
    SeedCategorySpec(
        name="Main Course",
        display_order=3,
        items=(
            SeedItemSpec(
                name="Paneer Butter Masala",
                price=Decimal("170.00"),
                description="Creamy tomato butter gravy simmered with soft paneer cubes.",
                image_url="/catalog/paneer-butter-masala.webp",
            ),
            SeedItemSpec(
                name="Kadhai Paneer",
                price=Decimal("170.00"),
                description="Paneer & bell peppers cooked in freshly ground kadhai spices.",
                image_url="/catalog/kadhai-paneer.webp",
            ),
            SeedItemSpec(
                name="Dal Tadka",
                price=Decimal("110.00"),
                description="Yellow lentils tempered with garlic, cumin, and ghee.",
                image_url="/catalog/dal-tadka.webp",
            ),
            SeedItemSpec(
                name="Chole Masala",
                price=Decimal("110.00"),
                description="Spiced Punjabi chickpeas cooked in aromatic masala.",
                image_url="/catalog/chole-masala.webp",
            ),
        ),
    ),
    SeedCategorySpec(
        name="Breads & Rice",
        display_order=4,
        items=(
            SeedItemSpec(
                name="Tandoori Butter Roti",
                price=Decimal("15.00"),
                description="Whole wheat tandoori roti brushed with butter.",
                image_url="/catalog/tandoori-roti.webp",
            ),
            SeedItemSpec(
                name="Butter Naan",
                price=Decimal("35.00"),
                description="Soft leavened tandoori naan glazed with butter.",
                image_url="/catalog/butter-naan.webp",
            ),
            SeedItemSpec(
                name="Jeera Rice",
                price=Decimal("90.00"),
                description="Fragrant basmati rice tempered with roasted cumin seeds.",
                image_url="/catalog/jeera-rice.webp",
            ),
            SeedItemSpec(
                name="Veg Fried Rice",
                price=Decimal("110.00"),
                description="Wok-tossed fried rice with crisp vegetables & spring onion.",
                image_url="/catalog/veg-fried-rice.webp",
            ),
        ),
    ),
    SeedCategorySpec(
        name="Combos",
        display_order=5,
        items=(
            SeedItemSpec(
                name="Chole Chawal Bowl",
                price=Decimal("90.00"),
                description="Steamed basmati rice served with spiced chickpea chole.",
                image_url="/catalog/chole-chawal.webp",
            ),
            SeedItemSpec(
                name="Rajma Chawal Bowl",
                price=Decimal("90.00"),
                description="Homestyle kidney bean curry paired with steamed rice.",
                image_url="/catalog/rajma-chawal.webp",
            ),
            SeedItemSpec(
                name="Paneer Curry + 2 Butter Naan Combo",
                price=Decimal("150.00"),
                description="Rich paneer curry served with two warm butter naans.",
                image_url="/catalog/paneer-naan-combo.webp",
            ),
        ),
    ),
    SeedCategorySpec(
        name="Beverages",
        display_order=6,
        items=(
            # Preserve all 22 existing beverage items
            *_beverage_variants("Coca-Cola", _RESTAURANT_BEVERAGE_PACKS, image_url="/catalog/cola-bottle.webp"),
            *_beverage_variants("Mountain Dew", _RESTAURANT_BEVERAGE_PACKS, image_url="/catalog/lemon-soda.webp"),
            *_beverage_variants("Sprite", _RESTAURANT_BEVERAGE_PACKS, image_url="/catalog/lemon-soda.webp"),
            *_beverage_variants("Fanta", _RESTAURANT_BEVERAGE_PACKS, image_url="/catalog/lemon-soda.webp"),
            *_beverage_variants("Thums Up", _RESTAURANT_BEVERAGE_PACKS, image_url="/catalog/cola-bottle.webp"),
            SeedItemSpec(
                name="Diet Coke Can",
                price=Decimal("35.00"),
                description="Chilled Diet Coke 300ml can.",
                image_url="/catalog/diet-coke.webp",
            ),
            SeedItemSpec(
                name="Campa Energy Drink",
                price=Decimal("20.00"),
                description="Chilled Campa Energy drink.",
                image_url="/catalog/energy-drink.webp",
            ),
        ),
    ),
    SeedCategorySpec(name="Other", display_order=99, items=()),
)

_STREET_FOOD_CATALOG: tuple[SeedCategorySpec, ...] = (
    SeedCategorySpec(
        name="Momos & Rolls",
        display_order=1,
        items=(
            SeedItemSpec(
                name="Veg Momos (Steamed)",
                price=Decimal("50.00"),
                description="Hot steamed vegetable momos served with spicy red chutney.",
                image_url="/catalog/steamed-momos.webp",
            ),
            SeedItemSpec(
                name="Steamed Momos (Classic)",
                price=Decimal("50.00"),
                description="Classic soft steamed street-style momos with chilli dip.",
                image_url="/catalog/steamed-momos.webp",
            ),
            SeedItemSpec(
                name="Fried Momos",
                price=Decimal("60.00"),
                description="Crispy golden deep-fried momos served with spicy chutney.",
                image_url="/catalog/fried-momos.webp",
            ),
            SeedItemSpec(
                name="Soyabean Momos",
                price=Decimal("50.00"),
                description="Protein-rich spiced soya keema stuffed steamed momos.",
                image_url="/catalog/steamed-momos.webp",
            ),
            SeedItemSpec(
                name="Cabbage Momos",
                price=Decimal("50.00"),
                description="Light seasoned cabbage-filled steamed dumplings.",
                image_url="/catalog/steamed-momos.webp",
            ),
            SeedItemSpec(
                name="Cabbage & Soyabean Mix Momos",
                price=Decimal("55.00"),
                description="Balanced cabbage & spiced soyabean blend momos.",
                image_url="/catalog/steamed-momos.webp",
            ),
            SeedItemSpec(
                name="Kurkure Cheese Corn Momos",
                price=Decimal("90.00"),
                description="Crunchy battered momos stuffed with cheese and sweet corn.",
                image_url="/catalog/kurkure-momos.webp",
            ),
            SeedItemSpec(
                name="Veg Kathi Roll",
                price=Decimal("60.00"),
                description="Flaky paratha wrap filled with spiced veggies & mint sauce.",
                image_url="/catalog/veg-kathi-roll.webp",
            ),
        ),
    ),
    SeedCategorySpec(
        name="Chaat & Snacks",
        display_order=2,
        items=(
            SeedItemSpec(
                name="Aloo Tikki Chaat",
                price=Decimal("40.00"),
                description="Crisp potato patties topped with curd, chutneys & sev.",
                image_url="/catalog/aloo-tikki-chaat.webp",
            ),
            SeedItemSpec(
                name="Pani Puri (6 pcs)",
                price=Decimal("30.00"),
                description="Six crisp golgappas with spiced potato-chana & mint pani.",
                image_url="/catalog/pani-puri.webp",
            ),
        ),
    ),
    SeedCategorySpec(
        name="Fast Food",
        display_order=3,
        items=(
            SeedItemSpec(
                name="Veg Chowmein",
                price=Decimal("60.00"),
                description="Street-style wok-tossed vegetable hakka chowmein.",
                image_url="/catalog/veg-chowmein.webp",
            ),
            SeedItemSpec(
                name="Paneer Chowmein",
                price=Decimal("90.00"),
                description="Stir-fried chowmein noodles tossed with golden paneer.",
                image_url="/catalog/paneer-chowmein.webp",
            ),
        ),
    ),
    SeedCategorySpec(name="Other", display_order=99, items=()),
)

_CATALOG_BY_VENDOR_TYPE: dict[str, tuple[SeedCategorySpec, ...]] = {
    VendorType.SHOP.value: _SHOP_CATALOG,
    VendorType.RESTAURANT.value: _RESTAURANT_CATALOG,
    VendorType.STREET_FOOD.value: _STREET_FOOD_CATALOG,
}


def category_seed_key(vendor_type: str, cat_spec: SeedCategorySpec) -> str:
    return cat_spec.seed_key or f"{vendor_type}.cat.{_slug_token(cat_spec.name)}"


def item_seed_key(
    vendor_type: str,
    cat_spec: SeedCategorySpec,
    item_spec: SeedItemSpec,
) -> str:
    return item_spec.seed_key or (
        f"{vendor_type}.{_slug_token(cat_spec.name)}.{_slug_token(item_spec.name)}"
    )


def _build_seed_image_index() -> dict[str, str]:
    mapping: dict[str, str] = {}
    for vendor_type, catalog in _CATALOG_BY_VENDOR_TYPE.items():
        for cat_spec in catalog:
            for item_spec in cat_spec.items:
                key = item_seed_key(vendor_type, cat_spec, item_spec)
                mapping[key] = item_spec.image_url or match_default_menu_image(
                    item_spec.name,
                    category_name=cat_spec.name,
                    vendor_type=vendor_type,
                )
    return mapping


_SEED_IMAGE_BY_KEY: dict[str, str] = _build_seed_image_index()


def get_seeded_default_image(seed_key: Optional[str]) -> Optional[str]:
    """Return the bundled default photo for a seeded item seed_key, if known."""
    if not seed_key:
        return None
    return _SEED_IMAGE_BY_KEY.get(seed_key)


def seed_vendor_catalog(
    db: Session,
    restaurant_id: UUID,
    vendor_type: str,
) -> tuple[int, int]:
    """Create default categories and menu items idempotently for a vendor.

    Returns (created_categories_count, created_items_count). Safe to invoke
    repeatedly:
    - Reuses existing categories and items matched by stable `seed_key` (or
      case-insensitive name for legacy pre-tracking rows), never overwriting
      seller-customized names, prices, descriptions, categories, images, or
      availability.
    - Respects `MenuSeedTombstone` records so seller-deleted defaults are never
      recreated.
    """
    catalog = _CATALOG_BY_VENDOR_TYPE.get(vendor_type, _RESTAURANT_CATALOG)

    if db.bind is not None and db.bind.dialect.name == "postgresql":
        # Serialize direct concurrent seeding attempts for the same restaurant row.
        db.scalar(
            select(Restaurant.id)
            .where(Restaurant.id == restaurant_id)
            .with_for_update()
        )

    tombstones = list(
        db.scalars(
            select(MenuSeedTombstone).where(
                MenuSeedTombstone.restaurant_id == restaurant_id
            )
        ).all()
    )
    suppressed_categories = {
        t.seed_key for t in tombstones if t.entity_type == "category"
    }
    suppressed_items = {
        t.seed_key for t in tombstones if t.entity_type == "item"
    }

    existing_cat_rows = list(
        db.scalars(
            select(MenuCategory).where(MenuCategory.restaurant_id == restaurant_id)
        ).all()
    )
    categories_by_seed_key: dict[str, MenuCategory] = {
        cat.seed_key: cat for cat in existing_cat_rows if cat.seed_key
    }
    unkeyed_categories_by_name: dict[str, MenuCategory] = {
        cat.name.strip().lower(): cat
        for cat in existing_cat_rows
        if not cat.seed_key
    }

    created_categories = 0
    category_map: dict[str, MenuCategory] = {}
    for cat_spec in catalog:
        c_key = category_seed_key(vendor_type, cat_spec)
        if c_key in suppressed_categories:
            continue
        existing_cat = categories_by_seed_key.get(c_key)
        if existing_cat is None:
            name_key = cat_spec.name.strip().lower()
            existing_cat = unkeyed_categories_by_name.get(name_key)
            if existing_cat is not None:
                existing_cat.seed_key = c_key
                categories_by_seed_key[c_key] = existing_cat
                unkeyed_categories_by_name.pop(name_key, None)
        if existing_cat is None:
            existing_cat = MenuCategory(
                restaurant_id=restaurant_id,
                seed_key=c_key,
                name=cat_spec.name,
                display_order=cat_spec.display_order,
                is_active=True,
            )
            db.add(existing_cat)
            categories_by_seed_key[c_key] = existing_cat
            created_categories += 1
        category_map[cat_spec.name] = existing_cat

    if created_categories > 0:
        db.flush()

    existing_item_rows = list(
        db.scalars(
            select(MenuItem).where(MenuItem.restaurant_id == restaurant_id)
        ).all()
    )
    items_by_seed_key: dict[str, MenuItem] = {
        item.seed_key: item for item in existing_item_rows if item.seed_key
    }
    unkeyed_items_by_cat_and_name: dict[tuple[Optional[UUID], str], MenuItem] = {}
    for item in existing_item_rows:
        if not item.seed_key:
            unkeyed_items_by_cat_and_name.setdefault(
                (item.category_id, item.name.strip().lower()),
                item,
            )

    created_items = 0
    for cat_spec in catalog:
        category = category_map.get(cat_spec.name)
        if category is None:
            continue
        for item_spec in cat_spec.items:
            i_key = item_seed_key(vendor_type, cat_spec, item_spec)
            if i_key in suppressed_items or i_key in items_by_seed_key:
                continue

            norm_name = item_spec.name.strip().lower()
            legacy_match = unkeyed_items_by_cat_and_name.get((category.id, norm_name))
            if legacy_match is not None:
                legacy_match.seed_key = i_key
                items_by_seed_key[i_key] = legacy_match
                unkeyed_items_by_cat_and_name.pop((category.id, norm_name), None)
                continue

            resolved_image = item_spec.image_url or match_default_menu_image(
                item_spec.name,
                category_name=cat_spec.name,
                vendor_type=vendor_type,
            )
            new_item = MenuItem(
                restaurant_id=restaurant_id,
                category_id=category.id,
                seed_key=i_key,
                name=item_spec.name,
                description=item_spec.description,
                price=item_spec.price,
                image_url=resolved_image,
                is_available=False,
            )
            db.add(new_item)
            items_by_seed_key[i_key] = new_item
            created_items += 1

    if created_items > 0:
        db.flush()

    return created_categories, created_items
