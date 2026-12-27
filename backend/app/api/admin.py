from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import case, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased, joinedload, selectinload

from app.api.headers import set_no_store_headers
from app.auth.dependencies import get_admin_profile
from app.db.session import get_db
from app.models import (
    AdminAuditLog,
    CommissionLedger,
    MenuItem,
    Order,
    OrderStatus,
    OrderStatusHistory,
    Payment,
    PaymentStatus,
    PickupVerificationEvent,
    Profile,
    ProfileRole,
    RazorpayWebhookEvent,
    Refund,
    RefundStatus,
    Restaurant,
    RestaurantMember,
    RestaurantStatus,
    VendorType,
)
from app.services.admin_audit import record_admin_audit_event
from app.services.order_deadlines import as_utc
from app.services.refunds import assess_manual_refund_eligibility, assess_retry_eligibility

router = APIRouter(prefix="/admin", tags=["admin"])


class AdminOverviewResponse(BaseModel):
    restaurants_by_status: dict[str, int]
    customers: dict[str, int]
    orders_by_status: dict[str, int]
    payments_by_status: dict[str, int]
    refunds_by_status: dict[str, int]
    commission_summary: dict[str, Decimal]
    settlement_status: dict[str, object]
    audit_capabilities: dict[str, object]


class AdminRestaurantSummary(BaseModel):
    id: UUID
    name: str
    slug: str
    vendor_type: str = "restaurant"
    vendor_type_verified_at: Optional[datetime] = None
    fssai_mode: Optional[str] = None
    fssai_status: str = "not_started"
    fssai_number: Optional[str] = None
    fssai_holder_name: Optional[str] = None
    fssai_verified_at: Optional[datetime] = None
    description: Optional[str]
    address: Optional[str]
    phone: Optional[str]
    status: str
    member_count: int
    order_count: int
    available_menu_items: int
    total_menu_items: int
    created_at: datetime
    updated_at: datetime


class AdminOrderPaymentSummary(BaseModel):
    id: UUID
    status: str
    amount: Decimal
    currency: str
    provider_order_id: Optional[str]
    provider_payment_id: Optional[str]


class AdminOrderRefundSummary(BaseModel):
    id: UUID
    status: str
    source: str
    amount: Decimal
    reason: str
    attempt_count: int
    provider_error_code: Optional[str]
    updated_at: datetime
    processed_at: Optional[datetime]


class AdminRefundEligibility(BaseModel):
    eligible: bool
    action_type: Literal["none", "initiate", "retry"]
    reason: Optional[str] = None


class AdminOrderSummary(BaseModel):
    id: UUID
    order_number: str
    restaurant_id: UUID
    restaurant_name: str
    subtotal: Decimal
    commission_amount: Decimal
    restaurant_amount: Decimal
    total_amount: Decimal
    order_status: str
    payment_status: str
    order_location_type: Optional[str]
    reconciliation_reason: Optional[str]
    cancellation_reason: Optional[str]
    paid_at: Optional[datetime]
    created_at: datetime
    latest_payment: Optional[AdminOrderPaymentSummary]
    latest_refund: Optional[AdminOrderRefundSummary]
    refund_eligibility: AdminRefundEligibility


class AdminRefundRecord(BaseModel):
    id: UUID
    order_id: UUID
    order_number: str
    restaurant_name: str
    amount: Decimal
    currency: str
    status: str
    source: str
    reason: str
    provider_status: Optional[str]
    provider_error_code: Optional[str]
    attempt_count: int
    retry_eligible: bool
    retry_ineligible_reason: Optional[str] = None
    reconciliation_required: bool
    created_at: datetime
    updated_at: datetime
    processed_at: Optional[datetime]


class AdminCommissionRecord(BaseModel):
    id: UUID
    order_id: UUID
    order_number: str
    restaurant_name: str
    entry_type: str
    amount: Decimal
    description: Optional[str]
    created_at: datetime


class AdminRefundsAndCommissionsResponse(BaseModel):
    refunds: list[AdminRefundRecord]
    commissions: list[AdminCommissionRecord]
    commission_summary: dict[str, Decimal]
    settlement_status: dict[str, object]


class AdminCustomerSummary(BaseModel):
    id: UUID
    full_name: Optional[str]
    email: Optional[str]
    phone_verified: bool
    profile_completed: bool
    default_location_type: Optional[str]
    disabled_at: Optional[datetime]
    order_count: int
    created_at: datetime


class AdminAuditEvent(BaseModel):
    id: str
    category: Literal["admin_action", "order_status", "pickup_verification", "webhook"]
    occurred_at: datetime
    event_name: str
    subject: str
    detail: str
    actor_id: Optional[UUID]
    actor_label: Optional[str] = None
    target_type: Optional[str] = None
    target_id: Optional[UUID] = None
    previous_state: Optional[str] = None
    new_state: Optional[str] = None
    reason: Optional[str] = None
    details: Optional[dict[str, object]] = None


