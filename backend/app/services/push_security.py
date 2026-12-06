import base64
import binascii
import hashlib
import hmac
import ipaddress
import socket
from dataclasses import dataclass
from urllib.parse import urlsplit
from uuid import UUID

import requests
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import Settings

_NON_PROD_PUSH_FALLBACK_SEED = "bitelane-nonprod-push-encryption-secret-do-not-use-in-prod"
_HASH_DOMAIN = b"bitelane-push-endpoint-hmac-v1"
_ENCRYPT_DOMAIN = b"bitelane-push-subscription-fernet-v1"

_BLOCKED_HOSTNAME_SUFFIXES = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".arpa",
    ".home",
    ".corp",
    ".lan",
)
_BLOCKED_EXACT_HOSTNAMES = {
    "localhost",
    "metadata",
    "metadata.google.internal",
}
_NON_PUBLIC_V4_NETWORKS = (
    ipaddress.ip_network("100.64.0.0/10"),  # RFC 6598 CGNAT
    ipaddress.ip_network("192.0.2.0/24"),   # TEST-NET-1
    ipaddress.ip_network("198.18.0.0/15"),  # Benchmarking
    ipaddress.ip_network("198.51.100.0/24"),  # TEST-NET-2
    ipaddress.ip_network("203.0.113.0/24"),   # TEST-NET-3
)
_NON_PUBLIC_V6_NETWORKS = (
    ipaddress.ip_network("2001:db8::/32"),
)


class PushCryptoError(RuntimeError):
    """Raised when push subscription encryption keys or ciphertexts fail validation."""


class PushEndpointValidationError(ValueError):
    """Raised when a Web Push subscription endpoint or key violates safety rules."""

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class ValidatedPushEndpoint:
    normalized_url: str
    hostname: str
    port: int
    resolved_ips: tuple[str, ...]


def _derive_push_keys(settings: Settings) -> tuple[bytes, bytes]:
    raw_secret = (settings.push_subscription_encryption_key or "").strip()
    if not raw_secret:
        if settings.is_production:
            raise PushCryptoError(
                "PUSH_SUBSCRIPTION_ENCRYPTION_KEY must be configured in production."
            )
        raw_secret = _NON_PROD_PUSH_FALLBACK_SEED

    master = hashlib.sha256(raw_secret.encode("utf-8")).digest()
    hash_key = hmac.new(master, _HASH_DOMAIN, hashlib.sha256).digest()
    enc_key = hmac.new(master, _ENCRYPT_DOMAIN, hashlib.sha256).digest()
    return hash_key, enc_key


def require_push_crypto_ready(settings: Settings) -> None:
    _derive_push_keys(settings)


def hash_push_endpoint(endpoint: str, settings: Settings) -> str:
    hash_key, _ = _derive_push_keys(settings)
    normalized = endpoint.strip()
    return hmac.new(hash_key, normalized.encode("utf-8"), hashlib.sha256).hexdigest()


def encrypt_push_field(
    user_id: UUID,
    field_name: str,
    plaintext: str,
    settings: Settings,
) -> str:
    _, enc_key = _derive_push_keys(settings)
    fernet = Fernet(base64.urlsafe_b64encode(enc_key))
    bound_payload = f"{user_id}:{field_name}:{plaintext}".encode("utf-8")
    return fernet.encrypt(bound_payload).decode("ascii")


def decrypt_push_field(
    user_id: UUID,
    field_name: str,
    ciphertext: str,
    settings: Settings,
) -> str:
    _, enc_key = _derive_push_keys(settings)
    fernet = Fernet(base64.urlsafe_b64encode(enc_key))
    try:
        decoded = fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError) as error:
        raise PushCryptoError("Stored push subscription field could not be decrypted.") from error

    prefix = f"{user_id}:{field_name}:"
    if not decoded.startswith(prefix):
        raise PushCryptoError("Stored push subscription field binding mismatch.")
    return decoded[len(prefix) :]


def _decode_base64url(value: str) -> bytes:
    cleaned = value.strip()
    if not cleaned:
        raise PushEndpointValidationError("Push key must not be empty.")
    padding = "=" * (-len(cleaned) % 4)
    try:
        return base64.urlsafe_b64decode(cleaned + padding)
    except (binascii.Error, ValueError) as error:
        raise PushEndpointValidationError("Push key is not valid base64url.") from error


def validate_push_keys(*, p256dh: str, auth: str) -> tuple[str, str]:
    p256dh_clean = p256dh.strip()
    auth_clean = auth.strip()

    p256dh_bytes = _decode_base64url(p256dh_clean)
    if len(p256dh_bytes) != 65 or p256dh_bytes[0] != 0x04:
        raise PushEndpointValidationError(
            "Invalid p256dh key: expected an uncompressed 65-byte P-256 public key."
        )

    auth_bytes = _decode_base64url(auth_clean)
    if len(auth_bytes) != 16:
        raise PushEndpointValidationError(
            "Invalid auth key: expected a 16-byte Web Push authentication secret."
        )

    return p256dh_clean, auth_clean


