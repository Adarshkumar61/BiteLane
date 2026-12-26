import re
import unicodedata
from datetime import datetime
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.auth.dependencies import get_current_profile, get_customer_profile
from app.db.session import get_db
from app.models import (
    Profile,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
    VendorType,
)

router = APIRouter(tags=["restaurant-applications"])


_PAN_PATTERN = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_FSSAI_PATTERN = re.compile(r"^[0-9]{14}$")
_GST_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")


class RestaurantApplicationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    vendor_type: VendorType = VendorType.RESTAURANT
    description: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=32)
    owner_full_name: Optional[str] = Field(default=None, max_length=120)
    fssai_number: Optional[str] = Field(default=None, max_length=32)
    pan_number: Optional[str] = Field(default=None, max_length=20)
    gst_number: Optional[str] = Field(default=None, max_length=32)

    @field_validator("pan_number")
    @classmethod
    def _validate_pan(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value:
            return None
        normalized = value.replace(" ", "").upper()
        if not _PAN_PATTERN.match(normalized):
            raise ValueError("Enter a valid 10-character PAN (e.g. ABCDE1234F).")
        return normalized

    @field_validator("fssai_number")
    @classmethod
    def _validate_fssai(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value:
            return None
        normalized = value.replace(" ", "")
        if not _FSSAI_PATTERN.match(normalized):
            raise ValueError("Enter a valid 14-digit FSSAI license number.")
        return normalized

    @field_validator("gst_number")
    @classmethod
    def _validate_gst(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value:
            return None
        normalized = value.replace(" ", "").upper()
        if not _GST_PATTERN.match(normalized):
            raise ValueError("Enter a valid 15-character GSTIN.")
        return normalized


class RestaurantApplicationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    vendor_type: str
    description: Optional[str]
    address: Optional[str]
    phone: Optional[str]
    owner_full_name: Optional[str] = None
    fssai_number: Optional[str] = None
    pan_number: Optional[str] = None
    gst_number: Optional[str] = None
    vendor_type_verified_at: Optional[datetime] = None
    status: str
    created_at: datetime
    updated_at: datetime


def _make_slug(name: str) -> str:
    normalized = unicodedata.normalize("NFKC", name).casefold()
    slug_parts: list[str] = []
    separator = False

    for character in normalized:
        if character.isalnum():
            if separator and slug_parts:
                slug_parts.append("-")
            slug_parts.append(character)
            separator = False
        else:
            separator = True

    slug = "".join(slug_parts)[:200].strip("-")
    if not slug:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Restaurant name must contain a letter or number.",
        )
    return slug


@router.post(
    "/restaurant-applications",
    response_model=RestaurantApplicationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_restaurant_application(
    application: RestaurantApplicationCreate,
    profile: Profile = Depends(get_customer_profile),
    db: Session = Depends(get_db),
) -> RestaurantApplicationResponse:
    with db.no_autoflush:
        existing_vendor_id = db.scalar(
            select(RestaurantMember.id)
            .join(Restaurant, Restaurant.id == RestaurantMember.restaurant_id)
            .where(
                RestaurantMember.user_id == profile.id,
                Restaurant.status != RestaurantStatus.REJECTED.value,
            )
            .limit(1)
        )
    if existing_vendor_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An existing shop or restaurant membership conflicts with registering another business. Only one vendor per account is allowed.",
        )

    restaurant = Restaurant(
        name=application.name,
        slug=_make_slug(application.name),
        vendor_type=application.vendor_type.value,
        description=application.description,
        address=application.address,
        phone=application.phone,
        owner_full_name=application.owner_full_name or None,
        fssai_number=application.fssai_number or None,
        pan_number=application.pan_number or None,
        gst_number=application.gst_number or None,
        status=RestaurantStatus.PENDING.value,
    )
    db.add(restaurant)

    try:
        db.flush()
        db.add(
            RestaurantMember(
                restaurant_id=restaurant.id,
                user_id=profile.id,
                role=RestaurantMemberRole.OWNER.value,
                is_active_owner=True,
            )
        )
        db.flush()
        db.refresh(restaurant)
        response = RestaurantApplicationResponse.model_validate(restaurant)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        constraint_name = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        orig_text = str(error.orig)
        if (
            constraint_name == "uq_restaurant_members_active_owner_user"
            or "uq_restaurant_members_active_owner_user" in orig_text
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An existing shop or restaurant membership conflicts with registering another business. Only one vendor per account is allowed.",
            ) from error
        if (
            constraint_name in {"uq_restaurants_slug", "restaurants_slug_key"}
            or "uq_restaurants_slug" in orig_text
            or "restaurants.slug" in orig_text
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A restaurant with this name or slug already exists.",
            ) from error
        raise
    except SQLAlchemyError:
        db.rollback()
        raise

    return response


@router.get(
    "/restaurant-applications/mine",
    response_model=list[RestaurantApplicationResponse],
)
def list_my_restaurant_applications(
    response: Response,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
) -> list[RestaurantApplicationResponse]:
    set_no_store_headers(response)
    statement = (
        select(Restaurant)
        .join(RestaurantMember, RestaurantMember.restaurant_id == Restaurant.id)
        .where(
            RestaurantMember.user_id == profile.id,
            RestaurantMember.role == RestaurantMemberRole.OWNER.value,
        )
        .order_by(Restaurant.created_at.desc(), Restaurant.id)
    )
    return [
        RestaurantApplicationResponse.model_validate(restaurant)
        for restaurant in db.scalars(statement).all()
    ]
