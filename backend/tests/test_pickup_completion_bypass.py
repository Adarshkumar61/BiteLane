"""Comprehensive unit and API tests for pickup OTP completion, bypass, audit, and notifications."""

import json
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Callable
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, select
from sqlalchemy.orm import Session, sessionmaker

from app.api import restaurant_orders as restaurant_orders_api
from app.core.config import Settings
from app.models import (
    NotificationChannel,
    NotificationDelivery,
    NotificationDeliveryStatus,
    NotificationEventType,
    NotificationOutbox,
    Order,
    OrderStatus,
    OrderStatusHistory,
    Payment,
    PaymentStatus,
    PickupBypassAuditLog,
    PickupVerification,
    PickupVerificationEvent,
    Profile,
    PushSubscription,
    Refund,
    RefundSource,
    RefundStatus,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
)
from app.services.notifications import (
    enqueue_order_completed_event,
    process_due_notifications,
)
from app.services.push_security import encrypt_push_field, hash_push_endpoint
from app.services.pickup_verification import (
    create_pickup_verification,
    decrypt_pickup_code,
)
from tests.test_auth import (
    add_member_to_order,
    add_profile,
    add_restaurant_member,
    bearer,
    client,
    create_refund_eligible_order,
    db_session,
    reset_rate_limiters,
    token_factory,
)


class _DummyBroadcaster:
    def __init__(self, *, status_code: int = 202, raise_timeout: bool = False) -> None:
        self.status_code = status_code
        self.raise_timeout = raise_timeout
        self.calls: list[dict[str, Any]] = []

    def broadcast(self, *, topic: str, event: str, payload: dict[str, Any]) -> int:
        self.calls.append({"topic": topic, "event": event, "payload": payload})
        if self.raise_timeout:
            raise httpx.TimeoutException("Realtime broadcast timeout")
        return self.status_code

    def close(self) -> None:
        return None


class _DummyPushSender:
    def __init__(self, *, status_code: int = 201) -> None:
        self.status_code = status_code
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
                "subscription_info": subscription_info,
                "data": json.loads(data),
                "content_encoding": content_encoding,
                "ttl": ttl,
            }
        )
        return self.status_code


def _seed_ready_order(
    db_session: Session,
    *,
    role: str = RestaurantMemberRole.STAFF.value,
    with_verification: bool = True,
    order_status: str = OrderStatus.READY_FOR_PICKUP.value,
    payment_status: str = PaymentStatus.SUCCESS.value,
    total_amount: Decimal = Decimal("100.00"),
) -> tuple[Order, UUID, str | None]:
    order, payment, _admin_id = create_refund_eligible_order(
        db_session,
        total_amount=total_amount,
    )
    member_id = add_member_to_order(db_session, order, role=role)
    order.order_status = order_status
    order.payment_status = payment_status
    if payment_status != PaymentStatus.SUCCESS.value:
        payment.status = payment_status

    plain_code: str | None = None
    if with_verification:
        settings = restaurant_orders_api.get_settings()
        verification = create_pickup_verification(
            db_session,
            order_id=order.id,
            settings=settings,
            now=datetime.now(timezone.utc),
        )
        db_session.flush()
        plain_code = decrypt_pickup_code(order.id, verification.code_ciphertext, settings)

    db_session.commit()
    db_session.get_bind().commit()
    return order, member_id, plain_code


