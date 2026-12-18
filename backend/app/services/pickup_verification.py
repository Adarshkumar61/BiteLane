import base64
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
import secrets
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import PickupVerification, PickupVerificationEvent

PICKUP_OTP_THRESHOLD_RUPEES = Decimal("49.00")
_NON_PROD_FALLBACK_SEED = "bitelane-nonprod-pickup-code-secret-do-not-use-in-prod"
_HASH_DOMAIN = b"bitelane-pickup-code-hmac-v1"
_ENCRYPT_DOMAIN = b"bitelane-pickup-code-fernet-v1"


def order_requires_pickup_otp(total_amount: Decimal) -> bool:
    """Return True only when authoritative order total exceeds ₹49.00."""
    return Decimal(total_amount) > PICKUP_OTP_THRESHOLD_RUPEES


class PickupCodeCryptoError(RuntimeError):
    """Raised when server pickup-code secret or ciphertext validation fails."""


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _derive_keys(settings: Settings) -> tuple[bytes, bytes]:
    raw_secret = (settings.pickup_code_secret or "").strip()
    if not raw_secret:
        if settings.is_production:
            raise PickupCodeCryptoError(
                "PICKUP_CODE_SECRET must be configured in production."
            )
        raw_secret = _NON_PROD_FALLBACK_SEED

    master = hashlib.sha256(raw_secret.encode("utf-8")).digest()
    hash_key = hmac.new(master, _HASH_DOMAIN, hashlib.sha256).digest()
    enc_key = hmac.new(master, _ENCRYPT_DOMAIN, hashlib.sha256).digest()
    return hash_key, enc_key


def generate_pickup_code() -> str:
    return f"{secrets.randbelow(10_000):04d}"


def hash_pickup_code(order_id: UUID, code: str, settings: Settings) -> str:
    hash_key, _ = _derive_keys(settings)
    payload = f"{order_id}:{code}".encode("utf-8")
    return hmac.new(hash_key, payload, hashlib.sha256).hexdigest()


def verify_pickup_code_hash(
    order_id: UUID,
    submitted_code: str,
    stored_hash: str,
    settings: Settings,
) -> bool:
    expected = hash_pickup_code(order_id, submitted_code, settings)
    return hmac.compare_digest(expected, stored_hash)


def encrypt_pickup_code(order_id: UUID, code: str, settings: Settings) -> str:
    _, enc_key = _derive_keys(settings)
    fernet = Fernet(base64.urlsafe_b64encode(enc_key))
    payload = f"{order_id}:{code}".encode("utf-8")
    return fernet.encrypt(payload).decode("ascii")


def decrypt_pickup_code(
    order_id: UUID,
    ciphertext: str,
    settings: Settings,
) -> str:
    _, enc_key = _derive_keys(settings)
    fernet = Fernet(base64.urlsafe_b64encode(enc_key))
    try:
        plaintext = fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError) as error:
        raise PickupCodeCryptoError("Stored pickup code could not be decrypted.") from error

    prefix = f"{order_id}:"
    if not plaintext.startswith(prefix):
        raise PickupCodeCryptoError("Stored pickup code does not match order.")
    code = plaintext[len(prefix) :]
    if len(code) != 4 or not code.isdigit():
        raise PickupCodeCryptoError("Stored pickup code format is invalid.")
    return code


def create_pickup_verification(
    db: Session,
    *,
    order_id: UUID,
    settings: Settings,
    actor_id: UUID | None = None,
    now: datetime | None = None,
) -> PickupVerification:
    issued_at = as_utc(now or datetime.now(timezone.utc))
    code = generate_pickup_code()
    verification = PickupVerification(
        order_id=order_id,
        code_hash=hash_pickup_code(order_id, code, settings),
        code_ciphertext=encrypt_pickup_code(order_id, code, settings),
        expires_at=issued_at + timedelta(hours=settings.pickup_code_expiry_hours),
        failed_attempts=0,
    )
    db.add(verification)
    db.flush()
    db.add(
        PickupVerificationEvent(
            pickup_verification_id=verification.id,
            order_id=order_id,
            event_type="issued",
            actor_id=actor_id,
            created_at=issued_at,
        )
    )
    return verification


def reissue_pickup_verification(
    db: Session,
    *,
    verification: PickupVerification,
    order_id: UUID,
    actor_id: UUID,
    settings: Settings,
    now: datetime | None = None,
) -> PickupVerification:
    issued_at = as_utc(now or datetime.now(timezone.utc))
    new_code = generate_pickup_code()
    for _ in range(16):
        if not verify_pickup_code_hash(
            order_id,
            new_code,
            verification.code_hash,
            settings,
        ):
            break
        new_code = generate_pickup_code()
    else:
        raise PickupCodeCryptoError(
            "Could not generate a distinct replacement pickup code."
        )

    verification.code_hash = hash_pickup_code(order_id, new_code, settings)
    verification.code_ciphertext = encrypt_pickup_code(order_id, new_code, settings)
    verification.expires_at = issued_at + timedelta(
        hours=settings.pickup_code_expiry_hours
    )
    verification.failed_attempts = 0
    verification.last_failed_at = None
    verification.locked_until = None
    verification.disabled_at = None
    verification.reissued_at = issued_at
    verification.reissued_by = actor_id
    verification.reissue_count += 1
    db.add(
        PickupVerificationEvent(
            pickup_verification_id=verification.id,
            order_id=order_id,
            event_type="reissued",
            actor_id=actor_id,
            created_at=issued_at,
        )
    )
    return verification
