from datetime import datetime, timedelta, timezone
from decimal import Decimal
import logging
from typing import NoReturn, Optional
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.api.order_filters import paid_restaurant_order_clause
from app.api.payments import get_razorpay_client
from app.auth.dependencies import (
    get_approved_restaurant_member,
    get_approved_restaurant_owner_or_manager,
)
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models import (
    Order,
    OrderStatus,
    OrderStatusHistory,
    Payment,
    PaymentStatus,
    PickupBypassAuditLog,
    PickupVerification,
    PickupVerificationEvent,
    Refund,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
)
from app.services.db_concurrency import run_with_concurrency_retry
from app.services.notifications import (
    RealtimeDispatchEnvelope,
    capture_realtime_envelope,
    enqueue_order_accepted_event,
    enqueue_order_completed_event,
    enqueue_order_ready_event,
    schedule_order_outbox_realtime_best_effort,
    session_factory_for_session,
)
from app.services.order_deadlines import acceptance_deadline
from app.services.payouts import record_order_earning_if_eligible
from app.services.pickup_verification import (
    PickupCodeCryptoError,
    as_utc,
    create_pickup_verification,
    order_requires_pickup_otp,
    reissue_pickup_verification,
    verify_pickup_code_hash,
)
from app.services.rate_limit import (
    client_ip_from_request,
    pickup_bypass_rate_limiter,
    pickup_reissue_rate_limiter,
    pickup_verify_rate_limiter,
)
from app.services.refunds import RefundServiceError, initiate_full_refund
from app.services.razorpay_client import RazorpayClient


router = APIRouter(
    prefix="/restaurants/{restaurant_id}/orders",
    tags=["restaurant orders"],
)
logger = logging.getLogger("bitelane.restaurant_orders")
_BYPASS_ALLOWED_ROLES = {
    RestaurantMemberRole.OWNER.value,
    RestaurantMemberRole.MANAGER.value,
    RestaurantMemberRole.STAFF.value,
}


class RestaurantOrderItemResponse(BaseModel):
    item_name: str
    unit_price: Decimal
    quantity: int
    line_total: Decimal


class RestaurantOrderResponse(BaseModel):
    id: UUID
    order_number: str
    restaurant_id: UUID
    subtotal: Optional[Decimal] = None
    commission_bps: Optional[int] = None
    commission_amount: Optional[Decimal] = None
    restaurant_amount: Optional[Decimal] = None
    total_amount: Decimal
    order_status: str
    payment_status: str
    order_location_type: Optional[str]
    customer_location: Optional[str]
    special_instructions: Optional[str]
    created_at: datetime
    updated_at: datetime
    paid_at: Optional[datetime] = None
    acceptance_deadline_at: Optional[datetime] = None
    cancellation_reason: Optional[str] = None
    pickup_expires_at: Optional[datetime] = None
    pickup_redeemed_at: Optional[datetime] = None
    pickup_locked_until: Optional[datetime] = None
    pickup_disabled_at: Optional[datetime] = None
    pickup_failed_attempts: int = 0
    pickup_reissued_at: Optional[datetime] = None
    pickup_reissue_count: int = 0
    pickup_bypassed_at: Optional[datetime] = None
    pickup_otp_required: bool = True
    items: list[RestaurantOrderItemResponse]


class RestaurantOrderDirectCompleteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RestaurantOrderPickupBypassRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(
        min_length=1,
        max_length=500,
        description="Mandatory operational reason for bypassing pickup OTP verification.",
    )


class RestaurantOrderRejectRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    reason: str = Field(
        min_length=1,
        max_length=500,
        description="Customer-visible reason for rejecting the order.",
    )


class RestaurantOrderPickupVerifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    pickup_code: str = Field(
        min_length=4,
        max_length=4,
        pattern=r"^\d{4}$",
        description="Customer-provided four-digit pickup code.",
    )


def _paid_order_statement(restaurant_id: UUID):
    return (
        select(Order)
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
        .options(
            selectinload(Order.items),
            selectinload(Order.pickup_verification),
            selectinload(Order.pickup_bypass_audit_log),
        )
        .where(
            Order.restaurant_id == restaurant_id,
            Restaurant.status == RestaurantStatus.APPROVED.value,
            paid_restaurant_order_clause(),
        )
    )