def is_public_unicast_ip(raw_ip: str) -> bool:
    try:
        parsed = ipaddress.ip_address(raw_ip.split("%", 1)[0])
    except ValueError:
        return False

    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        parsed = parsed.ipv4_mapped

    if (
        not parsed.is_global
        or parsed.is_private
        or parsed.is_loopback
        or parsed.is_link_local
        or parsed.is_multicast
        or parsed.is_reserved
        or parsed.is_unspecified
    ):
        return False

    if isinstance(parsed, ipaddress.IPv4Address):
        return not any(parsed in net for net in _NON_PUBLIC_V4_NETWORKS)
    return not any(parsed in net for net in _NON_PUBLIC_V6_NETWORKS)


def _is_ip_or_numeric_host(hostname: str) -> bool:
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        pass

    try:
        socket.inet_aton(hostname)
        return True
    except OSError:
        pass

    labels = [label for label in hostname.split(".") if label]
    if not labels:
        return True
    if labels[-1].isdigit():
        return True
    return False


def validate_push_endpoint_url(
    endpoint: str,
    *,
    resolve_dns: bool = False,
) -> ValidatedPushEndpoint:
    trimmed = endpoint.strip()
    if not trimmed or len(trimmed) > 2048:
        raise PushEndpointValidationError(
            "Push endpoint URL must be between 1 and 2048 characters."
        )
    if any(ord(ch) <= 0x20 or ord(ch) == 0x7F for ch in trimmed):
        raise PushEndpointValidationError("Push endpoint URL contains invalid characters.")

    parsed = urlsplit(trimmed)
    if parsed.scheme.lower() != "https":
        raise PushEndpointValidationError("Push endpoint URL must use HTTPS.")
    if parsed.username is not None or parsed.password is not None:
        raise PushEndpointValidationError(
            "Push endpoint URL must not include embedded credentials."
        )
    if not parsed.netloc or not parsed.hostname:
        raise PushEndpointValidationError("Push endpoint URL must include a hostname.")
    if parsed.fragment:
        raise PushEndpointValidationError("Push endpoint URL must not contain a fragment.")

    try:
        port = parsed.port or 443
    except ValueError as error:
        raise PushEndpointValidationError("Push endpoint URL port is invalid.") from error

    if port != 443:
        raise PushEndpointValidationError("Push endpoint URL must use default HTTPS port 443.")

    hostname = parsed.hostname.lower().rstrip(".")
    if (
        not hostname
        or hostname in _BLOCKED_EXACT_HOSTNAMES
        or any(hostname.endswith(suffix) for suffix in _BLOCKED_HOSTNAME_SUFFIXES)
        or _is_ip_or_numeric_host(hostname)
        or "." not in hostname
    ):
        raise PushEndpointValidationError(
            "Push endpoint hostname is not a permitted public domain."
        )

    resolved_ips: list[str] = []
    if resolve_dns:
        try:
            addrinfo = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except socket.gaierror as error:
            raise PushEndpointValidationError(
                "Could not resolve push endpoint hostname.",
                retryable=True,
            ) from error

        for entry in addrinfo:
            sockaddr = entry[4]
            if not sockaddr:
                continue
            ip_str = str(sockaddr[0])
            if not is_public_unicast_ip(ip_str):
                raise PushEndpointValidationError(
                    "Push endpoint resolves to a non-public IP address.",
                    retryable=False,
                )
            if ip_str not in resolved_ips:
                resolved_ips.append(ip_str)

        if not resolved_ips:
            raise PushEndpointValidationError(
                "Push endpoint hostname returned no usable public IP addresses.",
                retryable=True,
            )

    return ValidatedPushEndpoint(
        normalized_url=trimmed,
        hostname=hostname,
        port=port,
        resolved_ips=tuple(resolved_ips),
    )


class SafePushRequestsSession(requests.Session):
    """Requests session blocking redirects and non-public SSRF destinations."""

    def __init__(self, *, timeout_seconds: float, resolve_dns: bool = True) -> None:
        super().__init__()
        self.max_redirects = 0
        self._timeout_seconds = timeout_seconds
        self._resolve_dns = resolve_dns

    def request(self, method: str, url: str, *args, **kwargs):  # type: ignore[override]
        validate_push_endpoint_url(url, resolve_dns=self._resolve_dns)
        kwargs["allow_redirects"] = False
        kwargs.setdefault("timeout", self._timeout_seconds)
        response = super().request(method, url, *args, **kwargs)
        if 300 <= response.status_code < 400 or response.is_redirect or response.is_permanent_redirect:
            response.close()
            raise PushEndpointValidationError(
                "Push endpoint attempted an HTTP redirect, which is forbidden.",
                retryable=False,
            )
        return response
