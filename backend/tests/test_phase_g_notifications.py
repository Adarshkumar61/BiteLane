import base64
import hashlib
import hmac
import json
import socket
import ssl
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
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
from app.core.config import (
    PUSH_ALLOWLIST_WILDCARD,
    Settings,
    get_settings,
    parse_push_allowed_host_patterns,
    validate_notification_settings,
    validate_vapid_key_pair,
)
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
    PyWebPushSender,
    _DispatchOutcome,
    claim_due_notification_delivery,
    process_due_notifications,
    prune_stale_notification_records,
    record_notification_outcome,
)
from app.services.push_security import (
    PushCryptoError,
    PushEndpointValidationError,
    SafePushRequestsSession,
    decrypt_push_field,
    encrypt_push_field,
    hash_push_endpoint,
    is_allowed_push_hostname,
    sanitize_user_agent,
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
    assert status_resp.headers["cache-control"] == "no-store, private"
    assert status_resp.headers["pragma"] == "no-cache"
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
    assert create_resp.headers["cache-control"] == "no-store, private"
    assert create_resp.headers["pragma"] == "no-cache"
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


def test_ssrf_blocks_mixed_dns_ipv4_mapped_and_allowlist_spoofs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def mixed_getaddrinfo(host: str, port: int, type: int = 0):
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.12", 443)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", mixed_getaddrinfo)
    with pytest.raises(PushEndpointValidationError) as mixed_exc:
        validate_push_endpoint_url("https://fcm.googleapis.com/fcm/send/abc", resolve_dns=True)
    assert mixed_exc.value.retryable is False

    for mapped_ip in ("https://[::ffff:127.0.0.1]/send", "https://[::ffff:169.254.169.254]/latest"):
        with pytest.raises(PushEndpointValidationError):
            validate_push_endpoint_url(mapped_ip, resolve_dns=False)

    settings = Settings(_env_file=None)
    patterns = settings.push_allowed_host_pattern_list
    assert is_allowed_push_hostname("fcm.googleapis.com", patterns) is True
    assert is_allowed_push_hostname("api.sandbox.push.apple.com", patterns) is True
    assert is_allowed_push_hostname("evil-fcm.googleapis.com", patterns) is False
    assert is_allowed_push_hostname("evilapple.com", patterns) is False
    assert is_allowed_push_hostname("attacker.example.com", patterns) is False

    with pytest.raises(PushEndpointValidationError) as allowlist_exc:
        validate_push_endpoint_url(
            "https://evil-fcm.googleapis.com/fcm/send/abc",
            resolve_dns=False,
            allowed_host_patterns=patterns,
        )
    assert allowlist_exc.value.retryable is False

    wildcard_settings = Settings(_env_file=None, push_allowed_host_patterns="*")
    assert wildcard_settings.push_allowed_host_pattern_list == (PUSH_ALLOWLIST_WILDCARD,)
    validated_custom = validate_push_endpoint_url(
        "https://custom-push.example.org/hook",
        resolve_dns=False,
        allowed_host_patterns=wildcard_settings.push_allowed_host_pattern_list,
    )
    assert validated_custom.hostname == "custom-push.example.org"


def test_safe_push_session_dns_rebinding_pinned_ip_and_sni(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    dns_calls: list[str] = []

    def rebinding_getaddrinfo(host: str, port: int, type: int = 0):
        dns_calls.append(host)
        if len(dns_calls) == 1:
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        # Second lookup would return loopback if re-resolved by an unpinned stack.
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]

    connected_targets: list[tuple[str, int]] = []
    fake_peer_ip = "93.184.216.34"

    class _FakeSocket:
        def __init__(self, family: int, socktype: int, proto: int) -> None:
            self.family = family
            self.socktype = socktype
            self.proto = proto
            self.closed = False

        def setsockopt(self, *args: Any) -> None:
            pass

        def settimeout(self, timeout: float | None) -> None:
            pass

        def bind(self, addr: Any) -> None:
            pass

        def connect(self, sockaddr: tuple[Any, ...]) -> None:
            connected_targets.append((str(sockaddr[0]), int(sockaddr[1])))

        def getpeername(self) -> tuple[str, int]:
            return (fake_peer_ip, 443)

        def close(self) -> None:
            self.closed = True

    monkeypatch.setattr(socket, "getaddrinfo", rebinding_getaddrinfo)
    monkeypatch.setattr(socket, "socket", _FakeSocket)

    session = SafePushRequestsSession(timeout_seconds=5.0, resolve_dns=True)
    try:
        adapter = session.get_adapter("https://fcm.googleapis.com/fcm/send/abc")
        pool = adapter.get_connection_with_tls_context(
            request=type("_Req", (), {"url": "https://fcm.googleapis.com/fcm/send/abc"})(),
            verify=True,
        )
        conn = pool._new_conn()
        assert conn.host == "fcm.googleapis.com"
        assert conn.cert_reqs in ("CERT_REQUIRED", ssl.CERT_REQUIRED)

        # Exercise pinned socket creation inside SafePushRequestsSession context
        from app.services import push_security

        captured_sni_hosts: list[str] = []

        def fake_connect(self_conn) -> None:
            sock = self_conn._new_conn()
            captured_sni_hosts.append(self_conn.host)
            sock.close()
            raise RuntimeError("stop-before-tls-handshake")

        monkeypatch.setattr(push_security._PinnedPushHTTPSConnection, "connect", fake_connect)
        with pytest.raises(RuntimeError, match="stop-before-tls-handshake"):
            session.post("https://fcm.googleapis.com/fcm/send/abc", data=b"{}")

        assert len(dns_calls) == 1
        assert connected_targets == [("93.184.216.34", 443)]
        assert captured_sni_hosts == ["fcm.googleapis.com"]

        # Verify peer IP defense-in-depth check fails closed if OS peer mismatches public IP.
        fake_peer_ip = "127.0.0.1"
        dns_calls.clear()
        with pytest.raises(PushEndpointValidationError, match="Connected peer IP failed"):
            session.post("https://fcm.googleapis.com/fcm/send/abc", data=b"{}")
    finally:
        session.close()


