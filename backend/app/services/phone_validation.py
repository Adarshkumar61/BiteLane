import re

_ALLOWED_PHONE_CHARS_RE = re.compile(r"^\+?[0-9(][0-9().\s-]*$")
_INDIAN_MOBILE_10_RE = re.compile(r"^[6-9][0-9]{9}$")


def normalize_indian_mobile(raw_phone: str) -> str:
    """Validate and normalize an Indian mobile number to E.164 (+91XXXXXXXXXX).

    Accepts 10-digit national numbers starting with 6-9, 11-digit 0-prefixed numbers,
    or 12-digit / +91-prefixed numbers, with optional spaces, dashes, or parentheses.
    Matches the database phone_number_key rules for Indian mobile numbers without
    permitting non-Indian or malformed numbers.
    """
    trimmed = (raw_phone or "").strip()
    if not trimmed or not _ALLOWED_PHONE_CHARS_RE.match(trimmed):
        raise ValueError(
            "Enter a valid 10-digit Indian mobile number (for example 9876543210 or +91 9876543210)."
        )

    has_plus = trimmed.startswith("+")
    digits = re.sub(r"[^0-9]", "", trimmed)

    national: str | None = None
    if has_plus:
        if len(digits) == 12 and digits.startswith("91"):
            national = digits[2:]
    elif len(digits) == 10:
        national = digits
    elif len(digits) == 11 and digits.startswith("0"):
        national = digits[1:]
    elif len(digits) == 12 and digits.startswith("91"):
        national = digits[2:]

    if not national or not _INDIAN_MOBILE_10_RE.match(national):
        raise ValueError(
            "Enter a valid 10-digit Indian mobile number starting with 6, 7, 8, or 9."
        )
    return f"+91{national}"
