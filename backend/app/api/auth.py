from datetime import datetime, timezone
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_profile
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models import (
    OrderLocationType,
    Profile,
    ProfileRole,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
)
from app.services.phone_validation import normalize_indian_mobile
from app.services.rate_limit import client_ip_from_request, profile_update_rate_limiter

router = APIRouter(prefix="/auth", tags=["auth"])


def _set_no_store_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"


def is_profile_phone_verified(profile: Profile) -> bool:
    return bool(profile.verified_phone and profile.phone_verified_at)


def effective_profile_phone(profile: Profile) -> Optional[str]:
    if profile.phone and profile.phone.strip():
        return profile.phone.strip()
    if profile.verified_phone and profile.verified_phone.strip():
        return profile.verified_phone.strip()
    return None


def is_profile_complete(profile: Profile) -> bool:
    if profile.role == ProfileRole.ADMIN.value:
        return True
    return bool(
        profile.full_name
        and profile.full_name.strip()
        and effective_profile_phone(profile)
        and profile.default_location_type
        in {OrderLocationType.CAMPUS.value, OrderLocationType.OUTSIDE.value}
        and profile.default_location
        and profile.default_location.strip()
        and profile.profile_completed_at is not None
    )


class ProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    full_name: Optional[str]
    email: Optional[str]
    phone: Optional[str]
    phone_verified: bool
    verified_phone: Optional[str]
    phone_verified_at: Optional[datetime]
    default_location_type: Optional[str]
    default_location: Optional[str]
    profile_completed: bool
    profile_completed_at: Optional[datetime]
    has_restaurant_access: bool = False
    role: str


class ProfileCompletionUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    full_name: str = Field(min_length=1, max_length=200)
    phone: str = Field(min_length=1, max_length=32)
    default_location_type: OrderLocationType
    default_location: str = Field(min_length=1, max_length=500)

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, value: str) -> str:
        trimmed = " ".join(value.split())
        if not trimmed:
            raise ValueError("Full name cannot be blank.")
        if len(trimmed) > 200:
            raise ValueError("Full name cannot exceed 200 characters.")
        return trimmed

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        return normalize_indian_mobile(value)

    @field_validator("default_location")
    @classmethod
    def validate_default_location(cls, value: str) -> str:
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Location details cannot be blank.")
        if len(trimmed) > 500:
            raise ValueError("Location details cannot exceed 500 characters.")
        return trimmed


class ProfilePatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    full_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    phone: Optional[str] = Field(default=None, min_length=1, max_length=32)
    default_location_type: Optional[OrderLocationType] = None
    default_location: Optional[str] = Field(default=None, min_length=1, max_length=500)

    @field_validator("full_name")
    @classmethod
    def validate_full_name(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        trimmed = " ".join(value.split())
        if not trimmed:
            raise ValueError("Full name cannot be blank.")
        return trimmed

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        return normalize_indian_mobile(value)

    @field_validator("default_location")
    @classmethod
    def validate_default_location(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        trimmed = value.strip()
        if not trimmed:
            raise ValueError("Location details cannot be blank.")
        return trimmed


def _has_restaurant_membership(db: Session, user_id: UUID) -> bool:
    return (
        db.scalar(
            select(RestaurantMember.id)
            .join(Restaurant, Restaurant.id == RestaurantMember.restaurant_id)
            .where(
                RestaurantMember.user_id == user_id,
                Restaurant.status == RestaurantStatus.APPROVED.value,
                RestaurantMember.role.in_(
                    (
                        RestaurantMemberRole.OWNER.value,
                        RestaurantMemberRole.MANAGER.value,
                        RestaurantMemberRole.STAFF.value,
                    )
                ),
            )
            .limit(1)
        )
        is not None
    )


def _profile_response(profile: Profile, db: Session) -> ProfileResponse:
    return ProfileResponse(
        id=profile.id,
        full_name=profile.full_name,
        email=profile.email,
        phone=effective_profile_phone(profile),
        phone_verified=is_profile_phone_verified(profile),
        verified_phone=profile.verified_phone,
        phone_verified_at=profile.phone_verified_at,
        default_location_type=profile.default_location_type,
        default_location=profile.default_location,
        profile_completed=is_profile_complete(profile),
        profile_completed_at=profile.profile_completed_at,
        has_restaurant_access=_has_restaurant_membership(db, profile.id),
        role=profile.role,
    )


def _apply_unverified_phone_update(profile: Profile, normalized_phone: str) -> None:
    profile.phone = normalized_phone
    # Manual entry / Google sign-in NEVER grants phone verification.
    # If the user entered a different number than any historical OTP-verified number,
    # clear the stale legacy verification flags so the new number is accurately unverified.
    if profile.verified_phone is not None:
        try:
            existing_verified_norm = normalize_indian_mobile(profile.verified_phone)
        except ValueError:
            existing_verified_norm = None
        if existing_verified_norm != normalized_phone:
            profile.verified_phone = None
            profile.phone_verified_at = None


@router.get("/me", response_model=ProfileResponse)
def read_current_profile(
    response: Response,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
) -> ProfileResponse:
    _set_no_store_headers(response)
    return _profile_response(profile, db)


@router.put("/me/profile", response_model=ProfileResponse)
def complete_or_update_profile(
    payload: ProfileCompletionUpdateRequest,
    request: Request,
    response: Response,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ProfileResponse:
    _set_no_store_headers(response)
    client_ip = client_ip_from_request(request)
    profile_update_rate_limiter.check(
        f"{profile.id}:{client_ip}",
        max_requests=settings.profile_update_rate_limit_max,
        window_seconds=60,
        detail="Too many profile updates. Please wait before trying again.",
    )

    profile.full_name = payload.full_name
    _apply_unverified_phone_update(profile, payload.phone)
    profile.default_location_type = payload.default_location_type.value
    profile.default_location = payload.default_location
    if profile.profile_completed_at is None:
        profile.profile_completed_at = datetime.now(timezone.utc)

    try:
        db.commit()
        db.refresh(profile)
    except SQLAlchemyError:
        db.rollback()
        raise

    return _profile_response(profile, db)


@router.patch("/me/profile", response_model=ProfileResponse)
def patch_profile(
    payload: ProfilePatchRequest,
    request: Request,
    response: Response,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ProfileResponse:
    _set_no_store_headers(response)
    provided_fields = payload.model_fields_set
    if not provided_fields:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="At least one profile field is required.",
        )

    for nullable_key in ("full_name", "phone", "default_location_type", "default_location"):
        if nullable_key in provided_fields and getattr(payload, nullable_key) is None:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=f"{nullable_key} cannot be null.",
            )

    if (
        "default_location_type" in provided_fields
        and "default_location" not in provided_fields
    ) or (
        "default_location" in provided_fields
        and "default_location_type" not in provided_fields
    ):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Both default_location_type and default_location must be provided together.",
        )

    client_ip = client_ip_from_request(request)
    profile_update_rate_limiter.check(
        f"{profile.id}:{client_ip}",
        max_requests=settings.profile_update_rate_limit_max,
        window_seconds=60,
        detail="Too many profile updates. Please wait before trying again.",
    )

    if payload.full_name is not None:
        profile.full_name = payload.full_name
    if payload.phone is not None:
        _apply_unverified_phone_update(profile, payload.phone)
    if payload.default_location_type is not None and payload.default_location is not None:
        profile.default_location_type = payload.default_location_type.value
        profile.default_location = payload.default_location

    has_complete_fields = bool(
        profile.full_name
        and profile.full_name.strip()
        and effective_profile_phone(profile)
        and profile.default_location_type in {
            OrderLocationType.CAMPUS.value,
            OrderLocationType.OUTSIDE.value,
        }
        and profile.default_location
        and profile.default_location.strip()
    )
    if not has_complete_fields and profile.role != ProfileRole.ADMIN.value:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Complete name, mobile number, and default location before saving.",
        )

    if has_complete_fields and profile.profile_completed_at is None:
        profile.profile_completed_at = datetime.now(timezone.utc)

    try:
        db.commit()
        db.refresh(profile)
    except SQLAlchemyError:
        db.rollback()
        raise

    return _profile_response(profile, db)
