"""Curated local default product photography and SVG fallback matching for BiteLane menu items."""

from typing import Optional

DEFAULT_GENERIC_MENU_IMAGE = "/images/defaults/fallback-dish.svg"

DEFAULT_SVG_IMAGE_PATHS: frozenset[str] = frozenset(
    {
        "/images/defaults/beverages.svg",
        "/images/defaults/chai-coffee.svg",
        "/images/defaults/maggi-noodles.svg",
        "/images/defaults/chips-snacks.svg",
        "/images/defaults/biscuits-chocolates.svg",
        "/images/defaults/street-food.svg",
        "/images/defaults/rice-thali.svg",
        "/images/defaults/breads-curry.svg",
        "/images/defaults/essentials.svg",
        DEFAULT_GENERIC_MENU_IMAGE,
    }
)

DEFAULT_CATALOG_IMAGE_PATHS: frozenset[str] = frozenset(
    {
        "/catalog/milk-38.webp",
        "/catalog/milk-10.webp",
        "/catalog/coffee-sachet-2.webp",
        "/catalog/roasted-chana.webp",
        "/catalog/lays-magic-masala.webp",
        "/catalog/lays-cream-onion.webp",
        "/catalog/kurkure-puffcorn.webp",
        "/catalog/taka-tak-5.webp",
        "/catalog/taka-tak-10.webp",
        "/catalog/dove-shampoo-5.webp",
        "/catalog/shampoo-sachet-5.webp",
        "/catalog/surf-excel-10.webp",
        "/catalog/banana-1kg.webp",
        "/catalog/masala-maggi.webp",
        "/catalog/masala-chai.webp",
        "/catalog/hot-coffee.webp",
        "/catalog/veg-patties.webp",
        "/catalog/cola-bottle.webp",
        "/catalog/diet-coke.webp",
        "/catalog/lemon-soda.webp",
        "/catalog/energy-drink.webp",
        "/catalog/classic-chips.webp",
        "/catalog/biscuit-pack.webp",
        "/catalog/chocolate-bar.webp",
        "/catalog/bath-soap.webp",
        "/catalog/cappuccino-latte.webp",
        "/catalog/cold-coffee.webp",
        "/catalog/cold-coffee-icecream.webp",
        "/catalog/chocolate-shake.webp",
        "/catalog/veg-grilled-sandwich.webp",
        "/catalog/corn-pizza.webp",
        "/catalog/capsicum-pizza.webp",
        "/catalog/margherita-pizza.webp",
        "/catalog/paneer-tikka-pizza.webp",
        "/catalog/chilli-potato.webp",
        "/catalog/paneer-chilli.webp",
        "/catalog/french-fries.webp",
        "/catalog/paneer-butter-masala.webp",
        "/catalog/kadhai-paneer.webp",
        "/catalog/dal-tadka.webp",
        "/catalog/chole-masala.webp",
        "/catalog/tandoori-roti.webp",
        "/catalog/butter-naan.webp",
        "/catalog/jeera-rice.webp",
        "/catalog/veg-fried-rice.webp",
        "/catalog/chole-chawal.webp",
        "/catalog/rajma-chawal.webp",
        "/catalog/paneer-naan-combo.webp",
        "/catalog/steamed-momos.webp",
        "/catalog/fried-momos.webp",
        "/catalog/kurkure-momos.webp",
        "/catalog/veg-kathi-roll.webp",
        "/catalog/aloo-tikki-chaat.webp",
        "/catalog/pani-puri.webp",
        "/catalog/veg-chowmein.webp",
        "/catalog/paneer-chowmein.webp",
    }
)

DEFAULT_MENU_IMAGE_PATHS: frozenset[str] = DEFAULT_SVG_IMAGE_PATHS | DEFAULT_CATALOG_IMAGE_PATHS


def is_default_menu_image(image_url: Optional[str]) -> bool:
    return bool(image_url and image_url.strip() in DEFAULT_MENU_IMAGE_PATHS)


