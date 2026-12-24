"""Comprehensive Phase M backend tests: calculations, eligibility, refunds, duplicates, and security."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Callable
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.router import api_router
from app.db.session import get_db

from app.models import (
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    PayoutAuditLog,
    PayoutBatch,
    PayoutBatchItem,
    PayoutBatchStatus,
    PayoutPaymentMethod,
    ProfileRole,
    Refund,
    RefundSource,
    RefundStatus,
    RestaurantMember,
    RestaurantMemberRole,
    VendorLedgerEntry,
    VendorLedgerEntryType,
)
from app.services.payouts import (
    PayoutServiceError,
    _has_verified_captured_payment,
    calculate_order_earning_amounts,
    compute_vendor_balance_summary,
    create_payout_batch,
    record_order_earning_if_eligible,
    record_refund_adjustment_if_eligible,
    sync_vendor_financial_ledger,
)
from tests.test_auth import add_profile, bearer, db_session, token_factory
from tests.test_phase_l_hardening_ux import add_member_to_order, create_refund_eligible_order


@pytest.fixture
def client(db_session: Session):
    app = FastAPI()
    app.include_router(api_router)
    app.dependency_overrides[get_db] = lambda: db_session
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _make_completed_order(
    db: Session,
    *,
    total_amount: Decimal,
    restaurant_id=None,
    customer_id=None,
    order_status: OrderStatus = OrderStatus.COMPLETED,
    payment_status: PaymentStatus = PaymentStatus.SUCCESS,
) -> tuple[Order, Payment]:
    order, payment, _admin = create_refund_eligible_order(
        db,
        total_amount=total_amount,
        order_status=order_status,
    )
    order.payment_status = payment_status.value
    payment.status = (
        PaymentStatus.FAILED.value
        if payment_status == PaymentStatus.RECONCILIATION_REQUIRED
        else payment_status.value
    )
    if restaurant_id is not None:
        order.restaurant_id = restaurant_id
    if customer_id is not None:
        order.customer_id = customer_id
    db.commit()
    db.refresh(order)
    db.refresh(payment)
    return order, payment


def test_phase_m_exact_decimal_commission_and_rounding() -> None:
    assert calculate_order_earning_amounts(Decimal("100.00")) == (
        Decimal("100.00"),
        Decimal("5.00"),
        Decimal("95.00"),
    )
    assert calculate_order_earning_amounts(Decimal("500.00")) == (
        Decimal("500.00"),
        Decimal("25.00"),
        Decimal("475.00"),
    )
    # 999.99 * 0.05 = 49.9995 -> ROUND_HALF_UP = 50.00; net = 949.99
    assert calculate_order_earning_amounts(Decimal("999.99")) == (
        Decimal("999.99"),
        Decimal("50.00"),
        Decimal("949.99"),
    )


def test_phase_m_eligibility_excludes_non_completed_or_unverified_orders(
    db_session: Session,
) -> None:
    c_ok, _ = _make_completed_order(db_session, total_amount=Decimal("500.00"))
    owner_id = add_member_to_order(db_session, c_ok, role=RestaurantMemberRole.OWNER.value)
    rest_id = c_ok.restaurant_id

    for bad_order_status, bad_pay_status in (
        (OrderStatus.PENDING_ACCEPTANCE, PaymentStatus.PENDING),
        (OrderStatus.ACCEPTED, PaymentStatus.SUCCESS),
        (OrderStatus.PREPARING, PaymentStatus.SUCCESS),
        (OrderStatus.READY_FOR_PICKUP, PaymentStatus.SUCCESS),
        (OrderStatus.REJECTED, PaymentStatus.REFUNDED),
        (OrderStatus.CANCELLED, PaymentStatus.FAILED),
        (OrderStatus.EXPIRED, PaymentStatus.FAILED),
        (OrderStatus.COMPLETED, PaymentStatus.PENDING),
        (OrderStatus.COMPLETED, PaymentStatus.FAILED),
        (OrderStatus.COMPLETED, PaymentStatus.RECONCILIATION_REQUIRED),
    ):
        bad_order, _ = _make_completed_order(
            db_session,
            total_amount=Decimal("200.00"),
            restaurant_id=rest_id,
            order_status=bad_order_status,
            payment_status=bad_pay_status,
        )
        assert record_order_earning_if_eligible(db_session, bad_order.id) is None

    # Eligible completed order credits exactly once even if called repeatedly.
    e1 = record_order_earning_if_eligible(db_session, c_ok.id)
    e2 = record_order_earning_if_eligible(db_session, c_ok.id)
    db_session.commit()
    assert e1 is not None
    assert e2 is not None
    assert e1.id == e2.id

    # Order with a pending refund is blocked from payout until resolved.
    o_blocked, p_blocked = _make_completed_order(
        db_session,
        total_amount=Decimal("100.00"),
        restaurant_id=rest_id,
    )
    e_blocked = record_order_earning_if_eligible(db_session, o_blocked.id)
    assert e_blocked is not None
    db_session.add(
        Refund(
            order_id=o_blocked.id,
            payment_id=p_blocked.id,
            initiated_by=owner_id,
            amount=Decimal("100.00"),
            currency="INR",
            reason="Customer dispute pending",
            source=RefundSource.ADMIN_MANUAL.value,
            provider_idempotency_key=f"ref-pend-{uuid4()}",
            status=RefundStatus.PENDING.value,
        )
    )
    db_session.commit()

    summary = compute_vendor_balance_summary(db_session, rest_id)
    assert summary.total_earned == Decimal("570.00")  # 475.00 + 95.00
    assert summary.blocked_amount == Decimal("95.00")
    assert summary.available_to_receive == Decimal("475.00")
    assert summary.reconciliation_ok is True


def test_phase_m_payout_lifecycle_idempotency_immutability_and_post_paid_refund_carry_forward(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    o1, p1 = _make_completed_order(db_session, total_amount=Decimal("500.00"))
    rest_id = o1.restaurant_id
    owner_id = add_member_to_order(db_session, o1, role=RestaurantMemberRole.OWNER.value)
    manager_id = add_member_to_order(db_session, o1, role=RestaurantMemberRole.MANAGER.value)
    staff_id = add_member_to_order(db_session, o1, role=RestaurantMemberRole.STAFF.value)
    other_order, _ = _make_completed_order(db_session, total_amount=Decimal("100.00"))
    other_owner_id = add_member_to_order(db_session, other_order, role=RestaurantMemberRole.OWNER.value)

    admin_id = uuid4()
    add_profile(db_session, admin_id, role=ProfileRole.ADMIN.value)

    record_order_earning_if_eligible(db_session, o1.id)
    db_session.commit()

    # Security checks: staff & other vendor & customer cannot access vendor earnings/payouts or admin APIs.
    assert client.get(f"/restaurants/{rest_id}/earnings/summary", headers=bearer(token_factory(staff_id))).status_code == 403
    assert client.get(f"/restaurants/{rest_id}/earnings/summary", headers=bearer(token_factory(other_owner_id))).status_code == 404
    assert client.get("/admin/payouts/overview", headers=bearer(token_factory(owner_id))).status_code == 403

    # Owner and manager can view summary (₹475.00 available).
    for actor in (owner_id, manager_id):
        res = client.get(f"/restaurants/{rest_id}/earnings/summary", headers=bearer(token_factory(actor)))
        assert res.status_code == 200
        assert Decimal(str(res.json()["available_to_receive"])) == Decimal("475.00")

    # Admin creates payout batch with Idempotency-Key.
    idem_key = f"batch-{uuid4()}"
    b1_res = client.post(
        "/admin/payouts/batches",
        headers={**bearer(token_factory(admin_id)), "Idempotency-Key": idem_key},
        json={"restaurant_id": str(rest_id), "initial_status": "pending_payment"},
    )
    assert b1_res.status_code == 201
    batch_id = b1_res.json()["id"]
    assert Decimal(str(b1_res.json()["total_amount"])) == Decimal("475.00")

    # Idempotent replay returns same batch without duplicating.
    b1_replay = client.post(
        "/admin/payouts/batches",
        headers={**bearer(token_factory(admin_id)), "Idempotency-Key": idem_key},
        json={"restaurant_id": str(rest_id), "initial_status": "pending_payment"},
    )
    assert b1_replay.status_code == 200
    assert b1_replay.json()["id"] == batch_id

    # Second batch with different key fails (no unreserved earnings left).
    b2_res = client.post(
        "/admin/payouts/batches",
        headers={**bearer(token_factory(admin_id)), "Idempotency-Key": f"batch-{uuid4()}"},
        json={"restaurant_id": str(rest_id)},
    )
    assert b2_res.status_code == 409

    # Vendor sees ₹0.00 available and ₹475.00 pending_payout (never double-counted).
    vendor_sum = client.get(f"/restaurants/{rest_id}/earnings/summary", headers=bearer(token_factory(owner_id))).json()
    assert Decimal(str(vendor_sum["available_to_receive"])) == Decimal("0.00")
    assert Decimal(str(vendor_sum["pending_payout"])) == Decimal("475.00")
    assert vendor_sum["reconciliation_ok"] is True

    # Admin confirms payment with UTR/RRN.
    paid_at = datetime.now(timezone.utc).isoformat()
    confirm_res = client.post(
        f"/admin/payouts/batches/{batch_id}/confirm-payment",
        headers=bearer(token_factory(admin_id)),
        json={
            "payment_method": "upi",
            "payment_reference": "UTR1234567890",
            "paid_at": paid_at,
            "admin_note": "UPI transfer sent",
        },
    )
    assert confirm_res.status_code == 200
    assert confirm_res.json()["status"] == "paid"

    # Same payment confirmation retry is idempotent; changing UTR or cancelling paid batch is rejected (409).
    confirm_retry = client.post(
        f"/admin/payouts/batches/{batch_id}/confirm-payment",
        headers=bearer(token_factory(admin_id)),
        json={
            "payment_method": "upi",
            "payment_reference": "UTR1234567890",
            "paid_at": paid_at,
        },
    )
    assert confirm_retry.status_code == 200
    confirm_diff = client.post(
        f"/admin/payouts/batches/{batch_id}/confirm-payment",
        headers=bearer(token_factory(admin_id)),
        json={
            "payment_method": "upi",
            "payment_reference": "UTR9999999999",
            "paid_at": paid_at,
        },
    )
    assert confirm_diff.status_code == 409
    assert client.post(
        f"/admin/payouts/batches/{batch_id}/cancel",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Attempted cancel"},
    ).status_code == 409

    # Post-payout full refund on o1 creates a negative adjustment (-₹475.00) carried forward without mutating paid batch!
    refund = Refund(
        order_id=o1.id,
        payment_id=p1.id,
        initiated_by=admin_id,
        amount=Decimal("500.00"),
        currency="INR",
        reason="Post-pickup quality refund",
        source=RefundSource.ADMIN_MANUAL.value,
        provider_idempotency_key=f"ref-post-{uuid4()}",
        status=RefundStatus.PROCESSED.value,
    )
    db_session.add(refund)
    db_session.flush()
    adj1 = record_refund_adjustment_if_eligible(db_session, refund.id)
    adj2 = record_refund_adjustment_if_eligible(db_session, refund.id)
    db_session.commit()
    assert adj1 is not None and adj2 is not None and adj1.id == adj2.id
    assert adj1.net_amount == Decimal("-475.00")

    after_refund = client.get(f"/restaurants/{rest_id}/earnings/summary", headers=bearer(token_factory(owner_id))).json()
    assert Decimal(str(after_refund["total_paid"])) == Decimal("475.00")
    assert Decimal(str(after_refund["available_to_receive"])) == Decimal("0.00")
    assert Decimal(str(after_refund["carry_forward_deficit"])) == Decimal("475.00")
    assert after_refund["reconciliation_ok"] is True

    # Negative carry-forward offsets the next completed order (₹200.00 -> +₹190.00 net -> deficit becomes ₹285.00, no payout allowed).
    o2, _ = _make_completed_order(db_session, total_amount=Decimal("200.00"), restaurant_id=rest_id)
    record_order_earning_if_eligible(db_session, o2.id)
    db_session.commit()
    offset_sum = client.get(f"/restaurants/{rest_id}/earnings/summary", headers=bearer(token_factory(owner_id))).json()
    assert Decimal(str(offset_sum["carry_forward_deficit"])) == Decimal("285.00")
    assert Decimal(str(offset_sum["available_to_receive"])) == Decimal("0.00")
    assert offset_sum["reconciliation_ok"] is True

    # Next ₹400.00 order (+₹380.00 net) clears the ₹285.00 deficit leaving ₹95.00 available!
    o3, _ = _make_completed_order(db_session, total_amount=Decimal("400.00"), restaurant_id=rest_id)
    record_order_earning_if_eligible(db_session, o3.id)
    db_session.commit()
    final_sum = client.get(f"/restaurants/{rest_id}/earnings/summary", headers=bearer(token_factory(owner_id))).json()
    assert Decimal(str(final_sum["carry_forward_deficit"])) == Decimal("0.00")
    assert Decimal(str(final_sum["available_to_receive"])) == Decimal("95.00")
    assert final_sum["reconciliation_ok"] is True


def test_phase_m_cancel_batch_releases_reservations_and_duplicate_utr_rejected(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    o1, _ = _make_completed_order(db_session, total_amount=Decimal("100.00"))
    o2, _ = _make_completed_order(db_session, total_amount=Decimal("200.00"))
    admin_id = uuid4()
    add_profile(db_session, admin_id, role=ProfileRole.ADMIN.value)
    record_order_earning_if_eligible(db_session, o1.id)
    record_order_earning_if_eligible(db_session, o2.id)
    db_session.commit()

    # Batch 1 for o1.restaurant_id -> cancel -> re-batch -> confirm payment.
    b1_res = client.post(
        "/admin/payouts/batches",
        headers={**bearer(token_factory(admin_id)), "Idempotency-Key": f"k1-{uuid4()}"},
        json={"restaurant_id": str(o1.restaurant_id)},
    )
    assert b1_res.status_code == 201, b1_res.text
    b1 = b1_res.json()
    cancel_res = client.post(
        f"/admin/payouts/batches/{b1['id']}/cancel",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Wrong bank details, retrying"},
    )
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "cancelled"

    b1_re = client.post(
        "/admin/payouts/batches",
        headers={**bearer(token_factory(admin_id)), "Idempotency-Key": f"k2-{uuid4()}"},
        json={"restaurant_id": str(o1.restaurant_id)},
    )
    assert b1_re.status_code == 201
    paid_at = datetime.now(timezone.utc).isoformat()
    assert (
        client.post(
            f"/admin/payouts/batches/{b1_re.json()['id']}/confirm-payment",
            headers=bearer(token_factory(admin_id)),
            json={
                "payment_method": "bank_transfer",
                "payment_reference": "NEFT99887766",
                "paid_at": paid_at,
            },
        ).status_code
        == 200
    )

    # Batch 2 for o2.restaurant_id cannot reuse the same UTR/RRN (case-insensitive).
    b2 = client.post(
        "/admin/payouts/batches",
        headers={**bearer(token_factory(admin_id)), "Idempotency-Key": f"k3-{uuid4()}"},
        json={"restaurant_id": str(o2.restaurant_id)},
    ).json()
    dup_utr = client.post(
        f"/admin/payouts/batches/{b2['id']}/confirm-payment",
        headers=bearer(token_factory(admin_id)),
        json={
            "payment_method": "bank_transfer",
            "payment_reference": "neft99887766",
            "paid_at": paid_at,
        },
    )
    assert dup_utr.status_code == 409


def test_confirm_payment_paid_at_future_tolerance_validation(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    admin_id = uuid4()
    add_profile(db_session, admin_id, role=ProfileRole.ADMIN.value)

    batches: list[str] = []
    for idx in range(4):
        order, _ = _make_completed_order(db_session, total_amount=Decimal("100.00"))
        record_order_earning_if_eligible(db_session, order.id)
        db_session.commit()
        res = client.post(
            "/admin/payouts/batches",
            headers={**bearer(token_factory(admin_id)), "Idempotency-Key": f"time-{idx}-{uuid4()}"},
            json={"restaurant_id": str(order.restaurant_id)},
        )
        assert res.status_code == 201, res.text
        batches.append(res.json()["id"])

    now = datetime.now(timezone.utc)

    # 1. Future beyond 5-minute tolerance (+10 minutes) is rejected with 422.
    too_future = (now + timedelta(minutes=10)).isoformat()
    res_too_future = client.post(
        f"/admin/payouts/batches/{batches[0]}/confirm-payment",
        headers=bearer(token_factory(admin_id)),
        json={
            "payment_method": "upi",
            "payment_reference": "UTRFUTURE10MIN",
            "paid_at": too_future,
        },
    )
    assert res_too_future.status_code == 422
    assert "future" in res_too_future.json()["detail"].lower()

    # 2. Slight clock skew within 5-minute tolerance (+2 minutes) is accepted.
    within_tolerance = (now + timedelta(minutes=2)).isoformat()
    res_within = client.post(
        f"/admin/payouts/batches/{batches[0]}/confirm-payment",
        headers=bearer(token_factory(admin_id)),
        json={
            "payment_method": "upi",
            "payment_reference": "UTRSKEW2MIN",
            "paid_at": within_tolerance,
        },
    )
    assert res_within.status_code == 200, res_within.text

    # 3. Valid past timestamp (-1 hour) is accepted.
    past_ts = (now - timedelta(hours=1)).isoformat()
    res_past = client.post(
        f"/admin/payouts/batches/{batches[1]}/confirm-payment",
        headers=bearer(token_factory(admin_id)),
        json={
            "payment_method": "upi",
            "payment_reference": "UTRPAST1HR",
            "paid_at": past_ts,
        },
    )
    assert res_past.status_code == 200, res_past.text

    # 4. Current timestamp is accepted.
    current_ts = datetime.now(timezone.utc).isoformat()
    res_current = client.post(
        f"/admin/payouts/batches/{batches[2]}/confirm-payment",
        headers=bearer(token_factory(admin_id)),
        json={
            "payment_method": "upi",
            "payment_reference": "UTRCURRENT",
            "paid_at": current_ts,
        },
    )
    assert res_current.status_code == 200, res_current.text

    # 5. Naive past datetime is normalized to UTC and accepted; naive future (+10 min) is rejected.
    naive_future = (datetime.now(timezone.utc) + timedelta(minutes=10)).replace(tzinfo=None).isoformat()
    res_naive_future = client.post(
        f"/admin/payouts/batches/{batches[3]}/confirm-payment",
        headers=bearer(token_factory(admin_id)),
        json={
            "payment_method": "upi",
            "payment_reference": "UTRNAIVEFUTURE",
            "paid_at": naive_future,
        },
    )
    assert res_naive_future.status_code == 422

    naive_past = (datetime.now(timezone.utc) - timedelta(minutes=15)).replace(tzinfo=None).isoformat()
    res_naive_past = client.post(
        f"/admin/payouts/batches/{batches[3]}/confirm-payment",
        headers=bearer(token_factory(admin_id)),
        json={
            "payment_method": "upi",
            "payment_reference": "UTRNAIVEPAST",
            "paid_at": naive_past,
        },
    )
    assert res_naive_past.status_code == 200, res_naive_past.text


def test_phase_m_verified_payment_validation_for_earnings_and_sync(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    # 1. Missing provider_payment_id -> rejected on both direct credit and ledger sync.
    o_no_pid, p_no_pid = _make_completed_order(db_session, total_amount=Decimal("100.00"))
    p_no_pid.provider_payment_id = None
    db_session.commit()
    assert record_order_earning_if_eligible(db_session, o_no_pid.id) is None
    sync_vendor_financial_ledger(db_session, restaurant_id=o_no_pid.restaurant_id)
    assert (
        db_session.scalar(
            select(func.count(VendorLedgerEntry.id)).where(VendorLedgerEntry.order_id == o_no_pid.id)
        )
        == 0
    )

    # 2. Missing provider_order_id -> rejected.
    o_no_oid, p_no_oid = _make_completed_order(db_session, total_amount=Decimal("100.00"))
    p_no_oid.provider_order_id = "   "
    db_session.commit()
    assert record_order_earning_if_eligible(db_session, o_no_oid.id) is None

    # 3. Payment/order amount mismatch -> rejected.
    o_amt, p_amt = _make_completed_order(db_session, total_amount=Decimal("100.00"))
    p_amt.amount = Decimal("90.00")
    p_amt.provider_amount = Decimal("90.00")
    db_session.commit()
    assert record_order_earning_if_eligible(db_session, o_amt.id) is None

    # 4. Provider amount mismatch -> rejected.
    o_pamt, p_pamt = _make_completed_order(db_session, total_amount=Decimal("100.00"))
    p_pamt.provider_amount = Decimal("95.00")
    db_session.commit()
    assert record_order_earning_if_eligible(db_session, o_pamt.id) is None

    # 5. Wrong provider currency -> rejected.
    o_curr, p_curr = _make_completed_order(db_session, total_amount=Decimal("100.00"))
    p_curr.provider_currency = "USD"
    db_session.commit()
    assert record_order_earning_if_eligible(db_session, o_curr.id) is None

    # 6. Unverified / pending payment -> rejected.
    o_pend, p_pend = _make_completed_order(db_session, total_amount=Decimal("100.00"))
    p_pend.status = PaymentStatus.PENDING.value
    db_session.commit()
    assert record_order_earning_if_eligible(db_session, o_pend.id) is None

    # 7. Missing successful payment -> rejected.
    o_none, p_none = _make_completed_order(db_session, total_amount=Decimal("100.00"))
    db_session.delete(p_none)
    db_session.commit()
    assert record_order_earning_if_eligible(db_session, o_none.id) is None

    # 8. Non-razorpay provider, wrong payment currency, and ambiguous multiple successful payments -> rejected.
    o_valid, _p_valid = _make_completed_order(db_session, total_amount=Decimal("100.00"))
    fake_bad_provider = SimpleNamespace(
        provider="stripe",
        provider_payment_id="pay_1",
        provider_order_id="ord_1",
        amount=Decimal("100.00"),
        provider_amount=Decimal("100.00"),
        currency="INR",
        provider_currency="INR",
    )
    monkeypatch.setattr(db_session, "scalars", lambda *_a, **_k: SimpleNamespace(all=lambda: [fake_bad_provider]))
    assert _has_verified_captured_payment(db_session, o_valid) is False

    fake_bad_curr = SimpleNamespace(**{**fake_bad_provider.__dict__, "provider": "razorpay", "currency": "USD"})
    monkeypatch.setattr(db_session, "scalars", lambda *_a, **_k: SimpleNamespace(all=lambda: [fake_bad_curr]))
    assert _has_verified_captured_payment(db_session, o_valid) is False

    fake_good = SimpleNamespace(**{**fake_bad_provider.__dict__, "provider": "razorpay"})
    monkeypatch.setattr(db_session, "scalars", lambda *_a, **_k: SimpleNamespace(all=lambda: [fake_good, fake_good]))
    assert _has_verified_captured_payment(db_session, o_valid) is False
    monkeypatch.undo()

    # 9. Valid captured Razorpay payment creates exactly one earning, idempotent across repeated syncs.
    first_entry = record_order_earning_if_eligible(db_session, o_valid.id)
    assert first_entry is not None
    db_session.commit()
    sync_vendor_financial_ledger(db_session, restaurant_id=o_valid.restaurant_id)
    sync_vendor_financial_ledger(db_session, restaurant_id=o_valid.restaurant_id)
    assert (
        db_session.scalar(
            select(func.count(VendorLedgerEntry.id)).where(VendorLedgerEntry.order_id == o_valid.id)
        )
        == 1
    )


def test_phase_m_reconciliation_discrepancy_blocks_batch_creation(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    o_paid, _ = _make_completed_order(db_session, total_amount=Decimal("200.00"))
    admin_id = uuid4()
    add_profile(db_session, admin_id, role=ProfileRole.ADMIN.value)
    record_order_earning_if_eligible(db_session, o_paid.id)
    db_session.commit()

    # Clean reconciliation permits batch creation.
    clean_res = client.post(
        "/admin/payouts/batches",
        headers={**bearer(token_factory(admin_id)), "Idempotency-Key": f"clean-{uuid4()}"},
        json={"restaurant_id": str(o_paid.restaurant_id)},
    )
    assert clean_res.status_code == 201, clean_res.text
    paid_batch_id = clean_res.json()["id"]

    # Confirm payment so batch is paid.
    assert (
        client.post(
            f"/admin/payouts/batches/{paid_batch_id}/confirm-payment",
            headers=bearer(token_factory(admin_id)),
            json={
                "payment_method": "upi",
                "payment_reference": "UTRRECON001",
                "paid_at": datetime.now(timezone.utc).isoformat(),
            },
        ).status_code
        == 200
    )

    # Now introduce a reconciliation discrepancy (a paid batch whose total_amount disagrees with its items)
    # and credit a second eligible order.
    o_avail, _ = _make_completed_order(
        db_session,
        total_amount=Decimal("300.00"),
        restaurant_id=o_paid.restaurant_id,
    )
    record_order_earning_if_eligible(db_session, o_avail.id)
    batch_obj = db_session.get(PayoutBatch, UUID(paid_batch_id))
    assert batch_obj is not None
    # Simulate an unbalanced ledger/batch discrepancy directly in DB (bypassing ORM listener for test setup).
    db_session.execute(
        PayoutBatch.__table__.update()
        .where(PayoutBatch.id == batch_obj.id)
        .values(total_amount=Decimal("100.00"))
    )
    db_session.commit()

    summary = compute_vendor_balance_summary(db_session, o_paid.restaurant_id)
    assert summary.reconciliation_ok is False
    assert summary.reconciliation_discrepancy != Decimal("0.00")

    # API call with crafted reconciliation_ok=True is rejected by strict schema (422)
    # and normal API call cannot bypass server-side reconciliation check (409).
    forged_res = client.post(
        "/admin/payouts/batches",
        headers={**bearer(token_factory(admin_id)), "Idempotency-Key": f"forged-{uuid4()}"},
        json={
            "restaurant_id": str(o_paid.restaurant_id),
            "reconciliation_ok": True,
        },
    )
    assert forged_res.status_code == 422

    blocked_res = client.post(
        "/admin/payouts/batches",
        headers={**bearer(token_factory(admin_id)), "Idempotency-Key": f"blocked-{uuid4()}"},
        json={"restaurant_id": str(o_paid.restaurant_id)},
    )
    assert blocked_res.status_code == 409
    assert "reconciliation" in blocked_res.json()["detail"].lower()

    # Direct service invocation is also blocked and creates no partial batch or reservation.
    with pytest.raises(PayoutServiceError, match="reconciliation"):
        create_payout_batch(
            db_session,
            restaurant_id=o_paid.restaurant_id,
            admin_id=admin_id,
            idempotency_key=f"blocked-svc-{uuid4()}",
        )

    assert (
        db_session.scalar(
            select(func.count(PayoutBatch.id)).where(PayoutBatch.restaurant_id == o_paid.restaurant_id)
        )
        == 1
    )
    assert (
        db_session.scalar(
            select(func.count(PayoutBatchItem.id)).where(PayoutBatchItem.restaurant_id == o_paid.restaurant_id)
        )
        == 1
    )
