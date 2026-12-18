"""Curated local default image matching for BiteLane menu items."""

from typing import Optional

DEFAULT_GENERIC_MENU_IMAGE = "/images/defaults/fallback-dish.svg"

DEFAULT_MENU_IMAGE_PATHS: frozenset[str] = frozenset(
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


def is_default_menu_image(image_url: Optional[str]) -> bool:
    return bool(image_url and image_url.strip() in DEFAULT_MENU_IMAGE_PATHS)


def _match_text_image(text: str) -> Optional[str]:
    if not text:
        return None
    if any(token in text for token in ("chai", "tea", "coffee", "latte", "espresso")):
        return "/images/defaults/chai-coffee.svg"
    if any(token in text for token in ("maggi", "noodle", "instant", "pattie", "pasta", "ramen")):
        return "/images/defaults/maggi-noodles.svg"
    if any(
        token in text
        for token in (
            "beverage",
            "drink",
            "cola",
            "coke",
            "sprite",
            "fanta",
            "dew",
            "thums",
            "campa",
            "sting",
            "milk",
            "juice",
            "soda",
            "lassi",
            "shake",
        )
    ):
        return "/images/defaults/beverages.svg"
    if any(
        token in text
        for token in (
            "soap",
            "essential",
            "personal",
            "dettol",
            "dove",
            "pears",
            "lifebuoy",
            "toothpaste",
            "brush",
            "sanitary",
        )
    ):
        return "/images/defaults/essentials.svg"
    if any(
        token in text
        for token in (
            "biscuit",
            "chocolate",
            "cookie",
            "good day",
            "happy",
            "digestive",
            "dairy milk",
            "munch",
            "perk",
            "cake",
            "brownie",
        )
    ):
        return "/images/defaults/biscuits-chocolates.svg"
    if any(
        token in text
        for token in (
            "chip",
            "namkeen",
            "kurkure",
            "lay",
            "bhujia",
            "peanut",
            "popcorn",
            "wafer",
        )
    ):
        return "/images/defaults/chips-snacks.svg"
    if any(
        token in text
        for token in (
            "chaat",
            "momo",
            "roll",
            "street",
            "samosa",
            "tikki",
            "vada",
            "pav",
            "pakora",
            "fast food",
            "burger",
            "sandwich",
            "fries",
        )
    ):
        return "/images/defaults/street-food.svg"
    if any(
        token in text
        for token in (
            "thali",
            "biryani",
            "rice",
            "pulao",
            "khichdi",
            "bowl",
            "combo",
            "meal",
        )
    ):
        return "/images/defaults/rice-thali.svg"
    if any(
        token in text
        for token in (
            "paneer",
            "curry",
            "dal",
            "roti",
            "naan",
            "paratha",
            "bread",
            "main course",
            "starter",
            "masala",
            "kulcha",
        )
    ):
        return "/images/defaults/breads-curry.svg"
    return None


def match_default_menu_image(
    item_name: str,
    *,
    category_name: Optional[str] = None,
    vendor_type: Optional[str] = None,
) -> str:
    """Return a local curated BiteLane default image path for a menu item."""
    item_match = _match_text_image(item_name.casefold())
    if item_match is not None:
        return item_match
    if category_name:
        category_match = _match_text_image(category_name.casefold())
        if category_match is not None:
            return category_match
    if vendor_type == "shop":
        return "/images/defaults/essentials.svg"
    if vendor_type == "street_food":
        return "/images/defaults/street-food.svg"
    return DEFAULT_GENERIC_MENU_IMAGE
