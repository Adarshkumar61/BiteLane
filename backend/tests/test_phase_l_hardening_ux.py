"""Regression tests for Phase L security hardening, notifications, single-shop rule, and net income."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from typing import Any, Callable
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.api.admin_vendor_invites import hash_invite_token

from app.api.payments import get_razorpay_client
from app.core.config import Settings, get_settings
from app.main import app
from app.models import (
    NotificationEventType,
    NotificationOutbox,
    Order,
    OrderStatus,
    PaymentStatus,
    PickupVerification,
    ProfileRole,
    PushSubscription,
    Restaurant,
    RestaurantMemberRole,
    RestaurantStatus,
    VendorInvite,
)
from app.services.notifications import (
    capture_realtime_envelope,
    dispatch_order_outbox_realtime_best_effort,
    process_due_notifications,
)
from app.services.pickup_verification import create_pickup_verification, decrypt_pickup_code
from app.services.push_security import encrypt_push_field, hash_push_endpoint
from app.services.razorpay_client import RazorpayRefund
from tests.test_auth import (
    add_member_to_order,
    add_profile,
    bearer,
    client,
    create_refund_eligible_order,
    db_session,
    token_factory,
)


class _RecordingBroadcaster:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def broadcast(self, *, topic: str, event: str, payload: dict[str, Any]) -> int:
        self.calls.append({"topic": topic, "event": event, "payload": payload})
        return 202

    def close(self) -> None:
        return None


class _RecordingPushSender:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def send(
        self,
        *,
        subscription_info: dict[str, Any],
        data: str,
        content_encoding: str,
        ttl: int,
    ) -> int:
        self.calls.append(
            {
                "endpoint": subscription_info["endpoint"],
                "data": json.loads(data),
                "content_encoding": content_encoding,
                "ttl": ttl,
            }
        )
        return 201


def test_single_shop_per_account_and_optional_kyc_fields(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_id = uuid4()
    add_profile(db_session, owner_id, role=ProfileRole.CUSTOMER.value)
    headers = bearer(token_factory(owner_id))

    admin_id = uuid4()
    add_profile(db_session, admin_id, role=ProfileRole.ADMIN.value)
    invite = VendorInvite(
        token_hash=hash_invite_token("phase-l-tok-1"),
        created_by=admin_id,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
    )
    invite2 = VendorInvite(
        token_hash=hash_invite_token("phase-l-tok-2"),
        created_by=admin_id,
        expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
    )
    db_session.add_all([invite, invite2])
    db_session.flush()
    monkeypatch.setenv("PAN_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
    monkeypatch.setenv("PAN_HMAC_KEY", "phase-l-pan-hmac-key-32bytes-long!")
    get_settings.cache_clear()

    first = client.post(
        "/restaurant-applications",
        headers=headers,
        json={
            "invite_token": "phase-l-tok-1",
            "name": "Campus Corner Cafe",
            "vendor_type": "shop",
            "owner_full_name": "Rohan Sharma",
            "pan_number": "abcde1234f",
            "fssai_number": "12345678901234",
            "gst_number": "27abcde1234f1z5",
        },
    )
    assert first.status_code == 201
    body = first.json()
    assert body["owner_full_name"] == "Rohan Sharma"
    assert body["pan_masked"] == "ABCDE****F"
    assert body["fssai_number"] == "12345678901234"
    assert body["gst_number"] == "27ABCDE1234F1Z5"

    second = client.post(
        "/restaurant-applications",
        headers=headers,
        json={
            "invite_token": "phase-l-tok-2",
            "name": "Second Completely Different Shop",
            "vendor_type": "shop",
        },
    )
    get_settings.cache_clear()
    assert second.status_code == 409
    assert "only one vendor" in second.json()["detail"].lower()


def test_accept_and_reject_enqueue_customer_notifications_and_best_effort_realtime(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order_accept, _p1, _a1 = create_refund_eligible_order(db_session, total_amount=Decimal("120.00"))
    owner_accept = add_member_to_order(db_session, order_accept, role=RestaurantMemberRole.OWNER.value)

    accept_res = client.post(
        f"/restaurants/{order_accept.restaurant_id}/orders/{order_accept.id}/accept",
        headers=bearer(token_factory(owner_accept)),
    )
    assert accept_res.status_code == 200
    assert accept_res.json()["restaurant_amount"] == str(order_accept.restaurant_amount)

    accept_outbox = db_session.scalar(
        select(NotificationOutbox).where(
            NotificationOutbox.order_id == order_accept.id,
            NotificationOutbox.event_type == NotificationEventType.ORDER_ACCEPTED.value,
        )
    )
    assert accept_outbox is not None
    assert accept_outbox.topic == f"customer:{order_accept.customer_id}"

    broadcaster = _RecordingBroadcaster()
    assert (
        dispatch_order_outbox_realtime_best_effort(
            get_settings(),
            capture_realtime_envelope(accept_outbox),
            broadcaster=broadcaster,
        )
        is True
    )
    assert len(broadcaster.calls) == 1
    assert broadcaster.calls[0]["event"] == "order.accepted"

    order_reject, _p2, _a2 = create_refund_eligible_order(db_session, total_amount=Decimal("120.00"))
    owner_reject = add_member_to_order(db_session, order_reject, role=RestaurantMemberRole.OWNER.value)

    class _FakeRazorpay:
        def create_refund(self, *, payment_id: str, amount_paise: int, idempotency_key: str):
            return RazorpayRefund(
                id="rfnd_phase_l_1",
                payment_id=payment_id,
                amount=amount_paise,
                currency="INR",
                status="processed",
            )

    cast_app = client.app
    cast_app.dependency_overrides[get_razorpay_client] = lambda: _FakeRazorpay()
    try:
        reject_res = client.post(
            f"/restaurants/{order_reject.restaurant_id}/orders/{order_reject.id}/reject",
            headers=bearer(token_factory(owner_reject)),
            json={"reason": "Kitchen sold out"},
        )
    finally:
        cast_app.dependency_overrides.pop(get_razorpay_client, None)
    assert reject_res.status_code in (200, 201, 202), reject_res.text

    reject_outbox = db_session.scalar(
        select(NotificationOutbox).where(
            NotificationOutbox.order_id == order_reject.id,
            NotificationOutbox.event_type == NotificationEventType.ORDER_REJECTED.value,
        )
    )
    assert reject_outbox is not None
    assert reject_outbox.topic == f"customer:{order_reject.customer_id}"


def test_low_value_complete_pickup_accepts_empty_json_or_no_body(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    for send_empty_json in (True, False):
        order, _payment, _admin = create_refund_eligible_order(
            db_session,
            total_amount=Decimal("38.00"),
        )
        staff_id = add_member_to_order(db_session, order, role=RestaurantMemberRole.STAFF.value)
        order.order_status = OrderStatus.READY_FOR_PICKUP.value
        db_session.commit()

        kwargs = {"json": {}} if send_empty_json else {}
        res = client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-pickup",
            headers=bearer(token_factory(staff_id)),
            **kwargs,
        )
        assert res.status_code == 200
        assert res.json()["order_status"] == OrderStatus.COMPLETED.value


def test_restaurant_summary_computes_today_and_lifetime_net_income(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    now = datetime.now(timezone.utc)
    yesterday = now - timedelta(days=2)

    order_today, _p1, _a1 = create_refund_eligible_order(db_session, total_amount=Decimal("200.00"))
    owner_id = add_member_to_order(db_session, order_today, role=RestaurantMemberRole.OWNER.value)
    order_today.paid_at = now
    order_today.created_at = now
    order_today.order_status = OrderStatus.COMPLETED.value

    # Second paid order on an earlier day for the same restaurant.
    order_old = Order(
        customer_id=order_today.customer_id,
        restaurant_id=order_today.restaurant_id,
        idempotency_key=f"old-{uuid4()}",
        idempotency_payload_hash="a" * 64,
        order_number=f"BL-OLD-{uuid4().hex[:6]}",
        subtotal=Decimal("100.00"),
        commission_amount=Decimal("5.00"),
        restaurant_amount=Decimal("95.00"),
        total_amount=Decimal("100.00"),
        order_status=OrderStatus.COMPLETED.value,
        payment_status=PaymentStatus.SUCCESS.value,
        order_location_type="campus",
        customer_location="University Main Gate",
        paid_at=yesterday,
        created_at=yesterday,
    )
    db_session.add(order_old)
    db_session.flush()
    from app.models import Payment

    db_session.add(
        Payment(
            order_id=order_old.id,
            provider="razorpay",
            provider_order_id=f"order_{uuid4().hex[:14]}",
            provider_payment_id=f"pay_{uuid4().hex[:14]}",
            amount=Decimal("100.00"),
            provider_amount=Decimal("100.00"),
            currency="INR",
            provider_currency="INR",
            status=PaymentStatus.SUCCESS.value,
            idempotency_key=f"pay-old-{uuid4()}",
        )
    )
    db_session.commit()

    res = client.get("/restaurants/mine/summary", headers=bearer(token_factory(owner_id)))
    assert res.status_code == 200
    summary = res.json()[0]
    assert Decimal(summary["today_net_income"]) == Decimal("190.00")
    assert Decimal(summary["lifetime_net_income"]) == Decimal("285.00")


def test_ready_push_notification_delivers_pickup_code_ephemerally_while_outbox_stays_clean(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    token_factory: Callable[..., str],
) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role")
    monkeypatch.setenv("PICKUP_CODE_SECRET", "pickup-secret-phase-l-unit")
    monkeypatch.setenv("PUSH_ENCRYPTION_KEY", "push-secret-phase-l-unit")
    monkeypatch.setenv("PUSH_VAPID_PUBLIC_KEY", "BTestPublicKey")
    monkeypatch.setenv("PUSH_VAPID_PRIVATE_KEY", "BTestPrivateKey")
    monkeypatch.setenv("PUSH_VAPID_SUBJECT", "mailto:alerts@bitelane.test")
    settings = get_settings()
    try:
        order, _payment, _admin = create_refund_eligible_order(
            db_session,
            total_amount=Decimal("150.00"),
        )
        staff_id = add_member_to_order(db_session, order, role=RestaurantMemberRole.STAFF.value)
        order.order_status = OrderStatus.ACCEPTED.value
        endpoint = "https://fcm.googleapis.com/fcm/send/phase-l-cust"
        db_session.add(
            PushSubscription(
                user_id=order.customer_id,
                endpoint_hash=hash_push_endpoint(endpoint, settings),
                endpoint_ciphertext=encrypt_push_field(order.customer_id, "endpoint", endpoint, settings),
                p256dh_ciphertext=encrypt_push_field(order.customer_id, "p256dh", "p256-key", settings),
                auth_ciphertext=encrypt_push_field(order.customer_id, "auth", "auth-secret", settings),
                content_encoding="aes128gcm",
                is_active=True,
            )
        )
        db_session.commit()

        ready_res = client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
            headers=bearer(token_factory(staff_id)),
        )
        assert ready_res.status_code == 200
    finally:
        get_settings.cache_clear()

    verification = db_session.scalar(
        select(PickupVerification).where(PickupVerification.order_id == order.id)
    )
    assert verification is not None
    expected_code = decrypt_pickup_code(order.id, verification.code_ciphertext, settings)

    outbox = db_session.scalar(
        select(NotificationOutbox).where(
            NotificationOutbox.order_id == order.id,
            NotificationOutbox.event_type == NotificationEventType.ORDER_READY_FOR_PICKUP.value,
        )
    )
    assert outbox is not None
    assert "pickup_code" not in json.loads(outbox.payload_json)
    assert expected_code not in outbox.payload_json

    session_factory = sessionmaker(bind=db_session.get_bind(), autoflush=False, autocommit=False, future=True)
    broadcaster = _RecordingBroadcaster()
    push_sender = _RecordingPushSender()
    summary = process_due_notifications(
        session_factory,
        settings,
        realtime_broadcaster_factory=lambda: broadcaster,
        webpush_sender_factory=lambda: push_sender,
    )
    assert summary.sent_count == 2
    assert len(push_sender.calls) == 1
    assert expected_code in push_sender.calls[0]["data"]["body"]


def test_realtime_dispatch_only_schedules_after_commit_and_survives_http_failure(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    token_factory: Callable[..., str],
) -> None:
    from fastapi import BackgroundTasks
    from sqlalchemy.exc import SQLAlchemyError

    order_ok, _p1, _a1 = create_refund_eligible_order(db_session, total_amount=Decimal("100.00"))
    owner_ok = add_member_to_order(db_session, order_ok, role=RestaurantMemberRole.OWNER.value)

    scheduled_before_commit: list[bool] = []
    committed = False
    original_commit = db_session.commit
    original_add_task = BackgroundTasks.add_task

    def _tracked_commit(*args, **kwargs):
        nonlocal committed
        res = original_commit(*args, **kwargs)
        committed = True
        return res

    def _tracked_add_task(self, func, *args, **kwargs):
        scheduled_before_commit.append(committed)
        return original_add_task(self, func, *args, **kwargs)

    class _FailingBroadcaster:
        def __init__(self, **_kwargs) -> None:
            pass

        def broadcast(self, **_kwargs) -> int:
            raise RuntimeError("realtime endpoint unreachable")

        def close(self) -> None:
            return None

    monkeypatch.setattr(db_session, "commit", _tracked_commit)
    monkeypatch.setattr(BackgroundTasks, "add_task", _tracked_add_task)
    monkeypatch.setenv("SUPABASE_URL", "https://demo.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "service-role")
    get_settings.cache_clear()
    monkeypatch.setattr(
        "app.services.notifications.HttpSupabaseRealtimeBroadcaster",
        _FailingBroadcaster,
    )
    try:
        res = client.post(
            f"/restaurants/{order_ok.restaurant_id}/orders/{order_ok.id}/accept",
            headers=bearer(token_factory(owner_ok)),
        )
        assert res.status_code == 200
        assert scheduled_before_commit == [True]
    finally:
        get_settings.cache_clear()

    # Rolled-back transaction must NOT schedule or dispatch any Realtime event.
    order_fail, _p2, _a2 = create_refund_eligible_order(db_session, total_amount=Decimal("100.00"))
    owner_fail = add_member_to_order(db_session, order_fail, role=RestaurantMemberRole.OWNER.value)
    scheduled_before_commit.clear()

    def _failing_commit(*args, **kwargs):
        raise SQLAlchemyError("simulated commit failure")

    monkeypatch.setattr(db_session, "commit", _failing_commit)
    fail_res = client.post(
        f"/restaurants/{order_fail.restaurant_id}/orders/{order_fail.id}/accept",
        headers=bearer(token_factory(owner_fail)),
    )
    assert fail_res.status_code == 503
    assert scheduled_before_commit == []


def test_immediate_realtime_dispatch_marks_delivery_sent_to_avoid_worker_duplicate(
    db_session: Session,
) -> None:
    from app.models import NotificationChannel, NotificationDelivery, NotificationDeliveryStatus
    from app.services.notifications import enqueue_order_accepted_event

    SessionLocal = sessionmaker(
        bind=db_session.get_bind(),
        autoflush=False,
        autocommit=False,
        future=True,
    )

    order, _p, _a = create_refund_eligible_order(db_session, total_amount=Decimal("100.00"))
    order.order_status = OrderStatus.ACCEPTED.value
    outbox = enqueue_order_accepted_event(db_session, order)
    assert outbox is not None
    outbox_id = outbox.id
    envelope = capture_realtime_envelope(outbox)
    db_session.commit()

    settings = Settings(
        supabase_url="https://demo.supabase.co",
        supabase_service_role_key="service-role",
    )
    broadcaster = _RecordingBroadcaster()
    assert (
        dispatch_order_outbox_realtime_best_effort(
            settings,
            envelope,
            broadcaster=broadcaster,
            session_factory=SessionLocal,
        )
        is True
    )
    assert len(broadcaster.calls) == 1

    with SessionLocal() as check_db:
        delivery = check_db.scalar(
            select(NotificationDelivery).where(
                NotificationDelivery.outbox_id == outbox_id,
                NotificationDelivery.channel == NotificationChannel.REALTIME.value,
            )
        )
        assert delivery is not None
        assert delivery.status == NotificationDeliveryStatus.SENT.value

    # Worker run must NOT re-broadcast the already-sent Realtime delivery.
    worker_broadcaster = _RecordingBroadcaster()
    summary = process_due_notifications(
        SessionLocal,
        settings,
        realtime_broadcaster_factory=lambda: worker_broadcaster,
    )
    assert summary.sent_count == 0
    assert len(worker_broadcaster.calls) == 0


def test_staff_financial_least_privilege_hides_net_income_and_commission_while_preserving_owner_and_manager(
    client,
    db_session: Session,
    token_factory,
) -> None:
    order, _p, _a = create_refund_eligible_order(
        db_session,
        total_amount=Decimal("200.00"),
        order_status=OrderStatus.PENDING_ACCEPTANCE,
    )
    owner = add_member_to_order(db_session, order, role=RestaurantMemberRole.OWNER.value)
    manager = add_member_to_order(db_session, order, role=RestaurantMemberRole.MANAGER.value)
    staff = add_member_to_order(db_session, order, role=RestaurantMemberRole.STAFF.value)

    # Owner and manager see net income, subtotal, commission_amount, and restaurant_amount.
    for actor in (owner, manager):
        summary_res = client.get(
            "/restaurants/mine/summary",
            headers=bearer(token_factory(actor)),
        )
        assert summary_res.status_code == 200
        summary_row = summary_res.json()[0]
        assert Decimal(str(summary_row["today_net_income"])) == order.restaurant_amount
        assert Decimal(str(summary_row["lifetime_net_income"])) == order.restaurant_amount

        list_res = client.get(
            f"/restaurants/{order.restaurant_id}/orders",
            headers=bearer(token_factory(actor)),
        )
        assert list_res.status_code == 200
        order_row = list_res.json()[0]
        assert Decimal(str(order_row["subtotal"])) == order.subtotal
        assert Decimal(str(order_row["commission_amount"])) == order.commission_amount
        assert Decimal(str(order_row["restaurant_amount"])) == order.restaurant_amount

        detail_res = client.get(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}",
            headers=bearer(token_factory(actor)),
        )
        assert detail_res.status_code == 200
        assert Decimal(str(detail_res.json()["commission_amount"])) == order.commission_amount

    # Staff receives null for all financial fields, while retaining operational order access.
    staff_summary_res = client.get(
        "/restaurants/mine/summary",
        headers=bearer(token_factory(staff)),
    )
    assert staff_summary_res.status_code == 200
    staff_summary = staff_summary_res.json()[0]
    assert staff_summary["today_net_income"] is None
    assert staff_summary["lifetime_net_income"] is None

    staff_list_res = client.get(
        f"/restaurants/{order.restaurant_id}/orders",
        headers=bearer(token_factory(staff)),
    )
    assert staff_list_res.status_code == 200
    staff_order = staff_list_res.json()[0]
    assert staff_order["subtotal"] is None
    assert staff_order["commission_amount"] is None
    assert staff_order["restaurant_amount"] is None
    assert Decimal(str(staff_order["total_amount"])) == order.total_amount

    staff_detail_res = client.get(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}",
        headers=bearer(token_factory(staff)),
    )
    assert staff_detail_res.status_code == 200
    assert staff_detail_res.json()["commission_amount"] is None
    assert staff_detail_res.json()["restaurant_amount"] is None

    staff_accept_res = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/accept",
        headers=bearer(token_factory(staff)),
    )
    assert staff_accept_res.status_code == 200
    accepted = staff_accept_res.json()
    assert accepted["order_status"] == OrderStatus.ACCEPTED.value
    assert accepted["subtotal"] is None
    assert accepted["commission_amount"] is None
    assert accepted["restaurant_amount"] is None
    assert Decimal(str(accepted["total_amount"])) == order.total_amount
