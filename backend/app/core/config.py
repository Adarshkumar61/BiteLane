import base64
import binascii
import ipaddress
import re
import socket
from decimal import Decimal
from functools import lru_cache
from typing import List, Optional
from urllib.parse import urlparse

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from py_vapid import Vapid02
from sqlalchemy.engine.url import make_url


DEFAULT_PUSH_ALLOWED_HOST_PATTERNS = (
    "fcm.googleapis.com,"
    "android.googleapis.com,"
    "updates.push.services.mozilla.com,"
    "push.services.mozilla.com,"
    "web.push.apple.com,"
    ".push.apple.com,"
    ".notify.windows.com,"
    "push.api.opera.com"
)
PUSH_ALLOWLIST_WILDCARD = "*"

_PUSH_HOSTNAME_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_BASE64URL_RE = re.compile(r"^[A-Za-z0-9_-]+={0,2}$")
_BLOCKED_ALLOWLIST_INTERNAL_HOSTS = {
    "localhost",
    "metadata",
    "metadata.google.internal",
}
_BLOCKED_ALLOWLIST_INTERNAL_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".arpa",
    ".home",
    ".corp",
    ".lan",
)


def _is_ip_literal_pattern(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    try:
        socket.inet_aton(host)
        return True
    except OSError:
        return False


def validate_push_allowlist_pattern(raw_pattern: str) -> str:
    """Validate a single exact host or dot-prefixed domain suffix allowlist entry."""
    pattern = raw_pattern.strip().lower()
    if not pattern:
        raise ValueError("PUSH_ALLOWED_HOST_PATTERNS contains an empty entry.")
    if pattern == PUSH_ALLOWLIST_WILDCARD:
        raise ValueError(
            "Wildcard '*' in PUSH_ALLOWED_HOST_PATTERNS must be configured alone, never mixed with other patterns."
        )
    if any(ch in pattern for ch in ("*", ":", "/", "\\", "@", "?", "#", "[", "]")) or any(
        ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in pattern
    ):
        raise ValueError(
            f"Malformed push allowlist pattern '{raw_pattern.strip()}': use exact hosts or dot-prefixed suffixes (e.g. .push.apple.com)."
        )
    if pattern.endswith(".") or ".." in pattern:
        raise ValueError(
            f"Malformed push allowlist pattern '{raw_pattern.strip()}': invalid dot placement."
        )

    domain = pattern[1:] if pattern.startswith(".") else pattern
    if (
        not domain
        or len(domain) > 253
        or _is_ip_literal_pattern(domain)
        or domain in _BLOCKED_ALLOWLIST_INTERNAL_HOSTS
        or pattern in _BLOCKED_ALLOWLIST_INTERNAL_HOSTS
        or any(pattern.endswith(suffix) for suffix in _BLOCKED_ALLOWLIST_INTERNAL_SUFFIXES)
        or any(domain.endswith(suffix) for suffix in _BLOCKED_ALLOWLIST_INTERNAL_SUFFIXES)
    ):
        raise ValueError(
            f"Disallowed push allowlist pattern '{raw_pattern.strip()}': internal or IP-literal hosts are forbidden."
        )

    labels = domain.split(".")
    if len(labels) < 2 or labels[-1].isdigit() or len(labels[-1]) < 2:
        raise ValueError(
            f"Malformed push allowlist pattern '{raw_pattern.strip()}': expected a multi-label public domain."
        )
    if not all(_PUSH_HOSTNAME_LABEL_RE.match(label) for label in labels):
        raise ValueError(
            f"Malformed push allowlist pattern '{raw_pattern.strip()}': invalid DNS hostname label."
        )
    return pattern


def parse_push_allowed_host_patterns(raw_value: Optional[str]) -> tuple[str, ...]:
    """Parse PUSH_ALLOWED_HOST_PATTERNS with fail-closed empty handling and explicit '*' opt-out."""
    text = (raw_value or "").strip()
    if not text:
        return ()
    if text == PUSH_ALLOWLIST_WILDCARD:
        return (PUSH_ALLOWLIST_WILDCARD,)
    if PUSH_ALLOWLIST_WILDCARD in text:
        raise ValueError(
            "Unsafe wildcard in PUSH_ALLOWED_HOST_PATTERNS: use exact hosts, dot-prefixed suffixes, or standalone '*'."
        )

    validated: list[str] = []
    seen: set[str] = set()
    for token in text.split(","):
        cleaned = validate_push_allowlist_pattern(token)
        if cleaned not in seen:
            seen.add(cleaned)
            validated.append(cleaned)
    return tuple(validated)


DEFAULT_PUSH_ALLOWED_HOST_PATTERN_LIST: tuple[str, ...] = parse_push_allowed_host_patterns(
    DEFAULT_PUSH_ALLOWED_HOST_PATTERNS
)


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables and optional .env files."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "BiteLane"
    app_version: str = "0.1.0"
    app_env: str = "development"
    log_level: str = "INFO"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    database_url: Optional[str] = None

    supabase_url: Optional[str] = None
    supabase_anon_key: Optional[str] = None
    supabase_service_role_key: Optional[str] = None

    razorpay_key_id: Optional[str] = None
    razorpay_key_secret: Optional[str] = None
    razorpay_webhook_secret: Optional[str] = None
    live_payments: bool = False

    pickup_code_secret: Optional[str] = None
    pickup_code_expiry_hours: int = Field(default=24, ge=1, le=168)
    pickup_code_max_attempts: int = Field(default=5, ge=1, le=20)
    pickup_code_lockout_minutes: int = Field(default=15, ge=1, le=120)
    pickup_verify_rate_limit_max: int = Field(default=20, ge=1, le=200)
    pickup_bypass_rate_limit_max: int = Field(default=5, ge=1, le=60)
    pickup_bypass_rate_limit_window_seconds: int = Field(default=60, ge=10, le=3600)
    pickup_code_read_rate_limit_max: int = Field(default=30, ge=1, le=300)
    pickup_code_reissue_rate_limit_max: int = Field(default=3, ge=1, le=30)
    pickup_code_reissue_rate_limit_window_seconds: int = Field(
        default=3600, ge=60, le=86400
    )
    max_request_body_bytes: int = Field(default=1_048_576, ge=1024, le=10_485_760)
    profile_update_rate_limit_max: int = Field(default=15, ge=1, le=120)

    order_acceptance_timeout_seconds: int = Field(default=300, ge=30, le=3600)
    worker_poll_interval_seconds: float = Field(default=1.0, ge=0.2, le=30.0)
    worker_batch_size: int = Field(default=25, ge=1, le=200)
    worker_lease_seconds: int = Field(default=60, ge=10, le=600)
    internal_job_secret: Optional[str] = None
    internal_job_rate_limit_max: int = Field(default=10, ge=1, le=120)
    internal_job_rate_limit_window_seconds: int = Field(default=60, ge=10, le=3600)
    internal_job_max_seconds: float = Field(default=25.0, ge=1.0, le=60.0)
    refund_retry_max_attempts: int = Field(default=5, ge=1, le=20)
    refund_retry_base_delay_seconds: int = Field(default=5, ge=1, le=300)
    refund_retry_max_delay_seconds: int = Field(default=300, ge=5, le=3600)

    vapid_public_key: Optional[str] = None
    vapid_private_key: Optional[str] = None
    vapid_subject: Optional[str] = None
    push_subscription_encryption_key: Optional[str] = None
    notification_batch_size: int = Field(default=50, ge=1, le=200)
    notification_lease_seconds: int = Field(default=30, ge=5, le=300)
    notification_retry_max_attempts: int = Field(default=6, ge=1, le=20)
    notification_retry_base_delay_seconds: int = Field(default=5, ge=1, le=300)
    notification_retry_max_delay_seconds: int = Field(default=300, ge=5, le=3600)
    push_subscriptions_per_user_limit: int = Field(default=10, ge=1, le=50)
    push_subscribe_rate_limit_max: int = Field(default=20, ge=1, le=200)
    push_unsubscribe_rate_limit_max: int = Field(default=20, ge=1, le=200)
    push_http_timeout_seconds: float = Field(default=10.0, ge=1.0, le=30.0)
    realtime_http_timeout_seconds: float = Field(default=5.0, ge=1.0, le=30.0)
    push_allowed_host_patterns: str = DEFAULT_PUSH_ALLOWED_HOST_PATTERNS
    notification_retention_days: int = Field(default=30, ge=1, le=365)
    push_revoked_retention_days: int = Field(default=90, ge=1, le=365)

    pan_encryption_key: Optional[str] = None
    pan_hmac_key: Optional[str] = None
    require_fssai_verified_for_orders: bool = False
    vendor_documents_bucket: str = "vendor-documents"
    vendor_invite_default_ttl_hours: int = Field(default=72, ge=1, le=720)

    @property
    def cors_origin_list(self) -> List[str]:
        origins: list[str] = []
        for raw in self.cors_origins.split(","):
            origin = raw.strip()
            if not origin:
                continue
            if "*" in origin:
                raise ValueError(
                    "CORS_ORIGINS must not contain wildcard '*'. Use exact http(s):// origins."
                )
            parsed = urlparse(origin)
            if (
                parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.path
                or parsed.params
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    f"Invalid CORS origin '{origin}': must be an exact origin (e.g. https://bitelane.pages.dev) without trailing slash or path."
                )
            origins.append(origin)
        return origins

    @property
    def push_allowed_host_pattern_list(self) -> tuple[str, ...]:
        return parse_push_allowed_host_patterns(self.push_allowed_host_patterns)

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() in {"prod", "production"}


def parse_vapid_private_key(private_key: str) -> Vapid02:
    """Parse a raw/DER base64url or PEM ECDSA P-256 VAPID private key."""
    priv_clean = private_key.strip()
    if not priv_clean:
        raise ValueError("VAPID_PRIVATE_KEY must not be empty.")

    try:
        if "BEGIN" in priv_clean:
            normalized_pem = priv_clean.replace("\\n", "\n").encode("utf-8")
            loaded_priv = serialization.load_pem_private_key(normalized_pem, password=None)
            if not isinstance(loaded_priv, ec.EllipticCurvePrivateKey) or not isinstance(
                loaded_priv.curve, ec.SECP256R1
            ):
                raise ValueError("VAPID_PRIVATE_KEY must be an ECDSA P-256 private key.")
            vapid = Vapid02.from_pem(normalized_pem)
        else:
            if not _BASE64URL_RE.fullmatch(priv_clean):
                raise ValueError("VAPID_PRIVATE_KEY is not valid base64url or PEM.")
            vapid = Vapid02.from_string(priv_clean)
    except ValueError:
        raise
    except Exception as error:
        raise ValueError("VAPID_PRIVATE_KEY could not be parsed as an ECDSA P-256 key.") from error

    if not isinstance(vapid.public_key, ec.EllipticCurvePublicKey) or not isinstance(
        vapid.public_key.curve, ec.SECP256R1
    ):
        raise ValueError("VAPID_PRIVATE_KEY must use the ECDSA P-256 curve.")
    return vapid


def validate_vapid_key_pair(public_key: str, private_key: str) -> None:
    """Validate that VAPID public and private keys are valid matching ECDSA P-256 keys."""
    pub_clean = public_key.strip()
    priv_clean = private_key.strip()
    if not pub_clean or not priv_clean:
        raise ValueError("VAPID_PUBLIC_KEY and VAPID_PRIVATE_KEY must not be empty.")
    if not _BASE64URL_RE.fullmatch(pub_clean):
        raise ValueError("VAPID_PUBLIC_KEY is not valid base64url.")

    pub_padding = "=" * (-len(pub_clean) % 4)
    try:
        pub_bytes = base64.urlsafe_b64decode(pub_clean + pub_padding)
    except (binascii.Error, ValueError) as error:
        raise ValueError("VAPID_PUBLIC_KEY is not valid base64url.") from error

    if len(pub_bytes) != 65 or pub_bytes[0] != 0x04:
        raise ValueError(
            "VAPID_PUBLIC_KEY must be a 65-byte uncompressed P-256 public key."
        )
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), pub_bytes)
    except ValueError as error:
        raise ValueError("VAPID_PUBLIC_KEY is not a valid P-256 EC public point.") from error

    vapid = parse_vapid_private_key(priv_clean)
    derived_bytes = vapid.public_key.public_bytes(
        serialization.Encoding.X962,
        serialization.PublicFormat.UncompressedPoint,
    )
    if derived_bytes != pub_bytes:
        raise ValueError("VAPID_PUBLIC_KEY does not match VAPID_PRIVATE_KEY.")


