import hashlib
import hmac
import json
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Event
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.api import orders as orders_api
from app.api import payments as payments_api
from app.api import refunds as refunds_api
from app.api import restaurant_orders as restaurant_orders_api
from app.api import webhooks as webhooks_api
from app.auth.dependencies import (
    get_approved_restaurant_member,
    get_customer_profile,
)
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.models import (
    CommissionLedger,
    Order,
    OrderItem,
    OrderStatus,
    OrderStatusHistory,
    Payment,
    PaymentStatus,
    Profile,
    Refund,
    RefundSource,
    RefundStatus,
    RazorpayWebhookEvent,
    RazorpayWebhookOutcome,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
)
from app.services.auto_cancel import AUTO_CANCEL_REASON, process_due_order_cancellations
from app.services.razorpay_client import RazorpayClient
from app.services.refunds import _persist_refund_result, process_due_refunds
from app.worker import run_worker_loop, run_worker_tick

_KEY_ID = "rzp_test_phase_f"
_KEY_SECRET = "phase_f_test_secret"
_WEBHOOK_SECRET = "phase_f_webhook_secret"


@pytest.fixture
def phase_f_env(tmp_path: Path):
    db_path = tmp_path / "phase_f.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    scoped_engine = engine.execution_options(schema_translate_map={"auth": None})
    Base.metadata.create_all(scoped_engine)
    session_factory = sessionmaker(
        bind=scoped_engine,
        autoflush=False,
        autocommit=False,
        future=True,
    )
    settings = Settings(
        _env_file=None,
        razorpay_key_id=_KEY_ID,
        razorpay_key_secret=_KEY_SECRET,
        razorpay_webhook_secret=_WEBHOOK_SECRET,
        order_acceptance_timeout_seconds=300,
        worker_batch_size=10,
        worker_lease_seconds=60,
        refund_retry_max_attempts=3,
        refund_retry_base_delay_seconds=5,
        refund_retry_max_delay_seconds=60,
    )
    try:
        yield session_factory, settings
    finally:
        engine.dispose()


def _seed_order_and_payment(
    session_factory: sessionmaker[Session],
    *,
    order_created_at: datetime | None = None,
    payment_status: str = PaymentStatus.PENDING.value,
    order_payment_status: str = PaymentStatus.PENDING.value,
    order_status: str = OrderStatus.PENDING_ACCEPTANCE.value,
    paid_at: datetime | None = None,
    add_commission: bool = False,
) -> tuple[UUID, UUID, UUID, UUID, UUID]:
    customer_id = uuid4()
    member_id = uuid4()
    provider_order_id = f"order_{uuid4().hex[:16]}"
    provider_payment_id = (
        f"pay_{uuid4().hex[:16]}"
        if payment_status == PaymentStatus.SUCCESS.value
        else None
    )
    created_at = order_created_at or datetime.now(timezone.utc)
    with session_factory() as db:
        db.execute(
            Base.metadata.tables["auth.users"].insert(),
            [{"id": customer_id}, {"id": member_id}],
        )
        customer = Profile(id=customer_id, role="customer")
        member_profile = Profile(id=member_id, role="customer")
        restaurant = Restaurant(
            name="Phase F Cafe",
            slug=f"phase-f-{uuid4().hex[:8]}",
            status=RestaurantStatus.APPROVED.value,
        )
        db.add_all([customer, member_profile, restaurant])
        db.flush()
        db.add(
            RestaurantMember(
                restaurant_id=restaurant.id,
                user_id=member_id,
                role=RestaurantMemberRole.OWNER.value,
            )
        )
        order = Order(
            customer_id=customer_id,
            restaurant_id=restaurant.id,
            order_number=f"BLF-{uuid4().hex[:10]}",
            subtotal=Decimal("100.00"),
            commission_amount=Decimal("5.00"),
            restaurant_amount=Decimal("95.00"),
            total_amount=Decimal("100.00"),
            order_status=order_status,
            payment_status=order_payment_status,
            order_location_type="campus",
            customer_location="Library Lawn",
            paid_at=paid_at,
            created_at=created_at,
        )
        db.add(order)
        db.flush()
        db.add(
            OrderItem(
                order_id=order.id,
                item_name="Dosa",
                unit_price=Decimal("100.00"),
                quantity=1,
                line_total=Decimal("100.00"),
            )
        )
        payment = Payment(
            order_id=order.id,
            provider="razorpay",
            provider_order_id=provider_order_id,
            provider_payment_id=provider_payment_id,
            provider_receipt=f"rec_{uuid4().hex[:12]}",
            provider_amount=Decimal("100.00")
            if payment_status == PaymentStatus.SUCCESS.value
            else None,
            provider_currency="INR"
            if payment_status == PaymentStatus.SUCCESS.value
            else None,
            amount=Decimal("100.00"),
            currency="INR",
            status=payment_status,
            idempotency_key=f"pay-idem-{uuid4().hex[:12]}",
        )
        db.add(payment)
        db.flush()
        if add_commission:
            db.add(
                CommissionLedger(
                    order_id=order.id,
                    restaurant_id=restaurant.id,
                    payment_id=payment.id,
                    entry_type="commission",
                    amount=order.commission_amount,
                    description="Fixed 5% commission",
                )
            )
        db.commit()
        return order.id, payment.id, restaurant.id, customer_id, member_id


