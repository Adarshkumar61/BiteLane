import json
import logging
import random
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from threading import Event
from typing import Any, Protocol
from uuid import UUID, uuid4

import httpx
from fastapi import BackgroundTasks
from pywebpush import WebPushException, webpush
from sqlalchemy import delete, exists, or_, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import (
    DEFAULT_PUSH_ALLOWED_HOST_PATTERN_LIST,
    Settings,
    parse_vapid_private_key,
)
from app.models import (
    NotificationChannel,
    NotificationDelivery,
    NotificationDeliveryStatus,
    NotificationEventType,
    NotificationOutbox,
    Order,
    OrderStatus,
    PaymentStatus,
    PickupVerification,
    Profile,
    PushSubscription,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
)
from app.services.db_concurrency import run_with_concurrency_retry
from app.services.order_deadlines import as_utc
from app.services.pickup_verification import (
    PickupCodeCryptoError,
    decrypt_pickup_code,
    order_requires_pickup_otp,
)
from app.services.push_security import (
    PushCryptoError,
    PushEndpointValidationError,
    SafePushRequestsSession,
    decrypt_push_field,
    validate_push_endpoint_url,
)

logger = logging.getLogger("bitelane.notifications")


class RealtimeBroadcaster(Protocol):
    def broadcast(
        self,
        *,
        topic: str,
        event: str,
        payload: dict[str, Any],
    ) -> int: ...

    def close(self) -> None: ...


class WebPushSender(Protocol):
    def send(
        self,
        *,
        subscription_info: dict[str, Any],
        data: str,
        content_encoding: str,
        ttl: int,
    ) -> int: ...


@dataclass(frozen=True)
class ClaimedNotificationJob:
    delivery_id: UUID
    outbox_id: UUID
    channel: str
    event_type: str
    topic: str
    order_id: UUID
    restaurant_id: UUID
    customer_id: UUID
    payload: dict[str, Any]
    lease_token: UUID
    push_subscription_id: UUID | None = None
    endpoint: str | None = None
    p256dh: str | None = None
    auth: str | None = None
    content_encoding: str | None = None
    pickup_code: str | None = None


@dataclass(frozen=True)
class NotificationBatchSummary:
    scanned_count: int
    sent_count: int
    retried_count: int
    dead_letter_count: int
    obsolete_count: int
    realtime_skipped: bool
    push_skipped: bool


@dataclass(frozen=True)
class _DispatchOutcome:
    success: bool
    http_status: int | None
    error_code: str | None
    retryable: bool
    deactivate_subscription: bool = False
    retry_after_seconds: int | None = None


