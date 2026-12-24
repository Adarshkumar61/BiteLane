"""Vendor earnings summary, ledger history, and payout history endpoints."""

from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.auth.dependencies import get_approved_restaurant_owner_or_manager
from app.db.session import get_db
from app.models import (
    Order,
    PayoutBatch,
    PayoutBatchItem,
    PayoutBatchStatus,
    Refund,
    RestaurantMember,
    VendorLedgerEntry,
    VendorLedgerEntryType,
)
from app.services.payouts import (
    compute_vendor_balance_summary,
    sync_vendor_financial_ledger,
)

router = APIRouter(
    prefix="/restaurants/{restaurant_id}",
    tags=["vendor-earnings"],
)


class VendorEarningsSummaryResponse(BaseModel):
    restaurant_id: UUID
    available_to_receive: Decimal
    pending_payout: Decimal
    total_earned: Decimal
    total_paid: Decimal
    total_gross_earned: Decimal
    total_commission_deducted: Decimal
    total_refund_adjustments: Decimal
    total_manual_adjustments: Decimal
    total_adjustments: Decimal
    blocked_amount: Decimal
    carry_forward_deficit: Decimal
    eligible_entry_count: int
    eligible_order_count: int
    last_payout_at: Optional[datetime] = None
    reconciliation_discrepancy: Decimal
    reconciliation_ok: bool


class VendorLedgerTransactionItem(BaseModel):
    id: UUID
    entry_type: str
    reference_label: str
    order_id: Optional[UUID] = None
    order_number: Optional[str] = None
    refund_id: Optional[UUID] = None
    payout_batch_id: Optional[UUID] = None
    batch_reference: Optional[str] = None
    gross_amount: Decimal
    commission_amount: Decimal
    net_amount: Decimal
    status: str
    explanation: str
    reason: Optional[str] = None
    created_at: datetime


class VendorLedgerHistoryResponse(BaseModel):
    items: list[VendorLedgerTransactionItem]
    total_count: int
    has_more: bool


class VendorPayoutBatchSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    batch_reference: str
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
    failure_reason: Optional[str] = None
    created_at: datetime


class VendorPayoutBatchOrderItem(BaseModel):
    ledger_entry_id: UUID
    entry_type: str
    order_id: Optional[UUID] = None
    order_number: Optional[str] = None
    refund_id: Optional[UUID] = None
    gross_amount: Decimal
    commission_amount: Decimal
    net_amount: Decimal
    reason: Optional[str] = None
    created_at: datetime


class VendorPayoutBatchDetailResponse(VendorPayoutBatchSummary):
    items: list[VendorPayoutBatchOrderItem]


def _derive_entry_status_and_explanation(
    entry: VendorLedgerEntry,
    active_batch: Optional[PayoutBatch],
    is_blocked: bool,
) -> tuple[str, str]:
    if active_batch is not None:
        if active_batch.status == PayoutBatchStatus.PAID.value:
            return (
                "paid",
                f"Included in paid payout {active_batch.batch_reference}",
            )
        return (
            "pending_payout",
            f"Reserved in payout batch {active_batch.batch_reference}",
        )
    if is_blocked:
        return (
            "blocked",
            "On hold pending refund or payment reconciliation",
        )
    if entry.entry_type == VendorLedgerEntryType.ORDER_EARNING.value:
        return ("available", "Completed order earning (after 5% platform fee)")
    if entry.entry_type == VendorLedgerEntryType.REFUND_ADJUSTMENT.value:
        return ("refund_adjustment", "Refund deduction applied to payable balance")
    return ("manual_adjustment", "Admin ledger adjustment")


@router.get("/earnings/summary", response_model=VendorEarningsSummaryResponse)
def get_vendor_earnings_summary(
    restaurant_id: UUID,
    response: Response,
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
) -> VendorEarningsSummaryResponse:
    set_no_store_headers(response)
    sync_vendor_financial_ledger(db, restaurant_id=restaurant_id)
    db.commit()
    summary = compute_vendor_balance_summary(db, restaurant_id)
    return VendorEarningsSummaryResponse(**summary.__dict__)


