"""Authoritative vendor-type commission rates and integer-paise math."""

from decimal import Decimal, ROUND_HALF_UP

from app.models.business import VendorType

LEGACY_COMMISSION_BPS = 500

VENDOR_COMMISSION_BPS: dict[str, int] = {
    VendorType.SHOP.value: 500,
    VendorType.RESTAURANT.value: 800,
    VendorType.STREET_FOOD.value: 800,
}

_PAISE_PER_RUPEE = 100
_MONEY_QUANTUM = Decimal("0.01")


def get_commission_bps_for_vendor_type(vendor_type: str) -> int:
    """Return commission rate in basis points for a validated vendor type."""
    if vendor_type not in VENDOR_COMMISSION_BPS:
        raise ValueError(f"Unsupported vendor_type for commission: {vendor_type!r}")
    return VENDOR_COMMISSION_BPS[vendor_type]


def get_commission_bps_for_restaurant(
    vendor_type: str,
    vendor_type_verified_at: object,
) -> int:
    """Return effective commission bps; unverified vendors stay at legacy 500 bps."""
    if vendor_type_verified_at is None:
        return LEGACY_COMMISSION_BPS
    return get_commission_bps_for_vendor_type(vendor_type)


def decimal_to_paise(amount: Decimal) -> int:
    """Convert a rupee Decimal amount to integer paise using ROUND_HALF_UP."""
    quantized = amount.quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)
    return int((quantized * _PAISE_PER_RUPEE).to_integral_value(rounding=ROUND_HALF_UP))


def paise_to_decimal(paise: int) -> Decimal:
    """Convert integer paise to a two-decimal rupee Decimal."""
    return (Decimal(paise) / Decimal(_PAISE_PER_RUPEE)).quantize(
        _MONEY_QUANTUM,
        rounding=ROUND_HALF_UP,
    )


def round_half_up_bps(amount_paise: int, bps: int) -> int:
    """Compute round_half_up(amount_paise * bps / 10000) in exact integer arithmetic."""
    if amount_paise < 0:
        raise ValueError("amount_paise must be non-negative")
    if bps < 0:
        raise ValueError("bps must be non-negative")
    return (amount_paise * bps + 5000) // 10000


def calculate_order_commission_paise(
    subtotal_paise: int,
    commission_bps: int,
) -> tuple[int, int]:
    """Return (commission_paise, restaurant_amount_paise) from integer paise subtotal."""
    commission_paise = round_half_up_bps(subtotal_paise, commission_bps)
    restaurant_amount_paise = subtotal_paise - commission_paise
    return commission_paise, restaurant_amount_paise