def _build_api_app(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    customer_id: UUID,
    restaurant_id: UUID,
    member_id: UUID,
    provider_handler: Callable[[httpx.Request], httpx.Response],
) -> FastAPI:
    app = FastAPI()
    app.include_router(orders_api.router)
    app.include_router(payments_api.router)
    app.include_router(restaurant_orders_api.router)
    app.include_router(webhooks_api.router)
    app.include_router(refunds_api.router)

    def override_get_db() -> Iterator[Session]:
        with session_factory() as session:
            yield session

    def override_razorpay() -> Iterator[RazorpayClient]:
        client = RazorpayClient(
            _KEY_ID,
            _KEY_SECRET,
            transport=httpx.MockTransport(provider_handler),
        )
        try:
            yield client
        finally:
            client.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_customer_profile] = lambda: Profile(
        id=customer_id, role="customer"
    )
    app.dependency_overrides[get_approved_restaurant_member] = (
        lambda: RestaurantMember(
            restaurant_id=restaurant_id,
            user_id=member_id,
            role=RestaurantMemberRole.OWNER.value,
        )
    )
    app.dependency_overrides[payments_api.get_razorpay_client] = override_razorpay
    app.dependency_overrides[restaurant_orders_api.get_razorpay_client] = (
        override_razorpay
    )
    return app


def _post_signed_webhook(
    client: TestClient,
    payload: dict[str, object],
    event_id: str,
) -> httpx.Response:
    raw_body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    sig = hmac.new(
        _WEBHOOK_SECRET.encode("utf-8"),
        raw_body,
        hashlib.sha256,
    ).hexdigest()
    return client.post(
        "/webhooks/razorpay",
        content=raw_body,
        headers={
            "X-Razorpay-Signature": sig,
            "x-razorpay-event-id": event_id,
            "Content-Type": "application/json",
        },
    )


