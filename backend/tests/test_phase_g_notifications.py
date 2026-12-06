import base64
import hashlib
import hmac
import json
import socket
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pywebpush import WebPushException
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from app.api import payments as payments_api
from app.api import push_subscriptions as push_api
from app.api import restaurant_orders as restaurant_orders_api
from app.api import webhooks as webhooks_api
from app.auth.dependencies import (
    get_approved_restaurant_member,
    get_current_profile,
    get_customer_profile,
)
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.models import (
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
    PushSubscription,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
)
from app.services.notifications import (
    HttpSupabaseRealtimeBroadcaster,
    process_due_notifications,
)
from app.services.push_security import (
    PushCryptoError,
    PushEndpointValidationError,
    SafePushRequestsSession,
    decrypt_push_field,
    encrypt_push_field,
    hash_push_endpoint,
    validate_push_endpoint_url,
    validate_push_keys,
)
from app.services.rate_limit import (
    push_subscribe_rate_limiter,
    push_unsubscribe_rate_limiter,
)
from app.services.razorpay_client import RazorpayClient
from app.worker import run_worker_tick

_KEY_ID = "rzp_test_phase_g"
_KEY_SECRET = "phase_g_test_secret"
_WEBHOOK_SECRET = "phase_g_webhook_secret"
_VALID_P256DH = base64.urlsafe_b64encode(b"\x04" + (b"\x11" * 64)).decode("ascii").rstrip("=")
_VALID_AUTH = base64.urlsafe_b64encode(b"\x22" * 16).decode("ascii").rstrip("=")


