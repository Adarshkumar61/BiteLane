import unicodedata
from datetime import datetime
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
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


class RestaurantApplicationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    vendor_type: VendorType = VendorType.RESTAURANT
    description: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=32)


class RestaurantApplicationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    vendor_type: str
    description: Optional[str]
    address: Optional[str]
    phone: Optional[str]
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
    restaurant = Restaurant(
        name=application.name,
        slug=_make_slug(application.name),
        vendor_type=application.vendor_type.value,
        description=application.description,
        address=application.address,
        phone=application.phone,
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
            )
        )
        db.flush()
        db.refresh(restaurant)
        response = RestaurantApplicationResponse.model_validate(restaurant)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The restaurant slug or owner membership conflicts with an existing record.",
        ) from error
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
