from datetime import datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.api.payments import get_razorpay_client
from app.auth.dependencies import get_admin_profile
from app.db.session import get_db
from app.models import (
    Profile,
    Refund,
    RefundSource,
)
from app.services.refunds import (
    RefundServiceError,
    initiate_full_refund,
    retry_pending_refund as retry_refund_service,
)
from app.services.razorpay_client import RazorpayClient


router = APIRouter(tags=["admin refunds"])


class RefundCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(
        min_length=1,
        max_length=500,
        description="Customer-visible reason; exclude internal or sensitive notes.",
    )


class RefundResponse(BaseModel):
    id: UUID
    order_id: UUID
    payment_id: UUID
    amount: Decimal
    currency: str
    status: str
    reason: str
    source: str
    provider_status: str | None
    created_at: datetime
    processed_at: datetime | None


def _refund_response(refund: Refund) -> RefundResponse:
    return RefundResponse(
        id=refund.id,
        order_id=refund.order_id,
        payment_id=refund.payment_id,
        amount=refund.amount,
        currency=refund.currency,
        status=refund.status,
        reason=refund.reason,
        source=refund.source,
        provider_status=refund.provider_status,
        created_at=refund.created_at,
        processed_at=refund.processed_at,
    )


@router.post(
    "/admin/orders/{order_id}/refund",
    response_model=RefundResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_order_refund(
    order_id: UUID,
    refund_request: RefundCreateRequest,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
    razorpay: RazorpayClient = Depends(get_razorpay_client),
) -> RefundResponse:
    set_no_store_headers(response)
    try:
        result = initiate_full_refund(
            db,
            razorpay,
            order_id=order_id,
            initiated_by=admin.id,
            reason=refund_request.reason,
            source=RefundSource.ADMIN_MANUAL,
        )
    except RefundServiceError as error:
        raise HTTPException(
            status_code=error.status_code,
            detail=error.detail,
        ) from None
    response.status_code = result.status_code
    return _refund_response(result.refund)


@router.post(
    "/admin/refunds/{refund_id}/retry",
    response_model=RefundResponse,
)
def retry_pending_refund(
    refund_id: UUID,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
    razorpay: RazorpayClient = Depends(get_razorpay_client),
) -> RefundResponse:
    set_no_store_headers(response)
    try:
        result = retry_refund_service(
            db,
            razorpay,
            refund_id,
            actor_id=admin.id,
        )
    except RefundServiceError as error:
        raise HTTPException(
            status_code=error.status_code,
            detail=error.detail,
        ) from None
    response.status_code = (
        status.HTTP_200_OK
        if result.status_code == status.HTTP_201_CREATED
        else result.status_code
    )
    return _refund_response(result.refund)


@router.get(
    "/admin/refunds/{refund_id}",
    response_model=RefundResponse,
)
def get_admin_refund(
    refund_id: UUID,
    response: Response,
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> RefundResponse:
    set_no_store_headers(response)
    refund = db.get(Refund, refund_id)
    if refund is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Refund not found.",
        )
    return _refund_response(refund)