def _sign_payload(secret: str, message: str) -> str:
    return hmac.new(secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def _sign_webhook(secret: str, body: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


@pytest.fixture
def phase_g_env(tmp_path: Path):
    push_subscribe_rate_limiter.reset()
    push_unsubscribe_rate_limiter.reset()
    db_path = tmp_path / "phase_g.db"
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
        supabase_url="https://example-project.supabase.co",
        supabase_service_role_key="service-role-test-key",
        razorpay_key_id=_KEY_ID,
        razorpay_key_secret=_KEY_SECRET,
        razorpay_webhook_secret=_WEBHOOK_SECRET,
        pickup_code_secret="pickup-secret-not-for-push",
        push_subscription_encryption_key="dedicated-push-encryption-secret",
        vapid_public_key="BTestVapidPublicKey",
        vapid_private_key="TestVapidPrivateKey",
        vapid_subject="mailto:alerts@bitelane.test",
        notification_batch_size=20,
        notification_lease_seconds=30,
        notification_retry_max_attempts=3,
        notification_retry_base_delay_seconds=5,
        notification_retry_max_delay_seconds=60,
        push_subscriptions_per_user_limit=2,
        push_subscribe_rate_limit_max=20,
        push_unsubscribe_rate_limit_max=20,
    )
    try:
        yield session_factory, settings
    finally:
        engine.dispose()
        push_subscribe_rate_limiter.reset()
        push_unsubscribe_rate_limiter.reset()


def _seed_order_graph(
    db: Session,
    *,
    order_status: str = OrderStatus.PENDING_ACCEPTANCE.value,
    payment_status: str = PaymentStatus.PENDING.value,
    restaurant_status: str = RestaurantStatus.APPROVED.value,
    paid_at: datetime | None = None,
):
    customer = Profile(id=uuid4(), role="customer", email="customer@test.local")
    owner = Profile(id=uuid4(), role="customer", email="owner@test.local")
    staff = Profile(id=uuid4(), role="customer", email="staff@test.local")
    restaurant = Restaurant(
        name="Campus Grill",
        slug=f"campus-grill-{uuid4().hex[:6]}",
        status=restaurant_status,
    )
    db.add_all([customer, owner, staff, restaurant])
    db.flush()

    db.add_all(
        [
            RestaurantMember(
                restaurant_id=restaurant.id,
                user_id=owner.id,
                role=RestaurantMemberRole.OWNER.value,
            ),
            RestaurantMember(
                restaurant_id=restaurant.id,
                user_id=staff.id,
                role=RestaurantMemberRole.STAFF.value,
            ),
        ]
    )
    order = Order(
        order_number=f"BL-{uuid4().hex[:6]}",
        customer_id=customer.id,
        restaurant_id=restaurant.id,
        subtotal=Decimal("200.00"),
        commission_amount=Decimal("10.00"),
        restaurant_amount=Decimal("190.00"),
        total_amount=Decimal("200.00"),
        order_status=order_status,
        payment_status=payment_status,
        paid_at=paid_at,
    )
    db.add(order)
    db.flush()
    payment = Payment(
        order_id=order.id,
        provider_order_id=f"order_{uuid4().hex[:10]}",
        provider_receipt=f"rcpt_{uuid4().hex[:10]}",
        amount=Decimal("200.00"),
        currency="INR",
        status=payment_status,
        idempotency_key=f"pay_{uuid4().hex[:12]}",
    )
    db.add(payment)
    db.commit()
    return customer, owner, staff, restaurant, order, payment


def _save_push_subscription(
    db: Session,
    *,
    user_id: UUID,
    endpoint: str,
    settings: Settings,
    is_active: bool = True,
) -> PushSubscription:
    now = datetime.now(timezone.utc)
    sub = PushSubscription(
        user_id=user_id,
        endpoint_hash=hash_push_endpoint(endpoint, settings),
        endpoint_ciphertext=encrypt_push_field(user_id, "endpoint", endpoint, settings),
        p256dh_ciphertext=encrypt_push_field(user_id, "p256dh", _VALID_P256DH, settings),
        auth_ciphertext=encrypt_push_field(user_id, "auth", _VALID_AUTH, settings),
        content_encoding="aes128gcm",
        is_active=is_active,
        revoked_at=None if is_active else now,
        revoke_reason=None if is_active else "user_revoked",
        last_seen_at=now,
    )
    db.add(sub)
    db.commit()
    return sub


def test_push_crypto_fail_closed_in_prod_and_separate_from_pickup_secret() -> None:
    prod_missing = Settings(
        _env_file=None,
        app_env="production",
        pickup_code_secret="pickup-secret-present",
        push_subscription_encryption_key=None,
    )
    with pytest.raises(PushCryptoError):
        encrypt_push_field(uuid4(), "endpoint", "https://fcm.googleapis.com/fcm/send/abc", prod_missing)

    user_id = uuid4()
    other_user = uuid4()
    push_settings = Settings(
        _env_file=None,
        app_env="production",
        pickup_code_secret="pickup-secret",
        push_subscription_encryption_key="push-secret-A",
    )
    wrong_key_settings = Settings(
        _env_file=None,
        app_env="production",
        pickup_code_secret="pickup-secret",
        push_subscription_encryption_key="pickup-secret",
    )

    ciphertext = encrypt_push_field(
        user_id,
        "endpoint",
        "https://fcm.googleapis.com/fcm/send/secret-token",
        push_settings,
    )
    assert "secret-token" not in ciphertext
    assert decrypt_push_field(user_id, "endpoint", ciphertext, push_settings).endswith("secret-token")

    with pytest.raises(PushCryptoError):
        decrypt_push_field(user_id, "endpoint", ciphertext, wrong_key_settings)
    with pytest.raises(PushCryptoError):
        decrypt_push_field(other_user, "endpoint", ciphertext, push_settings)
    with pytest.raises(PushCryptoError):
        decrypt_push_field(user_id, "p256dh", ciphertext, push_settings)


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://fcm.googleapis.com/fcm/send/abc",
        "https://localhost/push",
        "https://127.0.0.1/push",
        "https://[::1]/push",
        "https://169.254.169.254/latest/meta-data",
        "https://10.0.0.5/push",
        "https://192.168.1.10/push",
        "https://100.64.0.1/push",
        "https://user:pass@fcm.googleapis.com/fcm/send/abc",
        "https://fcm.googleapis.com:8443/fcm/send/abc",
        "https://push.internal/send",
        "https://service.local/send",
        "https://2130706433/push",
        "https://fcm.googleapis.com/fcm/send/abc#frag",
    ],
)
def test_ssrf_blocks_unsafe_push_endpoints(bad_url: str) -> None:
    with pytest.raises(PushEndpointValidationError):
        validate_push_endpoint_url(bad_url, resolve_dns=False)


def test_ssrf_blocks_dns_rebinding_to_private_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_getaddrinfo(host: str, port: int, type: int = 0):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 443))]

    monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
    with pytest.raises(PushEndpointValidationError) as exc_info:
        validate_push_endpoint_url("https://fcm.googleapis.com/fcm/send/abc", resolve_dns=True)
    assert exc_info.value.retryable is False


