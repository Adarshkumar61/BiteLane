"""Server-side validation, upload, and safe orphan cleanup for restaurant menu images."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional, Protocol
from urllib.parse import quote, urlparse
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException, status

from app.core.config import Settings

logger = logging.getLogger("bitelane.menu_images")

MENU_IMAGES_BUCKET = "menu-images"
MAX_MENU_IMAGE_BYTES = 2 * 1024 * 1024  # Matches Supabase menu-images bucket limit (2 MiB).

_MIME_TO_EXTENSION: dict[str, str] = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}


class MenuImageStorageClient(Protocol):
    def upload_object(
        self,
        *,
        bucket: str,
        object_path: str,
        content: bytes,
        content_type: str,
    ) -> None: ...

    def delete_object(
        self,
        *,
        bucket: str,
        object_path: str,
    ) -> None: ...


@dataclass(frozen=True)
class ValidatedMenuImage:
    content: bytes
    content_type: str
    extension: str


class HttpSupabaseMenuImageStorageClient:
    """Storage client backed by Supabase Storage REST API with service-role credentials."""

    def __init__(
        self,
        *,
        supabase_url: str,
        service_role_key: str,
        timeout_seconds: float = 15.0,
        transport: Optional[httpx.BaseTransport] = None,
    ) -> None:
        self._base_url = supabase_url.rstrip("/")
        self._service_role_key = service_role_key
        self._client = httpx.Client(
            timeout=timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    def _headers(self, *, content_type: Optional[str] = None) -> dict[str, str]:
        headers = {
            "apikey": self._service_role_key,
            "Authorization": f"Bearer {self._service_role_key}",
        }
        if content_type is not None:
            headers["Content-Type"] = content_type
            headers["x-upsert"] = "false"
        return headers

    def upload_object(
        self,
        *,
        bucket: str,
        object_path: str,
        content: bytes,
        content_type: str,
    ) -> None:
        encoded_path = quote(object_path, safe="/")
        url = f"{self._base_url}/storage/v1/object/{bucket}/{encoded_path}"
        try:
            response = self._client.post(
                url,
                headers=self._headers(content_type=content_type),
                content=content,
            )
        except httpx.HTTPError as error:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Image storage service is temporarily unavailable.",
            ) from error
        if response.status_code not in {200, 201}:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Menu image could not be stored.",
            )

    def delete_object(
        self,
        *,
        bucket: str,
        object_path: str,
    ) -> None:
        encoded_path = quote(object_path, safe="/")
        url = f"{self._base_url}/storage/v1/object/{bucket}/{encoded_path}"
        response = self._client.delete(url, headers=self._headers())
        if response.status_code not in {200, 204, 404}:
            raise RuntimeError(
                f"Unexpected storage delete status {response.status_code} for {object_path}"
            )

    def close(self) -> None:
        self._client.close()


def detect_supported_image_mime(content: bytes) -> Optional[str]:
    """Detect JPEG, PNG, or WebP from actual file header bytes (magic numbers)."""
    if len(content) >= 3 and content[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if len(content) >= 8 and content[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_uploaded_menu_image(
    *,
    content: bytes,
    declared_content_type: Optional[str],
) -> ValidatedMenuImage:
    if not content:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Uploaded image file is empty.",
        )
    if len(content) > MAX_MENU_IMAGE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail="Menu image must be 2 MB or smaller.",
        )

    detected_mime = detect_supported_image_mime(content)
    if detected_mime is None:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail="Only JPEG, PNG, and WebP images are supported.",
        )

    if declared_content_type:
        cleaned_declared = declared_content_type.split(";", 1)[0].strip().lower()
        if cleaned_declared and cleaned_declared != "application/octet-stream":
            normalized_declared = (
                "image/jpeg" if cleaned_declared == "image/jpg" else cleaned_declared
            )
            if normalized_declared != detected_mime:
                raise HTTPException(
                    status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
                    detail="Image file contents do not match its declared media type.",
                )

    return ValidatedMenuImage(
        content=content,
        content_type=detected_mime,
        extension=_MIME_TO_EXTENSION[detected_mime],
    )


def build_menu_image_object_path(restaurant_id: UUID, extension: str) -> str:
    """Generate a collision-free, server-controlled object path scoped to the restaurant."""
    return f"{restaurant_id}/items/{uuid4().hex}.{extension}"


def build_public_menu_image_url(settings: Settings, object_path: str) -> str:
    if not settings.supabase_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Image storage is not configured.",
        )
    base_url = settings.supabase_url.rstrip("/")
    return f"{base_url}/storage/v1/object/public/{MENU_IMAGES_BUCKET}/{object_path}"


def is_valid_managed_object_path_for_restaurant(
    object_path: str,
    restaurant_id: UUID,
) -> bool:
    if (
        not object_path
        or "\\" in object_path
        or ".." in object_path
        or "\x00" in object_path
    ):
        return False
    parts = object_path.split("/")
    if len(parts) != 3:
        return False
    folder_id, subfolder, filename = parts
    if folder_id != str(restaurant_id) or subfolder != "items" or not filename:
        return False
    stem, sep, ext = filename.partition(".")
    if not sep or ext not in {"jpg", "png", "webp"}:
        return False
    return stem.isalnum() and len(stem) <= 64


def extract_managed_menu_image_path(
    image_url: Optional[str],
    restaurant_id: UUID,
    settings: Settings,
) -> Optional[str]:
    """Return the Storage object path only if image_url belongs to this restaurant in menu-images."""
    if not image_url or not settings.supabase_url:
        return None
    expected_base = urlparse(settings.supabase_url.rstrip("/"))
    parsed = urlparse(image_url)
    if (
        parsed.scheme != expected_base.scheme
        or parsed.netloc != expected_base.netloc
        or parsed.query
        or parsed.fragment
    ):
        return None
    prefix = f"/storage/v1/object/public/{MENU_IMAGES_BUCKET}/"
    if not parsed.path.startswith(prefix):
        return None
    object_path = parsed.path[len(prefix):]
    if not is_valid_managed_object_path_for_restaurant(object_path, restaurant_id):
        return None
    return object_path