def test_safe_push_session_blocks_proxy_bypass_and_insecure_verify(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8888")
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:8888")
    session = SafePushRequestsSession(timeout_seconds=5.0, resolve_dns=False)
    try:
        assert session.trust_env is False
        assert session.proxies == {}
        with pytest.raises(PushEndpointValidationError, match="Custom proxies are forbidden"):
            session.request(
                "POST",
                "https://fcm.googleapis.com/fcm/send/abc",
                proxies={"https": "http://127.0.0.1:8888"},
            )
        with pytest.raises(PushEndpointValidationError, match="Disabling TLS verification is forbidden"):
            session.request(
                "POST",
                "https://fcm.googleapis.com/fcm/send/abc",
                verify=False,
            )
    finally:
        session.close()


def test_pywebpush_integration_uses_pinned_safe_push_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vapid_key = ec.generate_private_key(ec.SECP256R1())
    vapid_priv_b64 = (
        base64.urlsafe_b64encode(vapid_key.private_numbers().private_value.to_bytes(32, "big"))
        .decode("ascii")
        .rstrip("=")
    )
    receiver_key = ec.generate_private_key(ec.SECP256R1())
    receiver_pub_b64 = (
        base64.urlsafe_b64encode(
            receiver_key.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        )
        .decode("ascii")
        .rstrip("=")
    )

    dns_calls: list[str] = []
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: (
            dns_calls.append(host)
            or [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        ),
    )

    sender = PyWebPushSender(
        vapid_private_key=vapid_priv_b64,
        vapid_subject="mailto:alerts@bitelane.test",
        timeout_seconds=5.0,
        resolve_dns=True,
        allowed_host_patterns=("fcm.googleapis.com",),
    )

    captured_requests: list[tuple[str, str, dict[str, Any], bytes]] = []
    orig_request = SafePushRequestsSession.__mro__[1].request

    def fake_super_request(self, method: str, url: str, *args: Any, **kwargs: Any):
        assert self.trust_env is False
        resp = httpx.Response(status_code=201, content=b"")
        headers = {k.lower(): v for k, v in (kwargs.get("headers") or {}).items()}
        captured_requests.append((method, url, headers, kwargs.get("data") or b""))

        class _RequestsResp:
            status_code = resp.status_code
            text = ""
            content = b""
            headers: dict[str, str] = {}
            is_redirect = False
            is_permanent_redirect = False

            def close(self) -> None:
                pass

        return _RequestsResp()

    monkeypatch.setattr(SafePushRequestsSession.__mro__[1], "request", fake_super_request)
    assert orig_request is not None
    status = sender.send(
        subscription_info={
            "endpoint": "https://fcm.googleapis.com/fcm/send/real-sub",
            "keys": {"p256dh": receiver_pub_b64, "auth": _VALID_AUTH},
        },
        data=json.dumps({"event_id": "evt-1", "title": "Paid", "body": "New order"}),
        content_encoding="aes128gcm",
        ttl=300,
    )
    assert status == 201
    assert len(dns_calls) == 1
    assert len(captured_requests) == 1
    method, url, req_headers, req_body = captured_requests[0]
    assert method == "POST"
    assert url == "https://fcm.googleapis.com/fcm/send/real-sub"
    assert "authorization" in req_headers
    assert req_headers.get("content-encoding") == "aes128gcm"
    assert len(req_body) > 0


def test_validate_notification_settings_and_headers_security(phase_g_env) -> None:
    session_factory, _ = phase_g_env

    # Fail closed in production when key missing, secret reused, VAPID partial, bad subject, or non-HTTPS Supabase.
    with pytest.raises(RuntimeError, match="PUSH_SUBSCRIPTION_ENCRYPTION_KEY must be configured"):
        validate_notification_settings(
            Settings(_env_file=None, app_env="production", push_subscription_encryption_key=None)
        )

    with pytest.raises(RuntimeError, match="must differ from PICKUP_CODE_SECRET"):
        validate_notification_settings(
            Settings(
                _env_file=None,
                app_env="development",
                pickup_code_secret="same-secret",
                push_subscription_encryption_key="same-secret",
            )
        )

    with pytest.raises(RuntimeError, match="Incomplete VAPID configuration"):
        validate_notification_settings(
            Settings(
                _env_file=None,
                app_env="production",
                push_subscription_encryption_key="prod-key",
                vapid_public_key="BPubOnly",
                vapid_private_key=None,
                vapid_subject="mailto:a@b.com",
            )
        )

    with pytest.raises(RuntimeError, match="VAPID_SUBJECT"):
        validate_notification_settings(
            Settings(
                _env_file=None,
                app_env="development",
                push_subscription_encryption_key="dev-key",
                vapid_public_key="pub",
                vapid_private_key="priv",
                vapid_subject="invalid-subject",
            )
        )

    with pytest.raises(RuntimeError, match="HTTPS in production"):
        validate_notification_settings(
            Settings(
                _env_file=None,
                app_env="production",
                push_subscription_encryption_key="prod-key",
                supabase_url="http://insecure.supabase.co",
            )
        )

    assert sanitize_user_agent("Chrome/125\r\nEvil-Header: 1\x00\tSafari") == "Chrome/125 Evil-Header: 1 Safari"

    # API cache-control headers + sanitized User-Agent + 503 crypto unavailable behavior.
    user_id = uuid4()
    with session_factory() as db:
        db.add(Profile(id=user_id, role="customer", email="u@test.local"))
        db.commit()

    broken_prod = Settings(
        _env_file=None,
        app_env="production",
        push_subscription_encryption_key=None,
        pickup_code_secret="pickup",
    )
    app = FastAPI()
    app.include_router(push_api.router)

    def override_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: broken_prod
    app.dependency_overrides[get_current_profile] = lambda: Profile(id=user_id, role="customer")
    with TestClient(app) as client:
        status_resp = client.get("/push/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["push_configured"] is False
        assert "no-store" in status_resp.headers.get("cache-control", "")
        assert "private" in status_resp.headers.get("cache-control", "")
        assert status_resp.headers.get("pragma") == "no-cache"


def test_worker_channel_filtering_lease_guard_and_retention(phase_g_env) -> None:
    session_factory, base_settings = phase_g_env
    realtime_only_settings = base_settings.model_copy(
        update={
            "vapid_public_key": None,
            "vapid_private_key": None,
            "notification_batch_size": 1,
            "notification_retention_days": 30,
            "push_revoked_retention_days": 90,
        }
    )
    now = datetime(2026, 12, 5, 14, 0, 0, tzinfo=timezone.utc)

    with session_factory() as db:
        customer, owner, staff, restaurant, order, _ = _seed_order_graph(
            db,
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.SUCCESS.value,
            paid_at=now - timedelta(seconds=10),
        )
        old_outbox = NotificationOutbox(
            id=uuid4(),
            event_type=NotificationEventType.ORDER_PAID.value,
            dedup_key="starve-test",
            order_id=order.id,
            restaurant_id=restaurant.id,
            customer_id=customer.id,
            topic=f"restaurant:{restaurant.id}",
            payload_json=json.dumps({"event_id": "evt-starve", "order_id": str(order.id)}),
            created_at=now - timedelta(minutes=5),
        )
        db.add(old_outbox)
        db.flush()

        # 3 unconfigured push deliveries queued earlier than 1 realtime delivery.
        for idx in range(3):
            db.add(
                NotificationDelivery(
                    outbox_id=old_outbox.id,
                    channel=NotificationChannel.PUSH.value,
                    target_key=f"sub:{idx}",
                    status=NotificationDeliveryStatus.PENDING.value,
                    attempt_count=0,
                    next_attempt_at=now - timedelta(minutes=4, seconds=idx),
                )
            )
        rt_delivery = NotificationDelivery(
            outbox_id=old_outbox.id,
            channel=NotificationChannel.REALTIME.value,
            target_key=f"restaurant:{restaurant.id}",
            status=NotificationDeliveryStatus.PENDING.value,
            attempt_count=0,
            next_attempt_at=now - timedelta(minutes=1),
        )
        db.add(rt_delivery)

        # Seed old terminal rows + active/recent rows to verify bounded retention pruning.
        stale_outbox = NotificationOutbox(
            id=uuid4(),
            event_type=NotificationEventType.ORDER_PAID.value,
            dedup_key="stale-outbox",
            order_id=order.id,
            restaurant_id=restaurant.id,
            customer_id=customer.id,
            topic="restaurant:old",
            payload_json=json.dumps({"event_id": "evt-old"}),
            created_at=now - timedelta(days=45),
        )
        db.add(stale_outbox)
        db.flush()
        db.add(
            NotificationDelivery(
                outbox_id=stale_outbox.id,
                channel=NotificationChannel.REALTIME.value,
                target_key="restaurant:old",
                status=NotificationDeliveryStatus.SENT.value,
                attempt_count=1,
                next_attempt_at=now - timedelta(days=45),
                updated_at=now - timedelta(days=45),
                sent_at=now - timedelta(days=45),
            )
        )
        revoked_old_sub = _save_push_subscription(
            db,
            user_id=owner.id,
            endpoint="https://fcm.googleapis.com/fcm/send/old-revoked",
            settings=realtime_only_settings,
            is_active=False,
        )
        revoked_old_sub.revoked_at = now - timedelta(days=100)
        revoked_old_sub.updated_at = now - timedelta(days=100)
        db.commit()
        rt_delivery_id = rt_delivery.id
        stale_outbox_id = stale_outbox.id
        old_outbox_id = old_outbox.id
        restaurant_id = restaurant.id
        order_id = order.id
        customer_id = customer.id

    sent_topics: list[str] = []

    class _MockRT:
        def __init__(self, **_kwargs) -> None:
            pass

        def broadcast(self, *, topic: str, event: str, payload: dict[str, Any]) -> int:
            sent_topics.append(topic)
            return 202

        def close(self) -> None:
            pass

    summary = process_due_notifications(
        session_factory,
        realtime_only_settings,
        realtime_broadcaster_factory=_MockRT,
        now=now,
    )
    # Anti-starvation: batch_size=1 picked configured realtime immediately instead of starving on 3 unconfigured push rows.
    assert summary.scanned_count == 1
    assert summary.sent_count == 1
    assert sent_topics == [f"restaurant:{restaurant_id}"]

    # Stale lease token guard: attempting to record a retry/send with wrong lease_token must no-op.
    with session_factory() as db:
        job, reason = claim_due_notification_delivery(
            db,
            rt_delivery_id,
            realtime_only_settings,
            now=now + timedelta(seconds=1),
            realtime_configured=True,
            push_configured=False,
        )
        assert job is None
        assert reason == "skipped"
        delivery = db.get(NotificationDelivery, rt_delivery_id)
        assert delivery is not None and delivery.status == NotificationDeliveryStatus.SENT.value
        from app.services.notifications import ClaimedNotificationJob

        stale_job = ClaimedNotificationJob(
            delivery_id=rt_delivery_id,
            outbox_id=old_outbox_id,
            channel=NotificationChannel.PUSH.value,
            event_type=NotificationEventType.ORDER_PAID.value,
            topic="sub:0",
            order_id=order_id,
            restaurant_id=restaurant_id,
            customer_id=customer_id,
            payload={},
            lease_token=uuid4(),
        )
        assert (
            record_notification_outcome(
                db,
                stale_job,
                _DispatchOutcome(success=False, http_status=500, error_code="err", retryable=True),
                realtime_only_settings,
                now=now + timedelta(seconds=2),
            )
            == "stale"
        )
        db.rollback()

    deleted_outbox, deleted_subs = prune_stale_notification_records(
        session_factory,
        realtime_only_settings,
        now=now,
    )
    assert deleted_outbox == 1
    assert deleted_subs == 1
    with session_factory() as db:
        assert db.get(NotificationOutbox, stale_outbox_id) is None
        assert db.get(NotificationDelivery, rt_delivery_id) is not None


@pytest.mark.parametrize(
    "bad_pattern_config",
    [
        "*.apple.com",
        "*apple.com",
        "fcm.googleapis.com*",
        "*,fcm.googleapis.com",
        "fcm.googleapis.com,*",
        "*,",
        ",",
        "fcm.googleapis.com,",
        "fcm.googleapis.com,,android.googleapis.com",
        "https://fcm.googleapis.com",
        "fcm.googleapis.com:443",
        "fcm.googleapis.com/send",
        "user@fcm.googleapis.com",
        ".com",
        "com",
        ".",
        "..apple.com",
        "fcm..googleapis.com",
        "fcm.googleapis.com.",
        "-bad.example.com",
        "bad-.example.com",
        "localhost",
        ".localhost",
        ".local",
        "push.internal",
        "metadata.google.internal",
        "127.0.0.1",
        "192.168.1.1",
    ],
)
def test_push_allowlist_rejects_malformed_and_unsafe_patterns(bad_pattern_config: str) -> None:
    with pytest.raises(ValueError):
        parse_push_allowed_host_patterns(bad_pattern_config)

    bad_settings = Settings(
        _env_file=None,
        app_env="production",
        push_subscription_encryption_key="prod-push-key",
        push_allowed_host_patterns=bad_pattern_config,
    )
    with pytest.raises(RuntimeError):
        validate_notification_settings(bad_settings)

    bad_dev_settings = Settings(
        _env_file=None,
        app_env="development",
        push_allowed_host_patterns=bad_pattern_config,
    )
    with pytest.raises(RuntimeError):
        validate_notification_settings(bad_dev_settings)


def test_push_allowlist_empty_whitespace_wildcard_defaults_and_lookalikes() -> None:
    # Missing env uses default supported provider allowlist.
    default_settings = Settings(_env_file=None)
    default_patterns = default_settings.push_allowed_host_pattern_list
    for allowed_host in (
        "fcm.googleapis.com",
        "android.googleapis.com",
        "updates.push.services.mozilla.com",
        "push.services.mozilla.com",
        "web.push.apple.com",
        "api.push.apple.com",
        "api.sandbox.push.apple.com",
        "wns2-bl2p.notify.windows.com",
        "push.api.opera.com",
    ):
        assert is_allowed_push_hostname(allowed_host, default_patterns) is True

    # Dot-prefixed suffix does not match the apex without explicit exact entry and blocks lookalikes.
    suffix_only = parse_push_allowed_host_patterns(".push.apple.com, fcm.googleapis.com")
    assert suffix_only == (".push.apple.com", "fcm.googleapis.com")
    assert is_allowed_push_hostname("api.push.apple.com", suffix_only) is True
    assert is_allowed_push_hostname("sub.api.push.apple.com", suffix_only) is True
    assert is_allowed_push_hostname("push.apple.com", suffix_only) is False
    assert is_allowed_push_hostname("sub.fcm.googleapis.com", suffix_only) is False
    for lookalike in (
        "evil-push.apple.com",
        "evilpush.apple.com",
        "push.apple.com.evil.com",
        "evil-fcm.googleapis.com",
        "fcm.googleapis.com.evil.com",
        "evilapple.com",
        ".push.apple.com",
        "",
    ):
        assert is_allowed_push_hostname(lookalike, suffix_only) is False

    # Direct malformed tuple passed to is_allowed_push_hostname fails loudly.
    with pytest.raises(PushEndpointValidationError):
        is_allowed_push_hostname("api.apple.com", ("*.apple.com",))
    with pytest.raises(PushEndpointValidationError):
        is_allowed_push_hostname("custom.example.com", ("*", "fcm.googleapis.com"))

    # Empty and whitespace-only allowlists fail closed everywhere.
    for empty_raw in ("", "   \t\n "):
        empty_settings = Settings(
            _env_file=None,
            app_env="production",
            push_subscription_encryption_key="prod-push-key",
            push_allowed_host_patterns=empty_raw,
        )
        assert empty_settings.push_allowed_host_pattern_list == ()
        assert is_allowed_push_hostname("fcm.googleapis.com", ()) is False
        with pytest.raises(PushEndpointValidationError):
            validate_push_endpoint_url(
                "https://fcm.googleapis.com/fcm/send/abc",
                resolve_dns=False,
                allowed_host_patterns=empty_settings.push_allowed_host_pattern_list,
            )
        with SafePushRequestsSession(
            timeout_seconds=5.0,
            resolve_dns=False,
            allowed_host_patterns=empty_settings.push_allowed_host_pattern_list,
        ) as session:
            with pytest.raises(PushEndpointValidationError, match="allowlist"):
                session.post("https://fcm.googleapis.com/fcm/send/abc")
        with pytest.raises(RuntimeError, match="PUSH_ALLOWED_HOST_PATTERNS is empty"):
            validate_notification_settings(empty_settings)

        dev_empty = empty_settings.model_copy(update={"app_env": "development"})
        dev_warnings = validate_notification_settings(dev_empty)
        assert any("PUSH_ALLOWED_HOST_PATTERNS is empty" in w for w in dev_warnings)

    # Deliberate '*' opt-out allows arbitrary valid public HTTPS hostnames.
    explicit_opt_out = Settings(
        _env_file=None,
        app_env="production",
        push_subscription_encryption_key="prod-push-key",
        push_allowed_host_patterns=" * ",
    )
    assert explicit_opt_out.push_allowed_host_pattern_list == (PUSH_ALLOWLIST_WILDCARD,)
    assert validate_notification_settings(explicit_opt_out) == []
    assert is_allowed_push_hostname("custom-relay.example.org", explicit_opt_out.push_allowed_host_pattern_list) is True


def test_push_allowlist_consistent_across_registration_and_outbound_dispatch(
    phase_g_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_factory, base_settings = phase_g_env
    now = datetime(2026, 12, 5, 15, 0, 0, tzinfo=timezone.utc)

    with session_factory() as db:
        customer, owner, _, restaurant, order, _ = _seed_order_graph(
            db,
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.SUCCESS.value,
            paid_at=now - timedelta(seconds=5),
        )
        db.commit()
        owner_id = owner.id
        customer_id = customer.id
        restaurant_id = restaurant.id
        order_id = order.id

    def build_client(custom_settings: Settings) -> TestClient:
        app = FastAPI()
        app.include_router(push_api.router)

        def override_db():
            with session_factory() as db:
                yield db

        app.dependency_overrides[get_db] = override_db
        app.dependency_overrides[get_settings] = lambda: custom_settings
        app.dependency_overrides[get_current_profile] = lambda: Profile(id=owner_id, role="customer")
        return TestClient(app)

    # 1. Empty allowlist rejects registration (422), even for FCM.
    empty_settings = base_settings.model_copy(
        update={"push_allowed_host_patterns": "   ", "supabase_url": None, "supabase_service_role_key": None}
    )
    with build_client(empty_settings) as client:
        denied_empty = client.post(
            "/push/subscriptions",
            json={
                "endpoint": "https://fcm.googleapis.com/fcm/send/empty-denied",
                "keys": {"p256dh": _VALID_P256DH, "auth": _VALID_AUTH},
            },
        )
        assert denied_empty.status_code == 422
        assert "allowlist" in denied_empty.json()["detail"].lower()

    # 2. Malformed allowlist returns 503 on subscription endpoints instead of silently allowing or 500ing.
    malformed_settings = base_settings.model_copy(update={"push_allowed_host_patterns": "*.googleapis.com"})
    with build_client(malformed_settings) as client:
        bad_cfg = client.post(
            "/push/subscriptions",
            json={
                "endpoint": "https://fcm.googleapis.com/fcm/send/bad-cfg",
                "keys": {"p256dh": _VALID_P256DH, "auth": _VALID_AUTH},
            },
        )
        assert bad_cfg.status_code == 503

    # 3. Pre-existing FCM subscription is blocked at dispatch when allowlist becomes empty -> dead_letter with zero sends.
    with session_factory() as db:
        sub = _save_push_subscription(
            db,
            user_id=owner_id,
            endpoint="https://fcm.googleapis.com/fcm/send/dispatch-blocked",
            settings=base_settings,
        )
        outbox = NotificationOutbox(
            id=uuid4(),
            event_type=NotificationEventType.ORDER_PAID.value,
            dedup_key="allowlist-empty-dispatch",
            order_id=order_id,
            restaurant_id=restaurant_id,
            customer_id=customer_id,
            topic=f"restaurant:{restaurant_id}",
            payload_json=json.dumps({"event_id": "evt-block", "order_id": str(order_id)}),
            created_at=now,
        )
        db.add(outbox)
        db.flush()
        delivery = NotificationDelivery(
            outbox_id=outbox.id,
            channel=NotificationChannel.PUSH.value,
            push_subscription_id=sub.id,
            target_key=f"push:{sub.id}",
            status=NotificationDeliveryStatus.PENDING.value,
            next_attempt_at=now,
        )
        db.add(delivery)
        db.commit()
        delivery_id = delivery.id

    sender_calls = 0

    class _CountingSender:
        def __init__(self, **_kwargs) -> None:
            pass

        def send(self, **_kwargs) -> int:
            nonlocal sender_calls
            sender_calls += 1
            return 201

    summary_empty = process_due_notifications(
        session_factory,
        empty_settings,
        webpush_sender_factory=_CountingSender,
        now=now,
    )
    assert sender_calls == 0
    assert summary_empty.dead_letter_count == 1
    with session_factory() as db:
        row = db.get(NotificationDelivery, delivery_id)
        assert row is not None
        assert row.status == NotificationDeliveryStatus.DEAD_LETTER.value
        assert row.last_error_code == "invalid_push_endpoint"

    # Also prove default worker PyWebPushSender passes validated empty allowlist into SafePushRequestsSession.
    vapid_key = ec.generate_private_key(ec.SECP256R1())
    vapid_priv_b64 = (
        base64.urlsafe_b64encode(vapid_key.private_numbers().private_value.to_bytes(32, "big"))
        .decode("ascii")
        .rstrip("=")
    )
    receiver_key = ec.generate_private_key(ec.SECP256R1())
    receiver_pub_b64 = (
        base64.urlsafe_b64encode(
            receiver_key.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        )
        .decode("ascii")
        .rstrip("=")
    )

    sender_empty = PyWebPushSender(
        vapid_private_key=vapid_priv_b64,
        vapid_subject="mailto:alerts@bitelane.test",
        resolve_dns=False,
        allowed_host_patterns=empty_settings.push_allowed_host_pattern_list,
    )
    with pytest.raises(PushEndpointValidationError, match="allowlist"):
        sender_empty.send(
            subscription_info={
                "endpoint": "https://fcm.googleapis.com/fcm/send/direct-block",
                "keys": {"p256dh": receiver_pub_b64, "auth": _VALID_AUTH},
            },
            data='{"hello":"world"}',
            content_encoding="aes128gcm",
            ttl=60,
        )

    # 4. Deliberate '*' opt-out allows custom public endpoint on registration and uses '*' in outbound dispatch.
    wildcard_settings = base_settings.model_copy(
        update={
            "push_allowed_host_patterns": "*",
            "supabase_url": None,
            "supabase_service_role_key": None,
        }
    )
    custom_endpoint = "https://custom-relay.example.org/push/device-1"
    with build_client(wildcard_settings) as client:
        ok_custom = client.post(
            "/push/subscriptions",
            json={
                "endpoint": custom_endpoint,
                "keys": {"p256dh": receiver_pub_b64, "auth": _VALID_AUTH},
            },
        )
        assert ok_custom.status_code == 201

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )
    sender_wildcard = PyWebPushSender(
        vapid_private_key=vapid_priv_b64,
        vapid_subject="mailto:alerts@bitelane.test",
        resolve_dns=True,
        allowed_host_patterns=wildcard_settings.push_allowed_host_pattern_list,
    )
    captured_urls: list[str] = []

    def fake_super_request(self, method: str, url: str, *args: Any, **kwargs: Any):
        captured_urls.append(url)

        class _Resp:
            status_code = 201
            text = ""
            content = b""
            headers: dict[str, str] = {}
            is_redirect = False
            is_permanent_redirect = False

            def close(self) -> None:
                pass

        return _Resp()

    monkeypatch.setattr(SafePushRequestsSession.__mro__[1], "request", fake_super_request)
    from app.services import notifications as notifications_svc

    monkeypatch.setattr(
        notifications_svc,
        "webpush",
        lambda **kw: kw["requests_session"].post(kw["subscription_info"]["endpoint"], data=b"enc"),
    )
    status_code = sender_wildcard.send(
        subscription_info={
            "endpoint": custom_endpoint,
            "keys": {"p256dh": _VALID_P256DH, "auth": _VALID_AUTH},
        },
        data='{"ok":true}',
        content_encoding="aes128gcm",
        ttl=60,
    )
    assert status_code == 201
    assert captured_urls == [custom_endpoint]


def test_vapid_key_pair_validation_and_prod_push_status_guard(phase_g_env) -> None:
    session_factory, _ = phase_g_env
    key_a = ec.generate_private_key(ec.SECP256R1())
    pub_a = (
        base64.urlsafe_b64encode(
            key_a.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        )
        .decode("ascii")
        .rstrip("=")
    )
    priv_a = (
        base64.urlsafe_b64encode(key_a.private_numbers().private_value.to_bytes(32, "big"))
        .decode("ascii")
        .rstrip("=")
    )
    priv_a_pem = (
        key_a.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode("ascii")
    )

    key_b = ec.generate_private_key(ec.SECP256R1())
    pub_b = (
        base64.urlsafe_b64encode(
            key_b.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        )
        .decode("ascii")
        .rstrip("=")
    )

    # Matching raw & PEM pairs succeed cleanly.
    validate_vapid_key_pair(pub_a, priv_a)
    validate_vapid_key_pair(pub_a, priv_a_pem)
    assert (
        validate_notification_settings(
            Settings(
                _env_file=None,
                app_env="production",
                push_subscription_encryption_key="prod-enc-key",
                pickup_code_secret="prod-pickup-key",
                vapid_public_key=pub_a,
                vapid_private_key=priv_a,
                vapid_subject="mailto:alerts@bitelane.test",
                supabase_url="https://example.supabase.co",
            )
        )
        == []
    )

    # Mismatched or malformed VAPID keys fail closed in production, warn in development.
    with pytest.raises(RuntimeError, match="does not match"):
        validate_notification_settings(
            Settings(
                _env_file=None,
                app_env="production",
                push_subscription_encryption_key="prod-enc-key",
                vapid_public_key=pub_b,
                vapid_private_key=priv_a,
                vapid_subject="mailto:alerts@bitelane.test",
            )
        )

    dev_warnings = validate_notification_settings(
        Settings(
            _env_file=None,
            app_env="development",
            push_subscription_encryption_key="dev-enc-key",
            vapid_public_key=pub_b,
            vapid_private_key=priv_a,
            vapid_subject="mailto:alerts@bitelane.test",
        )
    )
    assert any("does not match" in warning for warning in dev_warnings)

    # /push/status fails closed (push_configured=False, no key leaked) on mismatched prod VAPID keys.
    user_id = uuid4()
    with session_factory() as db:
        db.add(Profile(id=user_id, role="customer", email="vapid-guard@test.local"))
        db.commit()

    bad_prod = Settings(
        _env_file=None,
        app_env="production",
        push_subscription_encryption_key="prod-enc-key",
        pickup_code_secret="prod-pickup-key",
        vapid_public_key=pub_b,
        vapid_private_key=priv_a,
        vapid_subject="mailto:alerts@bitelane.test",
    )
    app = FastAPI()
    app.include_router(push_api.router)
    app.dependency_overrides[get_settings] = lambda: bad_prod
    app.dependency_overrides[get_current_profile] = lambda: Profile(id=user_id, role="customer")
    with session_factory() as db:
        app.dependency_overrides[get_db] = lambda: db
        with TestClient(app) as client:
            resp = client.get("/push/status")
            assert resp.status_code == 200
            assert resp.json()["push_configured"] is False
            assert resp.json()["vapid_public_key"] is None


def test_disabled_profile_excluded_from_push_enqueue_and_dispatch_and_invalid_allowlist_isolated(
    phase_g_env,
) -> None:
    session_factory, base_settings = phase_g_env
    now = datetime(2026, 12, 5, 17, 0, 0, tzinfo=timezone.utc)

    with session_factory() as db:
        customer, owner, staff, restaurant, order, _ = _seed_order_graph(
            db,
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.SUCCESS.value,
            paid_at=now,
        )
        # Disable customer before enqueue; disable staff after enqueue.
        customer.disabled_at = now
        _save_push_subscription(
            db,
            user_id=customer.id,
            endpoint="https://fcm.googleapis.com/fcm/send/disabled-cust",
            settings=base_settings,
        )
        _save_push_subscription(
            db,
            user_id=owner.id,
            endpoint="https://fcm.googleapis.com/fcm/send/active-owner",
            settings=base_settings,
        )
        staff_sub = _save_push_subscription(
            db,
            user_id=staff.id,
            endpoint="https://fcm.googleapis.com/fcm/send/to-disable-staff",
            settings=base_settings,
        )
        outbox = NotificationOutbox(
            id=uuid4(),
            event_type=NotificationEventType.ORDER_PAID.value,
            dedup_key="disabled-staff-suppression",
            order_id=order.id,
            restaurant_id=restaurant.id,
            customer_id=customer.id,
            topic=f"restaurant:{restaurant.id}",
            payload_json=json.dumps({"event_id": "evt-dis", "order_id": str(order.id)}),
            created_at=now,
        )
        db.add(outbox)
        db.flush()
        rt_delivery = NotificationDelivery(
            outbox_id=outbox.id,
            channel=NotificationChannel.REALTIME.value,
            target_key=f"topic:restaurant:{restaurant.id}",
            status=NotificationDeliveryStatus.PENDING.value,
            next_attempt_at=now,
        )
        staff_delivery = NotificationDelivery(
            outbox_id=outbox.id,
            channel=NotificationChannel.PUSH.value,
            push_subscription_id=staff_sub.id,
            target_key=f"push:{staff_sub.id}",
            status=NotificationDeliveryStatus.PENDING.value,
            next_attempt_at=now,
        )
        db.add_all([rt_delivery, staff_delivery])
        # Transition order to READY on a second order? Or test enqueue_order_ready_event on disabled customer directly:
        ready_order = Order(
            id=uuid4(),
            order_number="BL-DIS-READY",
            customer_id=customer.id,
            restaurant_id=restaurant.id,
            subtotal=Decimal("50.00"),
            commission_amount=Decimal("2.50"),
            restaurant_amount=Decimal("47.50"),
            total_amount=Decimal("50.00"),
            order_status=OrderStatus.READY_FOR_PICKUP.value,
            payment_status=PaymentStatus.SUCCESS.value,
            paid_at=now,
        )
        db.add(ready_order)
        db.flush()
        from app.services.notifications import enqueue_order_ready_event

        ready_outbox = enqueue_order_ready_event(db, ready_order, now=now)
        assert ready_outbox is not None
        staff.disabled_at = now
        db.commit()
        ready_outbox_id = ready_outbox.id
        staff_delivery_id = staff_delivery.id
        rt_delivery_id = rt_delivery.id

    with session_factory() as db:
        ready_push_deliveries = db.scalars(
            select(NotificationDelivery).where(
                NotificationDelivery.outbox_id == ready_outbox_id,
                NotificationDelivery.channel == NotificationChannel.PUSH.value,
            )
        ).all()
        assert ready_push_deliveries == []

    # Even with malformed PUSH_ALLOWED_HOST_PATTERNS, Realtime still dispatches while disabled staff push is suppressed.
    rt_calls: list[str] = []

    class _FakeRT:
        def broadcast(self, *, topic: str, event: str, payload: dict[str, Any]) -> int:
            rt_calls.append(topic)
            return 202

        def close(self) -> None:
            pass

    bad_push_settings = base_settings.model_copy(
        update={"push_allowed_host_patterns": "*.bad-wildcard.com"}
    )
    summary = process_due_notifications(
        session_factory,
        bad_push_settings,
        realtime_broadcaster_factory=_FakeRT,
        now=now,
    )
    assert summary.realtime_skipped is False
    assert summary.sent_count == 2  # both pending realtime events dispatched cleanly
    assert len(rt_calls) == 2

    # When push sender is enabled, disabled staff delivery resolves to obsolete ('user_disabled').
    summary_push = process_due_notifications(
        session_factory,
        base_settings,
        realtime_broadcaster_factory=_FakeRT,
        webpush_sender_factory=lambda: type(
            "_DummyPush",
            (),
            {"send": staticmethod(lambda **_kw: 201)},
        )(),
        now=now,
    )
    assert summary_push.obsolete_count == 1
    with session_factory() as db:
        refreshed_staff = db.get(NotificationDelivery, staff_delivery_id)
        refreshed_rt = db.get(NotificationDelivery, rt_delivery_id)
        assert refreshed_rt is not None and refreshed_rt.status == NotificationDeliveryStatus.SENT.value
        assert refreshed_staff is not None
        assert refreshed_staff.status == NotificationDeliveryStatus.OBSOLETE.value
        assert refreshed_staff.last_error_code == "user_disabled"


def test_vapid_pem_and_invalid_curve_plus_disabled_member_enqueue_exclusion(
    phase_g_env,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session_factory, base_settings = phase_g_env
    key_p256 = ec.generate_private_key(ec.SECP256R1())
    pub_p256 = (
        base64.urlsafe_b64encode(
            key_p256.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        )
        .decode("ascii")
        .rstrip("=")
    )
    pem_p256 = key_p256.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    pem_escaped = pem_p256.replace("\n", "\\n")

    validate_vapid_key_pair(pub_p256, pem_escaped)
    with pytest.raises(ValueError, match="not valid base64url"):
        validate_vapid_key_pair(pub_p256[:-2] + "!!", pem_p256)
    with pytest.raises(ValueError, match="65-byte uncompressed P-256"):
        validate_vapid_key_pair(pub_p256[:16], pem_p256)

    key_p384 = ec.generate_private_key(ec.SECP384R1())
    pem_p384 = key_p384.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    with pytest.raises(ValueError, match="ECDSA P-256"):
        validate_vapid_key_pair(pub_p256, pem_p384)

    # PyWebPushSender must sign & send cleanly when VAPID_PRIVATE_KEY is PEM (including escaped \n).
    receiver_key = ec.generate_private_key(ec.SECP256R1())
    receiver_pub_b64 = (
        base64.urlsafe_b64encode(
            receiver_key.public_key().public_bytes(
                serialization.Encoding.X962,
                serialization.PublicFormat.UncompressedPoint,
            )
        )
        .decode("ascii")
        .rstrip("=")
    )
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))],
    )

    def fake_super_request(self, method: str, url: str, *args: Any, **kwargs: Any):
        class _Resp:
            status_code = 201
            text = ""
            content = b""
            headers: dict[str, str] = {}
            is_redirect = False
            is_permanent_redirect = False

            def close(self) -> None:
                pass

        return _Resp()

    monkeypatch.setattr(SafePushRequestsSession.__mro__[1], "request", fake_super_request)
    sender = PyWebPushSender(
        vapid_private_key=pem_escaped,
        vapid_subject="mailto:alerts@bitelane.test",
        resolve_dns=True,
        allowed_host_patterns=("fcm.googleapis.com",),
    )
    status = sender.send(
        subscription_info={
            "endpoint": "https://fcm.googleapis.com/fcm/send/pem-sub",
            "keys": {"p256dh": receiver_pub_b64, "auth": _VALID_AUTH},
        },
        data=json.dumps({"event_id": "evt-pem", "title": "Ready", "body": "Order ready"}),
        content_encoding="aes128gcm",
        ttl=60,
    )
    assert status == 201

    # Disabled restaurant member does NOT receive an order.paid push delivery at enqueue time.
    now = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc)
    with session_factory() as db:
        _, owner, staff, _, order, _ = _seed_order_graph(
            db,
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.SUCCESS.value,
            paid_at=now,
        )
        staff.disabled_at = now
        owner_sub = _save_push_subscription(
            db,
            user_id=owner.id,
            endpoint="https://fcm.googleapis.com/fcm/send/enabled-owner",
            settings=base_settings,
        )
        _save_push_subscription(
            db,
            user_id=staff.id,
            endpoint="https://fcm.googleapis.com/fcm/send/disabled-staff",
            settings=base_settings,
        )
        from app.services.notifications import enqueue_order_paid_event

        paid_outbox = enqueue_order_paid_event(db, order, now=now)
        assert paid_outbox is not None
        db.commit()
        paid_push_subs = list(
            db.scalars(
                select(NotificationDelivery.push_subscription_id).where(
                    NotificationDelivery.outbox_id == paid_outbox.id,
                    NotificationDelivery.channel == NotificationChannel.PUSH.value,
                )
            ).all()
        )
        assert paid_push_subs == [owner_sub.id]