def test_valid_otp_completion_enqueues_single_customer_notification(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, member_id, plain_code = _seed_ready_order(db_session)
    assert plain_code is not None

    resp = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(member_id)),
        json={"pickup_code": plain_code},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["order_status"] == OrderStatus.COMPLETED.value
    assert body["pickup_redeemed_at"] is not None
    assert body["pickup_bypassed_at"] is None

    outbox_rows = db_session.scalars(
        select(NotificationOutbox).where(
            NotificationOutbox.order_id == order.id,
            NotificationOutbox.event_type == NotificationEventType.ORDER_COMPLETED.value,
        )
    ).all()
    assert len(outbox_rows) == 1
    assert outbox_rows[0].topic == f"customer:{order.customer_id}"
    assert outbox_rows[0].dedup_key == f"order.completed:{order.id}"

    # Duplicate completion retry via OTP is rejected cleanly without new notifications.
    dup = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(member_id)),
        json={"pickup_code": plain_code},
    )
    assert dup.status_code == 409
    assert (
        len(
            db_session.scalars(
                select(NotificationOutbox).where(
                    NotificationOutbox.order_id == order.id,
                    NotificationOutbox.event_type == NotificationEventType.ORDER_COMPLETED.value,
                )
            ).all()
        )
        == 1
    )


def test_invalid_otp_is_rejected_without_completing_order_or_notifying(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, member_id, plain_code = _seed_ready_order(db_session)
    wrong_code = "0001" if plain_code != "0001" else "0002"

    resp = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(member_id)),
        json={"pickup_code": wrong_code},
    )
    assert resp.status_code == 400
    assert resp.json()["detail"] == "Invalid pickup code."

    db_session.expire_all()
    refreshed = db_session.get(Order, order.id)
    assert refreshed is not None
    assert refreshed.order_status == OrderStatus.READY_FOR_PICKUP.value
    assert (
        db_session.scalar(
            select(NotificationOutbox).where(
                NotificationOutbox.order_id == order.id,
                NotificationOutbox.event_type == NotificationEventType.ORDER_COMPLETED.value,
            )
        )
        is None
    )


@pytest.mark.parametrize(
    "role",
    [
        RestaurantMemberRole.OWNER.value,
        RestaurantMemberRole.MANAGER.value,
        RestaurantMemberRole.STAFF.value,
    ],
)
def test_authorized_roles_can_complete_without_otp_and_record_immutable_audit(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
    role: str,
) -> None:
    # Seed WITHOUT a PickupVerification row to prove bypass does not require or fabricate an OTP.
    order, member_id, _ = _seed_ready_order(
        db_session,
        role=role,
        with_verification=False,
    )

    caplog.set_level(logging.INFO, logger="bitelane.restaurant_orders")
    resp = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-without-otp",
        headers=bearer(token_factory(member_id)),
        json={"reason": "Customer phone died at pickup counter"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["order_status"] == OrderStatus.COMPLETED.value
    assert body["pickup_redeemed_at"] is None
    assert body["pickup_bypassed_at"] is not None

    # No fake OTP row was fabricated.
    assert (
        db_session.scalar(
            select(PickupVerification).where(PickupVerification.order_id == order.id)
        )
        is None
    )
    assert (
        db_session.scalar(
            select(PickupVerificationEvent).where(
                PickupVerificationEvent.order_id == order.id
            )
        )
        is None
    )

    # Immutable audit row populated with backend actor/role/timestamp.
    audit = db_session.scalar(
        select(PickupBypassAuditLog).where(PickupBypassAuditLog.order_id == order.id)
    )
    assert audit is not None
    assert audit.order_id == order.id
    assert audit.restaurant_id == order.restaurant_id
    assert audit.actor_id == member_id
    assert audit.actor_role == role
    assert audit.action_type == "OTP_BYPASS"
    assert audit.reason == "Customer phone died at pickup counter"
    assert audit.created_at is not None

    # ORM update and delete fail due to immutability listeners.
    with pytest.raises(ValueError, match="immutable"):
        audit.reason = "Modified"
        db_session.flush()
    db_session.rollback()

    reloaded_audit = db_session.scalar(
        select(PickupBypassAuditLog).where(PickupBypassAuditLog.order_id == order.id)
    )
    assert reloaded_audit is not None
    with pytest.raises(ValueError, match="immutable"):
        db_session.delete(reloaded_audit)
        db_session.flush()
    db_session.rollback()

    # OrderStatusHistory and customer notification created atomically.
    history = db_session.scalars(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)
    ).all()
    assert len(history) == 1
    assert history[0].old_status == OrderStatus.READY_FOR_PICKUP.value
    assert history[0].new_status == OrderStatus.COMPLETED.value
    assert history[0].changed_by == member_id

    outbox = db_session.scalar(
        select(NotificationOutbox).where(
            NotificationOutbox.order_id == order.id,
            NotificationOutbox.event_type == NotificationEventType.ORDER_COMPLETED.value,
        )
    )
    assert outbox is not None
    assert outbox.topic == f"customer:{order.customer_id}"
    assert "pickup_code" not in outbox.payload_json

    # Logs must never contain OTPs or bearer tokens.
    assert "Bearer" not in caplog.text