def _set_no_store_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"


def _has_financial_access(membership: RestaurantMember) -> bool:
    return membership.role in {
        RestaurantMemberRole.OWNER.value,
        RestaurantMemberRole.MANAGER.value,
    }


def _order_response(
    order: Order,
    settings: Settings | None = None,
    *,
    include_financials: bool = True,
) -> RestaurantOrderResponse:
    verification = order.pickup_verification
    resolved_settings = settings or get_settings()
    return RestaurantOrderResponse(
        id=order.id,
        order_number=order.order_number,
        restaurant_id=order.restaurant_id,
        subtotal=order.subtotal if include_financials else None,
        commission_bps=order.commission_bps if include_financials else None,
        commission_amount=order.commission_amount if include_financials else None,
        restaurant_amount=order.restaurant_amount if include_financials else None,
        total_amount=order.total_amount,
        order_status=order.order_status,
        payment_status=order.payment_status,
        order_location_type=order.order_location_type,
        customer_location=order.customer_location,
        special_instructions=order.special_instructions,
        created_at=order.created_at,
        updated_at=order.updated_at,
        paid_at=order.paid_at,
        acceptance_deadline_at=acceptance_deadline(order, resolved_settings),
        cancellation_reason=order.cancellation_reason,
        pickup_expires_at=(
            verification.expires_at if verification is not None else None
        ),
        pickup_redeemed_at=(
            verification.redeemed_at if verification is not None else None
        ),
        pickup_locked_until=(
            verification.locked_until if verification is not None else None
        ),
        pickup_disabled_at=(
            verification.disabled_at if verification is not None else None
        ),
        pickup_failed_attempts=(
            verification.failed_attempts if verification is not None else 0
        ),
        pickup_reissued_at=(
            verification.reissued_at if verification is not None else None
        ),
        pickup_reissue_count=(
            verification.reissue_count if verification is not None else 0
        ),
        pickup_bypassed_at=(
            order.pickup_bypass_audit_log.created_at
            if order.pickup_bypass_audit_log is not None
            else None
        ),
        pickup_otp_required=order_requires_pickup_otp(order.total_amount),
        items=[
            RestaurantOrderItemResponse(
                item_name=item.item_name,
                unit_price=item.unit_price,
                quantity=item.quantity,
                line_total=item.line_total,
            )
            for item in sorted(
                order.items,
                key=lambda order_item: (
                    order_item.item_name.casefold(),
                    str(order_item.id),
                ),
            )
        ],
    )


def _reload_restaurant_order(
    db: Session,
    *,
    order_id: UUID,
    restaurant_id: UUID,
) -> Order:
    order = db.scalar(
        select(Order)
        .options(
            selectinload(Order.items),
            selectinload(Order.pickup_verification),
            selectinload(Order.pickup_bypass_audit_log),
        )
        .where(
            Order.id == order_id,
            Order.restaurant_id == restaurant_id,
        )
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The order status is temporarily unavailable.",
        )
    return order


def _has_refund_record(db: Session, order_id: UUID) -> bool:
    return (
        db.scalar(select(Refund.id).where(Refund.order_id == order_id).limit(1))
        is not None
    )


def _assert_completion_eligible(db: Session, order: Order, *, action_label: str) -> None:
    if (
        order.payment_status != PaymentStatus.SUCCESS.value
        or not _has_verified_successful_payment(db, order.id)
        or _has_refund_record(db, order.id)
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"This order is not eligible for {action_label}.",
        )
    if order.order_status == OrderStatus.COMPLETED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This order has already been completed.",
        )
    if order.order_status in {
        OrderStatus.CANCELLED.value,
        OrderStatus.REJECTED.value,
        OrderStatus.EXPIRED.value,
    }:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Cancelled, rejected, or expired orders cannot be completed.",
        )
    if order.order_status != OrderStatus.READY_FOR_PICKUP.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Order is not ready for {action_label}.",
        )


