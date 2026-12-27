from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx
import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.api.router import api_router
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.models import (
    CommissionLedger,
    NotificationChannel,
    NotificationDelivery,
    NotificationDeliveryStatus,
    NotificationEventType,
    NotificationOutbox,
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    Profile,
    ProfileRole,
    Refund,
    RefundSource,
    RefundStatus,
    Restaurant,
    RestaurantStatus,
    VendorType,
)
from app.services.notifications import RealtimeBroadcaster, WebPushSender
from app.services.razorpay_client import RazorpayClient


@pytest.fixture
def internal_jobs_env(tmp_path: Path):
    db_path = tmp_path / "phase1_jobs.db"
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
    Base.metadata.create_all(bind=scoped_engine)
    SessionLocal = sessionmaker(bind=scoped_engine, autoflush=False, autocommit=False, future=True)

    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{db_path}",
        internal_job_secret="super-secret-cron-token",
        internal_job_rate_limit_max=5,
        internal_job_rate_limit_window_seconds=60,
        internal_job_max_seconds=25.0,
        razorpay_key_id="rzp_test_phase1",
        razorpay_key_secret="phase1_secret",
        supabase_url="https://example-project.supabase.co",
        supabase_service_role_key="service-role-test-key",
        order_acceptance_timeout_seconds=300,
    )

    from app.api import internal_jobs as internal_jobs_api

    internal_jobs_api._internal_job_rate_limiter._buckets.clear()

    app = FastAPI()
    app.include_router(api_router)
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[internal_jobs_api._get_session_factory] = lambda: SessionLocal

    with TestClient(app) as client:
        yield client, SessionLocal, settings, internal_jobs_api

    app.dependency_overrides.clear()
    engine.dispose()


def test_internal_jobs_tick_rejects_unconfigured_missing_and_wrong_secret(
    internal_jobs_env,
    caplog: pytest.LogCaptureFixture,
):
    client, _SessionLocal, settings, _api = internal_jobs_env

    with caplog.at_level("INFO"):
        missing = client.post("/internal/jobs/tick")
        assert missing.status_code == 401

        wrong = client.post(
            "/internal/jobs/tick",
            headers={"X-Internal-Job-Secret": "wrong-secret"},
        )
        assert wrong.status_code == 401

    assert "wrong-secret" not in caplog.text
    assert settings.internal_job_secret not in caplog.text

    unconfigured = Settings(
        _env_file=None,
        database_url=settings.database_url,
        internal_job_secret=None,
    )
    client.app.dependency_overrides[get_settings] = lambda: unconfigured
    res_503 = client.post(
        "/internal/jobs/tick",
        headers={"X-Internal-Job-Secret": "anything"},
    )
    assert res_503.status_code == 503


def test_internal_jobs_tick_rate_limited(internal_jobs_env):
    client, _SessionLocal, settings, _api = internal_jobs_env
    headers = {"X-Internal-Job-Secret": settings.internal_job_secret or ""}

    for _ in range(settings.internal_job_rate_limit_max):
        res = client.post("/internal/jobs/tick", headers=headers)
        assert res.status_code == 200

    blocked = client.post("/internal/jobs/tick", headers=headers)
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