def test_safe_push_session_blocks_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    response = httpx.Response(status_code=302, headers={"Location": "http://127.0.0.1/"})

    class _FakeResp:
        status_code = 302
        is_redirect = True
        is_permanent_redirect = False
        closed = False

        def close(self) -> None:
            self.closed = True

    fake_resp = _FakeResp()
    session = SafePushRequestsSession(timeout_seconds=5.0, resolve_dns=False)
    monkeypatch.setattr(
        SafePushRequestsSession.__mro__[1],
        "request",
        lambda self, method, url, *args, **kwargs: fake_resp,
    )
    with pytest.raises(PushEndpointValidationError):
        session.request("POST", "https://fcm.googleapis.com/fcm/send/abc")
    assert fake_resp.closed is True
    assert response.status_code == 302


def test_push_keys_validation() -> None:
    p256dh, auth = validate_push_keys(p256dh=_VALID_P256DH, auth=_VALID_AUTH)
    assert p256dh == _VALID_P256DH
    assert auth == _VALID_AUTH

    with pytest.raises(PushEndpointValidationError):
        validate_push_keys(p256dh="not-valid-b64!", auth=_VALID_AUTH)
    with pytest.raises(PushEndpointValidationError):
        validate_push_keys(p256dh=_VALID_P256DH, auth=base64.urlsafe_b64encode(b"short").decode("ascii"))
    wrong_prefix = base64.urlsafe_b64encode(b"\x03" + (b"\x11" * 64)).decode("ascii")
    with pytest.raises(PushEndpointValidationError):
        validate_push_keys(p256dh=wrong_prefix, auth=_VALID_AUTH)


def test_push_subscription_api_upsert_reassign_limit_and_revoke(phase_g_env) -> None:
    session_factory, settings = phase_g_env
    with session_factory() as db:
        user_a = Profile(id=uuid4(), role="customer", email="a@test.local")
        user_b = Profile(id=uuid4(), role="customer", email="b@test.local")
        db.add_all([user_a, user_b])
        db.commit()
        user_a_id = user_a.id
        user_b_id = user_b.id

    active_user = {"id": user_a_id}

    app = FastAPI()
    app.include_router(push_api.router)

    def _override_db():
        with session_factory() as db:
            yield db

    def _override_profile():
        with session_factory() as db:
            return db.get(Profile, active_user["id"])

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_current_profile] = _override_profile
    client = TestClient(app)

    status_resp = client.get("/push/status")
    assert status_resp.status_code == 200
    assert status_resp.headers["cache-control"] == "no-store"
    assert status_resp.json() == {
        "push_configured": True,
        "vapid_public_key": "BTestVapidPublicKey",
        "active_subscription_count": 0,
    }

    endpoint_1 = "https://fcm.googleapis.com/fcm/send/device-1"
    create_resp = client.post(
        "/push/subscriptions",
        json={
            "endpoint": endpoint_1,
            "keys": {"p256dh": _VALID_P256DH, "auth": _VALID_AUTH},
            "content_encoding": "aes128gcm",
            "user_agent": "Chrome/130",
        },
    )
    assert create_resp.status_code == 201
    assert create_resp.headers["cache-control"] == "no-store"
    body = create_resp.json()
    assert set(body.keys()) == {"id", "is_active", "content_encoding", "created_at", "last_seen_at"}
    assert endpoint_1 not in create_resp.text

    # Same user + endpoint updates idempotently without increasing count.
    create_again = client.post(
        "/push/subscriptions",
        json={
            "endpoint": endpoint_1,
            "keys": {"p256dh": _VALID_P256DH, "auth": _VALID_AUTH},
        },
    )
    assert create_again.status_code == 201
    assert create_again.json()["id"] == body["id"]

    # Reject unsafe SSRF URL on endpoint registration.
    bad_resp = client.post(
        "/push/subscriptions",
        json={
            "endpoint": "http://127.0.0.1:8080/push",
            "keys": {"p256dh": _VALID_P256DH, "auth": _VALID_AUTH},
        },
    )
    assert bad_resp.status_code == 422

    # Second endpoint succeeds up to limit=2; third returns 409.
    assert (
        client.post(
            "/push/subscriptions",
            json={
                "endpoint": "https://fcm.googleapis.com/fcm/send/device-2",
                "keys": {"p256dh": _VALID_P256DH, "auth": _VALID_AUTH},
            },
        ).status_code
        == 201
    )
    assert (
        client.post(
            "/push/subscriptions",
            json={
                "endpoint": "https://fcm.googleapis.com/fcm/send/device-3",
                "keys": {"p256dh": _VALID_P256DH, "auth": _VALID_AUTH},
            },
        ).status_code
        == 409
    )

    # Shared device login by user_b reassigns endpoint_1 away from user_a atomically.
    active_user["id"] = user_b_id
    reassign_resp = client.post(
        "/push/subscriptions",
        json={
            "endpoint": endpoint_1,
            "keys": {"p256dh": _VALID_P256DH, "auth": _VALID_AUTH},
        },
    )
    assert reassign_resp.status_code == 201

    with session_factory() as db:
        rows = db.scalars(select(PushSubscription).order_by(PushSubscription.created_at)).all()
        user_a_sub1 = next(r for r in rows if r.user_id == user_a_id and r.id == UUID(body["id"]))
        user_b_sub1 = next(r for r in rows if r.user_id == user_b_id)
        assert user_a_sub1.is_active is False
        assert user_a_sub1.revoke_reason == "reassigned_to_user"
        assert user_b_sub1.is_active is True

    # Revoke user_b subscription cleanly.
    revoke_resp = client.request(
        "DELETE",
        "/push/subscriptions",
        json={"endpoint": endpoint_1},
    )
    assert revoke_resp.status_code == 200
    assert revoke_resp.json() == {"revoked_count": 1}