def test_pickup_bypass_rate_limit_blocks_repeated_attempts(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, member_id, _ = _seed_ready_order(db_session)
    url = (
        f"/restaurants/{order.restaurant_id}/orders/"
        f"{order.id}/complete-without-otp"
    )
    headers = bearer(token_factory(member_id))
    payload = {"reason": "Customer cannot access pickup OTP"}

    # The configured default permits five attempts in the rolling 60-second window.
    responses = [
        client.post(url, headers=headers, json=payload)
        for _ in range(6)
    ]
    assert responses[0].status_code == 200
    assert all(response.status_code == 409 for response in responses[1:5])
    assert responses[5].status_code == 429
    retry_after = responses[5].headers.get("Retry-After")
    assert retry_after is not None
    assert int(retry_after) >= 1


def test_pickup_bypass_rate_limit_settings_validation() -> None:
    from pydantic import ValidationError

    valid = Settings(
        _env_file=None,
        pickup_bypass_rate_limit_max=5,
        pickup_bypass_rate_limit_window_seconds=60,
    )
    assert valid.pickup_bypass_rate_limit_max == 5
    assert valid.pickup_bypass_rate_limit_window_seconds == 60

    with pytest.raises(ValidationError):
        Settings(_env_file=None, pickup_bypass_rate_limit_max=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, pickup_bypass_rate_limit_window_seconds=5)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"reason": ""},
        {"reason": "   \t\n  "},
        {
            "reason": "Customer phone dead",
            "actor_id": str(uuid4()),
            "created_at": "2020-01-01T00:00:00Z",
        },
    ],
)
def test_bypass_rejects_missing_blank_or_forged_fields(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    payload: dict[str, Any],
) -> None:
    order, member_id, _ = _seed_ready_order(db_session)

    resp = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-without-otp",
        headers=bearer(token_factory(member_id)),
        json=payload,
    )
    assert resp.status_code == 422

    db_session.expire_all()
    refreshed = db_session.get(Order, order.id)
    assert refreshed is not None
    assert refreshed.order_status == OrderStatus.READY_FOR_PICKUP.value
    assert (
        db_session.scalar(
            select(PickupBypassAuditLog).where(PickupBypassAuditLog.order_id == order.id)
        )
        is None
    )