class HttpSupabaseRealtimeBroadcaster:
    """Broadcasts private Realtime messages via Supabase Realtime HTTP API."""

    def __init__(
        self,
        *,
        supabase_url: str,
        service_role_key: str,
        timeout_seconds: float = 5.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        base_url = supabase_url.rstrip("/")
        self._endpoint = f"{base_url}/realtime/v1/api/broadcast"
        self._headers = {
            "apikey": service_role_key,
            "Authorization": f"Bearer {service_role_key}",
            "Content-Type": "application/json",
        }
        self._client = httpx.Client(
            timeout=timeout_seconds,
            follow_redirects=False,
            trust_env=False,
            transport=transport,
        )

    def broadcast(
        self,
        *,
        topic: str,
        event: str,
        payload: dict[str, Any],
    ) -> int:
        response = self._client.post(
            self._endpoint,
            headers=self._headers,
            json={
                "messages": [
                    {
                        "topic": topic,
                        "event": event,
                        "private": True,
                        "payload": payload,
                    }
                ]
            },
        )
        return response.status_code

    def close(self) -> None:
        self._client.close()


class PyWebPushSender:
    """Dispatches VAPID-signed Web Push notifications with DNS-pinned SSRF protection."""

    def __init__(
        self,
        *,
        vapid_private_key: str,
        vapid_subject: str,
        timeout_seconds: float = 10.0,
        resolve_dns: bool = True,
        allowed_host_patterns: tuple[str, ...] = DEFAULT_PUSH_ALLOWED_HOST_PATTERN_LIST,
    ) -> None:
        self._vapid_private_key = vapid_private_key
        self._vapid_subject = vapid_subject
        self._timeout_seconds = timeout_seconds
        self._resolve_dns = resolve_dns
        self._allowed_host_patterns = allowed_host_patterns

    def send(
        self,
        *,
        subscription_info: dict[str, Any],
        data: str,
        content_encoding: str,
        ttl: int,
    ) -> int:
        session = SafePushRequestsSession(
            timeout_seconds=self._timeout_seconds,
            resolve_dns=self._resolve_dns,
            allowed_host_patterns=self._allowed_host_patterns,
        )
        try:
            vapid_key_arg: Any = (
                parse_vapid_private_key(self._vapid_private_key)
                if "BEGIN" in self._vapid_private_key
                else self._vapid_private_key
            )
            response = webpush(
                subscription_info=subscription_info,
                data=data,
                vapid_private_key=vapid_key_arg,
                vapid_claims={"sub": self._vapid_subject},
                content_encoding=content_encoding,
                ttl=ttl,
                timeout=self._timeout_seconds,
                requests_session=session,
            )
        finally:
            session.close()

        return int(getattr(response, "status_code", 201) or 201)


def compute_notification_retry_delay_seconds(
    attempt_count: int,
    settings: Settings,
    *,
    retry_after_seconds: int | None = None,
) -> float:
    exponent = max(0, attempt_count - 1)
    raw = min(
        float(settings.notification_retry_max_delay_seconds),
        float(settings.notification_retry_base_delay_seconds) * (2**exponent),
    )
    if retry_after_seconds is not None and retry_after_seconds > 0:
        raw = max(
            raw,
            min(float(settings.notification_retry_max_delay_seconds), float(retry_after_seconds)),
        )
    jitter = random.uniform(0.0, min(1.0, raw * 0.25))
    return min(float(settings.notification_retry_max_delay_seconds), raw + jitter)


def _build_order_paid_payload(order: Order, event_id: UUID) -> dict[str, Any]:
    return {
        "event_id": str(event_id),
        "event_type": NotificationEventType.ORDER_PAID.value,
        "order_id": str(order.id),
        "order_number": order.order_number,
        "restaurant_id": str(order.restaurant_id),
        "order_status": OrderStatus.PENDING_ACCEPTANCE.value,
        "paid_at": as_utc(order.paid_at).isoformat() if order.paid_at is not None else None,
        "created_at": as_utc(order.created_at).isoformat() if order.created_at is not None else None,
    }


def _build_order_accepted_payload(order: Order, event_id: UUID) -> dict[str, Any]:
    return {
        "event_id": str(event_id),
        "event_type": NotificationEventType.ORDER_ACCEPTED.value,
        "order_id": str(order.id),
        "order_number": order.order_number,
        "restaurant_id": str(order.restaurant_id),
        "order_status": order.order_status,
    }


def _build_order_ready_payload(order: Order, event_id: UUID) -> dict[str, Any]:
    return {
        "event_id": str(event_id),
        "event_type": NotificationEventType.ORDER_READY_FOR_PICKUP.value,
        "order_id": str(order.id),
        "order_number": order.order_number,
        "restaurant_id": str(order.restaurant_id),
        "order_status": OrderStatus.READY_FOR_PICKUP.value,
        "pickup_otp_required": order_requires_pickup_otp(order.total_amount),
    }


def _build_order_completed_payload(order: Order, event_id: UUID) -> dict[str, Any]:
    return {
        "event_id": str(event_id),
        "event_type": NotificationEventType.ORDER_COMPLETED.value,
        "order_id": str(order.id),
        "order_number": order.order_number,
        "restaurant_id": str(order.restaurant_id),
        "order_status": OrderStatus.COMPLETED.value,
    }


def _build_order_rejected_payload(order: Order, event_id: UUID) -> dict[str, Any]:
    return {
        "event_id": str(event_id),
        "event_type": NotificationEventType.ORDER_REJECTED.value,
        "order_id": str(order.id),
        "order_number": order.order_number,
        "restaurant_id": str(order.restaurant_id),
        "order_status": OrderStatus.REJECTED.value,
    }


def _build_order_cancelled_payload(order: Order, event_id: UUID) -> dict[str, Any]:
    return {
        "event_id": str(event_id),
        "event_type": NotificationEventType.ORDER_CANCELLED.value,
        "order_id": str(order.id),
        "order_number": order.order_number,
        "restaurant_id": str(order.restaurant_id),
        "order_status": OrderStatus.CANCELLED.value,
    }


def _build_push_notification_body(job: ClaimedNotificationJob) -> tuple[str, int]:
    order_number = str(job.payload.get("order_number") or "Order")
    if job.event_type == NotificationEventType.ORDER_PAID.value:
        body = {
            "event_id": str(job.outbox_id),
            "event_type": job.event_type,
            "order_id": str(job.order_id),
            "order_number": order_number,
            "title": f"New paid order {order_number}",
            "body": "Open BiteLane restaurant orders to accept within the time window.",
            "url": f"/restaurants/{job.restaurant_id}/orders",
            "tag": f"order-paid-{job.order_id}",
        }
        return json.dumps(body, separators=(",", ":")), 300

    if job.event_type in {
        NotificationEventType.ORDER_ACCEPTED.value,
        NotificationEventType.ORDER_PREPARING.value,
    }:
        body = {
            "event_id": str(job.outbox_id),
            "event_type": job.event_type,
            "order_id": str(job.order_id),
            "order_number": order_number,
            "title": f"Order {order_number} is preparing",
            "body": "The kitchen accepted your order and started preparing it.",
            "url": f"/orders/{job.order_id}",
            "tag": f"order-preparing-{job.order_id}",
        }
        return json.dumps(body, separators=(",", ":")), 1800

    if job.event_type == NotificationEventType.ORDER_COMPLETED.value:
        body = {
            "event_id": str(job.outbox_id),
            "event_type": job.event_type,
            "order_id": str(job.order_id),
            "order_number": order_number,
            "title": f"Order {order_number} completed",
            "body": "Your pickup order is now marked completed. Thank you for ordering with BiteLane.",
            "url": f"/orders/{job.order_id}",
            "tag": f"order-completed-{job.order_id}",
        }
        return json.dumps(body, separators=(",", ":")), 3600

    if job.event_type in {
        NotificationEventType.ORDER_REJECTED.value,
        NotificationEventType.ORDER_CANCELLED.value,
    }:
        body = {
            "event_id": str(job.outbox_id),
            "event_type": job.event_type,
            "order_id": str(job.order_id),
            "order_number": order_number,
            "title": f"Order {order_number} {job.event_type.split('.')[1]}",
            "body": "Your payment refund has been initiated automatically.",
            "url": f"/orders/{job.order_id}",
            "tag": f"order-cancelled-{job.order_id}",
        }
        return json.dumps(body, separators=(",", ":")), 3600

    otp_required = job.payload.get("pickup_otp_required")
    if job.pickup_code:
        ready_body_text = (
            f"Pickup code: {job.pickup_code} · Show this 4-digit code at pickup."
        )
    elif otp_required is False:
        ready_body_text = "Your order is ready for pickup. No OTP required."
    else:
        ready_body_text = "Open BiteLane to view your four-digit pickup code."
    body = {
        "event_id": str(job.outbox_id),
        "event_type": job.event_type,
        "order_id": str(job.order_id),
        "order_number": order_number,
        "title": f"Order {order_number} ready for pickup",
        "body": ready_body_text,
        "url": f"/orders/{job.order_id}",
        "tag": f"order-ready-{job.order_id}",
    }
    return json.dumps(body, separators=(",", ":")), 3600


def _enqueue_event_with_deliveries(
    db: Session,
    *,
    event_type: NotificationEventType,
    dedup_key: str,
    order: Order,
    topic: str,
    payload_builder: Callable[[Order, UUID], dict[str, Any]],
    push_subscription_ids: list[UUID],
    now: datetime,
) -> NotificationOutbox | None:
    current_time = as_utc(now)
    event_id = uuid4()
    payload = payload_builder(order, event_id)

    # Flush caller-owned changes (e.g., CommissionLedger, Order status) first so any
    # outer race IntegrityError propagates to the caller instead of getting caught below.
    db.flush()

    try:
        with db.begin_nested():
            outbox = NotificationOutbox(
                id=event_id,
                event_type=event_type.value,
                dedup_key=dedup_key,
                order_id=order.id,
                restaurant_id=order.restaurant_id,
                customer_id=order.customer_id,
                topic=topic,
                payload_json=json.dumps(payload, separators=(",", ":"), sort_keys=True),
            )
            db.add(outbox)
            db.flush()

            db.add(
                NotificationDelivery(
                    outbox_id=outbox.id,
                    channel=NotificationChannel.REALTIME.value,
                    push_subscription_id=None,
                    target_key=f"topic:{topic}",
                    status=NotificationDeliveryStatus.PENDING.value,
                    next_attempt_at=current_time,
                )
            )
            for sub_id in sorted(set(push_subscription_ids)):
                db.add(
                    NotificationDelivery(
                        outbox_id=outbox.id,
                        channel=NotificationChannel.PUSH.value,
                        push_subscription_id=sub_id,
                        target_key=f"push:{sub_id}",
                        status=NotificationDeliveryStatus.PENDING.value,
                        next_attempt_at=current_time,
                    )
                )
            db.flush()
        return outbox
    except IntegrityError:
        return db.scalar(
            select(NotificationOutbox).where(NotificationOutbox.dedup_key == dedup_key)
        )


def enqueue_order_paid_event(
    db: Session,
    order: Order,
    *,
    now: datetime | None = None,
) -> NotificationOutbox | None:
    """Atomically record `order.paid` outbox event and initial channel deliveries."""
    if (
        order.order_status != OrderStatus.PENDING_ACCEPTANCE.value
        or order.payment_status != PaymentStatus.SUCCESS.value
    ):
        return None

    dedup_key = f"{NotificationEventType.ORDER_PAID.value}:{order.id}"
    existing = db.scalar(
        select(NotificationOutbox).where(NotificationOutbox.dedup_key == dedup_key)
    )
    if existing is not None:
        return existing

    push_sub_ids = list(
        db.scalars(
            select(PushSubscription.id)
            .join(
                Profile,
                Profile.id == PushSubscription.user_id,
            )
            .join(
                RestaurantMember,
                RestaurantMember.user_id == PushSubscription.user_id,
            )
            .join(
                Restaurant,
                Restaurant.id == RestaurantMember.restaurant_id,
            )
            .where(
                RestaurantMember.restaurant_id == order.restaurant_id,
                RestaurantMember.role.in_(
                    (
                        RestaurantMemberRole.OWNER.value,
                        RestaurantMemberRole.MANAGER.value,
                        RestaurantMemberRole.STAFF.value,
                    )
                ),
                Restaurant.status == RestaurantStatus.APPROVED.value,
                Profile.disabled_at.is_(None),
                PushSubscription.is_active.is_(True),
            )
            .order_by(PushSubscription.id)
        ).all()
    )
    return _enqueue_event_with_deliveries(
        db,
        event_type=NotificationEventType.ORDER_PAID,
        dedup_key=dedup_key,
        order=order,
        topic=f"restaurant:{order.restaurant_id}",
        payload_builder=_build_order_paid_payload,
        push_subscription_ids=push_sub_ids,
        now=now or order.paid_at or datetime.now(timezone.utc),
    )


def enqueue_order_ready_event(
    db: Session,
    order: Order,
    *,
    now: datetime | None = None,
) -> NotificationOutbox | None:
    """Atomically record `order.ready_for_pickup` outbox event and deliveries."""
    if order.order_status != OrderStatus.READY_FOR_PICKUP.value:
        return None

    dedup_key = f"{NotificationEventType.ORDER_READY_FOR_PICKUP.value}:{order.id}"
    existing = db.scalar(
        select(NotificationOutbox).where(NotificationOutbox.dedup_key == dedup_key)
    )
    if existing is not None:
        return existing

    push_sub_ids = list(
        db.scalars(
            select(PushSubscription.id)
            .join(
                Profile,
                Profile.id == PushSubscription.user_id,
            )
            .where(
                PushSubscription.user_id == order.customer_id,
                Profile.disabled_at.is_(None),
                PushSubscription.is_active.is_(True),
            )
            .order_by(PushSubscription.id)
        ).all()
    )
    return _enqueue_event_with_deliveries(
        db,
        event_type=NotificationEventType.ORDER_READY_FOR_PICKUP,
        dedup_key=dedup_key,
        order=order,
        topic=f"customer:{order.customer_id}",
        payload_builder=_build_order_ready_payload,
        push_subscription_ids=push_sub_ids,
        now=now or datetime.now(timezone.utc),
    )


def _active_customer_push_subscription_ids(db: Session, customer_id: UUID) -> list[UUID]:
    return list(
        db.scalars(
            select(PushSubscription.id)
            .join(
                Profile,
                Profile.id == PushSubscription.user_id,
            )
            .where(
                PushSubscription.user_id == customer_id,
                Profile.disabled_at.is_(None),
                PushSubscription.is_active.is_(True),
            )
            .order_by(PushSubscription.id)
        ).all()
    )


def enqueue_order_accepted_event(
    db: Session,
    order: Order,
    *,
    now: datetime | None = None,
) -> NotificationOutbox | None:
    """Atomically record `order.accepted` outbox event and deliveries."""
    if order.order_status not in {
        OrderStatus.ACCEPTED.value,
        OrderStatus.PREPARING.value,
    }:
        return None

    dedup_key = f"{NotificationEventType.ORDER_ACCEPTED.value}:{order.id}"
    existing = db.scalar(
        select(NotificationOutbox).where(NotificationOutbox.dedup_key == dedup_key)
    )
    if existing is not None:
        return existing

    push_sub_ids = _active_customer_push_subscription_ids(db, order.customer_id)
    return _enqueue_event_with_deliveries(
        db,
        event_type=NotificationEventType.ORDER_ACCEPTED,
        dedup_key=dedup_key,
        order=order,
        topic=f"customer:{order.customer_id}",
        payload_builder=_build_order_accepted_payload,
        push_subscription_ids=push_sub_ids,
        now=now or datetime.now(timezone.utc),
    )


def enqueue_order_completed_event(
    db: Session,
    order: Order,
    *,
    now: datetime | None = None,
) -> NotificationOutbox | None:
    """Atomically record `order.completed` outbox event and deliveries."""
    if order.order_status != OrderStatus.COMPLETED.value:
        return None

    dedup_key = f"{NotificationEventType.ORDER_COMPLETED.value}:{order.id}"
    existing = db.scalar(
        select(NotificationOutbox).where(NotificationOutbox.dedup_key == dedup_key)
    )
    if existing is not None:
        return existing

    push_sub_ids = _active_customer_push_subscription_ids(db, order.customer_id)
    return _enqueue_event_with_deliveries(
        db,
        event_type=NotificationEventType.ORDER_COMPLETED,
        dedup_key=dedup_key,
        order=order,
        topic=f"customer:{order.customer_id}",
        payload_builder=_build_order_completed_payload,
        push_subscription_ids=push_sub_ids,
        now=now or datetime.now(timezone.utc),
    )


def enqueue_order_rejected_event(
    db: Session,
    order: Order,
    *,
    now: datetime | None = None,
) -> NotificationOutbox | None:
    """Atomically record `order.rejected` outbox event and deliveries."""
    if order.order_status != OrderStatus.REJECTED.value:
        return None

    dedup_key = f"{NotificationEventType.ORDER_REJECTED.value}:{order.id}"
    existing = db.scalar(
        select(NotificationOutbox).where(NotificationOutbox.dedup_key == dedup_key)
    )
    if existing is not None:
        return existing

    push_sub_ids = _active_customer_push_subscription_ids(db, order.customer_id)
    return _enqueue_event_with_deliveries(
        db,
        event_type=NotificationEventType.ORDER_REJECTED,
        dedup_key=dedup_key,
        order=order,
        topic=f"customer:{order.customer_id}",
        payload_builder=_build_order_rejected_payload,
        push_subscription_ids=push_sub_ids,
        now=now or datetime.now(timezone.utc),
    )


def enqueue_order_cancelled_event(
    db: Session,
    order: Order,
    *,
    now: datetime | None = None,
) -> NotificationOutbox | None:
    """Atomically record `order.cancelled` outbox event and deliveries."""
    if order.order_status != OrderStatus.CANCELLED.value:
        return None

    dedup_key = f"{NotificationEventType.ORDER_CANCELLED.value}:{order.id}"
    existing = db.scalar(
        select(NotificationOutbox).where(NotificationOutbox.dedup_key == dedup_key)
    )
    if existing is not None:
        return existing

    push_sub_ids = _active_customer_push_subscription_ids(db, order.customer_id)
    return _enqueue_event_with_deliveries(
        db,
        event_type=NotificationEventType.ORDER_CANCELLED,
        dedup_key=dedup_key,
        order=order,
        topic=f"customer:{order.customer_id}",
        payload_builder=_build_order_cancelled_payload,
        push_subscription_ids=push_sub_ids,
        now=now or datetime.now(timezone.utc),
    )


def _check_delivery_relevance(
    db: Session,
    outbox: NotificationOutbox,
    delivery: NotificationDelivery,
    order: Order | None,
    sub: PushSubscription | None,
) -> str | None:
    if order is None:
        return "order_missing"

    if outbox.event_type == NotificationEventType.ORDER_PAID.value:
        if (
            order.order_status != OrderStatus.PENDING_ACCEPTANCE.value
            or order.payment_status != PaymentStatus.SUCCESS.value
        ):
            return "order_no_longer_pending"
    elif outbox.event_type in {
        NotificationEventType.ORDER_ACCEPTED.value,
        NotificationEventType.ORDER_PREPARING.value,
    }:
        if order.order_status not in {
            OrderStatus.ACCEPTED.value,
            OrderStatus.PREPARING.value,
        }:
            return "order_no_longer_preparing"
    elif outbox.event_type == NotificationEventType.ORDER_READY_FOR_PICKUP.value:
        if order.order_status != OrderStatus.READY_FOR_PICKUP.value:
            return "order_no_longer_ready"
    elif outbox.event_type == NotificationEventType.ORDER_COMPLETED.value:
        if order.order_status != OrderStatus.COMPLETED.value:
            return "order_no_longer_completed"
    elif outbox.event_type == NotificationEventType.ORDER_REJECTED.value:
        if order.order_status != OrderStatus.REJECTED.value:
            return "order_no_longer_rejected"
    elif outbox.event_type == NotificationEventType.ORDER_CANCELLED.value:
        if order.order_status != OrderStatus.CANCELLED.value:
            return "order_no_longer_cancelled"

    if delivery.channel == NotificationChannel.PUSH.value:
        if sub is None or not sub.is_active:
            return "subscription_inactive"
        is_disabled_user = db.scalar(
            select(Profile.id).where(
                Profile.id == sub.user_id,
                Profile.disabled_at.is_not(None),
            )
        )
        if is_disabled_user is not None:
            return "user_disabled"
        if outbox.event_type == NotificationEventType.ORDER_PAID.value:
            membership_id = db.scalar(
                select(RestaurantMember.id)
                .join(
                    Restaurant,
                    Restaurant.id == RestaurantMember.restaurant_id,
                )
                .where(
                    RestaurantMember.restaurant_id == outbox.restaurant_id,
                    RestaurantMember.user_id == sub.user_id,
                    RestaurantMember.role.in_(
                        (
                            RestaurantMemberRole.OWNER.value,
                            RestaurantMemberRole.MANAGER.value,
                            RestaurantMemberRole.STAFF.value,
                        )
                    ),
                    Restaurant.status == RestaurantStatus.APPROVED.value,
                )
            )
            if membership_id is None:
                return "membership_revoked"
        elif outbox.event_type in {
            NotificationEventType.ORDER_ACCEPTED.value,
            NotificationEventType.ORDER_PREPARING.value,
            NotificationEventType.ORDER_READY_FOR_PICKUP.value,
            NotificationEventType.ORDER_COMPLETED.value,
            NotificationEventType.ORDER_REJECTED.value,
            NotificationEventType.ORDER_CANCELLED.value,
        }:
            if sub.user_id != outbox.customer_id:
                return "recipient_mismatch"

    return None


def _clear_delivery_lease(delivery: NotificationDelivery) -> None:
    delivery.lease_token = None
    delivery.lease_expires_at = None


def claim_due_notification_delivery(
    db: Session,
    delivery_id: UUID,
    settings: Settings,
    *,
    now: datetime,
    realtime_configured: bool,
    push_configured: bool,
) -> tuple[ClaimedNotificationJob | None, str]:
    """Claim one due notification delivery with SKIP LOCKED and release locks before HTTP."""
    current_time = as_utc(now)

    def _attempt() -> tuple[ClaimedNotificationJob | None, str]:
        delivery = db.scalar(
            select(NotificationDelivery)
            .execution_options(populate_existing=True)
            .where(NotificationDelivery.id == delivery_id)
            .with_for_update(skip_locked=True)
        )
        if delivery is None:
            return None, "skipped"
        if delivery.status != NotificationDeliveryStatus.PENDING.value:
            return None, "skipped"
        if (
            delivery.next_attempt_at is not None
            and as_utc(delivery.next_attempt_at) > current_time
        ):
            return None, "skipped"
        if (
            delivery.lease_token is not None
            and delivery.lease_expires_at is not None
            and as_utc(delivery.lease_expires_at) > current_time
        ):
            return None, "skipped"

        outbox = db.get(NotificationOutbox, delivery.outbox_id)
        if outbox is None:
            delivery.status = NotificationDeliveryStatus.OBSOLETE.value
            delivery.last_error_code = "outbox_missing"
            _clear_delivery_lease(delivery)
            delivery.next_attempt_at = None
            db.commit()
            return None, "obsolete"

        order = db.scalar(
            select(Order)
            .execution_options(populate_existing=True)
            .where(Order.id == outbox.order_id)
        )
        sub = (
            db.scalar(
                select(PushSubscription)
                .execution_options(populate_existing=True)
                .where(PushSubscription.id == delivery.push_subscription_id)
            )
            if delivery.push_subscription_id is not None
            else None
        )

        obsolete_reason = _check_delivery_relevance(db, outbox, delivery, order, sub)
        if obsolete_reason is not None:
            delivery.status = NotificationDeliveryStatus.OBSOLETE.value
            delivery.last_error_code = obsolete_reason
            _clear_delivery_lease(delivery)
            delivery.next_attempt_at = None
            db.commit()
            return None, "obsolete"

        if (
            delivery.channel == NotificationChannel.REALTIME.value
            and not realtime_configured
        ):
            return None, "skipped_config"
        if (
            delivery.channel == NotificationChannel.PUSH.value
            and not push_configured
        ):
            return None, "skipped_config"

        if delivery.attempt_count >= settings.notification_retry_max_attempts:
            delivery.status = NotificationDeliveryStatus.DEAD_LETTER.value
            delivery.last_error_code = "max_attempts_exceeded"
            _clear_delivery_lease(delivery)
            delivery.next_attempt_at = None
            db.commit()
            return None, "dead_letter"

        decrypted_endpoint: str | None = None
        decrypted_p256dh: str | None = None
        decrypted_auth: str | None = None
        content_encoding: str | None = None
        if delivery.channel == NotificationChannel.PUSH.value:
            assert sub is not None
            try:
                decrypted_endpoint = decrypt_push_field(
                    sub.user_id,
                    "endpoint",
                    sub.endpoint_ciphertext,
                    settings,
                )
                decrypted_p256dh = decrypt_push_field(
                    sub.user_id,
                    "p256dh",
                    sub.p256dh_ciphertext,
                    settings,
                )
                decrypted_auth = decrypt_push_field(
                    sub.user_id,
                    "auth",
                    sub.auth_ciphertext,
                    settings,
                )
                validate_push_endpoint_url(
                    decrypted_endpoint,
                    resolve_dns=False,
                    allowed_host_patterns=settings.push_allowed_host_pattern_list,
                )
                content_encoding = sub.content_encoding
            except PushCryptoError:
                delivery.status = NotificationDeliveryStatus.DEAD_LETTER.value
                delivery.last_error_code = "push_crypto_error"
                _clear_delivery_lease(delivery)
                delivery.next_attempt_at = None
                db.commit()
                return None, "dead_letter"
            except (PushEndpointValidationError, ValueError):
                delivery.status = NotificationDeliveryStatus.DEAD_LETTER.value
                delivery.last_error_code = "invalid_push_endpoint"
                _clear_delivery_lease(delivery)
                delivery.next_attempt_at = None
                db.commit()
                return None, "dead_letter"

        pickup_code: str | None = None
        if (
            delivery.channel == NotificationChannel.PUSH.value
            and outbox.event_type == NotificationEventType.ORDER_READY_FOR_PICKUP.value
            and order is not None
            and order_requires_pickup_otp(order.total_amount)
            and settings.pickup_code_secret
        ):
            verification = db.scalar(
                select(PickupVerification).where(PickupVerification.order_id == order.id)
            )
            if (
                verification is not None
                and verification.redeemed_at is None
                and verification.disabled_at is None
                and as_utc(verification.expires_at) > current_time
            ):
                try:
                    pickup_code = decrypt_pickup_code(
                        order.id,
                        verification.code_ciphertext,
                        settings,
                    )
                except PickupCodeCryptoError:
                    pickup_code = None

        payload = json.loads(outbox.payload_json)
        lease_token = uuid4()
        delivery.lease_token = lease_token
        delivery.lease_expires_at = current_time + timedelta(
            seconds=settings.notification_lease_seconds
        )
        delivery.attempt_count += 1
        delivery.last_attempt_at = current_time
        db.commit()

        return (
            ClaimedNotificationJob(
                delivery_id=delivery.id,
                outbox_id=outbox.id,
                channel=delivery.channel,
                event_type=outbox.event_type,
                topic=outbox.topic,
                order_id=outbox.order_id,
                restaurant_id=outbox.restaurant_id,
                customer_id=outbox.customer_id,
                payload=payload,
                lease_token=lease_token,
                push_subscription_id=delivery.push_subscription_id,
                endpoint=decrypted_endpoint,
                p256dh=decrypted_p256dh,
                auth=decrypted_auth,
                content_encoding=content_encoding,
                pickup_code=pickup_code,
            ),
            "claimed",
        )

    return run_with_concurrency_retry(db, _attempt)


def _classify_http_failure(status_code: int, *, is_push: bool) -> _DispatchOutcome:
    if is_push and status_code in {404, 410}:
        return _DispatchOutcome(
            success=False,
            http_status=status_code,
            error_code="subscription_gone",
            retryable=False,
            deactivate_subscription=True,
        )
    if status_code in {408, 425, 429} or status_code >= 500:
        return _DispatchOutcome(
            success=False,
            http_status=status_code,
            error_code=f"http_{status_code}",
            retryable=True,
        )
    return _DispatchOutcome(
        success=False,
        http_status=status_code,
        error_code=f"permanent_http_{status_code}",
        retryable=False,
    )


def _parse_retry_after(raw: str | None) -> int | None:
    if not raw:
        return None
    cleaned = raw.strip()
    if cleaned.isdigit():
        return max(1, int(cleaned))
    return None


def _dispatch_realtime(
    job: ClaimedNotificationJob,
    broadcaster: RealtimeBroadcaster,
) -> _DispatchOutcome:
    try:
        status_code = broadcaster.broadcast(
            topic=job.topic,
            event=job.event_type,
            payload=job.payload,
        )
    except httpx.TimeoutException:
        return _DispatchOutcome(
            success=False,
            http_status=None,
            error_code="realtime_timeout",
            retryable=True,
        )
    except httpx.RequestError:
        return _DispatchOutcome(
            success=False,
            http_status=None,
            error_code="realtime_network_error",
            retryable=True,
        )
    except Exception as error:
        logger.warning(
            "Unexpected Realtime broadcast error",
            extra={"delivery_id": str(job.delivery_id), "error_type": type(error).__name__},
        )
        return _DispatchOutcome(
            success=False,
            http_status=None,
            error_code="realtime_unexpected_error",
            retryable=True,
        )

    if 200 <= status_code < 300:
        return _DispatchOutcome(
            success=True,
            http_status=status_code,
            error_code=None,
            retryable=False,
        )
    return _classify_http_failure(status_code, is_push=False)


def _dispatch_push(
    job: ClaimedNotificationJob,
    sender: WebPushSender,
) -> _DispatchOutcome:
    if not job.endpoint or not job.p256dh or not job.auth:
        return _DispatchOutcome(
            success=False,
            http_status=None,
            error_code="push_payload_missing",
            retryable=False,
        )

    data, ttl = _build_push_notification_body(job)
    subscription_info = {
        "endpoint": job.endpoint,
        "keys": {
            "p256dh": job.p256dh,
            "auth": job.auth,
        },
    }
    try:
        status_code = sender.send(
            subscription_info=subscription_info,
            data=data,
            content_encoding=job.content_encoding or "aes128gcm",
            ttl=ttl,
        )
    except PushEndpointValidationError as error:
        return _DispatchOutcome(
            success=False,
            http_status=None,
            error_code="push_endpoint_blocked",
            retryable=error.retryable,
        )
    except WebPushException as error:
        status_code = error.status_code
        if status_code is not None:
            outcome = _classify_http_failure(status_code, is_push=True)
            retry_after = _parse_retry_after(error.retry_after)
            if retry_after is not None:
                return _DispatchOutcome(
                    success=outcome.success,
                    http_status=outcome.http_status,
                    error_code=outcome.error_code,
                    retryable=outcome.retryable,
                    deactivate_subscription=outcome.deactivate_subscription,
                    retry_after_seconds=retry_after,
                )
            return outcome
        return _DispatchOutcome(
            success=False,
            http_status=None,
            error_code="push_transport_error",
            retryable=True,
        )
    except Exception as error:
        logger.warning(
            "Unexpected Web Push error",
            extra={"delivery_id": str(job.delivery_id), "error_type": type(error).__name__},
        )
        return _DispatchOutcome(
            success=False,
            http_status=None,
            error_code="push_unexpected_error",
            retryable=True,
        )

    if 200 <= status_code < 300:
        return _DispatchOutcome(
            success=True,
            http_status=status_code,
            error_code=None,
            retryable=False,
        )
    return _classify_http_failure(status_code, is_push=True)


def record_notification_outcome(
    db: Session,
    job: ClaimedNotificationJob,
    outcome: _DispatchOutcome,
    settings: Settings,
    *,
    now: datetime,
) -> str:
    """Persist delivery outcome in a fresh transaction verifying the lease token."""
    current_time = as_utc(now)

    def _attempt() -> str:
        delivery = db.scalar(
            select(NotificationDelivery)
            .execution_options(populate_existing=True)
            .where(NotificationDelivery.id == job.delivery_id)
            .with_for_update()
        )
        if (
            delivery is None
            or delivery.status != NotificationDeliveryStatus.PENDING.value
            or delivery.lease_token != job.lease_token
        ):
            return "stale"

        sub = (
            db.scalar(
                select(PushSubscription)
                .execution_options(populate_existing=True)
                .where(PushSubscription.id == delivery.push_subscription_id)
                .with_for_update()
            )
            if delivery.push_subscription_id is not None
            else None
        )

        delivery.last_http_status = outcome.http_status
        _clear_delivery_lease(delivery)

        if outcome.success:
            delivery.status = NotificationDeliveryStatus.SENT.value
            delivery.sent_at = current_time
            delivery.next_attempt_at = None
            delivery.last_error_code = None
            if sub is not None:
                sub.last_success_at = current_time
                sub.last_error_code = None
            db.commit()
            return "sent"

        delivery.last_error_code = outcome.error_code
        if sub is not None:
            sub.last_failure_at = current_time
            sub.last_error_code = outcome.error_code
            if outcome.deactivate_subscription:
                sub.is_active = False
                sub.revoked_at = current_time
                sub.revoke_reason = outcome.error_code or "push_http_gone"

        if (
            not outcome.retryable
            or delivery.attempt_count >= settings.notification_retry_max_attempts
        ):
            delivery.status = NotificationDeliveryStatus.DEAD_LETTER.value
            delivery.next_attempt_at = None
            if (
                outcome.retryable
                and delivery.attempt_count >= settings.notification_retry_max_attempts
            ):
                delivery.last_error_code = outcome.error_code or "max_attempts_exceeded"
            db.commit()
            return "dead_letter"

        delay_seconds = compute_notification_retry_delay_seconds(
            delivery.attempt_count,
            settings,
            retry_after_seconds=outcome.retry_after_seconds,
        )
        delivery.status = NotificationDeliveryStatus.PENDING.value
        delivery.next_attempt_at = current_time + timedelta(seconds=delay_seconds)
        db.commit()
        return "retried"

    return run_with_concurrency_retry(db, _attempt)


def process_due_notifications(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    realtime_broadcaster_factory: Callable[[], RealtimeBroadcaster] | None = None,
    webpush_sender_factory: Callable[[], WebPushSender] | None = None,
    now: datetime | None = None,
    stop_event: Event | None = None,
) -> NotificationBatchSummary:
    """Poll due notification deliveries, execute external I/O outside locks, and persist results."""
    current_time = as_utc(now or datetime.now(timezone.utc))
    realtime_configured = realtime_broadcaster_factory is not None or (
        bool(settings.supabase_url) and bool(settings.supabase_service_role_key)
    )
    allowed_push_patterns: tuple[str, ...] | None = None
    push_allowlist_valid = True
    if webpush_sender_factory is None:
        try:
            allowed_push_patterns = settings.push_allowed_host_pattern_list
        except ValueError as error:
            push_allowlist_valid = False
            logger.warning(
                "Invalid PUSH_ALLOWED_HOST_PATTERNS configuration; skipping push dispatch",
                extra={"error_type": type(error).__name__},
            )
    push_configured = webpush_sender_factory is not None or (
        push_allowlist_valid
        and bool(settings.vapid_private_key)
        and bool(settings.vapid_subject)
    )

    enabled_channels: list[str] = []
    if realtime_configured:
        enabled_channels.append(NotificationChannel.REALTIME.value)
    if push_configured:
        enabled_channels.append(NotificationChannel.PUSH.value)

    realtime_skipped = False
    push_skipped = False

    with session_factory() as db:
        if not realtime_configured:
            has_pending_realtime = db.scalar(
                select(NotificationDelivery.id)
                .where(
                    NotificationDelivery.status == NotificationDeliveryStatus.PENDING.value,
                    NotificationDelivery.channel == NotificationChannel.REALTIME.value,
                )
                .limit(1)
            )
            realtime_skipped = has_pending_realtime is not None
        if not push_configured:
            has_pending_push = db.scalar(
                select(NotificationDelivery.id)
                .where(
                    NotificationDelivery.status == NotificationDeliveryStatus.PENDING.value,
                    NotificationDelivery.channel == NotificationChannel.PUSH.value,
                )
                .limit(1)
            )
            push_skipped = has_pending_push is not None

        if not enabled_channels:
            candidate_ids = []
        else:
            candidate_ids = list(
                db.scalars(
                    select(NotificationDelivery.id)
                    .where(
                        NotificationDelivery.status == NotificationDeliveryStatus.PENDING.value,
                        NotificationDelivery.channel.in_(enabled_channels),
                        or_(
                            NotificationDelivery.next_attempt_at.is_(None),
                            NotificationDelivery.next_attempt_at <= current_time,
                        ),
                        or_(
                            NotificationDelivery.lease_expires_at.is_(None),
                            NotificationDelivery.lease_expires_at <= current_time,
                        ),
                    )
                    .order_by(
                        NotificationDelivery.next_attempt_at.asc().nullsfirst(),
                        NotificationDelivery.id,
                    )
                    .limit(settings.notification_batch_size)
                ).all()
            )

    if not candidate_ids:
        return NotificationBatchSummary(
            scanned_count=0,
            sent_count=0,
            retried_count=0,
            dead_letter_count=0,
            obsolete_count=0,
            realtime_skipped=realtime_skipped,
            push_skipped=push_skipped,
        )

    if realtime_broadcaster_factory is None and realtime_configured:
        realtime_broadcaster_factory = lambda: HttpSupabaseRealtimeBroadcaster(
            supabase_url=settings.supabase_url or "",
            service_role_key=settings.supabase_service_role_key or "",
            timeout_seconds=settings.realtime_http_timeout_seconds,
        )
    if webpush_sender_factory is None and push_configured:
        assert allowed_push_patterns is not None
        webpush_sender_factory = lambda: PyWebPushSender(
            vapid_private_key=settings.vapid_private_key or "",
            vapid_subject=settings.vapid_subject or "",
            timeout_seconds=settings.push_http_timeout_seconds,
            resolve_dns=True,
            allowed_host_patterns=allowed_push_patterns,
        )

    broadcaster: RealtimeBroadcaster | None = (
        realtime_broadcaster_factory() if realtime_broadcaster_factory else None
    )
    sender: WebPushSender | None = (
        webpush_sender_factory() if webpush_sender_factory else None
    )

    sent_count = 0
    retried_count = 0
    dead_letter_count = 0
    obsolete_count = 0

    try:
        for delivery_id in candidate_ids:
            if stop_event is not None and stop_event.is_set():
                break
            try:
                with session_factory() as db:
                    job, claim_state = claim_due_notification_delivery(
                        db,
                        delivery_id,
                        settings,
                        now=current_time,
                        realtime_configured=broadcaster is not None,
                        push_configured=sender is not None,
                    )
                if job is None:
                    if claim_state == "obsolete":
                        obsolete_count += 1
                    elif claim_state == "dead_letter":
                        dead_letter_count += 1
                    elif claim_state == "skipped_config":
                        if broadcaster is None:
                            realtime_skipped = True
                        if sender is None:
                            push_skipped = True
                    continue

                if job.channel == NotificationChannel.REALTIME.value:
                    assert broadcaster is not None
                    outcome = _dispatch_realtime(job, broadcaster)
                else:
                    assert sender is not None
                    outcome = _dispatch_push(job, sender)

                outcome_time = current_time if now is not None else datetime.now(timezone.utc)
                with session_factory() as db:
                    result = record_notification_outcome(
                        db,
                        job,
                        outcome,
                        settings,
                        now=outcome_time,
                    )
                if result == "sent":
                    sent_count += 1
                elif result == "retried":
                    retried_count += 1
                elif result == "dead_letter":
                    dead_letter_count += 1
            except Exception as error:
                logger.warning(
                    "Notification worker failed while processing delivery",
                    extra={
                        "delivery_id": str(delivery_id),
                        "error_type": type(error).__name__,
                    },
                )
    finally:
        if broadcaster is not None:
            broadcaster.close()

    return NotificationBatchSummary(
        scanned_count=len(candidate_ids),
        sent_count=sent_count,
        retried_count=retried_count,
        dead_letter_count=dead_letter_count,
        obsolete_count=obsolete_count,
        realtime_skipped=realtime_skipped,
        push_skipped=push_skipped,
    )


def prune_stale_notification_records(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    now: datetime | None = None,
    batch_limit: int = 100,
) -> tuple[int, int]:
    """Delete bounded batches of expired terminal outbox events and long-revoked push subscriptions."""
    current_time = as_utc(now or datetime.now(timezone.utc))
    outbox_cutoff = current_time - timedelta(days=settings.notification_retention_days)
    push_cutoff = current_time - timedelta(days=settings.push_revoked_retention_days)
    limit = max(1, min(batch_limit, 500))

    deleted_outbox = 0
    deleted_subs = 0
    with session_factory() as db:
        pending_exists = exists().where(
            NotificationDelivery.outbox_id == NotificationOutbox.id,
            NotificationDelivery.status == NotificationDeliveryStatus.PENDING.value,
        )
        old_outbox_ids = list(
            db.scalars(
                select(NotificationOutbox.id)
                .where(
                    NotificationOutbox.created_at <= outbox_cutoff,
                    ~pending_exists,
                )
                .order_by(NotificationOutbox.created_at.asc(), NotificationOutbox.id)
                .limit(limit)
            ).all()
        )
        if old_outbox_ids:
            outbox_res = db.execute(
                delete(NotificationOutbox).where(NotificationOutbox.id.in_(old_outbox_ids))
            )
            deleted_outbox = int(outbox_res.rowcount or 0)

        referenced_pending_sub = exists().where(
            NotificationDelivery.push_subscription_id == PushSubscription.id,
            NotificationDelivery.status == NotificationDeliveryStatus.PENDING.value,
        )
        old_sub_ids = list(
            db.scalars(
                select(PushSubscription.id)
                .where(
                    PushSubscription.is_active.is_(False),
                    PushSubscription.revoked_at.is_not(None),
                    PushSubscription.revoked_at <= push_cutoff,
                    ~referenced_pending_sub,
                )
                .order_by(PushSubscription.revoked_at.asc(), PushSubscription.id)
                .limit(limit)
            ).all()
        )
        if old_sub_ids:
            sub_res = db.execute(
                delete(PushSubscription).where(PushSubscription.id.in_(old_sub_ids))
            )
            deleted_subs = int(sub_res.rowcount or 0)

        if deleted_outbox or deleted_subs:
            db.commit()

    return deleted_outbox, deleted_subs


def broadcast_public_menu_event(
    settings: Settings,
    *,
    restaurant_slug: str,
    event_name: str,
    item_id: UUID | None = None,
    is_available: bool | None = None,
    is_open_now: bool | None = None,
    next_open_at: datetime | None = None,
    broadcaster: RealtimeBroadcaster | None = None,
) -> bool:
    """Best-effort Realtime Broadcast for public menu availability and schedule changes."""
    owns_client = broadcaster is None
    client = broadcaster
    if client is None:
        if not settings.supabase_url or not settings.supabase_service_role_key:
            return False
        client = HttpSupabaseRealtimeBroadcaster(
            supabase_url=settings.supabase_url,
            service_role_key=settings.supabase_service_role_key,
            timeout_seconds=min(settings.realtime_http_timeout_seconds, 2.5),
        )

    payload: dict[str, Any] = {
        "event_id": str(uuid4()),
        "restaurant_slug": restaurant_slug,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    if item_id is not None:
        payload["item_id"] = str(item_id)
    if is_available is not None:
        payload["is_available"] = is_available
    if is_open_now is not None:
        payload["is_open_now"] = is_open_now
    if is_open_now is not None:
        payload["next_open_at"] = (
            next_open_at.isoformat() if next_open_at is not None else None
        )

    try:
        status_code = client.broadcast(
            topic=f"menu:{restaurant_slug}",
            event=event_name,
            payload=payload,
        )
        return 200 <= status_code < 300
    except Exception as error:
        logger.warning(
            "Best-effort menu Realtime broadcast failed",
            extra={
                "restaurant_slug": restaurant_slug,
                "event_name": event_name,
                "error_type": type(error).__name__,
            },
        )
        return False
    finally:
        if owns_client:
            client.close()


@dataclass(frozen=True)
class RealtimeDispatchEnvelope:
    outbox_id: UUID
    topic: str
    event_type: str
    payload_json: str


def capture_realtime_envelope(
    outbox: NotificationOutbox | None,
) -> RealtimeDispatchEnvelope | None:
    if outbox is None:
        return None
    return RealtimeDispatchEnvelope(
        outbox_id=outbox.id,
        topic=outbox.topic,
        event_type=outbox.event_type,
        payload_json=outbox.payload_json,
    )


def session_factory_for_session(db: Session) -> sessionmaker | None:
    bind = db.get_bind()
    if isinstance(bind, Engine):
        return sessionmaker(
            bind=bind,
            autoflush=False,
            autocommit=False,
            future=True,
        )
    return None


def _mark_realtime_delivery_sent_best_effort(
    session_factory: sessionmaker | None,
    *,
    outbox_id: UUID,
    status_code: int,
) -> None:
    if session_factory is None:
        return
    try:
        with session_factory() as db:
            db.execute(
                update(NotificationDelivery)
                .where(
                    NotificationDelivery.outbox_id == outbox_id,
                    NotificationDelivery.channel == NotificationChannel.REALTIME.value,
                    NotificationDelivery.status == NotificationDeliveryStatus.PENDING.value,
                    NotificationDelivery.lease_token.is_(None),
                )
                .values(
                    status=NotificationDeliveryStatus.SENT.value,
                    sent_at=datetime.now(timezone.utc),
                    last_http_status=status_code,
                    last_error_code=None,
                    next_attempt_at=None,
                )
            )
            db.commit()
    except Exception:
        return


def dispatch_order_outbox_realtime_best_effort(
    settings: Settings,
    outbox: NotificationOutbox | RealtimeDispatchEnvelope | None,
    *,
    broadcaster: RealtimeBroadcaster | None = None,
    session_factory: sessionmaker | None = None,
) -> bool:
    """Broadcast a committed order NotificationOutbox event immediately over Supabase Realtime."""
    if outbox is None:
        return False
    envelope = (
        outbox
        if isinstance(outbox, RealtimeDispatchEnvelope)
        else capture_realtime_envelope(outbox)
    )
    if envelope is None:
        return False
    owns_client = broadcaster is None
    client = broadcaster
    if client is None:
        if not settings.supabase_url or not settings.supabase_service_role_key:
            return False
        client = HttpSupabaseRealtimeBroadcaster(
            supabase_url=settings.supabase_url,
            service_role_key=settings.supabase_service_role_key,
            timeout_seconds=min(settings.realtime_http_timeout_seconds, 1.5),
        )
    try:
        payload = json.loads(envelope.payload_json)
        status_code = client.broadcast(
            topic=envelope.topic,
            event=envelope.event_type,
            payload=payload,
        )
        succeeded = 200 <= status_code < 300
        if succeeded:
            _mark_realtime_delivery_sent_best_effort(
                session_factory,
                outbox_id=envelope.outbox_id,
                status_code=status_code,
            )
        return succeeded
    except Exception as error:
        logger.warning(
            "Best-effort order Realtime broadcast failed",
            extra={
                "outbox_id": str(envelope.outbox_id),
                "event_type": envelope.event_type,
                "error_type": type(error).__name__,
            },
        )
        return False
    finally:
        if owns_client:
            client.close()


def schedule_order_outbox_realtime_best_effort(
    background_tasks: BackgroundTasks | None,
    settings: Settings,
    outbox: NotificationOutbox | RealtimeDispatchEnvelope | None,
    *,
    broadcaster: RealtimeBroadcaster | None = None,
    session_factory: sessionmaker | None = None,
) -> bool:
    """Schedule post-commit Realtime broadcast via FastAPI BackgroundTasks when available."""
    if outbox is None:
        return False
    envelope = (
        outbox
        if isinstance(outbox, RealtimeDispatchEnvelope)
        else capture_realtime_envelope(outbox)
    )
    if envelope is None:
        return False
    if background_tasks is not None:
        background_tasks.add_task(
            dispatch_order_outbox_realtime_best_effort,
            settings,
            envelope,
            broadcaster=broadcaster,
            session_factory=session_factory,
        )
        return True
    return dispatch_order_outbox_realtime_best_effort(
        settings,
        envelope,
        broadcaster=broadcaster,
        session_factory=session_factory,
    )