def test_transactional_outbox_verify_and_webhook_dedup_and_ready_payload(phase_g_env) -> None:
    session_factory, settings = phase_g_env
    with session_factory() as db:
        customer, owner, staff, restaurant, order, payment = _seed_order_graph(db)
        owner_sub = _save_push_subscription(
            db,
            user_id=owner.id,
            endpoint="https://fcm.googleapis.com/fcm/send/owner-sub",
            settings=settings,
        )
        cust_sub = _save_push_subscription(
            db,
            user_id=customer.id,
            endpoint="https://fcm.googleapis.com/fcm/send/cust-sub",
            settings=settings,
        )
        inactive_staff_sub = _save_push_subscription(
            db,
            user_id=staff.id,
            endpoint="https://fcm.googleapis.com/fcm/send/staff-revoked",
            settings=settings,
            is_active=False,
        )
        order_id = order.id
        payment_id = payment.id
        provider_order_id = payment.provider_order_id
        customer_id = customer.id
        restaurant_id = restaurant.id
        owner_id = owner.id
        owner_sub_id = owner_sub.id
        cust_sub_id = cust_sub.id
        assert inactive_staff_sub.is_active is False

    assert provider_order_id is not None

    provider_payment_id = "pay_verify_123"
    signature = _sign_payload(_KEY_SECRET, f"{provider_order_id}|{provider_payment_id}")

    class _CapturedRazorpayTransport(httpx.BaseTransport):
        def handle_request(self, request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                json={
                    "id": provider_payment_id,
                    "order_id": provider_order_id,
                    "amount": 20000,
                    "currency": "INR",
                    "status": "captured",
                },
            )

    app = FastAPI()
    app.include_router(payments_api.router)
    app.include_router(webhooks_api.router)
    app.include_router(restaurant_orders_api.router)

    def _override_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_customer_profile] = lambda: Profile(id=customer_id, role="customer")
    app.dependency_overrides[get_approved_restaurant_member] = lambda: RestaurantMember(
        restaurant_id=restaurant_id,
        user_id=owner_id,
        role=RestaurantMemberRole.OWNER.value,
    )
    app.dependency_overrides[payments_api.get_razorpay_client] = lambda: RazorpayClient(
        _KEY_ID,
        _KEY_SECRET,
        transport=_CapturedRazorpayTransport(),
    )

    client = TestClient(app)

    verify_resp = client.post(
        f"/orders/{order_id}/payments/{payment_id}/verify",
        json={
            "razorpay_order_id": provider_order_id,
            "razorpay_payment_id": provider_payment_id,
            "razorpay_signature": signature,
        },
    )
    assert verify_resp.status_code == 200
    assert verify_resp.json()["attempt_status"] == "success"
    assert verify_resp.json()["order_payment_status"] == "success"

    # Replaying payment.captured webhook after verify must not duplicate outbox events.
    webhook_body = json.dumps(
        {
            "event": "payment.captured",
            "payload": {
                "payment": {
                    "entity": {
                        "id": provider_payment_id,
                        "order_id": provider_order_id,
                        "amount": 20000,
                        "currency": "INR",
                        "status": "captured",
                    }
                }
            },
        }
    ).encode("utf-8")
    webhook_resp = client.post(
        "/webhooks/razorpay",
        content=webhook_body,
        headers={
            "x-razorpay-signature": _sign_webhook(_WEBHOOK_SECRET, webhook_body),
            "x-razorpay-event-id": "evt_replay_capture_1",
            "content-type": "application/json",
        },
    )
    assert webhook_resp.status_code == 200

    with session_factory() as db:
        outbox_rows = db.scalars(select(NotificationOutbox)).all()
        assert len(outbox_rows) == 1
        paid_event = outbox_rows[0]
        assert paid_event.event_type == NotificationEventType.ORDER_PAID.value
        assert paid_event.topic == f"restaurant:{restaurant_id}"
        payload = json.loads(paid_event.payload_json)
        assert "pickup_code" not in payload
        assert "customer_location" not in payload

        deliveries = db.scalars(select(NotificationDelivery)).all()
        assert len(deliveries) == 2
        assert {d.channel for d in deliveries} == {
            NotificationChannel.REALTIME.value,
            NotificationChannel.PUSH.value,
        }
        push_delivery = next(d for d in deliveries if d.channel == "push")
        assert push_delivery.push_subscription_id == owner_sub_id

    # Transition to accepted -> preparing -> ready_for_pickup creates order.ready_for_pickup outbox.
    assert client.post(f"/restaurants/{restaurant_id}/orders/{order_id}/accept").status_code == 200
    assert client.post(f"/restaurants/{restaurant_id}/orders/{order_id}/preparing").status_code == 200
    assert client.post(f"/restaurants/{restaurant_id}/orders/{order_id}/ready").status_code == 200

    with session_factory() as db:
        ready_event = db.scalar(
            select(NotificationOutbox).where(
                NotificationOutbox.event_type == NotificationEventType.ORDER_READY_FOR_PICKUP.value
            )
        )
        assert ready_event is not None
        assert ready_event.topic == f"customer:{customer_id}"
        ready_payload = json.loads(ready_event.payload_json)
        assert "pickup_code" not in ready_payload
        assert ready_payload["order_id"] == str(order_id)

        ready_deliveries = db.scalars(
            select(NotificationDelivery).where(NotificationDelivery.outbox_id == ready_event.id)
        ).all()
        assert len(ready_deliveries) == 2
        ready_push = next(d for d in ready_deliveries if d.channel == "push")
        assert ready_push.push_subscription_id == cust_sub_id