def test_bypass_rejects_unauthenticated_non_member_disabled_unapproved_and_cross_restaurant(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, member_id, _ = _seed_ready_order(db_session)

    # Unauthenticated -> 401
    unauth = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-without-otp",
        json={"reason": "Phone dead"},
    )
    assert unauth.status_code == 401

    # Customer (non-member) -> 404
    cust_resp = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-without-otp",
        headers=bearer(token_factory(order.customer_id)),
        json={"reason": "Phone dead"},
    )
    assert cust_resp.status_code == 404

    # Member of Restaurant B calling Restaurant A's URL OR Restaurant A member targeting B's order -> rejected
    other_rest = Restaurant(
        name="Other Kitchen",
        slug=f"other-{uuid4().hex[:8]}",
        status=RestaurantStatus.APPROVED.value,
    )
    other_member_id = uuid4()
    db_session.add(other_rest)
    db_session.flush()
    db_session.add(Profile(id=other_member_id, role="customer"))
    db_session.flush()
    db_session.add(
        RestaurantMember(
            restaurant_id=other_rest.id,
            user_id=other_member_id,
            role=RestaurantMemberRole.OWNER.value,
        )
    )
    db_session.commit()
    db_session.get_bind().commit()

    cross_user = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-without-otp",
        headers=bearer(token_factory(other_member_id)),
        json={"reason": "Cross restaurant probe"},
    )
    assert cross_user.status_code == 404

    cross_route = client.post(
        f"/restaurants/{other_rest.id}/orders/{order.id}/complete-without-otp",
        headers=bearer(token_factory(other_member_id)),
        json={"reason": "Cross order probe"},
    )
    assert cross_route.status_code == 404

    # Suspended/unapproved restaurant -> 403
    restaurant = db_session.get(Restaurant, order.restaurant_id)
    assert restaurant is not None
    restaurant.status = RestaurantStatus.SUSPENDED.value
    db_session.commit()
    db_session.get_bind().commit()

    suspended_resp = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-without-otp",
        headers=bearer(token_factory(member_id)),
        json={"reason": "Suspended check"},
    )
    assert suspended_resp.status_code == 403

    restaurant.status = RestaurantStatus.APPROVED.value
    member_profile = db_session.get(Profile, member_id)
    assert member_profile is not None
    member_profile.disabled_at = datetime.now(timezone.utc)
    db_session.commit()
    db_session.get_bind().commit()

    disabled_resp = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-without-otp",
        headers=bearer(token_factory(member_id)),
        json={"reason": "Disabled member check"},
    )
    assert disabled_resp.status_code == 403


@pytest.mark.parametrize(
    ("order_status", "payment_status", "add_refund"),
    [
        (OrderStatus.CANCELLED.value, PaymentStatus.SUCCESS.value, False),
        (OrderStatus.REJECTED.value, PaymentStatus.SUCCESS.value, False),
        (OrderStatus.EXPIRED.value, PaymentStatus.SUCCESS.value, False),
        (OrderStatus.COMPLETED.value, PaymentStatus.SUCCESS.value, False),
        (OrderStatus.PREPARING.value, PaymentStatus.SUCCESS.value, False),
        (OrderStatus.PENDING_ACCEPTANCE.value, PaymentStatus.SUCCESS.value, False),
        (OrderStatus.READY_FOR_PICKUP.value, PaymentStatus.REFUNDED.value, False),
        (OrderStatus.READY_FOR_PICKUP.value, PaymentStatus.SUCCESS.value, True),
    ],
)
def test_bypass_rejects_ineligible_order_states_and_refunded_orders(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    order_status: str,
    payment_status: str,
    add_refund: bool,
) -> None:
    order, member_id, _ = _seed_ready_order(
        db_session,
        with_verification=False,
        order_status=order_status,
        payment_status=payment_status,
    )
    if add_refund:
        payment = db_session.scalar(select(Payment).where(Payment.order_id == order.id))
        assert payment is not None
        db_session.add(
            Refund(
                order_id=order.id,
                payment_id=payment.id,
                source=RefundSource.AUTO_CANCEL_TIMEOUT.value,
                amount=order.total_amount,
                currency="INR",
                reason="Refund initiated",
                status=RefundStatus.PENDING.value,
                provider_idempotency_key=f"refund-{uuid4().hex}",
            )
        )
        db_session.commit()
        db_session.get_bind().commit()

    resp = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-without-otp",
        headers=bearer(token_factory(member_id)),
        json={"reason": "Should fail"},
    )
    assert resp.status_code == 409
    assert (
        db_session.scalar(
            select(PickupBypassAuditLog).where(PickupBypassAuditLog.order_id == order.id)
        )
        is None
    )


