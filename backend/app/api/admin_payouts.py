"""Admin vendor payout overview, batch management, payment confirmation, and audit APIs."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.auth.dependencies import get_admin_profile
from app.db.session import get_db
from app.models import (
    Order,
    PayoutAuditLog,
    PayoutBatch,
    PayoutBatchItem,
    PayoutBatchStatus,
    PayoutPaymentMethod,
    Profile,
    Restaurant,
    RestaurantStatus,
    VendorLedgerEntry,
)
from app.services.payouts import (
    PayoutServiceError,
    compute_vendor_balance_summary,
    confirm_payout_batch_payment,
    create_manual_vendor_adjustment,
    create_payout_batch,
    fail_or_cancel_payout_batch,
    mark_batch_pending_payment,
    sync_vendor_financial_ledger,
    _unreserved_eligible_entries,
)

router = APIRouter(prefix="/admin/payouts", tags=["admin-payouts"])


class AdminVendorPayoutSummary(BaseModel):
    restaurant_id: UUID
    restaurant_name: str
    restaurant_slug: str
    restaurant_status: str
    available_to_receive: Decimal
    pending_payout: Decimal
    total_earned: Decimal
    total_paid: Decimal
    total_refund_adjustments: Decimal
    total_manual_adjustments: Decimal
    blocked_amount: Decimal
    carry_forward_deficit: Decimal
    eligible_order_count: int
    eligible_entry_count: int
    last_payout_at: Optional[datetime] = None
    reconciliation_discrepancy: Decimal
    reconciliation_ok: bool


class AdminPayoutOverviewResponse(BaseModel):
    total_eligible_vendor_balance: Decimal
    total_pending_payouts: Decimal
    total_paid_out: Decimal
    total_refund_adjustments: Decimal
    total_carry_forward_deficit: Decimal
    eligible_vendor_count: int
    reconciliation_discrepancy_count: int
    vendors: list[AdminVendorPayoutSummary]


class AdminVendorPreviewEntry(BaseModel):
    ledger_entry_id: UUID
    entry_type: str
    order_id: Optional[UUID] = None
    order_number: Optional[str] = None
    refund_id: Optional[UUID] = None
    gross_amount: Decimal
    commission_amount: Decimal
    net_amount: Decimal
    description: Optional[str] = None
    reason: Optional[str] = None
    created_at: datetime


class AdminVendorPreviewResponse(BaseModel):
    summary: AdminVendorPayoutSummary
    entries: list[AdminVendorPreviewEntry]


class CreatePayoutBatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    restaurant_id: UUID
    initial_status: Literal["draft", "pending_payment"] = "pending_payment"
    admin_note: Optional[str] = Field(default=None, max_length=500)


class ConfirmPayoutPaymentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    payment_method: PayoutPaymentMethod
    payment_reference: str = Field(min_length=4, max_length=128)
    paid_at: datetime
    admin_note: Optional[str] = Field(default=None, max_length=500)


class BatchReasonRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=1, max_length=500)


class ManualAdjustmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount: Decimal
    reason: str = Field(min_length=1, max_length=500)


class AdminPayoutBatchSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    batch_reference: str
    restaurant_id: UUID
    restaurant_name: Optional[str] = None
    status: str
    gross_amount: Decimal
    commission_amount: Decimal
    adjustment_amount: Decimal
    total_amount: Decimal
    currency: str
    order_count: int
    entry_count: int
    payment_method: Optional[str] = None
    payment_reference: Optional[str] = None
    paid_at: Optional[datetime] = None
    admin_note: Optional[str] = None
    failure_reason: Optional[str] = None
    created_by: UUID
    confirmed_by: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime


class AdminPayoutAuditLogItem(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    payout_batch_id: Optional[UUID] = None
    restaurant_id: UUID
    actor_id: UUID
    action: str
    previous_status: Optional[str] = None
    new_status: Optional[str] = None
    amount: Optional[Decimal] = None
    payment_reference: Optional[str] = None
    reason: Optional[str] = None
    created_at: datetime


class AdminPayoutBatchDetailResponse(AdminPayoutBatchSummary):
    items: list[AdminVendorPreviewEntry]
    audit_logs: list[AdminPayoutAuditLogItem]


def _raise_payout_error(error: PayoutServiceError) -> None:
    raise HTTPException(status_code=error.status_code, detail=error.detail) from None


def _build_vendor_summary(db: Session, restaurant: Restaurant) -> AdminVendorPayoutSummary:
    summary = compute_vendor_balance_summary(db, restaurant.id)
    return AdminVendorPayoutSummary(
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        restaurant_slug=restaurant.slug,
        restaurant_status=restaurant.status,
        available_to_receive=summary.available_to_receive,
        pending_payout=summary.pending_payout,
        total_earned=summary.total_earned,
        total_paid=summary.total_paid,
        total_refund_adjustments=summary.total_refund_adjustments,
        total_manual_adjustments=summary.total_manual_adjustments,
        blocked_amount=summary.blocked_amount,
        carry_forward_deficit=summary.carry_forward_deficit,
        eligible_order_count=summary.eligible_order_count,
        eligible_entry_count=summary.eligible_entry_count,
        last_payout_at=summary.last_payout_at,
        reconciliation_discrepancy=summary.reconciliation_discrepancy,
        reconciliation_ok=summary.reconciliation_ok,
    )


def _batch_detail_response(db: Session, batch: PayoutBatch) -> AdminPayoutBatchDetailResponse:
    restaurant = db.scalar(select(Restaurant).where(Restaurant.id == batch.restaurant_id))
    rows = db.execute(
        select(VendorLedgerEntry, Order.order_number)
        .join(PayoutBatchItem, PayoutBatchItem.ledger_entry_id == VendorLedgerEntry.id)
        .outerjoin(Order, Order.id == VendorLedgerEntry.order_id)
        .where(PayoutBatchItem.payout_batch_id == batch.id)
        .order_by(VendorLedgerEntry.created_at, VendorLedgerEntry.id)
    ).all()
    logs = db.scalars(
        select(PayoutAuditLog)
        .where(PayoutAuditLog.payout_batch_id == batch.id)
        .order_by(desc(PayoutAuditLog.created_at), desc(PayoutAuditLog.id))
    ).all()
    base = AdminPayoutBatchSummary.model_validate(batch).model_dump()
    base["restaurant_name"] = restaurant.name if restaurant is not None else None
    return AdminPayoutBatchDetailResponse(
        **base,
        items=[
            AdminVendorPreviewEntry(
                ledger_entry_id=entry.id,
                entry_type=entry.entry_type,
                order_id=entry.order_id,
                order_number=order_number,
                refund_id=entry.refund_id,
                gross_amount=entry.gross_amount,
                commission_amount=entry.commission_amount,
                net_amount=entry.net_amount,
                description=entry.description,
                reason=entry.reason,
                created_at=entry.created_at,
            )
            for entry, order_number in rows
        ],
        audit_logs=[AdminPayoutAuditLogItem.model_validate(log) for log in logs],
    )


@router.get("/overview", response_model=AdminPayoutOverviewResponse)
def get_admin_payout_overview(
    response: Response,
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminPayoutOverviewResponse:
    set_no_store_headers(response)
    sync_vendor_financial_ledger(db)
    db.commit()

    restaurants = db.scalars(
        select(Restaurant)
        .where(Restaurant.status != RestaurantStatus.REJECTED.value)
        .order_by(Restaurant.name)
    ).all()

    vendors: list[AdminVendorPayoutSummary] = []
    total_eligible = Decimal("0.00")
    total_pending = Decimal("0.00")
    total_paid = Decimal("0.00")
    total_refund_adj = Decimal("0.00")
    total_deficit = Decimal("0.00")
    eligible_count = 0
    discrepancy_count = 0

    for restaurant in restaurants:
        vs = _build_vendor_summary(db, restaurant)
        vendors.append(vs)
        total_eligible += vs.available_to_receive
        total_pending += vs.pending_payout
        total_paid += vs.total_paid
        total_refund_adj += vs.total_refund_adjustments
        total_deficit += vs.carry_forward_deficit
        if vs.available_to_receive > Decimal("0.00"):
            eligible_count += 1
        if not vs.reconciliation_ok:
            discrepancy_count += 1

    return AdminPayoutOverviewResponse(
        total_eligible_vendor_balance=total_eligible,
        total_pending_payouts=total_pending,
        total_paid_out=total_paid,
        total_refund_adjustments=total_refund_adj,
        total_carry_forward_deficit=total_deficit,
        eligible_vendor_count=eligible_count,
        reconciliation_discrepancy_count=discrepancy_count,
        vendors=vendors,
    )


@router.get("/vendors/{restaurant_id}/preview", response_model=AdminVendorPreviewResponse)
def preview_vendor_payout(
    restaurant_id: UUID,
    response: Response,
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminVendorPreviewResponse:
    set_no_store_headers(response)
    restaurant = db.scalar(select(Restaurant).where(Restaurant.id == restaurant_id))
    if restaurant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Restaurant not found.")

    sync_vendor_financial_ledger(db, restaurant_id=restaurant_id)
    db.commit()

    summary = _build_vendor_summary(db, restaurant)
    eligible_entries, _blocked = _unreserved_eligible_entries(db, restaurant_id)
    order_ids = {e.order_id for e in eligible_entries if e.order_id is not None}
    orders_by_id = (
        {o.id: o.order_number for o in db.scalars(select(Order).where(Order.id.in_(order_ids))).all()}
        if order_ids
        else {}
    )

    return AdminVendorPreviewResponse(
        summary=summary,
        entries=[
            AdminVendorPreviewEntry(
                ledger_entry_id=entry.id,
                entry_type=entry.entry_type,
                order_id=entry.order_id,
                order_number=orders_by_id.get(entry.order_id) if entry.order_id else None,
                refund_id=entry.refund_id,
                gross_amount=entry.gross_amount,
                commission_amount=entry.commission_amount,
                net_amount=entry.net_amount,
                description=entry.description,
                reason=entry.reason,
                created_at=entry.created_at,
            )
            for entry in eligible_entries
        ],
    )


@router.post(
    "/batches",
    response_model=AdminPayoutBatchDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_admin_payout_batch(
    payload: CreatePayoutBatchRequest,
    response: Response,
    idempotency_key: str = Header(..., alias="Idempotency-Key", min_length=1, max_length=128),
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminPayoutBatchDetailResponse:
    set_no_store_headers(response)
    try:
        batch, is_replay = create_payout_batch(
            db,
            restaurant_id=payload.restaurant_id,
            admin_id=admin.id,
            idempotency_key=idempotency_key,
            initial_status=PayoutBatchStatus(payload.initial_status),
            admin_note=payload.admin_note,
        )
    except PayoutServiceError as error:
        _raise_payout_error(error)
    if is_replay:
        response.status_code = status.HTTP_200_OK
    return _batch_detail_response(db, batch)


@router.get("/batches", response_model=list[AdminPayoutBatchSummary])
def list_admin_payout_batches(
    response: Response,
    batch_status: Optional[PayoutBatchStatus] = Query(default=None, alias="status"),
    restaurant_id: Optional[UUID] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> list[AdminPayoutBatchSummary]:
    set_no_store_headers(response)
    stmt = (
        select(PayoutBatch, Restaurant.name)
        .join(Restaurant, Restaurant.id == PayoutBatch.restaurant_id)
        .order_by(desc(PayoutBatch.created_at), desc(PayoutBatch.id))
        .limit(limit)
        .offset(offset)
    )
    if batch_status is not None:
        stmt = stmt.where(PayoutBatch.status == batch_status.value)
    if restaurant_id is not None:
        stmt = stmt.where(PayoutBatch.restaurant_id == restaurant_id)

    results: list[AdminPayoutBatchSummary] = []
    for batch, rest_name in db.execute(stmt).all():
        data = AdminPayoutBatchSummary.model_validate(batch).model_dump()
        data["restaurant_name"] = rest_name
        results.append(AdminPayoutBatchSummary(**data))
    return results


@router.get("/batches/{batch_id}", response_model=AdminPayoutBatchDetailResponse)
def get_admin_payout_batch_detail(
    batch_id: UUID,
    response: Response,
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminPayoutBatchDetailResponse:
    set_no_store_headers(response)
    batch = db.scalar(select(PayoutBatch).where(PayoutBatch.id == batch_id))
    if batch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Payout batch not found.")
    return _batch_detail_response(db, batch)


@router.post("/batches/{batch_id}/mark-pending", response_model=AdminPayoutBatchDetailResponse)
def mark_admin_payout_batch_pending(
    batch_id: UUID,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminPayoutBatchDetailResponse:
    set_no_store_headers(response)
    try:
        batch = mark_batch_pending_payment(db, batch_id=batch_id, admin_id=admin.id)
    except PayoutServiceError as error:
        _raise_payout_error(error)
    return _batch_detail_response(db, batch)


@router.post("/batches/{batch_id}/confirm-payment", response_model=AdminPayoutBatchDetailResponse)
def confirm_admin_payout_batch_payment(
    batch_id: UUID,
    payload: ConfirmPayoutPaymentRequest,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminPayoutBatchDetailResponse:
    set_no_store_headers(response)
    try:
        batch, _replayed = confirm_payout_batch_payment(
            db,
            batch_id=batch_id,
            admin_id=admin.id,
            payment_method=payload.payment_method,
            payment_reference=payload.payment_reference,
            paid_at=payload.paid_at,
            admin_note=payload.admin_note,
        )
    except PayoutServiceError as error:
        _raise_payout_error(error)
    return _batch_detail_response(db, batch)


@router.post("/batches/{batch_id}/fail", response_model=AdminPayoutBatchDetailResponse)
def fail_admin_payout_batch(
    batch_id: UUID,
    payload: BatchReasonRequest,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminPayoutBatchDetailResponse:
    set_no_store_headers(response)
    try:
        batch = fail_or_cancel_payout_batch(
            db,
            batch_id=batch_id,
            admin_id=admin.id,
            target_status=PayoutBatchStatus.FAILED,
            reason=payload.reason,
        )
    except PayoutServiceError as error:
        _raise_payout_error(error)
    return _batch_detail_response(db, batch)


@router.post("/batches/{batch_id}/cancel", response_model=AdminPayoutBatchDetailResponse)
def cancel_admin_payout_batch(
    batch_id: UUID,
    payload: BatchReasonRequest,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminPayoutBatchDetailResponse:
    set_no_store_headers(response)
    try:
        batch = fail_or_cancel_payout_batch(
            db,
            batch_id=batch_id,
            admin_id=admin.id,
            target_status=PayoutBatchStatus.CANCELLED,
            reason=payload.reason,
        )
    except PayoutServiceError as error:
        _raise_payout_error(error)
    return _batch_detail_response(db, batch)


@router.post(
    "/vendors/{restaurant_id}/adjustments",
    response_model=AdminVendorPreviewEntry,
    status_code=status.HTTP_201_CREATED,
)
def create_admin_manual_adjustment(
    restaurant_id: UUID,
    payload: ManualAdjustmentRequest,
    response: Response,
    admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> AdminVendorPreviewEntry:
    set_no_store_headers(response)
    try:
        entry = create_manual_vendor_adjustment(
            db,
            restaurant_id=restaurant_id,
            admin_id=admin.id,
            amount=payload.amount,
            reason=payload.reason,
        )
    except PayoutServiceError as error:
        _raise_payout_error(error)
    return AdminVendorPreviewEntry(
        ledger_entry_id=entry.id,
        entry_type=entry.entry_type,
        order_id=entry.order_id,
        order_number=None,
        refund_id=entry.refund_id,
        gross_amount=entry.gross_amount,
        commission_amount=entry.commission_amount,
        net_amount=entry.net_amount,
        description=entry.description,
        reason=entry.reason,
        created_at=entry.created_at,
    )


@router.get("/audit-logs", response_model=list[AdminPayoutAuditLogItem])
def list_admin_payout_audit_logs(
    response: Response,
    restaurant_id: Optional[UUID] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _admin: Profile = Depends(get_admin_profile),
    db: Session = Depends(get_db),
) -> list[AdminPayoutAuditLogItem]:
    set_no_store_headers(response)
    stmt = (
        select(PayoutAuditLog)
        .order_by(desc(PayoutAuditLog.created_at), desc(PayoutAuditLog.id))
        .limit(limit)
        .offset(offset)
    )
    if restaurant_id is not None:
        stmt = stmt.where(PayoutAuditLog.restaurant_id == restaurant_id)
    return [AdminPayoutAuditLogItem.model_validate(row) for row in db.scalars(stmt).all()]