def validate_notification_settings(settings: Settings) -> list[str]:
    """Validate notification encryption, VAPID, and Realtime transport settings.

    Raises RuntimeError on invalid production secrets or partial configuration so
    misconfigured production services fail closed at startup; returns actionable
    warning strings in non-production environments.
    """
    warnings: list[str] = []
    enc_key = (settings.push_subscription_encryption_key or "").strip()
    pickup_secret = (settings.pickup_code_secret or "").strip()

    if enc_key and pickup_secret and enc_key == pickup_secret:
        raise RuntimeError(
            "PUSH_SUBSCRIPTION_ENCRYPTION_KEY must differ from PICKUP_CODE_SECRET."
        )

    vapid_fields = (
        bool((settings.vapid_public_key or "").strip()),
        bool((settings.vapid_private_key or "").strip()),
        bool((settings.vapid_subject or "").strip()),
    )
    if any(vapid_fields) and not all(vapid_fields):
        msg = (
            "Incomplete VAPID configuration: VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY, "
            "and VAPID_SUBJECT must all be set together."
        )
        if settings.is_production:
            raise RuntimeError(msg)
        warnings.append(msg)

    vapid_subject = (settings.vapid_subject or "").strip()
    if vapid_subject and not (
        vapid_subject.startswith("mailto:") or vapid_subject.startswith("https://")
    ):
        raise RuntimeError("VAPID_SUBJECT must start with 'mailto:' or 'https://'.")

    if all(vapid_fields):
        try:
            validate_vapid_key_pair(
                settings.vapid_public_key or "",
                settings.vapid_private_key or "",
            )
        except ValueError as error:
            if settings.is_production:
                raise RuntimeError(str(error)) from error
            warnings.append(str(error))

    if settings.is_production:
        if not enc_key:
            raise RuntimeError(
                "PUSH_SUBSCRIPTION_ENCRYPTION_KEY must be configured in production."
            )
        supabase_url = (settings.supabase_url or "").strip().lower()
        if supabase_url and not supabase_url.startswith("https://"):
            raise RuntimeError("SUPABASE_URL must use HTTPS in production.")
    elif not enc_key:
        warnings.append(
            "PUSH_SUBSCRIPTION_ENCRYPTION_KEY is unset; using non-production fallback key."
        )

    try:
        allowlist = parse_push_allowed_host_patterns(settings.push_allowed_host_patterns)
    except ValueError as error:
        raise RuntimeError(str(error)) from error

    if not allowlist:
        msg = (
            "PUSH_ALLOWED_HOST_PATTERNS is empty; all Web Push endpoints will fail closed "
            "(set supported push hosts or '*' only as an explicit opt-out)."
        )
        if settings.is_production:
            raise RuntimeError(msg)
        warnings.append(msg)

    return warnings