def test_audit_insertion_failure_rolls_back_order_completion_transaction(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    from sqlalchemy.exc import OperationalError

    order, member_id, _ = _seed_ready_order(db_session, with_verification=False)

    def fail_audit_insert(_mapper, _connection, _target) -> None:
        raise OperationalError("INSERT", {}, Exception("simulated audit failure"))

    event.listen(PickupBypassAuditLog, "before_insert", fail_audit_insert)
    try:
        resp = client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-without-otp",
            headers=bearer(token_factory(member_id)),
            json={"reason": "Customer waiting at pickup desk"},
        )
    finally:
        event.remove(PickupBypassAuditLog, "before_insert", fail_audit_insert)

    assert resp.status_code == 503
    db_session.expire_all()
    reloaded = db_session.get(Order, order.id)
    assert reloaded is not None
    assert reloaded.order_status == OrderStatus.READY_FOR_PICKUP.value
    assert (
        db_session.scalars(
            select(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)
        ).all()
        == []
    )
    assert (
        db_session.scalar(
            select(PickupBypassAuditLog).where(PickupBypassAuditLog.order_id == order.id)
        )
        is None
    )
    assert (
        db_session.scalar(
            select(NotificationOutbox).where(
                NotificationOutbox.order_id == order.id,
                NotificationOutbox.event_type == NotificationEventType.ORDER_COMPLETED.value,
            )
        )
        is None
    )


def test_completion_notification_dispatch_resilient_and_deduplicated(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, member_id, _ = _seed_ready_order(db_session, with_verification=False)
    settings = Settings(
        _env_file=None,
        vapid_private_key="dummy-vapid-key",
        vapid_subject="mailto:alerts@bitelane.test",
        supabase_url="https://example.supabase.co",
        supabase_service_role_key="service-role",
        push_subscription_encryption_key="test-push-encryption-secret",
    )
    endpoint = "https://fcm.googleapis.com/fcm/send/example-token"
    sub = PushSubscription(
        user_id=order.customer_id,
        endpoint_hash=hash_push_endpoint(endpoint, settings),
        endpoint_ciphertext=encrypt_push_field(order.customer_id, "endpoint", endpoint, settings),
        p256dh_ciphertext=encrypt_push_field(order.customer_id, "p256dh", "B" * 87, settings),
        auth_ciphertext=encrypt_push_field(order.customer_id, "auth", "C" * 22, settings),
        content_encoding="aes128gcm",
        is_active=True,
    )
    db_session.add(sub)
    db_session.commit()
    db_session.get_bind().commit()

    resp = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-without-otp",
        headers=bearer(token_factory(member_id)),
        json={"reason": "Customer confirmed pickup verbally"},
    )
    assert resp.status_code == 200

    # Calling enqueue again on retry must deduplicate and create zero duplicate outbox/delivery rows.
    db_session.expire_all()
    completed_order = db_session.get(Order, order.id)
    assert completed_order is not None
    first_outbox = enqueue_order_completed_event(db_session, completed_order)
    second_outbox = enqueue_order_completed_event(db_session, completed_order)
    assert first_outbox is not None and second_outbox is not None
    assert first_outbox.id == second_outbox.id
    db_session.commit()

    outbox_rows = db_session.scalars(
        select(NotificationOutbox).where(
            NotificationOutbox.order_id == order.id,
            NotificationOutbox.event_type == NotificationEventType.ORDER_COMPLETED.value,
        )
    ).all()
    assert len(outbox_rows) == 1

    # Simulate Realtime failure while push succeeds -> worker schedules retry, order stays completed.
    session_factory = sessionmaker(bind=db_session.get_bind(), autoflush=False, expire_on_commit=False)
    failing_broadcaster = _DummyBroadcaster(raise_timeout=True)
    push_sender = _DummyPushSender()
    summary = process_due_notifications(
        session_factory,
        settings,
        realtime_broadcaster_factory=lambda: failing_broadcaster,
        webpush_sender_factory=lambda: push_sender,
        now=datetime.now(timezone.utc),
    )
    assert summary.retried_count == 1
    assert summary.sent_count == 1
    assert failing_broadcaster.calls[0]["event"] == "order.completed"
    assert failing_broadcaster.calls[0]["topic"] == f"customer:{order.customer_id}"
    assert "pickup_code" not in failing_broadcaster.calls[0]["payload"]
    assert push_sender.calls[0]["data"]["event_type"] == "order.completed"
    assert push_sender.calls[0]["data"]["url"] == f"/orders/{order.id}"

    db_session.expire_all()
    still_completed = db_session.get(Order, order.id)
    assert still_completed is not None
    assert still_completed.order_status == OrderStatus.COMPLETED.value


