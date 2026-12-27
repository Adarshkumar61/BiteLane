from typing import Optional
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.api.restaurant_applications import (
    RestaurantApplicationResponse,
    _build_application_response,
)
from app.auth.dependencies import get_admin_profile
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models import Profile, Restaurant, RestaurantStatus, VendorType
from app.services.admin_audit import record_admin_audit_event
from app.services.fssai import FssaiStatus, validate_fssai_transition
from app.services.vendor_catalog import seed_vendor_catalog
from app.services.vendor_documents import (
    VendorDocumentStorageClient,
    build_vendor_document_storage_client,
)

router = APIRouter(prefix="/admin/restaurant-applications", tags=["admin"])


def _get_document_storage_client(
    settings: Settings = Depends(get_settings),
) -> VendorDocumentStorageClient:
    return build_vendor_document_storage_client(settings)


class ApproveApplicationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verified_vendor_type: VendorType


class FssaiReviewRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fssai_status: FssaiStatus
    note: Optional[str] = None


class SignedDocumentUrlResponse(BaseModel):
    signed_url: str
    expires_in_seconds: int


@router.get("", response_model=list[RestaurantApplicationResponse])
def list_restaurant_applications(
    response: Response,
    application_status: RestaurantStatus = Query(
        default=RestaurantStatus.PENDING,
        alias="status",
    ),
    awaiting_fssai_review: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> list[RestaurantApplicationResponse]:
    set_no_store_headers(response)
    statement = select(Restaurant)
    if awaiting_fssai_review:
        statement = statement.where(
            Restaurant.status.in_(
                [
                    RestaurantStatus.PENDING.value,
                    RestaurantStatus.APPROVED.value,
                ]
            ),
            Restaurant.fssai_status.in_(
                [
                    FssaiStatus.PENDING_VERIFICATION.value,
                    FssaiStatus.HELP_REQUESTED.value,
                    FssaiStatus.HELP_IN_PROGRESS.value,
                ]
            ),
        )
    else:
        statement = statement.where(Restaurant.status == application_status.value)
    statement = (
        statement
        .order_by(Restaurant.created_at.asc(), Restaurant.id)
        .offset(offset)
        .limit(limit)
    )
    return [
        _build_application_response(db, restaurant)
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
        if new_status == RestaurantStatus.APPROVED:
            current_row = db.scalar(
                select(Restaurant)
                .where(Restaurant.id == restaurant_id)
                .with_for_update()
            )
            if current_row is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Restaurant application not found.",
                )
            if current_row.status != RestaurantStatus.PENDING.value:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This application is no longer pending.",
                )
            if current_row.fssai_status != FssaiStatus.VERIFIED.value:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="FSSAI must be verified before approving this vendor.",
                )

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
        response_payload = _build_application_response(db, restaurant)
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


@router.post(
    "/{restaurant_id}/fssai",
    response_model=RestaurantApplicationResponse,
)
def update_application_fssai_status(
    restaurant_id: UUID,
    payload: FssaiReviewRequest,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> RestaurantApplicationResponse:
    set_no_store_headers(response)
    if payload.fssai_status not in {
        FssaiStatus.HELP_IN_PROGRESS,
        FssaiStatus.VERIFIED,
        FssaiStatus.REJECTED,
    }:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Admin can only set FSSAI status to help_in_progress, verified, or rejected.",
        )

    restaurant = db.scalar(
        select(Restaurant).where(Restaurant.id == restaurant_id).with_for_update()
    )
    if restaurant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Restaurant application not found.",
        )
    validate_fssai_transition(restaurant.fssai_status, payload.fssai_status.value)
    previous_status = restaurant.fssai_status
    restaurant.fssai_status = payload.fssai_status.value
    if payload.fssai_status == FssaiStatus.VERIFIED:
        restaurant.fssai_verified_at = func.now()
        restaurant.fssai_verified_by = admin.id
    else:
        restaurant.fssai_verified_at = None
        restaurant.fssai_verified_by = None
    restaurant.updated_at = func.now()

    record_admin_audit_event(
        db,
        actor_id=admin.id,
        action_type="restaurant.fssai_review",
        target_type="restaurant",
        target_id=restaurant.id,
        target_label=restaurant.name,
        previous_state=previous_status,
        new_state=payload.fssai_status.value,
        details={
            "fssai_mode": restaurant.fssai_mode,
            "note": payload.note,
        },
    )
    db.commit()
    db.refresh(restaurant)
    return _build_application_response(db, restaurant)


@router.get(
    "/{restaurant_id}/fssai-document",
    response_model=SignedDocumentUrlResponse,
)
def get_application_fssai_document_url(
    restaurant_id: UUID,
    response: Response,
    _admin: Profile = Depends(get_admin_profile),
    settings: Settings = Depends(get_settings),
    storage_client: VendorDocumentStorageClient = Depends(_get_document_storage_client),
    db: Session = Depends(get_db),
) -> SignedDocumentUrlResponse:
    set_no_store_headers(response)
    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Restaurant application not found.",
        )
    if not restaurant.fssai_doc_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No FSSAI document uploaded for this vendor.",
        )
    expires_in = 120
    signed_url = storage_client.create_signed_url(
        bucket=settings.vendor_documents_bucket,
        object_path=restaurant.fssai_doc_path,
        expires_in_seconds=expires_in,
    )
    return SignedDocumentUrlResponse(
        signed_url=signed_url,
        expires_in_seconds=expires_in,
    )