def _has_verified_successful_payment(db: Session, order_id: UUID) -> bool:
    return (
        db.scalar(
            select(Payment.id)
            .where(
                Payment.order_id == order_id,
                Payment.provider == "razorpay",
                Payment.status == PaymentStatus.SUCCESS.value,
                Payment.provider_order_id.is_not(None),
                Payment.provider_payment_id.is_not(None),
                Payment.provider_amount == Payment.amount,
                Payment.provider_currency == "INR",
                Payment.currency == "INR",
            )
            .limit(1)
        )
        is not None
    )


def _locked_order_for_restaurant(
    db: Session,
    restaurant_id: UUID,
    order_id: UUID,
) -> Order:
    order = db.scalar(
        select(Order)
        .execution_options(populate_existing=True)
        .where(
            Order.id == order_id,
            Order.restaurant_id == restaurant_id,
        )
        .with_for_update()
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        )
    restaurant_is_approved = db.scalar(
        select(Restaurant.id).where(
            Restaurant.id == restaurant_id,
            Restaurant.status == RestaurantStatus.APPROVED.value,
        )
    )
    if restaurant_is_approved is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Restaurant operations are unavailable.",
        )
    return order


def _transition_order(
    db: Session,
    *,
    restaurant_id: UUID,
    order_id: UUID,
    membership: RestaurantMember,
    old_status: OrderStatus | tuple[OrderStatus, ...],
    new_status: OrderStatus,
    settings: Settings | None = None,
    background_tasks: BackgroundTasks | None = None,
) -> RestaurantOrderResponse:
    if new_status == OrderStatus.COMPLETED:
        raise ValueError(
            "Orders can only transition to completed through pickup code verification."
        )

    allowed_old_values = {
        state.value
        for state in (
            (old_status,) if isinstance(old_status, OrderStatus) else old_status
        )
    }

    def _attempt() -> Order:
        order = _locked_order_for_restaurant(db, restaurant_id, order_id)
        if order.order_status not in allowed_old_values:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This order cannot be changed from its current state.",
            )
        if (
            order.payment_status != PaymentStatus.SUCCESS.value
            or not _has_verified_successful_payment(db, order.id)
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This order is not eligible for restaurant operations.",
            )

        if new_status == OrderStatus.ACCEPTED:
            resolved_settings = settings or get_settings()
            deadline = acceptance_deadline(order, resolved_settings)
            if deadline is not None and datetime.now(timezone.utc) >= deadline:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="This order acceptance window has expired and can no longer be accepted.",
                )

        if new_status == OrderStatus.READY_FOR_PICKUP:
            if order_requires_pickup_otp(order.total_amount):
                if settings is None:
                    raise RuntimeError("Settings are required to generate a pickup code.")
                existing_verification = db.scalar(
                    select(PickupVerification)
                    .execution_options(populate_existing=True)
                    .where(PickupVerification.order_id == order.id)
                    .with_for_update()
                )
                if existing_verification is not None:
                    raise HTTPException(
                        status_code=status.HTTP_409_CONFLICT,
                        detail="Pickup verification has already been generated for this order.",
                    )
                try:
                    create_pickup_verification(
                        db,
                        order_id=order.id,
                        settings=settings,
                        actor_id=membership.user_id,
                        now=datetime.now(timezone.utc),
                    )
                except PickupCodeCryptoError as error:
                    db.rollback()
                    raise HTTPException(
                        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                        detail="Pickup verification is temporarily unavailable.",
                    ) from error

        previous_status = order.order_status
        order.order_status = new_status.value
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=previous_status,
                new_status=new_status.value,
                changed_by=membership.user_id,
            )
        )
        outbox = None
        if new_status in {OrderStatus.ACCEPTED, OrderStatus.PREPARING}:
            outbox = enqueue_order_accepted_event(db, order)
        elif new_status == OrderStatus.READY_FOR_PICKUP:
            outbox = enqueue_order_ready_event(db, order)
        envelope = capture_realtime_envelope(outbox)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This order cannot be changed from its current state.",
            ) from None
        return order, envelope

    try:
        committed_order, realtime_envelope = run_with_concurrency_retry(db, _attempt)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The order could not be updated.",
        ) from None

    schedule_order_outbox_realtime_best_effort(
        background_tasks,
        settings or get_settings(),
        realtime_envelope,
        session_factory=session_factory_for_session(db),
    )

    order = db.scalar(
        select(Order)
        .options(
            selectinload(Order.items),
            selectinload(Order.pickup_verification),
            selectinload(Order.pickup_bypass_audit_log),
        )
        .where(Order.id == committed_order.id)
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The order status is temporarily unavailable.",
        )
    return _order_response(
        order,
        settings,
        include_financials=_has_financial_access(membership),
    )