@pytest.mark.parametrize("amount", [Decimal("0.00"), Decimal("49.00")])
@pytest.mark.parametrize(
    "role",
    [
        RestaurantMemberRole.STAFF.value,
        RestaurantMemberRole.MANAGER.value,
        RestaurantMemberRole.OWNER.value,
    ],
)
def test_low_value_orders_do_not_require_otp_and_complete_directly(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    amount: Decimal,
    role: str,
) -> None:
    order, member_id, _ = _seed_ready_order(
        db_session,
        role=role,
        with_verification=False,
        order_status=OrderStatus.PREPARING.value,
        total_amount=amount,
    )

    ready = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
        headers=bearer(token_factory(member_id)),
    )
    assert ready.status_code == 200
    assert ready.json()["order_status"] == OrderStatus.READY_FOR_PICKUP.value
    assert ready.json()["pickup_otp_required"] is False
    assert db_session.scalar(
        select(PickupVerification).where(PickupVerification.order_id == order.id)
    ) is None

    customer_code = client.get(
        f"/orders/{order.id}/pickup-code",
        headers=bearer(token_factory(order.customer_id)),
    )
    assert customer_code.status_code == 200
    assert customer_code.json()["pickup_otp_required"] is False
    assert customer_code.json()["pickup_code"] is None

    # OTP verification and bypass endpoints are rejected for <= ₹49 orders.
    verify_attempt = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(member_id)),
        json={"pickup_code": "1234"},
    )
    assert verify_attempt.status_code == 409

    bypass_attempt = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-without-otp",
        headers=bearer(token_factory(member_id)),
        json={"reason": "Should not require bypass"},
    )
    assert bypass_attempt.status_code == 409

    # Rejects arbitrary OTP fields even on low-value direct completion.
    rejected_extra = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-pickup",
        headers=bearer(token_factory(member_id)),
        json={"pickup_code": "1234"},
    )
    assert rejected_extra.status_code == 422

    complete = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-pickup",
        headers=bearer(token_factory(member_id)),
    )
    assert complete.status_code == 200
    body = complete.json()
    assert body["order_status"] == OrderStatus.COMPLETED.value
    assert body["pickup_otp_required"] is False
    assert body["pickup_redeemed_at"] is None
    assert body["pickup_bypassed_at"] is None

    assert db_session.scalars(
        select(PickupBypassAuditLog).where(PickupBypassAuditLog.order_id == order.id)
    ).all() == []
    outbox_rows = db_session.scalars(
        select(NotificationOutbox).where(
            NotificationOutbox.order_id == order.id,
            NotificationOutbox.event_type == NotificationEventType.ORDER_COMPLETED.value,
        )
    ).all()
    assert len(outbox_rows) == 1

    # Repeated completion must fail with 409.
    repeat = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-pickup",
        headers=bearer(token_factory(member_id)),
    )
    assert repeat.status_code == 409


