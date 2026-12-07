from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel
from sqlalchemy import case, func, or_, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, joinedload, selectinload

from app.api.headers import set_no_store_headers
from app.auth.dependencies import get_admin_profile
from app.db.session import get_db
from app.models import (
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
)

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
    processed_at: Optional[datetime]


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
    created_at: datetime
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
    category: Literal["order_status", "pickup_verification", "webhook"]
    occurred_at: datetime
    event_name: str
    subject: str
    detail: str
    actor_id: Optional[UUID]


class AdminAuditResponse(BaseModel):
    events: list[AdminAuditEvent]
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
                "OrderStatusHistory",
                "PickupVerificationEvent",
                "RazorpayWebhookEvent",
            ],
            "missing_sources": [
                "Dedicated admin_audit_logs table for application approvals, restaurant suspensions, and account moderation is not yet implemented.",
            ],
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
        db.commit()
    except HTTPException:
        db.rollback()
        raise
    except SQLAlchemyError:
        db.rollback()
        raise

    restaurant = db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Restaurant not found.")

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
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminRestaurantSummary:
    set_no_store_headers(response)
    return _transition_restaurant_status(
        restaurant_id,
        expected_status=RestaurantStatus.APPROVED,
        target_status=RestaurantStatus.SUSPENDED,
        db=db,
    )


@router.post("/restaurants/{restaurant_id}/reactivate", response_model=AdminRestaurantSummary)
def reactivate_restaurant(
    restaurant_id: UUID,
    response: Response,
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminRestaurantSummary:
    set_no_store_headers(response)
    return _transition_restaurant_status(
        restaurant_id,
        expected_status=RestaurantStatus.SUSPENDED,
        target_status=RestaurantStatus.APPROVED,
        db=db,
    )


@router.get("/orders", response_model=list[AdminOrderSummary])
def list_admin_orders(
    response: Response,
    order_status: Optional[OrderStatus] = Query(default=None),
    payment_status: Optional[PaymentStatus] = Query(default=None),
    restaurant_id: Optional[UUID] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> list[AdminOrderSummary]:
    set_no_store_headers(response)
    statement = (
        select(Order)
        .options(
            joinedload(Order.restaurant),
            selectinload(Order.payments),
            selectinload(Order.refunds),
        )
    )
    if order_status is not None:
        statement = statement.where(Order.order_status == order_status.value)
    if payment_status is not None:
        statement = statement.where(Order.payment_status == payment_status.value)
    if restaurant_id is not None:
        statement = statement.where(Order.restaurant_id == restaurant_id)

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
                        processed_at=latest_refund.processed_at,
                    )
                    if latest_refund is not None
                    else None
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

    refund_stmt = (
        select(Refund, Order.order_number, Restaurant.name)
        .join(Order, Order.id == Refund.order_id)
        .join(Restaurant, Restaurant.id == Order.restaurant_id)
    )
    if refund_status is not None:
        refund_stmt = refund_stmt.where(Refund.status == refund_status.value)
    refund_rows = db.execute(
        refund_stmt.order_by(Refund.created_at.desc(), Refund.id.desc())
        .offset(offset)
        .limit(limit)
    )
    refunds = [
        AdminRefundRecord(
            id=refund.id,
            order_id=refund.order_id,
            order_number=order_number,
            restaurant_name=restaurant_name,
            amount=refund.amount,
            currency=refund.currency,
            status=refund.status,
            source=refund.source,
            reason=refund.reason,
            provider_status=refund.provider_status,
            provider_error_code=refund.provider_error_code,
            attempt_count=refund.attempt_count,
            created_at=refund.created_at,
            processed_at=refund.processed_at,
        )
        for refund, order_number, restaurant_name in refund_rows
    ]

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


@router.get("/audit", response_model=AdminAuditResponse)
def list_admin_audit_history(
    response: Response,
    category: Literal["all", "order_status", "pickup_verification", "webhook"] = Query(
        default="all"
    ),
    limit: int = Query(default=50, ge=1, le=100),
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminAuditResponse:
    set_no_store_headers(response)
    events: list[AdminAuditEvent] = []

    if category in ("all", "order_status"):
        rows = db.execute(
            select(OrderStatusHistory, Order.order_number)
            .join(Order, Order.id == OrderStatusHistory.order_id)
            .order_by(OrderStatusHistory.created_at.desc(), OrderStatusHistory.id.desc())
            .limit(limit)
        )
        for row, order_number in rows:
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
                )
            )

    if category in ("all", "pickup_verification"):
        rows = db.execute(
            select(PickupVerificationEvent, Order.order_number)
            .join(Order, Order.id == PickupVerificationEvent.order_id)
            .order_by(
                PickupVerificationEvent.created_at.desc(),
                PickupVerificationEvent.id.desc(),
            )
            .limit(limit)
        )
        for row, order_number in rows:
            events.append(
                AdminAuditEvent(
                    id=f"pickup-{row.id}",
                    category="pickup_verification",
                    occurred_at=row.created_at,
                    event_name=row.event_type,
                    subject=order_number,
                    detail=f"Pickup verification event: {row.event_type}",
                    actor_id=row.actor_id,
                )
            )

    if category in ("all", "webhook"):
        rows = db.scalars(
            select(RazorpayWebhookEvent)
            .order_by(
                RazorpayWebhookEvent.received_at.desc(),
                RazorpayWebhookEvent.id.desc(),
            )
            .limit(limit)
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

    events.sort(key=lambda item: item.occurred_at, reverse=True)
    return AdminAuditResponse(
        events=events[:limit],
        supported_sources=[
            "OrderStatusHistory",
            "PickupVerificationEvent",
            "RazorpayWebhookEvent",
        ],
        unsupported_sources=[
            "Dedicated admin_audit_logs records for application approvals/rejections, restaurant suspensions, and account moderation are not yet persisted by the database schema.",
        ],
    )