def _raise_refund_service_error(error: RefundServiceError) -> NoReturn:
    raise HTTPException(
        status_code=error.status_code,
        detail=error.detail,
    ) from None


@router.get("", response_model=list[RestaurantOrderResponse])
def list_restaurant_orders(
    restaurant_id: UUID,
    response: Response,
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    order_status: Optional[OrderStatus] = Query(default=None),
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[RestaurantOrderResponse]:
    _set_no_store_headers(response)
    statement = _paid_order_statement(restaurant_id)
    if order_status is not None:
        statement = statement.where(Order.order_status == order_status.value)
    orders = db.scalars(
        statement.order_by(
            Order.created_at,
            Order.id,
        )
        .limit(limit)
        .offset(offset)
    ).all()
    include_financials = _has_financial_access(membership)
    return [
        _order_response(order, settings, include_financials=include_financials)
        for order in orders
    ]


@router.get("/{order_id}", response_model=RestaurantOrderResponse)
def get_restaurant_order(
    restaurant_id: UUID,
    order_id: UUID,
    response: Response,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RestaurantOrderResponse:
    _set_no_store_headers(response)
    order = db.scalar(
        _paid_order_statement(restaurant_id).where(Order.id == order_id)
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Order not found.",
        )
    return _order_response(
        order,
        settings,
        include_financials=_has_financial_access(membership),
    )


@router.post("/{order_id}/accept", response_model=RestaurantOrderResponse)
def accept_restaurant_order(
    restaurant_id: UUID,
    order_id: UUID,
    response: Response,
    background_tasks: BackgroundTasks,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RestaurantOrderResponse:
    _set_no_store_headers(response)
    return _transition_order(
        db,
        restaurant_id=restaurant_id,
        order_id=order_id,
        membership=membership,
        old_status=OrderStatus.PENDING_ACCEPTANCE,
        new_status=OrderStatus.ACCEPTED,
        settings=settings,
        background_tasks=background_tasks,
    )


@router.post("/{order_id}/preparing", response_model=RestaurantOrderResponse)
def start_restaurant_order_preparation(
    restaurant_id: UUID,
    order_id: UUID,
    response: Response,
    background_tasks: BackgroundTasks,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
) -> RestaurantOrderResponse:
    _set_no_store_headers(response)
    return _transition_order(
        db,
        restaurant_id=restaurant_id,
        order_id=order_id,
        membership=membership,
        old_status=OrderStatus.ACCEPTED,
        new_status=OrderStatus.PREPARING,
        background_tasks=background_tasks,
    )


@router.post("/{order_id}/ready", response_model=RestaurantOrderResponse)
def mark_restaurant_order_ready(
    restaurant_id: UUID,
    order_id: UUID,
    response: Response,
    background_tasks: BackgroundTasks,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RestaurantOrderResponse:
    _set_no_store_headers(response)
    return _transition_order(
        db,
        restaurant_id=restaurant_id,
        order_id=order_id,
        membership=membership,
        old_status=(
            OrderStatus.ACCEPTED,
            OrderStatus.PREPARING,
        ),
        new_status=OrderStatus.READY_FOR_PICKUP,
        settings=settings,
        background_tasks=background_tasks,
    )


@router.post(
    "/{order_id}/verify-pickup",
    response_model=RestaurantOrderResponse,
)
def verify_restaurant_order_pickup(
    restaurant_id: UUID,
    order_id: UUID,
    payload: RestaurantOrderPickupVerifyRequest,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RestaurantOrderResponse:
    _set_no_store_headers(response)
    pickup_verify_rate_limiter.check(
        f"verify-pickup:{membership.user_id}:{client_ip_from_request(request)}",
        max_requests=settings.pickup_verify_rate_limit_max,
        window_seconds=60,
        detail="Too many pickup verification requests. Please wait before trying again.",
    )

    def _attempt() -> Order:
        order = _locked_order_for_restaurant(db, restaurant_id, order_id)
        _assert_completion_eligible(db, order, action_label="pickup verification")
        if not order_requires_pickup_otp(order.total_amount):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Pickup OTP is not required for orders of ₹49 or below; use standard pickup completion.",
            )

        verification = db.scalar(
            select(PickupVerification)
            .execution_options(populate_existing=True)
            .where(PickupVerification.order_id == order.id)
            .with_for_update()
        )
        if verification is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Pickup verification is unavailable for this order.",
            )
        if verification.redeemed_at is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Pickup code has already been used.",
            )

        now = datetime.now(timezone.utc)
        if (
            verification.disabled_at is not None
            or verification.failed_attempts >= settings.pickup_code_max_attempts
        ):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="This pickup code has been disabled after too many incorrect attempts. Ask a restaurant owner or manager to reissue a new code.",
            )

        if as_utc(verification.expires_at) <= now:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Pickup code has expired.",
            )

        try:
            matched = verify_pickup_code_hash(
                order.id,
                payload.pickup_code,
                verification.code_hash,
                settings,
            )
        except PickupCodeCryptoError as error:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Pickup verification is temporarily unavailable.",
            ) from error

        if not matched:
            verification.failed_attempts += 1
            verification.last_failed_at = now
            if verification.failed_attempts >= settings.pickup_code_max_attempts:
                verification.disabled_at = now
                verification.locked_until = now + timedelta(
                    minutes=settings.pickup_code_lockout_minutes
                )
                db.add(
                    PickupVerificationEvent(
                        pickup_verification_id=verification.id,
                        order_id=order.id,
                        event_type="disabled",
                        actor_id=membership.user_id,
                        created_at=now,
                    )
                )
                db.commit()
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many incorrect pickup code attempts. This pickup code is now disabled until an owner or manager reissues a new code.",
                )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid pickup code.",
            )

        verification.redeemed_at = now
        verification.verified_by = membership.user_id
        verification.locked_until = None
        order.order_status = OrderStatus.COMPLETED.value
        db.add(
            PickupVerificationEvent(
                pickup_verification_id=verification.id,
                order_id=order.id,
                event_type="redeemed",
                actor_id=membership.user_id,
                created_at=now,
            )
        )
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=OrderStatus.READY_FOR_PICKUP.value,
                new_status=OrderStatus.COMPLETED.value,
                changed_by=membership.user_id,
            )
        )
        completed_outbox = enqueue_order_completed_event(db, order, now=now)
        record_order_earning_if_eligible(db, order.id, source_event="order.completed")
        envelope = capture_realtime_envelope(completed_outbox)
        db.commit()
        return order, envelope

    try:
        committed_order, realtime_envelope = run_with_concurrency_retry(db, _attempt)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The order pickup could not be verified.",
        ) from None

    schedule_order_outbox_realtime_best_effort(
        background_tasks,
        settings,
        realtime_envelope,
        session_factory=session_factory_for_session(db),
    )

    order = _reload_restaurant_order(
        db,
        order_id=committed_order.id,
        restaurant_id=restaurant_id,
    )
    return _order_response(
        order,
        include_financials=_has_financial_access(membership),
    )


