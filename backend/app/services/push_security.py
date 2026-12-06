import base64
import binascii
import contextvars
import hashlib
import hmac
import ipaddress
import socket
import sys
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import requests
from cryptography.fernet import Fernet, InvalidToken
from requests.adapters import BaseAdapter, HTTPAdapter
from urllib3.connection import HTTPSConnection
from urllib3.connectionpool import HTTPSConnectionPool
from urllib3.exceptions import ConnectTimeoutError, NewConnectionError
from urllib3.util import connection as urllib3_connection

from app.core.config import (
    DEFAULT_PUSH_ALLOWED_HOST_PATTERN_LIST,
    PUSH_ALLOWLIST_WILDCARD,
    Settings,
    validate_push_allowlist_pattern,
)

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

_SocketTarget = tuple[int, int, int, tuple[Any, ...]]
_pinned_push_targets: contextvars.ContextVar[dict[str, tuple[_SocketTarget, ...]] | None] = (
    contextvars.ContextVar("bitelane_pinned_push_targets", default=None)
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
    resolved_targets: tuple[_SocketTarget, ...] = ()


def sanitize_user_agent(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(ch_word for ch_word in value.replace("\x00", " ").split())
    if not cleaned:
        return None
    return cleaned[:256]


def is_allowed_push_hostname(hostname: str, allowed_patterns: tuple[str, ...]) -> bool:
    """Match hostname strictly by exact equality or dot-prefixed domain label suffix.

    An empty allowlist fails closed (`False`). Only standalone `('*',)` permits any valid
    public hostname as an explicit opt-out. Malformed patterns raise PushEndpointValidationError.
    """
    if not allowed_patterns:
        return False

    normalized_host = hostname.strip().lower().rstrip(".")
    if (
        not normalized_host
        or normalized_host.startswith(".")
        or ".." in normalized_host
        or "." not in normalized_host
    ):
        return False

    if allowed_patterns == (PUSH_ALLOWLIST_WILDCARD,):
        return True

    validated_patterns: list[str] = []
    for raw_pattern in allowed_patterns:
        try:
            validated_patterns.append(validate_push_allowlist_pattern(raw_pattern))
        except ValueError as error:
            raise PushEndpointValidationError(str(error), retryable=False) from error

    for pattern in validated_patterns:
        if pattern.startswith("."):
            if normalized_host.endswith(pattern) and len(normalized_host) > len(pattern):
                prefix = normalized_host[: -len(pattern)]
                if prefix and not prefix.endswith("."):
                    return True
        elif normalized_host == pattern:
            return True
    return False


def _derive_push_keys(settings: Settings) -> tuple[bytes, bytes]:
    raw_secret = (settings.push_subscription_encryption_key or "").strip()
    if not raw_secret:
        if settings.is_production:
            raise PushCryptoError(
                "PUSH_SUBSCRIPTION_ENCRYPTION_KEY must be configured in production."
            )
        raw_secret = _NON_PROD_PUSH_FALLBACK_SEED

    pickup_secret = (settings.pickup_code_secret or "").strip()
    if pickup_secret and raw_secret == pickup_secret:
        raise PushCryptoError(
            "PUSH_SUBSCRIPTION_ENCRYPTION_KEY must differ from PICKUP_CODE_SECRET."
        )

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
    allowed_host_patterns: tuple[str, ...] = DEFAULT_PUSH_ALLOWED_HOST_PATTERN_LIST,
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

    if not is_allowed_push_hostname(hostname, allowed_host_patterns):
        raise PushEndpointValidationError(
            "Push endpoint hostname is not in the permitted Web Push provider allowlist."
        )

    resolved_ips: list[str] = []
    resolved_targets: list[_SocketTarget] = []
    seen_targets: set[tuple[int, str, int]] = set()
    if resolve_dns:
        try:
            addrinfo = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except socket.gaierror as error:
            raise PushEndpointValidationError(
                "Could not resolve push endpoint hostname.",
                retryable=True,
            ) from error

        for entry in addrinfo:
            family, socktype, proto, _canonname, sockaddr = entry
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
            dedup_target = (int(family), ip_str, int(sockaddr[1]))
            if dedup_target not in seen_targets:
                seen_targets.add(dedup_target)
                resolved_targets.append((int(family), int(socktype), int(proto), sockaddr))

        if not resolved_ips or not resolved_targets:
            raise PushEndpointValidationError(
                "Push endpoint hostname returned no usable public IP addresses.",
                retryable=True,
            )

    return ValidatedPushEndpoint(
        normalized_url=trimmed,
        hostname=hostname,
        port=port,
        resolved_ips=tuple(resolved_ips),
        resolved_targets=tuple(resolved_targets),
    )


class _BlockedSchemeAdapter(BaseAdapter):
    """Blocks non-HTTPS schemes before any socket activity."""

    def send(self, request, *args, **kwargs):  # type: ignore[override]
        raise PushEndpointValidationError("Push endpoint URL must use HTTPS.")

    def close(self) -> None:
        return None


class _PinnedPushHTTPSConnection(HTTPSConnection):
    """HTTPS connection connecting strictly to pre-validated public IPs without re-resolving DNS.

    Preserves `self.host` for HTTP Host, TLS SNI, and certificate hostname verification.
    """

    def _new_conn(self) -> socket.socket:
        pinned_map = _pinned_push_targets.get()
        hostname = (self.host or "").lower().rstrip(".")
        if not pinned_map or hostname not in pinned_map:
            raise PushEndpointValidationError(
                "Refusing outbound push connection without verified DNS-pinned IPs."
            )

        targets = pinned_map[hostname]
        last_error: OSError | None = None
        for family, socktype, proto, sockaddr in targets:
            candidate_ip = str(sockaddr[0])
            if not is_public_unicast_ip(candidate_ip):
                raise PushEndpointValidationError(
                    "Pinned push target IP is not a public unicast address."
                )
            sock: socket.socket | None = None
            try:
                sock = socket.socket(family, socktype, proto)
                if self.socket_options:
                    urllib3_connection._set_socket_options(sock, self.socket_options)
                if self.timeout is not None:
                    sock.settimeout(self.timeout)
                if self.source_address:
                    sock.bind(self.source_address)
                sock.connect(sockaddr)
                peer_addr = sock.getpeername()
                if not peer_addr or not is_public_unicast_ip(str(peer_addr[0])):
                    raise PushEndpointValidationError(
                        "Connected peer IP failed public unicast verification."
                    )
                sys.audit("http.client.connect", self, self.host, self.port)
                return sock
            except PushEndpointValidationError:
                if sock is not None:
                    sock.close()
                raise
            except socket.timeout as error:
                if sock is not None:
                    sock.close()
                last_error = error
            except OSError as error:
                if sock is not None:
                    sock.close()
                last_error = error

        if isinstance(last_error, socket.timeout):
            raise ConnectTimeoutError(
                self,
                f"Connection to {self.host} timed out. (connect timeout={self.timeout})",
            ) from last_error
        raise NewConnectionError(
            self,
            f"Failed to establish pinned push connection to {self.host}: {last_error}",
        ) from last_error


class _PinnedPushHTTPSConnectionPool(HTTPSConnectionPool):
    ConnectionCls = _PinnedPushHTTPSConnection


class _PinnedPushHTTPAdapter(HTTPAdapter):
    """HTTPAdapter mounting `_PinnedPushHTTPSConnectionPool` for DNS-rebinding immunity."""

    def init_poolmanager(self, connections, maxsize, block=False, **pool_kwargs) -> None:
        super().init_poolmanager(connections, maxsize, block=block, **pool_kwargs)
        self.poolmanager.pool_classes_by_scheme = {
            **self.poolmanager.pool_classes_by_scheme,
            "https": _PinnedPushHTTPSConnectionPool,
        }

    def proxy_manager_for(self, proxy, **proxy_kwargs):  # type: ignore[override]
        raise PushEndpointValidationError("Proxies are forbidden for outbound push requests.")


class SafePushRequestsSession(requests.Session):
    """Requests session enforcing single-lookup DNS pinning, strict TLS, and no redirects/proxies."""

    def __init__(
        self,
        *,
        timeout_seconds: float,
        resolve_dns: bool = True,
        allowed_host_patterns: tuple[str, ...] = DEFAULT_PUSH_ALLOWED_HOST_PATTERN_LIST,
        pin_connections: bool | None = None,
    ) -> None:
        super().__init__()
        self.trust_env = False
        self.proxies = {}
        self.max_redirects = 0
        self._timeout_seconds = timeout_seconds
        self._resolve_dns = resolve_dns
        self._allowed_host_patterns = allowed_host_patterns
        self._pin_connections = resolve_dns if pin_connections is None else pin_connections

        self.mount("http://", _BlockedSchemeAdapter())
        if self._pin_connections:
            self.mount("https://", _PinnedPushHTTPAdapter(pool_connections=1, pool_maxsize=1))

    def request(self, method: str, url: str, *args, **kwargs):  # type: ignore[override]
        if kwargs.get("verify") is False:
            raise PushEndpointValidationError("Disabling TLS verification is forbidden.")
        if kwargs.get("proxies"):
            raise PushEndpointValidationError("Custom proxies are forbidden for push delivery.")

        validated = validate_push_endpoint_url(
            url,
            resolve_dns=self._resolve_dns,
            allowed_host_patterns=self._allowed_host_patterns,
        )
        kwargs["allow_redirects"] = False
        kwargs["proxies"] = {}
        kwargs.setdefault("verify", True)
        kwargs.setdefault("timeout", self._timeout_seconds)

        token = None
        if self._pin_connections:
            token = _pinned_push_targets.set({validated.hostname: validated.resolved_targets})
        try:
            response = super().request(method, url, *args, **kwargs)
        finally:
            if token is not None:
                _pinned_push_targets.reset(token)

        if 300 <= response.status_code < 400 or response.is_redirect or response.is_permanent_redirect:
            response.close()
            raise PushEndpointValidationError(
                "Push endpoint attempted an HTTP redirect, which is forbidden.",
                retryable=False,
            )
        return response