def test_worker_dispatch_retries_410_deactivation_and_obsolete_suppression(phase_g_env) -> None:
    session_factory, settings = phase_g_env
    with session_factory() as db:
        now = datetime.now(timezone.utc)
        customer, owner, staff, restaurant, order, _payment = _seed_order_graph(
            db,
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.SUCCESS.value,
            paid_at=now,
        )
        owner_sub = _save_push_subscription(
            db,
            user_id=owner.id,
            endpoint="https://fcm.googleapis.com/fcm/send/owner-active",
            settings=settings,
        )
        staff_sub = _save_push_subscription(
            db,
            user_id=staff.id,
            endpoint="https://fcm.googleapis.com/fcm/send/staff-gone",
            settings=settings,
        )

        from app.services.notifications import enqueue_order_paid_event

        outbox = enqueue_order_paid_event(db, order, now=now)
        assert outbox is not None
        db.commit()
        owner_sub_id = owner_sub.id
        staff_sub_id = staff_sub.id
        restaurant_id = restaurant.id
        order_id = order.id

    realtime_calls: list[dict[str, Any]] = []
    push_calls: list[dict[str, Any]] = []

    class _MockBroadcaster:
        def broadcast(self, *, topic: str, event: str, payload: dict[str, Any]) -> int:
            realtime_calls.append({"topic": topic, "event": event, "payload": payload})
            return 202

        def close(self) -> None:
            pass

    class _MockPushSender:
        def send(self, *, subscription_info: dict[str, Any], data: str, content_encoding: str, ttl: int) -> int:
            push_calls.append({"endpoint": subscription_info["endpoint"], "data": json.loads(data), "ttl": ttl})
            if subscription_info["endpoint"].endswith("staff-gone"):
                raise WebPushException("Gone", response=httpx.Response(410))
            if subscription_info["endpoint"].endswith("owner-active") and len(push_calls) <= 2:
                raise WebPushException("Rate limited", response=httpx.Response(429, headers={"Retry-After": "10"}))
            return 201

    summary_1 = run_worker_tick(
        session_factory,
        settings,
        realtime_broadcaster_factory=_MockBroadcaster,
        webpush_sender_factory=_MockPushSender,
        now=datetime.now(timezone.utc),
    )
    assert summary_1.notifications_sent == 1  # realtime sent
    assert summary_1.notifications_dead_letter == 1  # staff 410 deactivated
    assert summary_1.notifications_retried == 1  # owner 429 scheduled for retry

    with session_factory() as db:
        deactivated = db.get(PushSubscription, staff_sub_id)
        assert deactivated is not None
        assert deactivated.is_active is False
        assert deactivated.revoke_reason == "subscription_gone"

        owner_delivery = db.scalar(
            select(NotificationDelivery).where(NotificationDelivery.push_subscription_id == owner_sub_id)
        )
        assert owner_delivery is not None
        assert owner_delivery.status == NotificationDeliveryStatus.PENDING.value
        assert owner_delivery.attempt_count == 1
        assert owner_delivery.next_attempt_at is not None

    # Advance past retry window -> owner push succeeds!
    summary_2 = process_due_notifications(
        session_factory,
        settings,
        realtime_broadcaster_factory=_MockBroadcaster,
        webpush_sender_factory=_MockPushSender,
        now=datetime.now(timezone.utc) + timedelta(minutes=2),
    )
    assert summary_2.sent_count == 1
    assert len(realtime_calls) == 1
    assert realtime_calls[0]["topic"] == f"restaurant:{restaurant_id}"
    assert realtime_calls[0]["event"] == "order.paid"

    # Obsolete suppression check: if order is already accepted before dispatch, nothing sends.
    with session_factory() as db:
        _, _, _, _, order2, _ = _seed_order_graph(
            db,
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.SUCCESS.value,
            paid_at=datetime.now(timezone.utc),
        )
        # Put a second customer/owner subscription so enqueue creates deliveries cleanly
        owner2 = db.scalar(select(RestaurantMember).where(RestaurantMember.restaurant_id == order2.restaurant_id))
        assert owner2 is not None
        _save_push_subscription(
            db,
            user_id=owner2.user_id,
            endpoint="https://fcm.googleapis.com/fcm/send/owner2-sub",
            settings=settings,
        )
        from app.services.notifications import enqueue_order_paid_event

        ob_outbox = enqueue_order_paid_event(db, order2, now=datetime.now(timezone.utc))
        assert ob_outbox is not None
        order2.order_status = OrderStatus.ACCEPTED.value
        db.commit()
        ob_outbox_id = ob_outbox.id

    realtime_calls.clear()
    push_calls.clear()
    summary_3 = process_due_notifications(
        session_factory,
        settings,
        realtime_broadcaster_factory=_MockBroadcaster,
        webpush_sender_factory=_MockPushSender,
        now=datetime.now(timezone.utc),
    )
    assert summary_3.obsolete_count == 2
    assert summary_3.sent_count == 0
    assert realtime_calls == []
    assert push_calls == []

    with session_factory() as db:
        ob_deliveries = db.scalars(
            select(NotificationDelivery).where(NotificationDelivery.outbox_id == ob_outbox_id)
        ).all()
        assert all(d.status == NotificationDeliveryStatus.OBSOLETE.value for d in ob_deliveries)
        assert all(d.last_error_code == "order_no_longer_pending" for d in ob_deliveries)


def test_http_realtime_broadcaster_sends_private_true_payload() -> None:
    captured: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(
            {
                "url": str(request.url),
                "apikey": request.headers.get("apikey"),
                "auth": request.headers.get("authorization"),
                "json": json.loads(request.content.decode("utf-8")),
            }
        )
        return httpx.Response(202)

    broadcaster = HttpSupabaseRealtimeBroadcaster(
        supabase_url="https://demo.supabase.co",
        service_role_key="svc-secret",
        transport=httpx.MockTransport(handler),
    )
    try:
        code = broadcaster.broadcast(
            topic="restaurant:123",
            event="order.paid",
            payload={"event_id": "e1", "order_id": "o1"},
        )
    finally:
        broadcaster.close()

    assert code == 202
    assert len(captured) == 1
    assert captured[0]["url"] == "https://demo.supabase.co/realtime/v1/api/broadcast"
    assert captured[0]["apikey"] == "svc-secret"
    assert captured[0]["auth"] == "Bearer svc-secret"
    assert captured[0]["json"] == {
        "messages": [
            {
                "topic": "restaurant:123",
                "event": "order.paid",
                "private": True,
                "payload": {"event_id": "e1", "order_id": "o1"},
            }
        ]
    }