@router.post(
    "/{order_id}/complete-pickup",
    response_model=RestaurantOrderResponse,
)
def complete_low_value_restaurant_order_pickup(
    restaurant_id: UUID,
    order_id: UUID,
    response: Response,
    background_tasks: BackgroundTasks,
    _payload: Optional[RestaurantOrderDirectCompleteRequest] = Body(default=None),
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RestaurantOrderResponse:
    """Complete eligible pickup orders of ₹49 or below without asking for or accepting an OTP."""
    _set_no_store_headers(response)
    if membership.role not in _BYPASS_ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Restaurant owner, manager, or staff access required.",
        )

    def _attempt() -> tuple[Order, RealtimeDispatchEnvelope | None]:
        order = _locked_order_for_restaurant(db, restaurant_id, order_id)
        _assert_completion_eligible(db, order, action_label="pickup completion")
        if order_requires_pickup_otp(order.total_amount):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Pickup OTP verification or audited bypass is required for orders above ₹49.",
            )

        now = datetime.now(timezone.utc)
        order.order_status = OrderStatus.COMPLETED.value
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=OrderStatus.READY_FOR_PICKUP.value,
                new_status=OrderStatus.COMPLETED.value,
                changed_by=membership.user_id,
            )
        )
        completed_outbox = enqueue_order_completed_event(db, order, now=now)
        record_order_earning_if_eligible(db, order.id, source_event="order.completed")
        envelope = capture_realtime_envelope(completed_outbox)
        db.commit()
        return order, envelope

    try:
        committed_order, realtime_envelope = run_with_concurrency_retry(db, _attempt)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The order pickup could not be completed.",
        ) from None

    schedule_order_outbox_realtime_best_effort(
        background_tasks,
        settings,
        realtime_envelope,
        session_factory=session_factory_for_session(db),
    )

    order = _reload_restaurant_order(
        db,
        order_id=committed_order.id,
        restaurant_id=restaurant_id,
    )
    return _order_response(
        order,
        include_financials=_has_financial_access(membership),
    )


