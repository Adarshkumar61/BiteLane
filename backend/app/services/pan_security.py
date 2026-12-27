"""Fail-closed Fernet encryption and separate-key HMAC-SHA256 for vendor PAN."""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken

_PAN_PATTERN = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_HMAC_DOMAIN = b"bitelane-vendor-pan-hmac-v1:"


class PanCryptoError(RuntimeError):
    """Raised when PAN encryption/HMAC keys are missing, invalid, or decryption fails."""


def normalize_pan(pan: str) -> str:
    normalized = pan.replace(" ", "").strip().upper()
    if not _PAN_PATTERN.match(normalized):
        raise ValueError("Enter a valid 10-character PAN (e.g. ABCDE1234F).")
    return normalized


def mask_pan(pan: str) -> str:
    normalized = normalize_pan(pan)
    return f"{normalized[:5]}****{normalized[-1]}"


def _build_fernet(encryption_key: Optional[str]) -> Fernet:
    raw = (encryption_key or "").strip()
    if not raw:
        raise PanCryptoError("PAN_ENCRYPTION_KEY is required and must not be empty.")
    try:
        return Fernet(raw.encode("ascii"))
    except Exception as error:
        raise PanCryptoError("PAN_ENCRYPTION_KEY is not a valid Fernet key.") from error


def _hmac_key_bytes(hmac_key: Optional[str]) -> bytes:
    raw = (hmac_key or "").strip()
    if len(raw) < 16:
        raise PanCryptoError(
            "PAN_HMAC_KEY is required and must be at least 16 characters."
        )
    return raw.encode("utf-8")


def compute_pan_hmac(pan: str, *, hmac_key: Optional[str]) -> str:
    normalized = normalize_pan(pan)
    key_bytes = _hmac_key_bytes(hmac_key)
    return hmac.new(
        key_bytes,
        _HMAC_DOMAIN + normalized.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()


def encrypt_pan(
    pan: str,
    *,
    encryption_key: Optional[str],
    hmac_key: Optional[str],
) -> tuple[str, str, str]:
    """Return (ciphertext, masked_pan, pan_hmac) using separate encryption and HMAC keys."""
    normalized = normalize_pan(pan)
    fernet = _build_fernet(encryption_key)
    pan_hmac = compute_pan_hmac(normalized, hmac_key=hmac_key)
    ciphertext = fernet.encrypt(normalized.encode("ascii")).decode("ascii")
    return ciphertext, mask_pan(normalized), pan_hmac


def decrypt_pan(ciphertext: str, *, encryption_key: Optional[str]) -> str:
    """Decrypt a stored PAN ciphertext and verify format."""
    fernet = _build_fernet(encryption_key)
    try:
        plaintext = fernet.decrypt(ciphertext.encode("ascii")).decode("ascii")
    except (InvalidToken, UnicodeDecodeError) as error:
        raise PanCryptoError("Unable to decrypt stored PAN ciphertext.") from error
    return normalize_pan(plaintext)
