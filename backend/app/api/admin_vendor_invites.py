"""Admin endpoints for single-use, expiring vendor onboarding invite links."""

from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.auth.dependencies import get_admin_profile
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models import Profile, VendorInvite, VendorType

router = APIRouter(prefix="/admin/vendor-invites", tags=["admin"])


class VendorInviteCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    vendor_type_hint: Optional[VendorType] = None
    expires_in_hours: Optional[int] = Field(default=None, ge=1, le=720)


class VendorInviteCreatedResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    invite_token: str
    invite_path: str
    vendor_type_hint: Optional[str] = None
    expires_at: datetime
    created_at: datetime


class VendorInviteSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    vendor_type_hint: Optional[str] = None
    expires_at: datetime
    used_at: Optional[datetime] = None
    used_by: Optional[UUID] = None
    restaurant_id: Optional[UUID] = None
    created_at: datetime


def hash_invite_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.strip().encode("utf-8")).hexdigest()


@router.post(
    "",
    response_model=VendorInviteCreatedResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_vendor_invite(
    payload: VendorInviteCreateRequest,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> VendorInviteCreatedResponse:
    set_no_store_headers(response)
    ttl_hours = payload.expires_in_hours or settings.vendor_invite_default_ttl_hours
    raw_token = secrets.token_urlsafe(32)
    token_hash = hash_invite_token(raw_token)
    expires_at = datetime.now(timezone.utc) + timedelta(hours=ttl_hours)

    invite = VendorInvite(
        token_hash=token_hash,
        vendor_type_hint=payload.vendor_type_hint.value if payload.vendor_type_hint else None,
        created_by=admin.id,
        expires_at=expires_at,
    )
    db.add(invite)
    db.commit()
    db.refresh(invite)

    return VendorInviteCreatedResponse(
        id=invite.id,
        invite_token=raw_token,
        invite_path=f"/partner/apply#invite={raw_token}",
        vendor_type_hint=invite.vendor_type_hint,
        expires_at=invite.expires_at,
        created_at=invite.created_at,
    )


@router.get("", response_model=list[VendorInviteSummaryResponse])
def list_vendor_invites(
    response: Response,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> list[VendorInviteSummaryResponse]:
    set_no_store_headers(response)
    rows = db.scalars(
        select(VendorInvite)
        .order_by(VendorInvite.created_at.desc(), VendorInvite.id)
        .offset(offset)
        .limit(limit)
    ).all()
    return [VendorInviteSummaryResponse.model_validate(row) for row in rows]