@router.post(
    "/{order_id}/complete-without-otp",
    response_model=RestaurantOrderResponse,
)
def complete_restaurant_order_without_otp(
    restaurant_id: UUID,
    order_id: UUID,
    payload: RestaurantOrderPickupBypassRequest,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RestaurantOrderResponse:
    _set_no_store_headers(response)
    if membership.role not in _BYPASS_ALLOWED_ROLES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Restaurant owner, manager, or staff access required.",
        )
    pickup_bypass_rate_limiter.check(
        f"pickup-bypass:{membership.user_id}:{restaurant_id}:{client_ip_from_request(request)}",
        max_requests=settings.pickup_bypass_rate_limit_max,
        window_seconds=settings.pickup_bypass_rate_limit_window_seconds,
        detail="Too many pickup bypass requests. Please wait before trying again.",
    )

    reason = payload.reason.strip()
    if not reason:
        raise HTTPException(
            status_code=422,
            detail="A non-empty reason is required to complete pickup without OTP.",
        )

    def _attempt() -> Order:
        order = _locked_order_for_restaurant(db, restaurant_id, order_id)
        _assert_completion_eligible(db, order, action_label="pickup completion")
        if not order_requires_pickup_otp(order.total_amount):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Orders of ₹49 or below do not require OTP bypass; use standard pickup completion.",
            )

        now = datetime.now(timezone.utc)
        order.order_status = OrderStatus.COMPLETED.value
        db.add(
            OrderStatusHistory(
                order_id=order.id,
                old_status=OrderStatus.READY_FOR_PICKUP.value,
                new_status=OrderStatus.COMPLETED.value,
                changed_by=membership.user_id,
            )
        )
        db.add(
            PickupBypassAuditLog(
                order_id=order.id,
                restaurant_id=restaurant_id,
                actor_id=membership.user_id,
                actor_role=membership.role,
                action_type="OTP_BYPASS",
                reason=reason,
            )
        )
        db.flush()
        completed_outbox = enqueue_order_completed_event(db, order, now=now)
        record_order_earning_if_eligible(db, order.id, source_event="order.completed")
        envelope = capture_realtime_envelope(completed_outbox)
        db.commit()
        return order, envelope

    try:
        committed_order, realtime_envelope = run_with_concurrency_retry(db, _attempt)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The order could not be completed without OTP.",
        ) from None

    schedule_order_outbox_realtime_best_effort(
        background_tasks,
        settings,
        realtime_envelope,
        session_factory=session_factory_for_session(db),
    )

    logger.info(
        "Order completed without OTP via authorized bypass",
        extra={
            "order_id": str(committed_order.id),
            "restaurant_id": str(restaurant_id),
            "actor_id": str(membership.user_id),
            "actor_role": membership.role,
            "action_type": "OTP_BYPASS",
        },
    )
    order = _reload_restaurant_order(
        db,
        order_id=committed_order.id,
        restaurant_id=restaurant_id,
    )
    return _order_response(
        order,
        include_financials=_has_financial_access(membership),
    )