@pytest.mark.parametrize("amount", [Decimal("50.00"), Decimal("250.00")])
def test_orders_above_threshold_require_otp_or_audited_bypass(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    amount: Decimal,
) -> None:
    order, member_id, _ = _seed_ready_order(
        db_session,
        role=RestaurantMemberRole.STAFF.value,
        with_verification=False,
        order_status=OrderStatus.PREPARING.value,
        total_amount=amount,
    )

    ready = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
        headers=bearer(token_factory(member_id)),
    )
    assert ready.status_code == 200
    assert ready.json()["pickup_otp_required"] is True

    verification = db_session.scalar(
        select(PickupVerification).where(PickupVerification.order_id == order.id)
    )
    assert verification is not None
    settings = restaurant_orders_api.get_settings()
    valid_code = decrypt_pickup_code(order.id, verification.code_ciphertext, settings)

    customer_code = client.get(
        f"/orders/{order.id}/pickup-code",
        headers=bearer(token_factory(order.customer_id)),
    )
    assert customer_code.status_code == 200
    assert customer_code.json()["pickup_otp_required"] is True
    assert customer_code.json()["pickup_code"] == valid_code

    # Direct non-OTP completion must be rejected for orders > ₹49.
    direct = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-pickup",
        headers=bearer(token_factory(member_id)),
    )
    assert direct.status_code == 409

    # Missing OTP is rejected with 422.
    missing_otp = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(member_id)),
        json={},
    )
    assert missing_otp.status_code == 422

    # Invalid OTP is rejected with 400.
    wrong_code = "0000" if valid_code != "0000" else "9999"
    invalid_otp = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(member_id)),
        json={"pickup_code": wrong_code},
    )
    assert invalid_otp.status_code == 400

    # Valid OTP completes the order.
    verified = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(member_id)),
        json={"pickup_code": valid_code},
    )
    assert verified.status_code == 200
    assert verified.json()["order_status"] == OrderStatus.COMPLETED.value
    assert verified.json()["pickup_redeemed_at"] is not None


def test_low_value_direct_completion_enforces_auth_isolation_and_eligibility(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, member_id, _ = _seed_ready_order(
        db_session,
        role=RestaurantMemberRole.STAFF.value,
        with_verification=False,
        total_amount=Decimal("49.00"),
    )

    assert (
        client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-pickup",
        ).status_code
        == 401
    )

    assert (
        client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-pickup",
            headers=bearer(token_factory(order.customer_id)),
        ).status_code
        == 404
    )

    # Suspended/unapproved restaurant returns 403 for its own staff member.
    restaurant = db_session.get(Restaurant, order.restaurant_id)
    assert restaurant is not None
    restaurant.status = RestaurantStatus.SUSPENDED.value
    db_session.commit()
    assert (
        client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-pickup",
            headers=bearer(token_factory(member_id)),
        ).status_code
        == 403
    )
    restaurant.status = RestaurantStatus.APPROVED.value
    db_session.commit()

    other_owner_id = uuid4()
    add_profile(db_session, other_owner_id, role="customer")
    add_restaurant_member(
        db_session,
        other_owner_id,
        role=RestaurantMemberRole.OWNER.value,
    )
    assert (
        client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-pickup",
            headers=bearer(token_factory(other_owner_id)),
        ).status_code
        == 404
    )

    for bad_status in (
        OrderStatus.PENDING_ACCEPTANCE.value,
        OrderStatus.ACCEPTED.value,
        OrderStatus.PREPARING.value,
        OrderStatus.CANCELLED.value,
        OrderStatus.REJECTED.value,
        OrderStatus.COMPLETED.value,
    ):
        order.order_status = bad_status
        db_session.commit()
        res = client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-pickup",
            headers=bearer(token_factory(member_id)),
        )
        assert res.status_code == 409

    order.order_status = OrderStatus.READY_FOR_PICKUP.value
    for bad_payment in (PaymentStatus.PENDING.value, PaymentStatus.FAILED.value):
        order.payment_status = bad_payment
        db_session.commit()
        res = client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-pickup",
            headers=bearer(token_factory(member_id)),
        )
        assert res.status_code == 409

    order.payment_status = PaymentStatus.SUCCESS.value
    db_session.add(
        Refund(
            order_id=order.id,
            payment_id=db_session.scalar(select(Payment.id).where(Payment.order_id == order.id)),
            source=RefundSource.ADMIN_MANUAL.value,
            status=RefundStatus.PROCESSED.value,
            amount=order.total_amount,
            reason="Refunded order",
            initiated_by=member_id,
            provider_idempotency_key=f"refund-{uuid4().hex}",
        )
    )
    db_session.commit()
    assert (
        client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete-pickup",
            headers=bearer(token_factory(member_id)),
        ).status_code
        == 409
    )