@router.get("/earnings/ledger", response_model=VendorLedgerHistoryResponse)
def list_vendor_earnings_ledger(
    restaurant_id: UUID,
    response: Response,
    filter_mode: Literal["all", "earnings", "pending", "paid", "adjustments"] = Query(
        default="all",
        alias="filter",
    ),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
) -> VendorLedgerHistoryResponse:
    set_no_store_headers(response)
    sync_vendor_financial_ledger(db, restaurant_id=restaurant_id)
    db.commit()

    entries = list(
        db.scalars(
            select(VendorLedgerEntry)
            .where(VendorLedgerEntry.restaurant_id == restaurant_id)
            .order_by(desc(VendorLedgerEntry.created_at), desc(VendorLedgerEntry.id))
        ).all()
    )

    order_ids = {e.order_id for e in entries if e.order_id is not None}
    orders_by_id = (
        {
            o.id: o
            for o in db.scalars(select(Order).where(Order.id.in_(order_ids))).all()
        }
        if order_ids
        else {}
    )
    blocking_order_ids = set(
        db.scalars(
            select(Refund.order_id).where(
                Refund.order_id.in_(order_ids),
                Refund.status.in_(("pending", "reconciliation_required")),
            )
        ).all()
        if order_ids
        else []
    )
    for oid, order in orders_by_id.items():
        if order.payment_status == "reconciliation_required":
            blocking_order_ids.add(oid)

    active_items = db.execute(
        select(PayoutBatchItem.ledger_entry_id, PayoutBatch)
        .join(PayoutBatch, PayoutBatch.id == PayoutBatchItem.payout_batch_id)
        .where(
            PayoutBatchItem.restaurant_id == restaurant_id,
            PayoutBatchItem.is_active_reservation.is_(True),
        )
    ).all()
    batch_by_entry_id = {entry_id: batch for entry_id, batch in active_items}

    filtered_items: list[VendorLedgerTransactionItem] = []
    for entry in entries:
        batch = batch_by_entry_id.get(entry.id)
        is_blocked = bool(
            entry.order_id is not None
            and entry.order_id in blocking_order_ids
            and entry.entry_type == VendorLedgerEntryType.ORDER_EARNING.value
        )
        derived_status, explanation = _derive_entry_status_and_explanation(
            entry,
            batch,
            is_blocked,
        )

        if filter_mode == "earnings" and entry.entry_type != VendorLedgerEntryType.ORDER_EARNING.value:
            continue
        if filter_mode == "pending" and derived_status != "pending_payout":
            continue
        if filter_mode == "paid" and derived_status != "paid":
            continue
        if filter_mode == "adjustments" and entry.entry_type == VendorLedgerEntryType.ORDER_EARNING.value:
            continue

        order = orders_by_id.get(entry.order_id) if entry.order_id else None
        ref_label = (
            f"Order #{order.order_number}"
            if order is not None
            else (entry.description or "Ledger adjustment")
        )
        filtered_items.append(
            VendorLedgerTransactionItem(
                id=entry.id,
                entry_type=entry.entry_type,
                reference_label=ref_label,
                order_id=entry.order_id,
                order_number=order.order_number if order is not None else None,
                refund_id=entry.refund_id,
                payout_batch_id=batch.id if batch is not None else None,
                batch_reference=batch.batch_reference if batch is not None else None,
                gross_amount=entry.gross_amount,
                commission_amount=entry.commission_amount,
                net_amount=entry.net_amount,
                status=derived_status,
                explanation=explanation,
                reason=entry.reason,
                created_at=entry.created_at,
            )
        )

    total_count = len(filtered_items)
    sliced = filtered_items[offset : offset + limit]
    return VendorLedgerHistoryResponse(
        items=sliced,
        total_count=total_count,
        has_more=(offset + len(sliced)) < total_count,
    )


@router.get("/payouts", response_model=list[VendorPayoutBatchSummary])
def list_vendor_payouts(
    restaurant_id: UUID,
    response: Response,
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
) -> list[VendorPayoutBatchSummary]:
    set_no_store_headers(response)
    batches = db.scalars(
        select(PayoutBatch)
        .where(PayoutBatch.restaurant_id == restaurant_id)
        .order_by(desc(PayoutBatch.created_at), desc(PayoutBatch.id))
        .limit(limit)
        .offset(offset)
    ).all()
    return [VendorPayoutBatchSummary.model_validate(b) for b in batches]


@router.get("/payouts/{batch_id}", response_model=VendorPayoutBatchDetailResponse)
def get_vendor_payout_detail(
    restaurant_id: UUID,
    batch_id: UUID,
    response: Response,
    _membership: RestaurantMember = Depends(get_approved_restaurant_owner_or_manager),
    db: Session = Depends(get_db),
) -> VendorPayoutBatchDetailResponse:
    set_no_store_headers(response)
    batch = db.scalar(
        select(PayoutBatch).where(
            PayoutBatch.id == batch_id,
            PayoutBatch.restaurant_id == restaurant_id,
        )
    )
    if batch is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Payout batch not found.",
        )

    rows = db.execute(
        select(VendorLedgerEntry, Order.order_number)
        .join(PayoutBatchItem, PayoutBatchItem.ledger_entry_id == VendorLedgerEntry.id)
        .outerjoin(Order, Order.id == VendorLedgerEntry.order_id)
        .where(PayoutBatchItem.payout_batch_id == batch.id)
        .order_by(VendorLedgerEntry.created_at, VendorLedgerEntry.id)
    ).all()

    base = VendorPayoutBatchSummary.model_validate(batch).model_dump()
    return VendorPayoutBatchDetailResponse(
        **base,
        items=[
            VendorPayoutBatchOrderItem(
                ledger_entry_id=entry.id,
                entry_type=entry.entry_type,
                order_id=entry.order_id,
                order_number=order_number,
                refund_id=entry.refund_id,
                gross_amount=entry.gross_amount,
                commission_amount=entry.commission_amount,
                net_amount=entry.net_amount,
                reason=entry.reason,
                created_at=entry.created_at,
            )
            for entry, order_number in rows
        ],
    )
