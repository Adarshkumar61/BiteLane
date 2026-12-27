"""Private vendor document validation (magic-byte PDF/JPG/PNG) and signed URL client."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional, Protocol
from urllib.parse import quote
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException, status

from app.core.config import Settings

MAX_VENDOR_DOCUMENT_BYTES = 5 * 1024 * 1024  # 5 MiB


@dataclass(frozen=True)
class ValidatedVendorDocument:
    content: bytes
    content_type: str
    extension: str


class VendorDocumentStorageClient(Protocol):
    def upload_object(
        self,
        *,
        bucket: str,
        object_path: str,
        content: bytes,
        content_type: str,
    ) -> None: ...

    def create_signed_url(
        self,
        *,
        bucket: str,
        object_path: str,
        expires_in_seconds: int = 120,
    ) -> str: ...

    def delete_object(
        self,
        *,
        bucket: str,
        object_path: str,
    ) -> None: ...


class HttpSupabaseVendorDocumentStorageClient:
    """Private Supabase Storage client using service-role credentials on the backend only."""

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
                detail="Document storage is temporarily unavailable.",
            ) from error
        if response.status_code >= 400:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Failed to store document in private storage.",
            )

    def create_signed_url(
        self,
        *,
        bucket: str,
        object_path: str,
        expires_in_seconds: int = 120,
    ) -> str:
        encoded_path = quote(object_path, safe="/")
        url = f"{self._base_url}/storage/v1/object/sign/{bucket}/{encoded_path}"
        try:
            response = self._client.post(
                url,
                headers=self._headers(content_type="application/json"),
                json={"expiresIn": expires_in_seconds},
            )
        except httpx.HTTPError as error:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Document storage is temporarily unavailable.",
            ) from error
        if response.status_code >= 400:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Failed to generate signed document URL.",
            )
        data = response.json()
        signed_path = data.get("signedURL") or data.get("signedUrl") or ""
        if not signed_path:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Storage did not return a signed URL.",
            )
        if signed_path.startswith("http://") or signed_path.startswith("https://"):
            return signed_path
        if signed_path.startswith("/storage/v1/"):
            return f"{self._base_url}{signed_path}"
        return f"{self._base_url}/storage/v1/{signed_path.lstrip('/')}"

    def delete_object(
        self,
        *,
        bucket: str,
        object_path: str,
    ) -> None:
        encoded_path = quote(object_path, safe="/")
        url = f"{self._base_url}/storage/v1/object/{bucket}/{encoded_path}"
        try:
            self._client.delete(url, headers=self._headers())
        except httpx.HTTPError:
            pass


def build_vendor_document_storage_client(
    settings: Settings,
) -> VendorDocumentStorageClient:
    supabase_url = (settings.supabase_url or "").strip()
    service_role_key = (settings.supabase_service_role_key or "").strip()
    if not supabase_url or not service_role_key:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Private document storage is not configured on the server.",
        )
    return HttpSupabaseVendorDocumentStorageClient(
        supabase_url=supabase_url,
        service_role_key=service_role_key,
    )


def detect_vendor_document_type(content: bytes) -> tuple[str, str]:
    """Inspect magic bytes to allow only PDF, JPEG, or PNG."""
    if content.startswith(b"%PDF-"):
        return "application/pdf", "pdf"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", "jpg"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", "png"
    raise HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail="Only PDF, JPG, and PNG documents are allowed (checked by file content).",
    )


def validate_uploaded_vendor_document(content: bytes) -> ValidatedVendorDocument:
    if not content:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Uploaded document is empty.",
        )
    if len(content) > MAX_VENDOR_DOCUMENT_BYTES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Document exceeds the 5 MB size limit.",
        )
    content_type, extension = detect_vendor_document_type(content)
    return ValidatedVendorDocument(
        content=content,
        content_type=content_type,
        extension=extension,
    )


def build_vendor_document_object_path(restaurant_id: UUID, extension: str) -> str:
    return f"vendors/{restaurant_id}/fssai/{uuid4().hex}.{extension}"
