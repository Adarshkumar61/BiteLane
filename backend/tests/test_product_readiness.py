"""Comprehensive unit and API tests for Post Phase D product-readiness features (A-D)."""

from __future__ import annotations

from datetime import datetime, time, timezone
from decimal import Decimal
from typing import Any, Callable
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import restaurant_menu as restaurant_menu_api
from app.api import restaurants as restaurants_api
from app.core.config import Settings, get_settings
from app.models import (
    CommissionLedger,
    MenuCategory,
    MenuItem,
    NotificationEventType,
    NotificationOutbox,
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    RazorpayWebhookEvent,
    RazorpayWebhookOutcome,
    RestaurantMemberRole,
    RestaurantStatus,
)
from app.services.menu_images import MAX_MENU_IMAGE_BYTES
from app.services.restaurant_schedule import evaluate_restaurant_schedule
from tests.test_auth import (
    SUPABASE_URL,
    add_member_to_order,
    add_order_restaurant_and_item,
    add_profile,
    add_restaurant_member,
    bearer,
    configure_webhook_secret,
    create_refund_eligible_order,
    create_webhook_order_and_payment,
    db_session,
    post_order,
    post_signed_webhook,
    reset_rate_limiters,
    token_factory,
    webhook_body,
    client,
)


class _RecordingMenuStorage:
    def __init__(self) -> None:
        self.uploads: list[dict[str, Any]] = []
        self.deletions: list[tuple[str, str]] = []

    def upload_object(
        self,
        *,
        bucket: str,
        object_path: str,
        content: bytes,
        content_type: str,
    ) -> None:
        self.uploads.append(
            {
                "bucket": bucket,
                "object_path": object_path,
                "size": len(content),
                "content_type": content_type,
            }
        )

    def delete_object(
        self,
        *,
        bucket: str,
        object_path: str,
    ) -> None:
        self.deletions.append((bucket, object_path))


# ---------------------------------------------------------------------------
# Section A: Razorpay order.paid / payment.captured idempotency
# ---------------------------------------------------------------------------