def test_internal_jobs_tick_expires_order_retries_refund_and_dispatches_notification(
    internal_jobs_env,
):
    client, SessionLocal, settings, internal_jobs_api = internal_jobs_env
    now = datetime.now(timezone.utc)

    with SessionLocal() as db:
        customer = Profile(
            id=uuid4(),
            email="c1@example.com",
            full_name="Customer One",
            role=ProfileRole.CUSTOMER.value,
        )
        restaurant = Restaurant(
            name="Campus Bites",
            slug="campus-bites",
            vendor_type=VendorType.RESTAURANT.value,
            status=RestaurantStatus.APPROVED.value,
        )
        db.add_all([customer, restaurant])
        db.flush()

        expired_order = Order(
            customer_id=customer.id,
            restaurant_id=restaurant.id,
            order_number=f"BLP1-{uuid4().hex[:8]}",
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.SUCCESS.value,
            subtotal=Decimal("100.00"),
            commission_bps=800,
            commission_amount=Decimal("8.00"),
            restaurant_amount=Decimal("92.00"),
            total_amount=Decimal("100.00"),
            subtotal_paise=10000,
            commission_paise=800,
            restaurant_amount_paise=9200,
            total_paise=10000,
            order_location_type="campus",
            customer_location="Main Gate",
            paid_at=now - timedelta(minutes=6),
        )
        refund_order = Order(
            customer_id=customer.id,
            restaurant_id=restaurant.id,
            order_number=f"BLP1-{uuid4().hex[:8]}",
            order_status=OrderStatus.CANCELLED.value,
            payment_status=PaymentStatus.SUCCESS.value,
            subtotal=Decimal("50.00"),
            commission_bps=800,
            commission_amount=Decimal("4.00"),
            restaurant_amount=Decimal("46.00"),
            total_amount=Decimal("50.00"),
            subtotal_paise=5000,
            commission_paise=400,
            restaurant_amount_paise=4600,
            total_paise=5000,
            order_location_type="campus",
            customer_location="Main Gate",
            paid_at=now - timedelta(minutes=10),
        )
        db.add_all([expired_order, refund_order])
        db.flush()

        payment_1 = Payment(
            order_id=expired_order.id,
            provider="razorpay",
            provider_order_id="order_exp_1",
            provider_payment_id="pay_exp_1",
            provider_amount=Decimal("100.00"),
            provider_currency="INR",
            amount=Decimal("100.00"),
            status=PaymentStatus.SUCCESS.value,
            idempotency_key=f"pay-idem-{uuid4().hex}",
        )
        payment_2 = Payment(
            order_id=refund_order.id,
            provider="razorpay",
            provider_order_id="order_ref_2",
            provider_payment_id="pay_ref_2",
            provider_amount=Decimal("50.00"),
            provider_currency="INR",
            amount=Decimal("50.00"),
            status=PaymentStatus.SUCCESS.value,
            idempotency_key=f"pay-idem-{uuid4().hex}",
        )
        db.add_all([payment_1, payment_2])
        db.flush()
        db.add_all(
            [
                CommissionLedger(
                    order_id=expired_order.id,
                    payment_id=payment_1.id,
                    restaurant_id=restaurant.id,
                    entry_type="commission",
                    amount=Decimal("8.00"),
                ),
                CommissionLedger(
                    order_id=refund_order.id,
                    payment_id=payment_2.id,
                    restaurant_id=restaurant.id,
                    entry_type="commission",
                    amount=Decimal("4.00"),
                ),
            ]
        )
        db.flush()

        due_refund = Refund(
            order_id=refund_order.id,
            payment_id=payment_2.id,
            amount=Decimal("50.00"),
            status=RefundStatus.PENDING.value,
            source=RefundSource.AUTO_CANCEL_TIMEOUT.value,
            reason="acceptance_timeout",
            attempt_count=1,
            next_attempt_at=now - timedelta(seconds=5),
            provider_idempotency_key=f"refund-{refund_order.id}",
        )
        outbox = NotificationOutbox(
            id=uuid4(),
            event_type=NotificationEventType.ORDER_CANCELLED.value,
            dedup_key=f"notif-{refund_order.id}-cancelled",
            order_id=refund_order.id,
            restaurant_id=restaurant.id,
            customer_id=customer.id,
            topic=f"customer:{customer.id}:orders",
            payload_json=json.dumps({"order_id": str(refund_order.id)}),
        )
        db.add_all([due_refund, outbox])
        db.flush()

        delivery = NotificationDelivery(
            outbox_id=outbox.id,
            channel=NotificationChannel.REALTIME.value,
            target_key="realtime",
            status=NotificationDeliveryStatus.PENDING.value,
            next_attempt_at=now - timedelta(seconds=5),
        )
        db.add(delivery)
        db.commit()
        expired_order_id = expired_order.id
        refund_id = due_refund.id
        delivery_id = delivery.id

    def rzp_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/refund"):
            payment_id = request.url.path.split("/")[-2]
            return httpx.Response(
                200,
                json={
                    "id": f"rfnd_{uuid4().hex[:12]}",
                    "payment_id": payment_id,
                    "amount": 5000 if payment_id == "pay_ref_2" else 10000,
                    "currency": "INR",
                    "status": "processed",
                },
            )
        return httpx.Response(404, json={})

    rzp_client = RazorpayClient(
        "rzp_test_phase1",
        "phase1_secret",
        transport=httpx.MockTransport(rzp_handler),
    )

    class FakeRealtime(RealtimeBroadcaster):
        def broadcast(self, *, topic: str, event: str, payload: dict) -> int:
            return 202

    class FakeWebPush(WebPushSender):
        def send(self, **_kwargs):
            raise AssertionError("No push delivery expected")

    client.app.dependency_overrides[internal_jobs_api._get_razorpay_factory] = (
        lambda: (lambda: rzp_client)
    )
    client.app.dependency_overrides[internal_jobs_api._get_realtime_factory] = (
        lambda: (lambda: FakeRealtime())
    )
    client.app.dependency_overrides[internal_jobs_api._get_webpush_factory] = (
        lambda: (lambda: FakeWebPush())
    )

    res = client.post(
        "/internal/jobs/tick",
        headers={"X-Internal-Job-Secret": settings.internal_job_secret or ""},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["cancelled_orders"] == 1
    assert body["processed_refunds"] >= 1
    assert body["notifications_sent"] >= 1
    assert body["timed_out"] is False
    assert set(body.keys()) == {
        "scanned_orders",
        "cancelled_orders",
        "reconciliation_orders",
        "processed_refunds",
        "refund_dispatch_skipped",
        "notifications_sent",
        "notifications_retried",
        "notifications_dead_letter",
        "notifications_obsolete",
        "pruned_outbox",
        "pruned_push_subscriptions",
        "timed_out",
    }

    with SessionLocal() as db:
        refreshed_order = db.get(Order, expired_order_id)
        assert refreshed_order is not None
        assert refreshed_order.order_status == OrderStatus.CANCELLED.value

        refreshed_refund = db.get(Refund, refund_id)
        assert refreshed_refund is not None
        assert refreshed_refund.status == RefundStatus.PROCESSED.value

        refreshed_delivery = db.get(NotificationDelivery, delivery_id)
        assert refreshed_delivery is not None
        assert refreshed_delivery.status == NotificationDeliveryStatus.SENT.value


def test_internal_jobs_tick_time_bounded(internal_jobs_env, monkeypatch):
    client, _SessionLocal, settings, internal_jobs_api = internal_jobs_env
    bounded_settings = Settings(
        _env_file=None,
        database_url=settings.database_url,
        internal_job_secret=settings.internal_job_secret,
        internal_job_rate_limit_max=10,
        internal_job_rate_limit_window_seconds=60,
        internal_job_max_seconds=1.0,
    )
    client.app.dependency_overrides[get_settings] = lambda: bounded_settings

    def slow_tick(_session_factory, _settings, **kwargs):
        stop_event = kwargs.get("stop_event")
        assert stop_event is not None
        stop_event.set()
        from app.worker import WorkerTickSummary

        return WorkerTickSummary(
            scanned_orders=0,
            cancelled_orders=0,
            reconciliation_orders=0,
            processed_refunds=0,
            refund_dispatch_skipped=True,
        )

    monkeypatch.setattr(internal_jobs_api, "run_worker_tick", slow_tick)
    res = client.post(
        "/internal/jobs/tick",
        headers={"X-Internal-Job-Secret": settings.internal_job_secret or ""},
    )
    assert res.status_code == 200
    assert res.json()["timed_out"] is True