def _match_text_catalog_photo(text: str) -> Optional[str]:
    if not text:
        return None
    if "cold coffee" in text and "ice cream" in text:
        return "/catalog/cold-coffee-icecream.webp"
    if "cold coffee" in text:
        return "/catalog/cold-coffee.webp"
    if "cappuccino" in text or "latte" in text or "cafe coffee" in text:
        return "/catalog/cappuccino-latte.webp"
    if "sachet" in text and "coffee" in text:
        return "/catalog/coffee-sachet-2.webp"
    if "chai" in text or "tea" in text:
        return "/catalog/masala-chai.webp"
    if "coffee" in text or "espresso" in text:
        return "/catalog/hot-coffee.webp"
    if "chocolate" in text and "shake" in text:
        return "/catalog/chocolate-shake.webp"
    if "sandwich" in text:
        return "/catalog/veg-grilled-sandwich.webp"
    if "paneer" in text and "pizza" in text:
        return "/catalog/paneer-tikka-pizza.webp"
    if "capsicum" in text and "pizza" in text:
        return "/catalog/capsicum-pizza.webp"
    if "corn" in text and "pizza" in text:
        return "/catalog/corn-pizza.webp"
    if "pizza" in text:
        return "/catalog/margherita-pizza.webp"
    if "chilli potato" in text:
        return "/catalog/chilli-potato.webp"
    if "paneer chilli" in text:
        return "/catalog/paneer-chilli.webp"
    if "fries" in text:
        return "/catalog/french-fries.webp"
    if "paneer" in text and "naan" in text:
        return "/catalog/paneer-naan-combo.webp"
    if "kadhai" in text and "paneer" in text:
        return "/catalog/kadhai-paneer.webp"
    if "paneer" in text and ("butter" in text or "masala" in text or "curry" in text):
        return "/catalog/paneer-butter-masala.webp"
    if "dal" in text:
        return "/catalog/dal-tadka.webp"
    if "chole" in text and ("chawal" in text or "rice" in text):
        return "/catalog/chole-chawal.webp"
    if "rajma" in text:
        return "/catalog/rajma-chawal.webp"
    if "chole" in text:
        return "/catalog/chole-masala.webp"
    if "roti" in text:
        return "/catalog/tandoori-roti.webp"
    if "naan" in text or "kulcha" in text or "paratha" in text or "bread" in text:
        return "/catalog/butter-naan.webp"
    if "fried rice" in text:
        return "/catalog/veg-fried-rice.webp"
    if "rice" in text or "pulao" in text or "biryani" in text:
        return "/catalog/jeera-rice.webp"
    if "kurkure" in text and "momo" in text:
        return "/catalog/kurkure-momos.webp"
    if "fried" in text and "momo" in text:
        return "/catalog/fried-momos.webp"
    if "momo" in text:
        return "/catalog/steamed-momos.webp"
    if "roll" in text:
        return "/catalog/veg-kathi-roll.webp"
    if "pani puri" in text or "golgappa" in text:
        return "/catalog/pani-puri.webp"
    if "tikki" in text or "chaat" in text or "samosa" in text:
        return "/catalog/aloo-tikki-chaat.webp"
    if "paneer" in text and "chowmein" in text:
        return "/catalog/paneer-chowmein.webp"
    if "chowmein" in text or "hakka" in text:
        return "/catalog/veg-chowmein.webp"
    if "maggi" in text or "instant" in text or "noodle" in text or "pasta" in text:
        return "/catalog/masala-maggi.webp"
    if "pattie" in text or "puff" in text:
        return "/catalog/veg-patties.webp"
    if "banana" in text or "kela" in text or "fruit" in text:
        return "/catalog/banana-1kg.webp"
    if "milk" in text and ("small" in text or "10" in text):
        return "/catalog/milk-10.webp"
    if "milk" in text:
        return "/catalog/milk-38.webp"
    if "diet" in text:
        return "/catalog/diet-coke.webp"
    if "energy" in text or "sting" in text:
        return "/catalog/energy-drink.webp"
    if "sprite" in text or "mountain dew" in text or "fanta" in text or "lemon" in text:
        return "/catalog/lemon-soda.webp"
    if (
        "coca" in text
        or "cola" in text.replace("chocolate", "")
        or "thums" in text
        or "beverage" in text
        or "soda" in text
        or "drink" in text
    ):
        return "/catalog/cola-bottle.webp"
    if "chana" in text:
        return "/catalog/roasted-chana.webp"
    if "cream" in text and "onion" in text:
        return "/catalog/lays-cream-onion.webp"
    if "magic masala" in text:
        return "/catalog/lays-magic-masala.webp"
    if "puffcorn" in text:
        return "/catalog/kurkure-puffcorn.webp"
    if "taka tak" in text and "5" in text:
        return "/catalog/taka-tak-5.webp"
    if "taka tak" in text:
        return "/catalog/taka-tak-10.webp"
    if "chip" in text or "namkeen" in text or "kurkure" in text or "bhujia" in text or "peanut" in text:
        return "/catalog/classic-chips.webp"
    if "biscuit" in text or "cookie" in text or "good day" in text or "happy" in text or "digestive" in text:
        return "/catalog/biscuit-pack.webp"
    if "chocolate" in text or "dairy milk" in text or "munch" in text or "perk" in text or "brownie" in text:
        return "/catalog/chocolate-bar.webp"
    if "dove" in text and "shampoo" in text:
        return "/catalog/dove-shampoo-5.webp"
    if "shampoo" in text:
        return "/catalog/shampoo-sachet-5.webp"
    if "surf" in text or "detergent" in text or "wash" in text:
        return "/catalog/surf-excel-10.webp"
    if "soap" in text or "essential" in text or "dettol" in text or "dove" in text or "pears" in text or "lifebuoy" in text:
        return "/catalog/bath-soap.webp"
    if "shake" in text or "lassi" in text or "juice" in text:
        return "/catalog/cold-coffee.webp"
    if "combo" in text or "thali" in text or "bowl" in text or "meal" in text:
        return "/catalog/paneer-naan-combo.webp"
    if "paneer" in text or "curry" in text or "masala" in text or "main course" in text or "starter" in text:
        return "/catalog/paneer-butter-masala.webp"
    if "street" in text or "fast food" in text:
        return "/catalog/veg-chowmein.webp"
    return None


def match_default_menu_image(
    item_name: str,
    *,
    category_name: Optional[str] = None,
    vendor_type: Optional[str] = None,
) -> str:
    """Return a bundled local BiteLane product photo (or safe local default) for a menu item."""
    item_match = _match_text_catalog_photo(item_name.casefold())
    if item_match is not None:
        return item_match
    if category_name:
        category_match = _match_text_catalog_photo(category_name.casefold())
        if category_match is not None:
            return category_match
    if vendor_type == "shop":
        return "/catalog/classic-chips.webp"
    if vendor_type == "street_food":
        return "/catalog/steamed-momos.webp"
    return "/catalog/paneer-butter-masala.webp"