def test_order_paid_webhook_marks_order_paid_and_dedupes_with_payment_captured(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    provider_order_id = payment.provider_order_id or ""
    provider_payment_id = f"pay_upi_qr_{uuid4().hex[:12]}"

    order_paid_payload = webhook_body(
        "order.paid",
        payment_id=provider_payment_id,
        order_id=provider_order_id,
        payment_status="captured",
        amount=1000,
    )
    first_res = post_signed_webhook(
        client,
        order_paid_payload,
        event_id=f"evt_{uuid4().hex[:12]}",
    )
    assert first_res.status_code == 200

    # Follow-up payment.captured for the same payment must remain idempotent with 1 ledger + 1 outbox row.
    captured_payload = webhook_body(
        "payment.captured",
        payment_id=provider_payment_id,
        order_id=provider_order_id,
        payment_status="captured",
        amount=1000,
    )
    second_res = post_signed_webhook(
        client,
        captured_payload,
        event_id=f"evt_{uuid4().hex[:12]}",
    )
    assert second_res.status_code == 200

    db_session.expire_all()
    refreshed_order = db_session.get(Order, order.id)
    refreshed_payment = db_session.get(Payment, payment.id)
    assert refreshed_order is not None and refreshed_payment is not None
    assert refreshed_order.payment_status == PaymentStatus.SUCCESS.value
    assert refreshed_payment.status == PaymentStatus.SUCCESS.value
    assert refreshed_payment.provider_payment_id == provider_payment_id
    assert len(db_session.scalars(select(CommissionLedger)).all()) == 1
    assert (
        len(
            db_session.scalars(
                select(NotificationOutbox).where(
                    NotificationOutbox.order_id == order.id,
                    NotificationOutbox.event_type == NotificationEventType.ORDER_PAID.value,
                )
            ).all()
        )
        == 1
    )
    events = db_session.scalars(select(RazorpayWebhookEvent)).all()
    assert len(events) == 2
    assert all(e.outcome == RazorpayWebhookOutcome.PROCESSED.value for e in events)


# ---------------------------------------------------------------------------
# Section B: Curated default images & secure Storage upload/replace/delete
# ---------------------------------------------------------------------------


def test_create_and_reset_menu_item_assigns_curated_default_image_and_validates_urls(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    owner_id = uuid4()
    add_profile(db_session, owner_id)
    restaurant = add_restaurant_member(
        db_session,
        owner_id,
        role=RestaurantMemberRole.OWNER.value,
    )
    cat = MenuCategory(restaurant_id=restaurant.id, name="Beverages", display_order=1)
    db_session.add(cat)
    db_session.commit()

    # Create without image_url -> gets curated chai/coffee default image path.
    chai = client.post(
        f"/restaurants/{restaurant.id}/menu/items",
        headers=bearer(token_factory(owner_id)),
        json={
            "name": "Ginger Masala Chai",
            "price": "15.00",
            "category_id": str(cat.id),
        },
    )
    assert chai.status_code == 201
    assert chai.json()["image_url"] == "/images/defaults/chai-coffee.svg"

    # Unmatched item inside a known category inherits category default.
    cola = client.post(
        f"/restaurants/{restaurant.id}/menu/items",
        headers=bearer(token_factory(owner_id)),
        json={
            "name": "House Cooler",
            "price": "40.00",
            "category_id": str(cat.id),
        },
    )
    assert cola.status_code == 201
    assert cola.json()["image_url"] == "/images/defaults/beverages.svg"

    # Rejects javascript: or arbitrary unapproved relative paths.
    for bad_url in ("javascript:alert(1)", "/arbitrary/local/path.png"):
        bad_res = client.post(
            f"/restaurants/{restaurant.id}/menu/items",
            headers=bearer(token_factory(owner_id)),
            json={"name": "Bad Photo", "price": "10.00", "image_url": bad_url},
        )
        assert bad_res.status_code == 422

    # Explicitly setting image_url to None resets a custom URL back to matched default.
    item_id = chai.json()["id"]
    with_custom = client.patch(
        f"/restaurants/{restaurant.id}/menu/items/{item_id}",
        headers=bearer(token_factory(owner_id)),
        json={"image_url": "https://cdn.example.com/custom-chai.jpg"},
    )
    assert with_custom.status_code == 200
    assert with_custom.json()["image_url"] == "https://cdn.example.com/custom-chai.jpg"

    reset_res = client.patch(
        f"/restaurants/{restaurant.id}/menu/items/{item_id}",
        headers=bearer(token_factory(owner_id)),
        json={"image_url": None},
    )
    assert reset_res.status_code == 200
    assert reset_res.json()["image_url"] == "/images/defaults/chai-coffee.svg"


def test_menu_image_upload_validation_permissions_replacement_and_orphan_cleanup(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _RecordingMenuStorage()
    storage_settings = Settings(
        supabase_url=SUPABASE_URL,
        supabase_service_role_key="service-role-secret-for-test",
    )

    owner_id = uuid4()
    staff_id = uuid4()
    other_owner_id = uuid4()
    for uid in (owner_id, staff_id, other_owner_id):
        add_profile(db_session, uid)

    restaurant = add_restaurant_member(
        db_session,
        owner_id,
        role=RestaurantMemberRole.OWNER.value,
    )
    db_session.add(
        RestaurantMember_row := __import__(
            "app.models", fromlist=["RestaurantMember"]
        ).RestaurantMember(
            restaurant_id=restaurant.id,
            user_id=staff_id,
            role=RestaurantMemberRole.STAFF.value,
        )
    )
    assert RestaurantMember_row is not None
    add_restaurant_member(
        db_session,
        other_owner_id,
        role=RestaurantMemberRole.OWNER.value,
    )
    db_session.commit()

    client.app.dependency_overrides[restaurant_menu_api.get_settings] = lambda: storage_settings
    client.app.dependency_overrides[
        restaurant_menu_api.get_menu_image_storage_client
    ] = lambda: storage
    monkeypatch.setattr(restaurant_menu_api, "get_settings", lambda: storage_settings)
    monkeypatch.setattr(
        restaurant_menu_api,
        "_best_effort_storage_client",
        lambda _settings: storage,
    )
    # _best_effort_storage_client is closed inside finally blocks during cleanup; make close a no-op.
    storage.close = lambda: None  # type: ignore[attr-defined]

    try:
        jpeg_bytes = b"\xff\xd8\xff\xe0" + (b"\x00" * 64)
        png_bytes = b"\x89PNG\r\n\x1a\n" + (b"\x00" * 64)

        # Staff and cross-restaurant owner cannot upload.
        assert (
            client.post(
                f"/restaurants/{restaurant.id}/menu/images",
                headers={**bearer(token_factory(staff_id)), "Content-Type": "image/jpeg"},
                content=jpeg_bytes,
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/restaurants/{restaurant.id}/menu/images",
                headers={**bearer(token_factory(other_owner_id)), "Content-Type": "image/jpeg"},
                content=jpeg_bytes,
            ).status_code
            == 404
        )

        # Reject empty body, > 2 MiB payload, SVG/spoofed bytes.
        assert (
            client.post(
                f"/restaurants/{restaurant.id}/menu/images",
                headers={**bearer(token_factory(owner_id)), "Content-Type": "image/jpeg"},
                content=b"",
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"/restaurants/{restaurant.id}/menu/images",
                headers={**bearer(token_factory(owner_id)), "Content-Type": "image/svg+xml"},
                content=b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
            ).status_code
            == 415
        )
        assert (
            client.post(
                f"/restaurants/{restaurant.id}/menu/images",
                headers={**bearer(token_factory(owner_id)), "Content-Type": "image/jpeg"},
                content=b"<script>alert(1)</script>",
            ).status_code
            == 415
        )
        assert (
            client.post(
                f"/restaurants/{restaurant.id}/menu/images",
                headers={**bearer(token_factory(owner_id)), "Content-Type": "image/jpeg"},
                content=b"\xff\xd8\xff" + (b"A" * (MAX_MENU_IMAGE_BYTES + 1)),
            ).status_code
            == 413
        )

        # Upload first valid JPEG (1.5 MiB passes upload middleware limit).
        big_valid_jpeg = b"\xff\xd8\xff\xe0" + (b"A" * (1_500_000))
        up1 = client.post(
            f"/restaurants/{restaurant.id}/menu/images",
            headers={**bearer(token_factory(owner_id)), "Content-Type": "image/jpeg"},
            content=big_valid_jpeg,
        )
        assert up1.status_code == 201
        path1 = up1.json()["object_path"]
        url1 = up1.json()["image_url"]
        assert path1.startswith(f"{restaurant.id}/items/") and path1.endswith(".jpg")
        assert url1 == f"{SUPABASE_URL}/storage/v1/object/public/menu-images/{path1}"

        # Create item using uploaded URL; deleting an in-use image via DELETE /images fails with 409.
        item = client.post(
            f"/restaurants/{restaurant.id}/menu/items",
            headers=bearer(token_factory(owner_id)),
            json={"name": "Special Samosa", "price": "20.00", "image_url": url1},
        )
        assert item.status_code == 201
        item_id = item.json()["id"]

        assert (
            client.delete(
                f"/restaurants/{restaurant.id}/menu/images",
                params={"object_path": path1},
                headers=bearer(token_factory(owner_id)),
            ).status_code
            == 409
        )
        assert (
            client.delete(
                f"/restaurants/{restaurant.id}/menu/images",
                params={"object_path": f"../{uuid4()}/items/hack.jpg"},
                headers=bearer(token_factory(owner_id)),
            ).status_code
            == 400
        )

        # Replace custom photo with PNG -> old JPEG path1 is automatically cleaned up after commit.
        up2 = client.post(
            f"/restaurants/{restaurant.id}/menu/images",
            headers={**bearer(token_factory(owner_id)), "Content-Type": "image/png"},
            content=png_bytes,
        )
        assert up2.status_code == 201
        path2 = up2.json()["object_path"]
        url2 = up2.json()["image_url"]

        patch_replace = client.patch(
            f"/restaurants/{restaurant.id}/menu/items/{item_id}",
            headers=bearer(token_factory(owner_id)),
            json={"image_url": url2},
        )
        assert patch_replace.status_code == 200
        assert ("menu-images", path1) in storage.deletions
        assert ("menu-images", path2) not in storage.deletions

        # Deleting the item cleans up path2 as well.
        del_item = client.delete(
            f"/restaurants/{restaurant.id}/menu/items/{item_id}",
            headers=bearer(token_factory(owner_id)),
        )
        assert del_item.status_code == 204
        assert ("menu-images", path2) in storage.deletions
    finally:
        client.app.dependency_overrides.pop(restaurant_menu_api.get_settings, None)
        client.app.dependency_overrides.pop(
            restaurant_menu_api.get_menu_image_storage_client,
            None,
        )


# ---------------------------------------------------------------------------
# Section C: Menu availability Realtime broadcast resilience
# ---------------------------------------------------------------------------


def test_menu_availability_and_schedule_updates_emit_best_effort_realtime_broadcasts(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner_id = uuid4()
    add_profile(db_session, owner_id)
    restaurant = add_restaurant_member(
        db_session,
        owner_id,
        role=RestaurantMemberRole.OWNER.value,
    )
    menu_item = MenuItem(
        restaurant_id=restaurant.id,
        name="Filter Coffee",
        price=Decimal("25.00"),
        is_available=True,
    )
    db_session.add(menu_item)
    db_session.commit()

    emitted: list[dict[str, Any]] = []

    def fake_broadcast(_settings: Settings, **kwargs: Any) -> bool:
        emitted.append(kwargs)
        return True

    monkeypatch.setattr(restaurant_menu_api, "broadcast_public_menu_event", fake_broadcast)
    monkeypatch.setattr(restaurants_api, "broadcast_public_menu_event", fake_broadcast)

    avail_res = client.patch(
        f"/restaurants/{restaurant.id}/menu/items/{menu_item.id}/availability",
        headers=bearer(token_factory(owner_id)),
        json={"is_available": False},
    )
    assert avail_res.status_code == 200
    assert len(emitted) == 1
    assert emitted[0]["restaurant_slug"] == restaurant.slug
    assert emitted[0]["event_name"] == "menu.availability_updated"
    assert emitted[0]["item_id"] == menu_item.id
    assert emitted[0]["is_available"] is False

    sched_res = client.patch(
        f"/restaurants/{restaurant.id}",
        headers=bearer(token_factory(owner_id)),
        json={"is_closed": True},
    )
    assert sched_res.status_code == 200
    assert len(emitted) == 2
    assert emitted[1]["event_name"] == "menu.updated"
    assert emitted[1]["is_open_now"] is False


# ---------------------------------------------------------------------------
# Section D: Daily opening/closing schedule boundaries & backend order enforcement
# ---------------------------------------------------------------------------


def test_restaurant_schedule_evaluation_handles_ist_midnight_cross_and_closed_days() -> None:
    ist = ZoneInfo("Asia/Kolkata")

    # 1. Default/unconfigured schedule is always open.
    default_open = evaluate_restaurant_schedule(
        is_closed=False,
        opening_time=None,
        closing_time=None,
        closed_days=[],
        timezone_name="Asia/Kolkata",
        now=datetime(2026, 12, 18, 3, 15, tzinfo=ist),
    )
    assert default_open.is_open_now is True
    assert default_open.next_open_at is None

    # 2. Same-day schedule 09:00 -> 22:00 IST boundaries.
    before_open = evaluate_restaurant_schedule(
        is_closed=False,
        opening_time=time(9, 0),
        closing_time=time(22, 0),
        closed_days=[],
        timezone_name="Asia/Kolkata",
        now=datetime(2026, 12, 18, 8, 59, 59, tzinfo=ist),
    )
    assert before_open.is_open_now is False
    assert before_open.next_open_at == datetime(2026, 12, 18, 9, 0, tzinfo=ist)

    at_open = evaluate_restaurant_schedule(
        is_closed=False,
        opening_time=time(9, 0),
        closing_time=time(22, 0),
        closed_days=[],
        timezone_name="Asia/Kolkata",
        now=datetime(2026, 12, 18, 9, 0, 0, tzinfo=ist),
    )
    assert at_open.is_open_now is True

    at_close = evaluate_restaurant_schedule(
        is_closed=False,
        opening_time=time(9, 0),
        closing_time=time(22, 0),
        closed_days=[],
        timezone_name="Asia/Kolkata",
        now=datetime(2026, 12, 18, 22, 0, 0, tzinfo=ist),
    )
    assert at_close.is_open_now is False
    assert at_close.next_open_at == datetime(2026, 12, 19, 9, 0, tzinfo=ist)

    # 3. Cross-midnight overnight schedule 20:00 -> 02:00 IST, closed Sundays ("sun").
    # Saturday Dec 19, 2026 23:30 IST -> open.
    sat_night = evaluate_restaurant_schedule(
        is_closed=False,
        opening_time=time(20, 0),
        closing_time=time(2, 0),
        closed_days=["sun"],
        timezone_name="Asia/Kolkata",
        now=datetime(2026, 12, 19, 23, 30, tzinfo=ist),
    )
    assert sat_night.is_open_now is True

    # Sunday Dec 20, 2026 01:30 IST (still part of Saturday's overnight shift) -> open.
    sun_early_am = evaluate_restaurant_schedule(
        is_closed=False,
        opening_time=time(20, 0),
        closing_time=time(2, 0),
        closed_days=["sun"],
        timezone_name="Asia/Kolkata",
        now=datetime(2026, 12, 20, 1, 30, tzinfo=ist),
    )
    assert sun_early_am.is_open_now is True

    # Sunday Dec 20, 2026 02:00 IST -> closed, and since Sunday shift is disabled, next open is Mon 20:00!
    sun_after_shift = evaluate_restaurant_schedule(
        is_closed=False,
        opening_time=time(20, 0),
        closing_time=time(2, 0),
        closed_days=["sun"],
        timezone_name="Asia/Kolkata",
        now=datetime(2026, 12, 20, 2, 0, tzinfo=ist),
    )
    assert sun_after_shift.is_open_now is False
    assert sun_after_shift.next_open_at == datetime(2026, 12, 21, 20, 0, tzinfo=ist)

    # 4. Manual closed override closes regardless of hours.
    manual_closed = evaluate_restaurant_schedule(
        is_closed=True,
        opening_time=time(9, 0),
        closing_time=time(22, 0),
        closed_days=[],
        timezone_name="Asia/Kolkata",
        now=datetime(2026, 12, 18, 12, 0, tzinfo=ist),
    )
    assert manual_closed.is_open_now is False
    assert manual_closed.next_open_at is None


def test_closed_restaurant_blocks_new_orders_on_backend_while_existing_paid_orders_stay_operable(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    # Existing paid order placed before closure remains acceptable/ready/completable.
    paid_order, _payment, _admin = create_refund_eligible_order(
        db_session,
        order_status=OrderStatus.PENDING_ACCEPTANCE.value,
        total_amount=Decimal("40.00"),
    )
    owner_id = add_member_to_order(
        db_session,
        paid_order,
        role=RestaurantMemberRole.OWNER.value,
    )
    menu_item = MenuItem(
        restaurant_id=paid_order.restaurant_id,
        name="Campus Tea",
        price=Decimal("15.00"),
        is_available=True,
    )
    db_session.add(menu_item)
    db_session.commit()

    # Owner marks the vendor temporarily closed.
    close_res = client.patch(
        f"/restaurants/{paid_order.restaurant_id}",
        headers=bearer(token_factory(owner_id)),
        json={
            "is_closed": True,
            "opening_time": "09:00",
            "closing_time": "22:00",
            "closed_days": ["sun"],
        },
    )
    assert close_res.status_code == 200
    assert close_res.json()["is_closed"] is True
    assert close_res.json()["is_open_now"] is False

    # Public API exposes closed status clearly.
    pub_detail = client.get(f"/public/restaurants/{close_res.json()['slug']}")
    assert pub_detail.status_code == 200
    assert pub_detail.json()["restaurant"]["is_open_now"] is False
    assert pub_detail.json()["restaurant"]["is_closed"] is True

    # New order creation is blocked with 409 Conflict on backend regardless of client UI.
    new_customer_id = uuid4()
    add_profile(db_session, new_customer_id)
    blocked_order = post_order(
        client,
        token_factory(new_customer_id),
        idempotency_key=f"closed-{uuid4().hex}",
        restaurant_slug=close_res.json()["slug"],
        items=[(menu_item.id, 1)],
    )
    assert blocked_order.status_code == 409
    assert "closed" in blocked_order.json()["detail"].lower()

    # Unpaired opening/closing hours must be rejected with 422.
    bad_sched = client.patch(
        f"/restaurants/{paid_order.restaurant_id}",
        headers=bearer(token_factory(owner_id)),
        json={"opening_time": "09:00", "closing_time": None},
    )
    assert bad_sched.status_code == 422

    # Existing paid order can still be accepted -> prepared -> ready -> completed directly (<= Rs 49).
    assert (
        client.post(
            f"/restaurants/{paid_order.restaurant_id}/orders/{paid_order.id}/accept",
            headers=bearer(token_factory(owner_id)),
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/restaurants/{paid_order.restaurant_id}/orders/{paid_order.id}/preparing",
            headers=bearer(token_factory(owner_id)),
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/restaurants/{paid_order.restaurant_id}/orders/{paid_order.id}/ready",
            headers=bearer(token_factory(owner_id)),
        ).status_code
        == 200
    )
    assert (
        client.post(
            f"/restaurants/{paid_order.restaurant_id}/orders/{paid_order.id}/complete-pickup",
            headers=bearer(token_factory(owner_id)),
        ).status_code
        == 200
    )