def validate_auth_and_database_settings(settings: Settings) -> list[str]:
    """Validate SUPABASE_URL and DATABASE_URL formatting without exposing secrets.

    Raises RuntimeError on invalid/placeholder settings in production so
    misconfigured deployments fail closed at startup; returns actionable warning
    messages in non-production environments.
    """
    warnings: list[str] = []

    raw_supa = (settings.supabase_url or "").strip()
    supa_ref: Optional[str] = None
    if not raw_supa:
        msg = "SUPABASE_URL is unset; authenticated endpoints will return 503."
        if settings.is_production:
            raise RuntimeError(msg)
        warnings.append(msg)
    elif "=" in raw_supa or any(ch.isspace() for ch in raw_supa):
        msg = "SUPABASE_URL appears malformed (contains '=' or whitespace); JWT JWKS verification will fail."
        if settings.is_production:
            raise RuntimeError(msg)
        warnings.append(msg)
    else:
        parsed = urlparse(raw_supa)
        host = (parsed.hostname or "").lower()
        allowed_schemes = {"https"} if settings.is_production else {"https", "http"}
        if parsed.scheme.lower() not in allowed_schemes or not host:
            msg = "SUPABASE_URL must be a valid Supabase project URL."
            if settings.is_production:
                raise RuntimeError(msg)
            warnings.append(msg)
        elif host == "your-project.supabase.co" or "your-project" in host:
            msg = (
                "SUPABASE_URL still uses placeholder hostname 'your-project.supabase.co'; "
                "set SUPABASE_URL in backend/.env to your real project URL."
            )
            if settings.is_production:
                raise RuntimeError(msg)
            warnings.append(msg)
        elif host.endswith(".supabase.co"):
            supa_ref = host.split(".")[0]

    raw_db = (settings.database_url or "").strip()
    if raw_db:
        if raw_db.startswith("DATABASE_URL="):
            msg = "DATABASE_URL contains an embedded 'DATABASE_URL=' prefix."
            if settings.is_production:
                raise RuntimeError(msg)
            warnings.append(msg)
        else:
            try:
                parsed_db = make_url(raw_db)
            except Exception:
                msg = "DATABASE_URL could not be parsed as a valid SQLAlchemy URL."
                if settings.is_production:
                    raise RuntimeError(msg)
                warnings.append(msg)
            else:
                db_host = (parsed_db.host or "").lower()
                db_user = parsed_db.username or ""
                if db_host.endswith(".pooler.supabase.com"):
                    if "." not in db_user:
                        msg = (
                            "DATABASE_URL uses a Supabase pooler host without a project-qualified "
                            "username (expected 'postgres.<project_ref>')."
                        )
                        if settings.is_production:
                            raise RuntimeError(msg)
                        warnings.append(msg)
                    elif supa_ref:
                        pooler_ref = db_user.split(".", 1)[1]
                        if pooler_ref != supa_ref:
                            msg = (
                                "SUPABASE_URL project ref does not match DATABASE_URL "
                                "pooler username project ref."
                            )
                            if settings.is_production:
                                raise RuntimeError(msg)
                            warnings.append(msg)

    return warnings


def validate_hosting_and_payment_settings(settings: Settings) -> list[str]:
    """Validate CORS origins and LIVE_PAYMENTS safety invariants."""
    warnings: list[str] = []
    origins = settings.cors_origin_list
    if settings.is_production and not origins:
        raise RuntimeError(
            "CORS_ORIGINS must be configured with exact origin(s) in production."
        )

    rzp_key = (settings.razorpay_key_id or "").strip()
    if not settings.live_payments and rzp_key.startswith("rzp_live_"):
        raise RuntimeError(
            "LIVE_PAYMENTS=false forbids live Razorpay keys (rzp_live_*). Use rzp_test_* keys."
        )
    return warnings


@lru_cache
def get_settings() -> Settings:
    return Settings()