@router.post(
    "/{order_id}/reissue-pickup-code",
    response_model=RestaurantOrderResponse,
)
def reissue_restaurant_order_pickup_code(
    restaurant_id: UUID,
    order_id: UUID,
    response: Response,
    membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> RestaurantOrderResponse:
    _set_no_store_headers(response)
    pickup_reissue_rate_limiter.check(
        f"reissue-pickup:{order_id}",
        max_requests=settings.pickup_code_reissue_rate_limit_max,
        window_seconds=settings.pickup_code_reissue_rate_limit_window_seconds,
        detail="Too many pickup code reissuance requests for this order. Please wait before trying again.",
    )

    def _attempt() -> Order:
        order = _locked_order_for_restaurant(db, restaurant_id, order_id)
        if (
            order.payment_status != PaymentStatus.SUCCESS.value
            or not _has_verified_successful_payment(db, order.id)
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This order is not eligible for pickup code reissuance.",
            )
        if order.order_status != OrderStatus.READY_FOR_PICKUP.value:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Pickup codes can only be reissued while an order is ready for pickup.",
            )
        if not order_requires_pickup_otp(order.total_amount):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Pickup OTP is not used for orders of ₹49 or below.",
            )

        verification = db.scalar(
            select(PickupVerification)
            .execution_options(populate_existing=True)
            .where(PickupVerification.order_id == order.id)
            .with_for_update()
        )
        if verification is None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Pickup verification is unavailable for this order.",
            )
        if verification.redeemed_at is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Pickup code has already been redeemed and cannot be reissued.",
            )

        now = datetime.now(timezone.utc)
        window_start = now - timedelta(
            seconds=settings.pickup_code_reissue_rate_limit_window_seconds
        )
        recent_reissues = db.scalar(
            select(func.count(PickupVerificationEvent.id)).where(
                PickupVerificationEvent.order_id == order.id,
                PickupVerificationEvent.event_type == "reissued",
                PickupVerificationEvent.created_at >= window_start,
            )
        )
        if (recent_reissues or 0) >= settings.pickup_code_reissue_rate_limit_max:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many pickup code reissuance requests for this order. Please wait before trying again.",
                headers={
                    "Retry-After": str(
                        settings.pickup_code_reissue_rate_limit_window_seconds
                    )
                },
            )

        try:
            reissue_pickup_verification(
                db,
                verification=verification,
                order_id=order.id,
                actor_id=membership.user_id,
                settings=settings,
                now=now,
            )
        except PickupCodeCryptoError as error:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Pickup verification is temporarily unavailable.",
            ) from error

        db.commit()
        return order

    try:
        committed_order = run_with_concurrency_retry(db, _attempt)
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The pickup code could not be reissued.",
        ) from None

    order = db.scalar(
        select(Order)
        .options(
            selectinload(Order.items),
            selectinload(Order.pickup_verification),
            selectinload(Order.pickup_bypass_audit_log),
        )
        .where(Order.id == committed_order.id)
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The order status is temporarily unavailable.",
        )
    return _order_response(
        order,
        settings,
        include_financials=_has_financial_access(membership),
    )


@router.post(
    "/{order_id}/reject",
    response_model=RestaurantOrderResponse,
)
def reject_restaurant_order(
    restaurant_id: UUID,
    order_id: UUID,
    rejection: RestaurantOrderRejectRequest,
    response: Response,
    background_tasks: BackgroundTasks,
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
    db: Session = Depends(get_db),
    razorpay: RazorpayClient = Depends(get_razorpay_client),
) -> RestaurantOrderResponse:
    _set_no_store_headers(response)
    try:
        result = initiate_full_refund(
            db,
            razorpay,
            order_id=order_id,
            initiated_by=membership.user_id,
            reason=rejection.reason,
            restaurant_id=restaurant_id,
            pending_acceptance_only=True,
            require_verified_capture=True,
            background_tasks=background_tasks,
        )
    except RefundServiceError as error:
        _raise_refund_service_error(error)

    response.status_code = result.status_code
    order = db.scalar(
        select(Order)
        .options(
            selectinload(Order.items),
            selectinload(Order.pickup_verification),
            selectinload(Order.pickup_bypass_audit_log),
        )
        .where(
            Order.id == result.refund.order_id,
            Order.restaurant_id == restaurant_id,
        )
    )
    if order is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The order status is temporarily unavailable.",
        )
    return _order_response(
        order,
        include_financials=_has_financial_access(membership),
    )