def test_paid_at_set_once_across_verify_and_webhooks_and_skipped_for_non_captures(
    phase_f_env,
) -> None:
    session_factory, settings = phase_f_env
    order_id, payment_id, rest_id, cust_id, member_id = _seed_order_and_payment(
        session_factory,
        order_created_at=datetime.now(timezone.utc) - timedelta(minutes=2),
    )
    with session_factory() as db:
        payment = db.get(Payment, payment_id)
        assert payment is not None
        provider_order_id = payment.provider_order_id or ""
    provider_payment_id = f"pay_{uuid4().hex[:14]}"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and f"/v1/payments/{provider_payment_id}" in str(
            request.url
        ):
            return httpx.Response(
                200,
                json={
                    "id": provider_payment_id,
                    "order_id": provider_order_id,
                    "amount": 10000,
                    "currency": "INR",
                    "status": "captured",
                },
            )
        return httpx.Response(500)

    app = _build_api_app(
        session_factory,
        settings,
        customer_id=cust_id,
        restaurant_id=rest_id,
        member_id=member_id,
        provider_handler=handler,
    )

    sig = hmac.new(
        _KEY_SECRET.encode("utf-8"),
        f"{provider_order_id}|{provider_payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()

    with TestClient(app) as client:
        verified = client.post(
            f"/orders/{order_id}/payments/{payment_id}/verify",
            json={
                "razorpay_order_id": provider_order_id,
                "razorpay_payment_id": provider_payment_id,
                "razorpay_signature": sig,
            },
        )
        assert verified.status_code == 200
        with session_factory() as db:
            stored_order = db.get(Order, order_id)
            assert stored_order is not None
            first_paid_at = stored_order.paid_at
            assert first_paid_at is not None

        # Repeated verification does not mutate paid_at.
        repeated = client.post(
            f"/orders/{order_id}/payments/{payment_id}/verify",
            json={
                "razorpay_order_id": provider_order_id,
                "razorpay_payment_id": provider_payment_id,
                "razorpay_signature": sig,
            },
        )
        assert repeated.status_code == 200

        # Subsequent capture webhook does not reset paid_at or create second commission.
        webhook_res = _post_signed_webhook(
            client,
            {
                "entity": "event",
                "event": "payment.captured",
                "payload": {
                    "payment": {
                        "entity": {
                            "id": provider_payment_id,
                            "order_id": provider_order_id,
                            "amount": 10000,
                            "currency": "INR",
                            "status": "captured",
                        }
                    }
                },
            },
            f"evt_{uuid4().hex}",
        )
        assert webhook_res.status_code == 200

        with session_factory() as db:
            stored_order = db.get(Order, order_id)
            assert stored_order is not None
            assert stored_order.paid_at == first_paid_at
            ledgers = db.scalars(
                select(CommissionLedger).where(CommissionLedger.order_id == order_id)
            ).all()
            assert len(ledgers) == 1

        # Customer detail exposes paid_at and server-derived acceptance_deadline_at.
        detail = client.get(f"/orders/{order_id}")
        assert detail.status_code == 200
        assert detail.headers["cache-control"] == "no-store, private"
        body = detail.json()
        assert body["paid_at"] is not None
        assert body["acceptance_deadline_at"] is not None

    # Webhook path also sets paid_at on capture and skips paid_at on authorized/failed/late.
    ord2, pay2, rest2, cust2, mem2 = _seed_order_and_payment(session_factory)
    with session_factory() as db:
        p2_obj = db.get(Payment, pay2)
        assert p2_obj is not None
        p2_order_id = p2_obj.provider_order_id or ""
    p2_pid = f"pay_{uuid4().hex[:14]}"
    app2 = _build_api_app(
        session_factory,
        settings,
        customer_id=cust2,
        restaurant_id=rest2,
        member_id=mem2,
        provider_handler=lambda _r: httpx.Response(500),
    )
    with TestClient(app2) as client:
        auth_evt = _post_signed_webhook(
            client,
            {
                "entity": "event",
                "event": "payment.authorized",
                "payload": {
                    "payment": {
                        "entity": {
                            "id": p2_pid,
                            "order_id": p2_order_id,
                            "amount": 10000,
                            "currency": "INR",
                            "status": "authorized",
                        }
                    }
                },
            },
            f"evt_{uuid4().hex}",
        )
        assert auth_evt.status_code == 200
        with session_factory() as db:
            assert db.get(Order, ord2).paid_at is None

        cap_evt = _post_signed_webhook(
            client,
            {
                "entity": "event",
                "event": "payment.captured",
                "payload": {
                    "payment": {
                        "entity": {
                            "id": p2_pid,
                            "order_id": p2_order_id,
                            "amount": 10000,
                            "currency": "INR",
                            "status": "captured",
                        }
                    }
                },
            },
            f"evt_{uuid4().hex}",
        )
        assert cap_evt.status_code == 200
        with session_factory() as db:
            order_after_cap = db.get(Order, ord2)
            assert order_after_cap is not None
            cap_paid_at = order_after_cap.paid_at
            assert cap_paid_at is not None

        dup_evt = _post_signed_webhook(
            client,
            {
                "entity": "event",
                "event": "payment.captured",
                "payload": {
                    "payment": {
                        "entity": {
                            "id": p2_pid,
                            "order_id": p2_order_id,
                            "amount": 10000,
                            "currency": "INR",
                            "status": "captured",
                        }
                    }
                },
            },
            f"evt_{uuid4().hex}",
        )
        assert dup_evt.status_code == 200
        with session_factory() as db:
            assert db.get(Order, ord2).paid_at == cap_paid_at


def test_acceptance_deadline_and_auto_cancellation_worker_lifecycle(
    phase_f_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_factory, settings = phase_f_env
    now = datetime(2026, 12, 5, 12, 0, 0, tzinfo=timezone.utc)

    class _FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return now.replace(tzinfo=None)
            return now.astimezone(tz)

    monkeypatch.setattr(restaurant_orders_api, "datetime", _FixedDatetime)

    # 1. Before deadline (299s elapsed): worker skips; restaurant accept succeeds.
    ord_before, _, rest_id, cust_id, mem_id = _seed_order_and_payment(
        session_factory,
        payment_status=PaymentStatus.SUCCESS.value,
        order_payment_status=PaymentStatus.SUCCESS.value,
        paid_at=now - timedelta(seconds=299),
        add_commission=True,
    )
    summary_before = process_due_order_cancellations(
        session_factory, settings, now=now
    )
    assert summary_before.scanned_count == 0

    # 2. Exactly at deadline (300s elapsed): restaurant accept rejects even before worker runs.
    ord_due, pay_due, _, _, _ = _seed_order_and_payment(
        session_factory,
        payment_status=PaymentStatus.SUCCESS.value,
        order_payment_status=PaymentStatus.SUCCESS.value,
        paid_at=now - timedelta(seconds=300),
        add_commission=True,
    )
    # Historical order with paid_at=None is not auto-cancelled.
    ord_historical, _, _, _, _ = _seed_order_and_payment(
        session_factory,
        payment_status=PaymentStatus.SUCCESS.value,
        order_payment_status=PaymentStatus.SUCCESS.value,
        paid_at=None,
        add_commission=True,
    )
    # Unpaid order created long ago is never auto-cancelled or auto-refunded.
    ord_unpaid, _, _, _, _ = _seed_order_and_payment(
        session_factory,
        order_created_at=now - timedelta(hours=2),
        payment_status=PaymentStatus.PENDING.value,
        order_payment_status=PaymentStatus.PENDING.value,
        paid_at=None,
    )

    with session_factory() as db:
        due_obj = db.get(Order, ord_due)
        hist_obj = db.get(Order, ord_historical)
        assert due_obj is not None and hist_obj is not None
        due_rest = due_obj.restaurant_id

    app_due = _build_api_app(
        session_factory,
        settings,
        customer_id=cust_id,
        restaurant_id=due_rest,
        member_id=mem_id,
        provider_handler=lambda _r: httpx.Response(200),
    )

    with TestClient(app_due) as client:
        late_accept = client.post(
            f"/restaurants/{due_rest}/orders/{ord_due}/accept"
        )
        assert late_accept.status_code == 409

    # Worker runs against the same fixed clock and cancels ONLY ord_due.
    summary = process_due_order_cancellations(
        session_factory, settings, now=now
    )
    assert summary.cancelled_count == 1
    assert summary.scanned_count == 1

    with session_factory() as db:
        cancelled_order = db.get(Order, ord_due)
        assert cancelled_order is not None
        assert cancelled_order.order_status == OrderStatus.CANCELLED.value
        assert cancelled_order.cancellation_reason == AUTO_CANCEL_REASON
        assert db.get(Order, ord_before).order_status == OrderStatus.PENDING_ACCEPTANCE.value
        assert db.get(Order, ord_historical).order_status == OrderStatus.PENDING_ACCEPTANCE.value
        assert db.get(Order, ord_unpaid).order_status == OrderStatus.PENDING_ACCEPTANCE.value

        refunds = db.scalars(select(Refund).where(Refund.order_id == ord_due)).all()
        assert len(refunds) == 1
        assert refunds[0].source == RefundSource.AUTO_CANCEL_TIMEOUT.value
        assert refunds[0].initiated_by is None
        assert refunds[0].status == RefundStatus.PENDING.value
        assert refunds[0].amount == Decimal("100.00")

        history = db.scalars(
            select(OrderStatusHistory).where(OrderStatusHistory.order_id == ord_due)
        ).all()
        assert len(history) == 1
        assert history[0].new_status == OrderStatus.CANCELLED.value
        assert history[0].changed_by is None

    # Cancelled order stays visible to restaurant (cannot accept/prepare/ready) and customer.
    with TestClient(app_due) as client:
        assert (
            client.post(f"/restaurants/{due_rest}/orders/{ord_due}/accept").status_code
            == 409
        )
        assert (
            client.post(f"/restaurants/{due_rest}/orders/{ord_due}/preparing").status_code
            == 409
        )
        assert (
            client.post(f"/restaurants/{due_rest}/orders/{ord_due}/ready").status_code
            == 409
        )
        rest_detail = client.get(f"/restaurants/{due_rest}/orders/{ord_due}")
        assert rest_detail.status_code == 200
        assert rest_detail.json()["order_status"] == OrderStatus.CANCELLED.value

    # Re-running worker does not double-process.
    rescan = process_due_order_cancellations(
        session_factory, settings, now=now
    )
    assert rescan.scanned_count == 0


def test_invalid_financial_state_enters_reconciliation_without_fake_refund_or_spin(
    phase_f_env,
) -> None:
    session_factory, settings = phase_f_env
    ord_bad, _pay_bad, _, _, _ = _seed_order_and_payment(
        session_factory,
        payment_status=PaymentStatus.SUCCESS.value,
        order_payment_status=PaymentStatus.SUCCESS.value,
        paid_at=datetime.now(timezone.utc) - timedelta(minutes=10),
        add_commission=False,  # missing commission!
    )

    first = process_due_order_cancellations(session_factory, settings)
    assert first.reconciliation_count == 1
    assert first.cancelled_count == 0

    with session_factory() as db:
        order = db.get(Order, ord_bad)
        assert order is not None
        assert order.order_status == OrderStatus.CANCELLED.value
        assert order.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value
        assert order.reconciliation_reason == "commission_entry_mismatch"
        assert db.scalars(select(Refund).where(Refund.order_id == ord_bad)).all() == []

    # Second tick does NOT spin on the flagged order.
    second = process_due_order_cancellations(session_factory, settings)
    assert second.scanned_count == 0


def test_refund_worker_retries_timeout_recovers_expired_lease_and_respects_webhook(
    phase_f_env,
) -> None:
    session_factory, settings = phase_f_env
    ord_id, pay_id, rest_id, cust_id, mem_id = _seed_order_and_payment(
        session_factory,
        payment_status=PaymentStatus.SUCCESS.value,
        order_payment_status=PaymentStatus.SUCCESS.value,
        paid_at=datetime.now(timezone.utc) - timedelta(minutes=10),
        add_commission=True,
    )
    assert (
        process_due_order_cancellations(session_factory, settings).cancelled_count
        == 1
    )

    sent_keys: list[str] = []
    sent_amounts: list[int] = []

    def timeout_then_pending(request: httpx.Request) -> httpx.Response:
        sent_keys.append(request.headers["X-Refund-Idempotency"])
        sent_amounts.append(json.loads(request.content)["amount"])
        if len(sent_keys) == 1:
            raise httpx.ReadTimeout("timeout")
        return httpx.Response(
            200,
            json={
                "id": "rfnd_pending_01",
                "payment_id": request.url.path.split("/")[-2],
                "amount": 10000,
                "currency": "INR",
                "status": "pending",
            },
        )

    def factory_tp() -> RazorpayClient:
        return RazorpayClient(
            _KEY_ID,
            _KEY_SECRET,
            transport=httpx.MockTransport(timeout_then_pending),
        )

    # Attempt 1: timeout keeps PENDING, preserves idempotency key, schedules retry.
    assert process_due_refunds(session_factory, settings, factory_tp) == 1
    with session_factory() as db:
        ref = db.scalar(select(Refund).where(Refund.order_id == ord_id))
        assert ref is not None
        assert ref.status == RefundStatus.PENDING.value
        assert ref.attempt_count == 1
        assert ref.lease_token is None
        assert ref.next_attempt_at is not None
        first_key = ref.provider_idempotency_key
        # Simulate crashed worker holding expired lease -> clears on recovery!
        ref.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        ref.lease_token = uuid4()
        ref.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()

    # Attempt 2: recovers expired lease, sends SAME idempotency key, provider returns pending.
    assert process_due_refunds(session_factory, settings, factory_tp) == 1
    assert sent_keys == [first_key, first_key]
    assert sent_amounts == [10000, 10000]

    with session_factory() as db:
        ref = db.scalar(select(Refund).where(Refund.order_id == ord_id))
        pay = db.get(Payment, pay_id)
        assert ref is not None and pay is not None
        assert ref.status == RefundStatus.PENDING.value
        assert ref.provider_refund_id == "rfnd_pending_01"
        assert ref.attempt_count == 2
        provider_payment_id = pay.provider_payment_id or ""

    # Webhook confirms refund.processed -> sets REFUNDED + creates 1 commission reversal.
    app = _build_api_app(
        session_factory,
        settings,
        customer_id=cust_id,
        restaurant_id=rest_id,
        member_id=mem_id,
        provider_handler=lambda _r: httpx.Response(500),
    )
    with TestClient(app) as client:
        wh = _post_signed_webhook(
            client,
            {
                "entity": "event",
                "event": "refund.processed",
                "payload": {
                    "refund": {
                        "entity": {
                            "id": "rfnd_pending_01",
                            "payment_id": provider_payment_id,
                            "amount": 10000,
                            "currency": "INR",
                            "status": "processed",
                        }
                    }
                },
            },
            f"evt_{uuid4().hex}",
        )
        assert wh.status_code == 200
        with session_factory() as db:
            evt_row = db.scalar(
                select(RazorpayWebhookEvent).order_by(RazorpayWebhookEvent.received_at.desc())
            )
            assert evt_row is not None
            assert evt_row.outcome == RazorpayWebhookOutcome.PROCESSED.value

        # Customer API exposes refund without internal lease/error/provider IDs.
        cust_res = client.get(f"/orders/{ord_id}")
        assert cust_res.status_code == 200
        cust_json = cust_res.json()
        assert cust_json["order_status"] == OrderStatus.CANCELLED.value
        assert cust_json["refund"]["status"] == RefundStatus.PROCESSED.value
        assert cust_json["refund"]["source"] == RefundSource.AUTO_CANCEL_TIMEOUT.value
        assert "rfnd_pending_01" not in cust_res.text
        assert "lease_token" not in cust_res.text

    # Late worker result arriving AFTER webhook cannot overwrite PROCESSED or duplicate reversal.
    from app.services.razorpay_client import RazorpayRefund

    with session_factory() as db:
        ref = db.scalar(select(Refund).where(Refund.order_id == ord_id))
        assert ref is not None
        late = _persist_refund_result(
            db,
            ref.id,
            RazorpayRefund(
                id="rfnd_pending_01",
                payment_id=provider_payment_id,
                amount=10000,
                currency="INR",
                status="failed",
            ),
            settings=settings,
        )
        assert late.status == RefundStatus.PROCESSED.value
        reversals = db.scalars(
            select(CommissionLedger).where(
                CommissionLedger.order_id == ord_id,
                CommissionLedger.entry_type == "commission_reversal",
            )
        ).all()
        assert len(reversals) == 1


def test_refund_worker_stops_at_max_attempts_and_does_not_retry_permanent_rejection(
    phase_f_env,
) -> None:
    session_factory, settings = phase_f_env
    # Case A: Max attempts exhausted -> reconciliation_required.
    ord_max, _, _, _, _ = _seed_order_and_payment(
        session_factory,
        payment_status=PaymentStatus.SUCCESS.value,
        order_payment_status=PaymentStatus.SUCCESS.value,
        paid_at=datetime.now(timezone.utc) - timedelta(minutes=10),
        add_commission=True,
    )
    assert process_due_order_cancellations(session_factory, settings).cancelled_count == 1

    def always_timeout(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("connect timeout")

    for _ in range(3):
        with session_factory() as db:
            r = db.scalar(select(Refund).where(Refund.order_id == ord_max))
            assert r is not None
            r.next_attempt_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()
        process_due_refunds(
            session_factory,
            settings,
            lambda: RazorpayClient(
                _KEY_ID, _KEY_SECRET, transport=httpx.MockTransport(always_timeout)
            ),
        )

    with session_factory() as db:
        r_done = db.scalar(select(Refund).where(Refund.order_id == ord_max))
        assert r_done is not None
        assert r_done.status == RefundStatus.RECONCILIATION_REQUIRED.value
        assert r_done.provider_error_code == "refund_max_attempts_exceeded"

    # Case B: Definite provider 400 rejection -> FAILED immediately without blind retries.
    ord_rej, pay_rej, _, _, _ = _seed_order_and_payment(
        session_factory,
        payment_status=PaymentStatus.SUCCESS.value,
        order_payment_status=PaymentStatus.SUCCESS.value,
        paid_at=datetime.now(timezone.utc) - timedelta(minutes=10),
        add_commission=True,
    )
    assert process_due_order_cancellations(session_factory, settings).cancelled_count == 1
    assert (
        process_due_refunds(
            session_factory,
            settings,
            lambda: RazorpayClient(
                _KEY_ID,
                _KEY_SECRET,
                transport=httpx.MockTransport(
                    lambda _r: httpx.Response(400, json={"error": {"description": "Bad"}})
                ),
            ),
        )
        == 1
    )
    with session_factory() as db:
        r_fail = db.scalar(select(Refund).where(Refund.order_id == ord_rej))
        p_fail = db.get(Payment, pay_rej)
        assert r_fail is not None and p_fail is not None
        assert r_fail.status == RefundStatus.FAILED.value
        assert p_fail.status == PaymentStatus.SUCCESS.value
        assert db.scalars(
            select(CommissionLedger).where(
                CommissionLedger.order_id == ord_rej,
                CommissionLedger.entry_type == "commission_reversal",
            )
        ).all() == []


def test_capture_after_auto_cancel_stays_late_captured_and_worker_loop_handles_errors(
    phase_f_env,
) -> None:
    session_factory, settings = phase_f_env
    ord_id, pay_id, rest_id, cust_id, mem_id = _seed_order_and_payment(
        session_factory,
        order_status=OrderStatus.CANCELLED.value,
        payment_status=PaymentStatus.PENDING.value,
        order_payment_status=PaymentStatus.PENDING.value,
    )
    with session_factory() as db:
        pay = db.get(Payment, pay_id)
        assert pay is not None
        p_oid = pay.provider_order_id or ""

    app = _build_api_app(
        session_factory,
        settings,
        customer_id=cust_id,
        restaurant_id=rest_id,
        member_id=mem_id,
        provider_handler=lambda _r: httpx.Response(500),
    )
    with TestClient(app) as client:
        cap = _post_signed_webhook(
            client,
            {
                "entity": "event",
                "event": "payment.captured",
                "payload": {
                    "payment": {
                        "entity": {
                            "id": f"pay_{uuid4().hex[:14]}",
                            "order_id": p_oid,
                            "amount": 10000,
                            "currency": "INR",
                            "status": "captured",
                        }
                    }
                },
            },
            f"evt_{uuid4().hex}",
        )
        assert cap.status_code == 200
        with session_factory() as db:
            evt_row = db.scalar(
                select(RazorpayWebhookEvent).where(
                    RazorpayWebhookEvent.provider_order_id == p_oid
                )
            )
            assert evt_row is not None
            assert evt_row.outcome == RazorpayWebhookOutcome.RECONCILIATION_REQUIRED.value

    with session_factory() as db:
        o = db.get(Order, ord_id)
        p = db.get(Payment, pay_id)
        assert o is not None and p is not None
        assert o.order_status == OrderStatus.CANCELLED.value
        assert o.paid_at is None
        assert p.status == PaymentStatus.LATE_CAPTURED.value
        assert o.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value

    # Worker loop runs cleanly without Razorpay creds configured and handles DB errors + stop_event.
    no_creds_settings = Settings(
        _env_file=None,
        razorpay_key_id=None,
        razorpay_key_secret=None,
    )
    tick = run_worker_tick(session_factory, no_creds_settings)
    assert tick.refund_dispatch_skipped is True
    stop = Event()
    run_worker_loop(
        no_creds_settings,
        stop_event=stop,
        session_factory=session_factory,
        max_ticks=1,
    )
