from datetime import datetime
from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.auth.dependencies import (
    get_approved_restaurant_member,
    get_current_profile,
)
from app.db.session import get_db
from app.models import (
    Profile,
    Restaurant,
    RestaurantMember,
    RestaurantStatus,
)

router = APIRouter(prefix="/restaurants", tags=["restaurants"])


class RestaurantMembershipResponse(BaseModel):
    id: UUID
    name: str
    status: str
    role: str


class RestaurantProfileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    description: Optional[str]
    address: Optional[str]
    phone: Optional[str]
    logo_url: Optional[str]
    status: str
    created_at: datetime
    updated_at: datetime


class RestaurantProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    description: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=32)


@router.get("/mine", response_model=list[RestaurantMembershipResponse])
def list_my_restaurants(
    response: Response,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
) -> list[RestaurantMembershipResponse]:
    set_no_store_headers(response)
    statement = (
        select(Restaurant, RestaurantMember.role)
        .join(RestaurantMember, RestaurantMember.restaurant_id == Restaurant.id)
        .where(RestaurantMember.user_id == profile.id)
        .order_by(Restaurant.name, Restaurant.id)
    )
    return [
        RestaurantMembershipResponse(
            id=restaurant.id,
            name=restaurant.name,
            status=restaurant.status,
            role=role,
        )
        for restaurant, role in db.execute(statement)
    ]


@router.get(
    "/{restaurant_id}",
    response_model=RestaurantProfileResponse,
)
def read_restaurant_profile(
    restaurant_id: UUID,
    response: Response,
    _membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> Restaurant:
    set_no_store_headers(response)
    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Restaurant not found.",
        )
    return restaurant


@router.patch(
    "/{restaurant_id}",
    response_model=RestaurantProfileResponse,
)
def update_restaurant_profile(
    restaurant_id: UUID,
    changes: RestaurantProfileUpdate,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> Restaurant:
    fields = changes.model_dump(exclude_unset=True)
    if not fields:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="At least one permitted profile field is required.",
        )
    if membership.role == "staff":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Restaurant staff cannot edit the profile.",
        )
    if "name" in fields and fields["name"] is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Restaurant name cannot be empty.",
        )
    if "name" in fields and membership.role != "owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the restaurant owner can change its name.",
        )

    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Restaurant not found.",
        )
    for field, value in fields.items():
        setattr(restaurant, field, value)

    try:
        db.commit()
        db.refresh(restaurant)
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="The restaurant profile conflicts with an existing record.",
        ) from error
    except SQLAlchemyError:
        db.rollback()
        raise
    return restaurant
