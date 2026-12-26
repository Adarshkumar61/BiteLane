from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.api.restaurant_applications import RestaurantApplicationResponse
from app.auth.dependencies import get_admin_profile
from app.db.session import get_db
from app.models import Profile, Restaurant, RestaurantStatus, VendorType
from app.services.admin_audit import record_admin_audit_event
from app.services.vendor_catalog import seed_vendor_catalog

router = APIRouter(prefix="/admin/restaurant-applications", tags=["admin"])


class ApproveApplicationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verified_vendor_type: VendorType


@router.get("", response_model=list[RestaurantApplicationResponse])
def list_restaurant_applications(
    response: Response,
    application_status: RestaurantStatus = Query(
        default=RestaurantStatus.PENDING,
        alias="status",
    ),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> list[RestaurantApplicationResponse]:
    set_no_store_headers(response)
    statement = (
        select(Restaurant)
        .where(Restaurant.status == application_status.value)
        .order_by(Restaurant.created_at.asc(), Restaurant.id)
        .offset(offset)
        .limit(limit)
    )
    return [
        RestaurantApplicationResponse.model_validate(restaurant)
        for restaurant in db.scalars(statement).all()
    ]


def _decide_pending_application(
    restaurant_id: UUID,
    new_status: RestaurantStatus,
    actor_id: UUID,
    db: Session,
    *,
    verified_vendor_type: Optional[VendorType] = None,
) -> RestaurantApplicationResponse:
    try:
        update_values: dict[str, object] = {
            "status": new_status.value,
            "updated_at": func.now(),
        }
        if new_status == RestaurantStatus.APPROVED:
            update_values["vendor_type_verified_at"] = func.now()
            update_values["vendor_type_verified_by"] = actor_id
            if verified_vendor_type is not None:
                update_values["vendor_type"] = verified_vendor_type.value

        result = db.execute(
            update(Restaurant)
            .where(
                Restaurant.id == restaurant_id,
                Restaurant.status == RestaurantStatus.PENDING.value,
            )
            .values(**update_values)
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            restaurant = db.get(Restaurant, restaurant_id)
            if restaurant is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Restaurant application not found.",
                )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This application is no longer pending.",
            )

        restaurant = db.get(Restaurant, restaurant_id)
        if restaurant is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Restaurant application not found.",
            )
        db.refresh(restaurant)
        seeded_categories = 0
        seeded_items = 0
        if new_status == RestaurantStatus.APPROVED:
            seeded_categories, seeded_items = seed_vendor_catalog(
                db,
                restaurant.id,
                restaurant.vendor_type,
            )
        action_type = (
            "restaurant_application.approve"
            if new_status == RestaurantStatus.APPROVED
            else "restaurant_application.reject"
        )
        audit_details: dict[str, object] = {
            "restaurant_slug": restaurant.slug,
            "vendor_type": restaurant.vendor_type,
        }
        if new_status == RestaurantStatus.APPROVED:
            audit_details["vendor_type_verified"] = True
            audit_details["seeded_categories"] = seeded_categories
            audit_details["seeded_items"] = seeded_items
        record_admin_audit_event(
            db,
            actor_id=actor_id,
            action_type=action_type,
            target_type="restaurant",
            target_id=restaurant.id,
            target_label=restaurant.name,
            previous_state=RestaurantStatus.PENDING.value,
            new_state=new_status.value,
            details=audit_details,
        )
        response_payload = RestaurantApplicationResponse.model_validate(restaurant)
        db.commit()
        return response_payload
    except SQLAlchemyError:
        db.rollback()
        raise


@router.post(
    "/{restaurant_id}/approve",
    response_model=RestaurantApplicationResponse,
)
def approve_restaurant_application(
    restaurant_id: UUID,
    payload: ApproveApplicationRequest,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> RestaurantApplicationResponse:
    set_no_store_headers(response)
    return _decide_pending_application(
        restaurant_id,
        RestaurantStatus.APPROVED,
        admin.id,
        db,
        verified_vendor_type=payload.verified_vendor_type,
    )


@router.post(
    "/{restaurant_id}/reject",
    response_model=RestaurantApplicationResponse,
)
def reject_restaurant_application(
    restaurant_id: UUID,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> RestaurantApplicationResponse:
    set_no_store_headers(response)
    return _decide_pending_application(
        restaurant_id,
        RestaurantStatus.REJECTED,
        admin.id,
        db,
    )