class AdminAuditResponse(BaseModel):
    events: list[AdminAuditEvent]
    total_count: Optional[int] = None
    has_more: bool = False
    historical_gap_notice: str
    supported_sources: list[str]
    unsupported_sources: list[str]


def _commission_totals(db: Session) -> dict[str, Decimal]:
    gross = Decimal("0.00")
    reversed_total = Decimal("0.00")
    for entry_type, total in db.execute(
        select(CommissionLedger.entry_type, func.coalesce(func.sum(CommissionLedger.amount), 0))
        .group_by(CommissionLedger.entry_type)
    ):
        value = Decimal(str(total or "0.00"))
        if entry_type == "commission":
            gross = value
        elif entry_type == "commission_reversal":
            reversed_total = value
    return {
        "gross_commission": gross,
        "reversed_commission": reversed_total,
        "net_commission": gross - reversed_total,
    }


def _settlement_status_payload() -> dict[str, object]:
    return {
        "settlement_mode": "ledger_only",
        "razorpay_route_configured": False,
        "message": (
            "Razorpay Route marketplace payouts are not configured yet. "
            "Amounts shown reflect recorded order commissions and refund reversals only."
        ),
    }


@router.get("/overview", response_model=AdminOverviewResponse)
def get_admin_overview(
    response: Response,
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminOverviewResponse:
    set_no_store_headers(response)

    restaurants_by_status = {status_item.value: 0 for status_item in RestaurantStatus}
    for row_status, count in db.execute(
        select(Restaurant.status, func.count(Restaurant.id)).group_by(Restaurant.status)
    ):
        restaurants_by_status[row_status] = int(count)

    customer_row = db.execute(
        select(
            func.count(Profile.id),
            func.coalesce(
                func.sum(case((Profile.profile_completed_at.is_not(None), 1), else_=0)),
                0,
            ),
            func.coalesce(
                func.sum(case((Profile.disabled_at.is_not(None), 1), else_=0)),
                0,
            ),
        ).where(Profile.role == ProfileRole.CUSTOMER.value)
    ).one()

    orders_by_status = {status_item.value: 0 for status_item in OrderStatus}
    for row_status, count in db.execute(
        select(Order.order_status, func.count(Order.id)).group_by(Order.order_status)
    ):
        orders_by_status[row_status] = int(count)

    payments_by_status = {status_item.value: 0 for status_item in PaymentStatus}
    for row_status, count in db.execute(
        select(Payment.status, func.count(Payment.id)).group_by(Payment.status)
    ):
        payments_by_status[row_status] = int(count)

    refunds_by_status = {status_item.value: 0 for status_item in RefundStatus}
    for row_status, count in db.execute(
        select(Refund.status, func.count(Refund.id)).group_by(Refund.status)
    ):
        refunds_by_status[row_status] = int(count)

    return AdminOverviewResponse(
        restaurants_by_status=restaurants_by_status,
        customers={
            "total": int(customer_row[0] or 0),
            "profile_completed": int(customer_row[1] or 0),
            "disabled": int(customer_row[2] or 0),
        },
        orders_by_status=orders_by_status,
        payments_by_status=payments_by_status,
        refunds_by_status=refunds_by_status,
        commission_summary=_commission_totals(db),
        settlement_status=_settlement_status_payload(),
        audit_capabilities={
            "supported_sources": [
                "AdminAuditLog",
                "OrderStatusHistory",
                "PickupVerificationEvent",
                "RazorpayWebhookEvent",
            ],
            "missing_sources": [],
        },
    )


@router.get("/restaurants", response_model=list[AdminRestaurantSummary])
def list_admin_restaurants(
    response: Response,
    restaurant_status: Optional[RestaurantStatus] = Query(default=None, alias="status"),
    search: Optional[str] = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> list[AdminRestaurantSummary]:
    set_no_store_headers(response)

    member_subquery = (
        select(
            RestaurantMember.restaurant_id.label("restaurant_id"),
            func.count(RestaurantMember.id).label("member_count"),
        )
        .group_by(RestaurantMember.restaurant_id)
        .subquery()
    )
    order_subquery = (
        select(
            Order.restaurant_id.label("restaurant_id"),
            func.count(Order.id).label("order_count"),
        )
        .group_by(Order.restaurant_id)
        .subquery()
    )
    menu_subquery = (
        select(
            MenuItem.restaurant_id.label("restaurant_id"),
            func.count(MenuItem.id).label("total_menu_items"),
            func.coalesce(
                func.sum(case((MenuItem.is_available.is_(True), 1), else_=0)),
                0,
            ).label("available_menu_items"),
        )
        .group_by(MenuItem.restaurant_id)
        .subquery()
    )

    statement = (
        select(
            Restaurant,
            func.coalesce(member_subquery.c.member_count, 0),
            func.coalesce(order_subquery.c.order_count, 0),
            func.coalesce(menu_subquery.c.available_menu_items, 0),
            func.coalesce(menu_subquery.c.total_menu_items, 0),
        )
        .outerjoin(member_subquery, member_subquery.c.restaurant_id == Restaurant.id)
        .outerjoin(order_subquery, order_subquery.c.restaurant_id == Restaurant.id)
        .outerjoin(menu_subquery, menu_subquery.c.restaurant_id == Restaurant.id)
    )
    if restaurant_status is not None:
        statement = statement.where(Restaurant.status == restaurant_status.value)
    if search is not None and search.strip():
        needle = f"%{search.strip().lower()}%"
        statement = statement.where(
            or_(
                func.lower(Restaurant.name).like(needle),
                func.lower(Restaurant.slug).like(needle),
            )
        )

    rows = db.execute(
        statement.order_by(Restaurant.created_at.desc(), Restaurant.id)
        .offset(offset)
        .limit(limit)
    )
    return [
        AdminRestaurantSummary(
            id=restaurant.id,
            name=restaurant.name,
            slug=restaurant.slug,
            vendor_type=restaurant.vendor_type,
            vendor_type_verified_at=restaurant.vendor_type_verified_at,
            fssai_mode=restaurant.fssai_mode,
            fssai_status=restaurant.fssai_status,
            fssai_number=restaurant.fssai_number,
            fssai_holder_name=restaurant.fssai_holder_name,
            fssai_verified_at=restaurant.fssai_verified_at,
            description=restaurant.description,
            address=restaurant.address,
            phone=restaurant.phone,
            status=restaurant.status,
            member_count=int(member_count),
            order_count=int(order_count),
            available_menu_items=int(available_items),
            total_menu_items=int(total_items),
            created_at=restaurant.created_at,
            updated_at=restaurant.updated_at,
        )
        for restaurant, member_count, order_count, available_items, total_items in rows
    ]


def _transition_restaurant_status(
    restaurant_id: UUID,
    expected_status: RestaurantStatus,
    target_status: RestaurantStatus,
    actor_id: UUID,
    db: Session,
) -> AdminRestaurantSummary:
    try:
        result = db.execute(
            update(Restaurant)
            .where(
                Restaurant.id == restaurant_id,
                Restaurant.status == expected_status.value,
            )
            .values(status=target_status.value, updated_at=func.now())
            .execution_options(synchronize_session=False)
        )
        if result.rowcount != 1:
            existing = db.get(Restaurant, restaurant_id)
            if existing is None:
                raise HTTPException(
                    status_code=status.HTTP_404_NOT_FOUND,
                    detail="Restaurant not found.",
                )
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"Restaurant status is {existing.status} and cannot transition to {target_status.value}.",
            )
        restaurant = db.get(Restaurant, restaurant_id)
        if restaurant is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Restaurant not found.")
        action_type = (
            "restaurant.suspend"
            if target_status == RestaurantStatus.SUSPENDED
            else "restaurant.reactivate"
        )
        record_admin_audit_event(
            db,
            actor_id=actor_id,
            action_type=action_type,
            target_type="restaurant",
            target_id=restaurant.id,
            target_label=restaurant.name,
            previous_state=expected_status.value,
            new_state=target_status.value,
            details={"restaurant_slug": restaurant.slug},
        )
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except SQLAlchemyError:
        db.rollback()
        raise

    db.refresh(restaurant)

    member_count = int(
        db.scalar(
            select(func.count(RestaurantMember.id)).where(
                RestaurantMember.restaurant_id == restaurant_id
            )
        )
        or 0
    )
    order_count = int(
        db.scalar(select(func.count(Order.id)).where(Order.restaurant_id == restaurant_id)) or 0
    )
    menu_row = db.execute(
        select(
            func.count(MenuItem.id),
            func.coalesce(func.sum(case((MenuItem.is_available.is_(True), 1), else_=0)), 0),
        ).where(MenuItem.restaurant_id == restaurant_id)
    ).one()
    return AdminRestaurantSummary(
        id=restaurant.id,
        name=restaurant.name,
        slug=restaurant.slug,
        vendor_type=restaurant.vendor_type,
        vendor_type_verified_at=restaurant.vendor_type_verified_at,
        fssai_mode=restaurant.fssai_mode,
        fssai_status=restaurant.fssai_status,
        fssai_number=restaurant.fssai_number,
        fssai_holder_name=restaurant.fssai_holder_name,
        fssai_verified_at=restaurant.fssai_verified_at,
        description=restaurant.description,
        address=restaurant.address,
        phone=restaurant.phone,
        status=restaurant.status,
        member_count=member_count,
        order_count=order_count,
        available_menu_items=int(menu_row[1] or 0),
        total_menu_items=int(menu_row[0] or 0),
        created_at=restaurant.created_at,
        updated_at=restaurant.updated_at,
    )


@router.post("/restaurants/{restaurant_id}/suspend", response_model=AdminRestaurantSummary)
def suspend_restaurant(
    restaurant_id: UUID,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminRestaurantSummary:
    set_no_store_headers(response)
    return _transition_restaurant_status(
        restaurant_id,
        expected_status=RestaurantStatus.APPROVED,
        target_status=RestaurantStatus.SUSPENDED,
        actor_id=admin.id,
        db=db,
    )


@router.post("/restaurants/{restaurant_id}/reactivate", response_model=AdminRestaurantSummary)
def reactivate_restaurant(
    restaurant_id: UUID,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminRestaurantSummary:
    set_no_store_headers(response)
    return _transition_restaurant_status(
        restaurant_id,
        expected_status=RestaurantStatus.SUSPENDED,
        target_status=RestaurantStatus.APPROVED,
        actor_id=admin.id,
        db=db,
    )


class VerifyVendorTypeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verified_vendor_type: VendorType


@router.post(
    "/restaurants/{restaurant_id}/verify-vendor-type",
    response_model=AdminRestaurantSummary,
)
def verify_restaurant_vendor_type(
    restaurant_id: UUID,
    payload: VerifyVendorTypeRequest,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminRestaurantSummary:
    set_no_store_headers(response)
    try:
        restaurant = db.scalar(
            select(Restaurant)
            .where(Restaurant.id == restaurant_id)
            .with_for_update()
        )
        if restaurant is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Restaurant not found.",
            )
        if restaurant.status == RestaurantStatus.REJECTED.value:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Rejected restaurants cannot be verified.",
            )

        previous_vendor_type = restaurant.vendor_type
        restaurant.vendor_type = payload.verified_vendor_type.value
        restaurant.vendor_type_verified_at = func.now()
        restaurant.vendor_type_verified_by = admin.id
        if previous_vendor_type != payload.verified_vendor_type.value:
            restaurant.agreement_version = None
            restaurant.agreement_accepted_at = None
            restaurant.agreement_commission_bps = None
        restaurant.updated_at = func.now()
        record_admin_audit_event(
            db,
            actor_id=admin.id,
            action_type="restaurant.verify_vendor_type",
            target_type="restaurant",
            target_id=restaurant.id,
            target_label=restaurant.name,
            previous_state=previous_vendor_type,
            new_state=payload.verified_vendor_type.value,
            details={
                "restaurant_slug": restaurant.slug,
                "previous_vendor_type": previous_vendor_type,
                "verified_vendor_type": payload.verified_vendor_type.value,
                "vendor_type_verified": True,
            },
        )
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except SQLAlchemyError:
        db.rollback()
        raise

    db.refresh(restaurant)
    member_count = int(
        db.scalar(
            select(func.count(RestaurantMember.id)).where(
                RestaurantMember.restaurant_id == restaurant_id
            )
        )
        or 0
    )
    order_count = int(
        db.scalar(select(func.count(Order.id)).where(Order.restaurant_id == restaurant_id)) or 0
    )
    menu_row = db.execute(
        select(
            func.count(MenuItem.id),
            func.coalesce(func.sum(case((MenuItem.is_available.is_(True), 1), else_=0)), 0),
        ).where(MenuItem.restaurant_id == restaurant_id)
    ).one()
    return AdminRestaurantSummary(
        id=restaurant.id,
        name=restaurant.name,
        slug=restaurant.slug,
        vendor_type=restaurant.vendor_type,
        vendor_type_verified_at=restaurant.vendor_type_verified_at,
        fssai_mode=restaurant.fssai_mode,
        fssai_status=restaurant.fssai_status,
        fssai_number=restaurant.fssai_number,
        fssai_holder_name=restaurant.fssai_holder_name,
        fssai_verified_at=restaurant.fssai_verified_at,
        description=restaurant.description,
        address=restaurant.address,
        phone=restaurant.phone,
        status=restaurant.status,
        member_count=member_count,
        order_count=order_count,
        available_menu_items=int(menu_row[1] or 0),
        total_menu_items=int(menu_row[0] or 0),
        created_at=restaurant.created_at,
        updated_at=restaurant.updated_at,
    )


@router.get("/orders", response_model=list[AdminOrderSummary])
def list_admin_orders(
    response: Response,
    order_status: Optional[OrderStatus] = Query(default=None),
    payment_status: Optional[PaymentStatus] = Query(default=None),
    restaurant_id: Optional[UUID] = Query(default=None),
    search: Optional[str] = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> list[AdminOrderSummary]:
    set_no_store_headers(response)
    now = datetime.now(timezone.utc)
    statement = (
        select(Order)
        .options(
            joinedload(Order.restaurant),
            selectinload(Order.payments),
            selectinload(Order.refunds),
            selectinload(Order.commission_entries),
        )
    )
    if order_status is not None:
        statement = statement.where(Order.order_status == order_status.value)
    if payment_status is not None:
        statement = statement.where(Order.payment_status == payment_status.value)
    if restaurant_id is not None:
        statement = statement.where(Order.restaurant_id == restaurant_id)
    if search is not None and search.strip():
        needle = f"%{search.strip().lower()}%"
        statement = statement.where(
            or_(
                func.lower(Order.order_number).like(needle),
                Order.restaurant.has(func.lower(Restaurant.name).like(needle)),
            )
        )

    orders = db.scalars(
        statement.order_by(Order.created_at.desc(), Order.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()

    summaries: list[AdminOrderSummary] = []
    for order in orders:
        latest_payment = (
            max(order.payments, key=lambda entry: (entry.created_at, entry.id))
            if order.payments
            else None
        )
        latest_refund = (
            max(order.refunds, key=lambda entry: (entry.created_at, entry.id))
            if order.refunds
            else None
        )
        eligible, action_type, reason = assess_manual_refund_eligibility(
            order,
            list(order.payments),
            list(order.refunds),
            list(order.commission_entries),
            now=now,
        )
        summaries.append(
            AdminOrderSummary(
                id=order.id,
                order_number=order.order_number,
                restaurant_id=order.restaurant_id,
                restaurant_name=order.restaurant.name,
                subtotal=order.subtotal,
                commission_amount=order.commission_amount,
                restaurant_amount=order.restaurant_amount,
                total_amount=order.total_amount,
                order_status=order.order_status,
                payment_status=order.payment_status,
                order_location_type=order.order_location_type,
                reconciliation_reason=order.reconciliation_reason,
                cancellation_reason=order.cancellation_reason,
                paid_at=order.paid_at,
                created_at=order.created_at,
                latest_payment=(
                    AdminOrderPaymentSummary(
                        id=latest_payment.id,
                        status=latest_payment.status,
                        amount=latest_payment.amount,
                        currency=latest_payment.currency,
                        provider_order_id=latest_payment.provider_order_id,
                        provider_payment_id=latest_payment.provider_payment_id,
                    )
                    if latest_payment is not None
                    else None
                ),
                latest_refund=(
                    AdminOrderRefundSummary(
                        id=latest_refund.id,
                        status=latest_refund.status,
                        source=latest_refund.source,
                        amount=latest_refund.amount,
                        reason=latest_refund.reason,
                        attempt_count=latest_refund.attempt_count,
                        provider_error_code=latest_refund.provider_error_code,
                        updated_at=latest_refund.updated_at,
                        processed_at=latest_refund.processed_at,
                    )
                    if latest_refund is not None
                    else None
                ),
                refund_eligibility=AdminRefundEligibility(
                    eligible=eligible,
                    action_type=action_type,
                    reason=reason,
                ),
            )
        )
    return summaries


@router.get("/refunds-and-commissions", response_model=AdminRefundsAndCommissionsResponse)
def list_admin_refunds_and_commissions(
    response: Response,
    refund_status: Optional[RefundStatus] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminRefundsAndCommissionsResponse:
    set_no_store_headers(response)
    now = datetime.now(timezone.utc)

    refund_stmt = (
        select(Refund, Order, Restaurant.name)
        .join(Order, Order.id == Refund.order_id)
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
    )
    if refund_status is not None:
        refund_stmt = refund_stmt.where(Refund.status == refund_status.value)
    refund_rows = db.execute(
        refund_stmt.order_by(Refund.created_at.desc(), Refund.id.desc())
        .offset(offset)
        .limit(limit)
    ).all()

    payment_ids = {refund.payment_id for refund, _order, _restaurant_name in refund_rows}
    order_ids = {order.id for _refund, order, _restaurant_name in refund_rows}
    payments_by_id: dict[UUID, Payment] = {}
    commissions_by_key: dict[tuple[UUID, UUID], CommissionLedger] = {}
    if payment_ids:
        for payment in db.scalars(select(Payment).where(Payment.id.in_(payment_ids))).all():
            payments_by_id[payment.id] = payment
    if order_ids and payment_ids:
        for entry in db.scalars(
            select(CommissionLedger).where(
                CommissionLedger.order_id.in_(order_ids),
                CommissionLedger.payment_id.in_(payment_ids),
                CommissionLedger.entry_type == "commission",
            )
        ).all():
            if entry.payment_id is not None:
                commissions_by_key[(entry.order_id, entry.payment_id)] = entry

    refunds: list[AdminRefundRecord] = []
    for refund, order, restaurant_name in refund_rows:
        payment = payments_by_id.get(refund.payment_id)
        commission = commissions_by_key.get((order.id, refund.payment_id))
        retry_eligible, retry_reason = assess_retry_eligibility(
            order,
            payment,
            refund,
            commission,
            now=now,
        )
        refunds.append(
            AdminRefundRecord(
                id=refund.id,
                order_id=refund.order_id,
                order_number=order.order_number,
                restaurant_name=restaurant_name,
                amount=refund.amount,
                currency=refund.currency,
                status=refund.status,
                source=refund.source,
                reason=refund.reason,
                provider_status=refund.provider_status,
                provider_error_code=refund.provider_error_code,
                attempt_count=refund.attempt_count,
                retry_eligible=retry_eligible,
                retry_ineligible_reason=retry_reason,
                reconciliation_required=(
                    refund.status == RefundStatus.RECONCILIATION_REQUIRED.value
                    or order.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value
                ),
                created_at=refund.created_at,
                updated_at=refund.updated_at,
                processed_at=refund.processed_at,
            )
        )

    commission_rows = db.execute(
        select(CommissionLedger, Order.order_number, Restaurant.name)
        .join(Order, Order.id == CommissionLedger.order_id)
        .join(Restaurant, Restaurant.id == CommissionLedger.restaurant_id)
        .order_by(CommissionLedger.created_at.desc(), CommissionLedger.id.desc())
        .offset(offset)
        .limit(limit)
    )
    commissions = [
        AdminCommissionRecord(
            id=entry.id,
            order_id=entry.order_id,
            order_number=order_number,
            restaurant_name=restaurant_name,
            entry_type=entry.entry_type,
            amount=entry.amount,
            description=entry.description,
            created_at=entry.created_at,
        )
        for entry, order_number, restaurant_name in commission_rows
    ]

    return AdminRefundsAndCommissionsResponse(
        refunds=refunds,
        commissions=commissions,
        commission_summary=_commission_totals(db),
        settlement_status=_settlement_status_payload(),
    )


@router.get("/customers", response_model=list[AdminCustomerSummary])
def list_admin_customers(
    response: Response,
    account_status: Literal["all", "active", "disabled"] = Query(default="all", alias="status"),
    search: Optional[str] = Query(default=None, max_length=100),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> list[AdminCustomerSummary]:
    set_no_store_headers(response)

    order_subquery = (
        select(
            Order.customer_id.label("customer_id"),
            func.count(Order.id).label("order_count"),
        )
        .group_by(Order.customer_id)
        .subquery()
    )
    statement = (
        select(Profile, func.coalesce(order_subquery.c.order_count, 0))
        .outerjoin(order_subquery, order_subquery.c.customer_id == Profile.id)
        .where(Profile.role == ProfileRole.CUSTOMER.value)
    )
    if account_status == "active":
        statement = statement.where(Profile.disabled_at.is_(None))
    elif account_status == "disabled":
        statement = statement.where(Profile.disabled_at.is_not(None))

    if search is not None and search.strip():
        needle = f"%{search.strip().lower()}%"
        statement = statement.where(
            or_(
                func.lower(func.coalesce(Profile.full_name, "")).like(needle),
                func.lower(func.coalesce(Profile.email, "")).like(needle),
            )
        )

    rows = db.execute(
        statement.order_by(Profile.created_at.desc(), Profile.id.desc())
        .offset(offset)
        .limit(limit)
    )
    return [
        AdminCustomerSummary(
            id=profile.id,
            full_name=profile.full_name,
            email=profile.email,
            phone_verified=bool(
                profile.verified_phone and profile.phone_verified_at
            ),
            profile_completed=bool(profile.profile_completed_at),
            default_location_type=profile.default_location_type,
            disabled_at=profile.disabled_at,
            order_count=int(order_count),
            created_at=profile.created_at,
        )
        for profile, order_count in rows
    ]


def _format_actor_label(full_name: Optional[str], email: Optional[str]) -> Optional[str]:
    cleaned_name = full_name.strip() if full_name else ""
    cleaned_email = email.strip() if email else ""
    if cleaned_name and cleaned_email:
        return f"{cleaned_name} ({cleaned_email})"
    return cleaned_name or cleaned_email or None


@router.get("/audit", response_model=AdminAuditResponse)
def list_admin_audit_history(
    response: Response,
    category: Literal[
        "all",
        "admin_action",
        "order_status",
        "pickup_verification",
        "webhook",
    ] = Query(default="all"),
    action_type: Optional[str] = Query(default=None, max_length=64),
    target_type: Optional[Literal["restaurant", "order", "refund"]] = Query(default=None),
    actor_id: Optional[UUID] = Query(default=None),
    search: Optional[str] = Query(default=None, max_length=100),
    date_from: Optional[date] = Query(default=None),
    date_to: Optional[date] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminAuditResponse:
    set_no_store_headers(response)
    if date_from is not None and date_to is not None and date_from > date_to:
        raise HTTPException(
            status_code=422,
            detail="date_from cannot be after date_to.",
        )

    start_dt = (
        datetime.combine(date_from, time.min, tzinfo=timezone.utc)
        if date_from is not None
        else None
    )
    end_dt = (
        datetime.combine(date_to + timedelta(days=1), time.min, tzinfo=timezone.utc)
        if date_to is not None
        else None
    )
    cleaned_action = action_type.strip() if action_type and action_type.strip() else None
    needle = f"%{search.strip().lower()}%" if search and search.strip() else None
    fetch_window = offset + limit + 1
    events: list[AdminAuditEvent] = []
    total_count: Optional[int] = None

    if category in ("all", "admin_action"):
        actor_profile = aliased(Profile)
        admin_stmt = select(
            AdminAuditLog,
            actor_profile.full_name,
            actor_profile.email,
        ).outerjoin(actor_profile, actor_profile.id == AdminAuditLog.actor_id)
        if cleaned_action is not None:
            admin_stmt = admin_stmt.where(AdminAuditLog.action_type == cleaned_action)
        if target_type is not None:
            admin_stmt = admin_stmt.where(AdminAuditLog.target_type == target_type)
        if actor_id is not None:
            admin_stmt = admin_stmt.where(AdminAuditLog.actor_id == actor_id)
        if start_dt is not None:
            admin_stmt = admin_stmt.where(AdminAuditLog.created_at >= start_dt)
        if end_dt is not None:
            admin_stmt = admin_stmt.where(AdminAuditLog.created_at < end_dt)
        if needle is not None:
            admin_stmt = admin_stmt.where(
                or_(
                    func.lower(AdminAuditLog.action_type).like(needle),
                    func.lower(func.coalesce(AdminAuditLog.target_label, "")).like(needle),
                    func.lower(func.coalesce(AdminAuditLog.reason, "")).like(needle),
                    func.lower(func.coalesce(actor_profile.full_name, "")).like(needle),
                    func.lower(func.coalesce(actor_profile.email, "")).like(needle),
                )
            )

        if category == "admin_action":
            count_subq = admin_stmt.with_only_columns(AdminAuditLog.id).subquery()
            total_count = int(db.scalar(select(func.count()).select_from(count_subq)) or 0)

        rows = db.execute(
            admin_stmt.order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc())
            .offset(offset if category == "admin_action" else 0)
            .limit(limit + 1 if category == "admin_action" else fetch_window)
        ).all()
        for row, full_name, email in rows:
            transition = (
                f" ({row.previous_state} -> {row.new_state})"
                if row.previous_state and row.new_state
                else ""
            )
            reason_suffix = f" Reason: {row.reason}" if row.reason else ""
            events.append(
                AdminAuditEvent(
                    id=f"admin-{row.id}",
                    category="admin_action",
                    occurred_at=row.created_at,
                    event_name=row.action_type,
                    subject=row.target_label or str(row.target_id),
                    detail=f"Admin action {row.action_type}{transition}.{reason_suffix}".strip(),
                    actor_id=row.actor_id,
                    actor_label=_format_actor_label(full_name, email),
                    target_type=row.target_type,
                    target_id=row.target_id,
                    previous_state=row.previous_state,
                    new_state=row.new_state,
                    reason=row.reason,
                    details=row.details if isinstance(row.details, dict) else None,
                )
            )

    order_actor_ids: set[UUID] = set()
    status_rows: list[tuple[OrderStatusHistory, str]] = []
    pickup_rows: list[tuple[PickupVerificationEvent, str]] = []

    if (
        category in ("all", "order_status")
        and target_type in (None, "order")
    ):
        status_stmt = select(OrderStatusHistory, Order.order_number).join(
            Order, Order.id == OrderStatusHistory.order_id
        )
        if cleaned_action is not None:
            status_stmt = status_stmt.where(OrderStatusHistory.new_status == cleaned_action)
        if actor_id is not None:
            status_stmt = status_stmt.where(OrderStatusHistory.changed_by == actor_id)
        if start_dt is not None:
            status_stmt = status_stmt.where(OrderStatusHistory.created_at >= start_dt)
        if end_dt is not None:
            status_stmt = status_stmt.where(OrderStatusHistory.created_at < end_dt)
        if needle is not None:
            status_stmt = status_stmt.where(
                or_(
                    func.lower(Order.order_number).like(needle),
                    func.lower(OrderStatusHistory.new_status).like(needle),
                    func.lower(func.coalesce(OrderStatusHistory.old_status, "")).like(needle),
                )
            )
        status_rows = db.execute(
            status_stmt.order_by(
                OrderStatusHistory.created_at.desc(),
                OrderStatusHistory.id.desc(),
            ).limit(fetch_window)
        ).all()
        order_actor_ids.update(row.changed_by for row, _ in status_rows if row.changed_by is not None)

    if (
        category in ("all", "pickup_verification")
        and target_type in (None, "order")
    ):
        pickup_stmt = select(PickupVerificationEvent, Order.order_number).join(
            Order, Order.id == PickupVerificationEvent.order_id
        )
        if cleaned_action is not None:
            pickup_stmt = pickup_stmt.where(PickupVerificationEvent.event_type == cleaned_action)
        if actor_id is not None:
            pickup_stmt = pickup_stmt.where(PickupVerificationEvent.actor_id == actor_id)
        if start_dt is not None:
            pickup_stmt = pickup_stmt.where(PickupVerificationEvent.created_at >= start_dt)
        if end_dt is not None:
            pickup_stmt = pickup_stmt.where(PickupVerificationEvent.created_at < end_dt)
        if needle is not None:
            pickup_stmt = pickup_stmt.where(
                or_(
                    func.lower(Order.order_number).like(needle),
                    func.lower(PickupVerificationEvent.event_type).like(needle),
                )
            )
        pickup_rows = db.execute(
            pickup_stmt.order_by(
                PickupVerificationEvent.created_at.desc(),
                PickupVerificationEvent.id.desc(),
            ).limit(fetch_window)
        ).all()
        order_actor_ids.update(row.actor_id for row, _ in pickup_rows if row.actor_id is not None)

    actor_labels: dict[UUID, Optional[str]] = {}
    if order_actor_ids:
        for prof in db.scalars(select(Profile).where(Profile.id.in_(order_actor_ids))).all():
            actor_labels[prof.id] = _format_actor_label(prof.full_name, prof.email)

    for row, order_number in status_rows:
        transition = (
            f"{row.old_status} -> {row.new_status}"
            if row.old_status
            else row.new_status
        )
        events.append(
            AdminAuditEvent(
                id=f"status-{row.id}",
                category="order_status",
                occurred_at=row.created_at,
                event_name=row.new_status,
                subject=order_number,
                detail=f"Order transitioned {transition}",
                actor_id=row.changed_by,
                actor_label=actor_labels.get(row.changed_by) if row.changed_by else None,
                target_type="order",
                target_id=row.order_id,
                previous_state=row.old_status,
                new_state=row.new_status,
            )
        )

    for row, order_number in pickup_rows:
        events.append(
            AdminAuditEvent(
                id=f"pickup-{row.id}",
                category="pickup_verification",
                occurred_at=row.created_at,
                event_name=row.event_type,
                subject=order_number,
                detail=f"Pickup verification event: {row.event_type}",
                actor_id=row.actor_id,
                actor_label=actor_labels.get(row.actor_id) if row.actor_id else None,
                target_type="order",
                target_id=row.order_id,
            )
        )

    if (
        category in ("all", "webhook")
        and target_type is None
        and actor_id is None
    ):
        webhook_stmt = select(RazorpayWebhookEvent)
        if cleaned_action is not None:
            webhook_stmt = webhook_stmt.where(RazorpayWebhookEvent.event_type == cleaned_action)
        if start_dt is not None:
            webhook_stmt = webhook_stmt.where(RazorpayWebhookEvent.received_at >= start_dt)
        if end_dt is not None:
            webhook_stmt = webhook_stmt.where(RazorpayWebhookEvent.received_at < end_dt)
        if needle is not None:
            webhook_stmt = webhook_stmt.where(
                or_(
                    func.lower(RazorpayWebhookEvent.event_type).like(needle),
                    func.lower(RazorpayWebhookEvent.event_id).like(needle),
                    func.lower(RazorpayWebhookEvent.outcome).like(needle),
                )
            )
        rows = db.scalars(
            webhook_stmt.order_by(
                RazorpayWebhookEvent.received_at.desc(),
                RazorpayWebhookEvent.id.desc(),
            ).limit(fetch_window)
        ).all()
        for row in rows:
            events.append(
                AdminAuditEvent(
                    id=f"webhook-{row.id}",
                    category="webhook",
                    occurred_at=row.received_at,
                    event_name=row.event_type,
                    subject=row.event_id,
                    detail=f"Webhook outcome: {row.outcome}"
                    + (f" ({row.error_reason})" if row.error_reason else ""),
                    actor_id=None,
                )
            )

    if category == "admin_action":
        has_more = len(events) > limit
        paged_events = events[:limit]
    else:
        events.sort(key=lambda item: (as_utc(item.occurred_at), item.id), reverse=True)
        has_more = len(events) > offset + limit
        paged_events = events[offset : offset + limit]

    return AdminAuditResponse(
        events=paged_events,
        total_count=total_count,
        has_more=has_more,
        historical_gap_notice=(
            "Admin decisions (application approvals/rejections, restaurant suspensions/reactivations, "
            "manual refund initiations, and refund retries) are persisted in admin_audit_logs from "
            "migration 0013_admin_audit_logs onward. Earlier administrative actions that predate "
            "0013_admin_audit_logs were not recorded separately and are not reconstructed."
        ),
        supported_sources=[
            "AdminAuditLog",
            "OrderStatusHistory",
            "PickupVerificationEvent",
            "RazorpayWebhookEvent",
        ],
        unsupported_sources=[],
    )
