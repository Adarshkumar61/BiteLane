"""Customer order privacy, ownership isolation, and authorization boundary tests."""

from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.api import payments as payments_api
from app.auth.dependencies import AuthenticatedUser, get_current_user
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import create_app
from app.models import (
    MenuItem,
    Order,
    OrderLocationType,
    OrderStatus,
    Payment,
    PaymentStatus,
    PickupVerification,
    Profile,
    ProfileRole,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
    VendorType,
)
from app.models.business import _supabase_auth_users
from app.services.pickup_verification import create_pickup_verification, decrypt_pickup_code
from app.services.razorpay_client import RazorpayClient


@pytest.fixture()
def privacy_env(tmp_path: Path):
    db_path = tmp_path / "customer_privacy.sqlite"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
        future=True,
    )

    @event.listens_for(engine, "connect")
    def _enable_sqlite_fk(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    scoped_engine = engine.execution_options(schema_translate_map={"auth": None})
    Base.metadata.create_all(scoped_engine)
    session_factory = sessionmaker(
        bind=scoped_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )

    state: dict[str, Any] = {"user_id": None}
    test_settings = Settings(
        app_env="test",
        razorpay_key_id="rzp_test_public",
        razorpay_key_secret="rzp_test_secret_privacy",
        razorpay_webhook_secret="rzp_test_webhook_privacy",
    )

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"No provider call expected in privacy test: {request.method} {request.url}")

    razorpay_client = RazorpayClient(
        key_id="rzp_test_public",
        key_secret="rzp_test_secret_privacy",
        transport=httpx.MockTransport(_mock_handler),
    )

    app = create_app()

    def _override_get_db():
        with session_factory() as session:
            yield session

    def _override_get_settings() -> Settings:
        return test_settings

    def _override_current_user() -> AuthenticatedUser:
        return AuthenticatedUser(id=state["user_id"])

    def _override_razorpay_client() -> RazorpayClient:
        return razorpay_client

    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_settings] = _override_get_settings
    app.dependency_overrides[get_current_user] = _override_current_user
    app.dependency_overrides[payments_api.get_razorpay_client] = _override_razorpay_client

    unauth_app = create_app()
    unauth_app.dependency_overrides[get_db] = _override_get_db
    unauth_app.dependency_overrides[get_settings] = _override_get_settings

    try:
        with TestClient(app) as client, TestClient(unauth_app) as anon_client:
            yield {
                "client": client,
                "anon_client": anon_client,
                "session_factory": session_factory,
                "state": state,
                "settings": test_settings,
            }
    finally:
        app.dependency_overrides.clear()
        unauth_app.dependency_overrides.clear()
        razorpay_client.close()
        engine.dispose()


def _create_user(session: Session, *, role: str = ProfileRole.CUSTOMER.value, phone: str) -> UUID:
    user_id = uuid4()
    session.execute(_supabase_auth_users.insert().values(id=user_id))
    session.add(
        Profile(
            id=user_id,
            full_name=f"User {user_id.hex[:6]}",
            email=f"{user_id.hex[:6]}@example.com",
            phone=phone,
            default_location_type="campus",
            default_location="University Main Gate",
            role=role,
            profile_completed_at=datetime.now(timezone.utc),
        )
    )
    session.commit()
    return user_id


def test_strict_customer_order_pickup_and_payment_isolation(privacy_env) -> None:
    client: TestClient = privacy_env["client"]
    anon_client: TestClient = privacy_env["anon_client"]
    session_factory = privacy_env["session_factory"]
    state: dict[str, Any] = privacy_env["state"]
    settings: Settings = privacy_env["settings"]

    with session_factory() as session:
        user_a_id = _create_user(session, phone="+919876543210")
        user_b_id = _create_user(session, phone="+919876543211")
        owner_id = _create_user(session, phone="+919876543212")

        restaurant = Restaurant(
            name="Privacy Cafe",
            slug="privacy-cafe",
            vendor_type=VendorType.SHOP.value,
            status=RestaurantStatus.APPROVED.value,
        )
        other_restaurant = Restaurant(
            name="Unrelated Shop",
            slug="unrelated-shop",
            vendor_type=VendorType.SHOP.value,
            status=RestaurantStatus.APPROVED.value,
        )
        session.add_all([restaurant, other_restaurant])
        session.flush()
        session.add(
            RestaurantMember(
                restaurant_id=restaurant.id,
                user_id=owner_id,
                role=RestaurantMemberRole.OWNER.value,
            )
        )
        item = MenuItem(
            restaurant_id=restaurant.id,
            name="Masala Maggi",
            price=Decimal("40.00"),
            is_available=True,
        )
        session.add(item)
        session.flush()

        order_a = Order(
            order_number="BL-PRIVA1",
            customer_id=user_a_id,
            restaurant_id=restaurant.id,
            subtotal=Decimal("40.00"),
            commission_amount=Decimal("2.00"),
            restaurant_amount=Decimal("38.00"),
            total_amount=Decimal("40.00"),
            order_status=OrderStatus.READY_FOR_PICKUP.value,
            payment_status=PaymentStatus.SUCCESS.value,
            order_location_type=OrderLocationType.CAMPUS.value,
            customer_location="Hostel 4 Gate",
            idempotency_key="priv-order-a",
            idempotency_payload_hash="a" * 64,
        )
        order_b = Order(
            order_number="BL-PRIVB1",
            customer_id=user_b_id,
            restaurant_id=restaurant.id,
            subtotal=Decimal("40.00"),
            commission_amount=Decimal("2.00"),
            restaurant_amount=Decimal("38.00"),
            total_amount=Decimal("40.00"),
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.PENDING.value,
            order_location_type=OrderLocationType.OUTSIDE.value,
            customer_location="East Gate",
            idempotency_key="priv-order-b",
            idempotency_payload_hash="b" * 64,
        )
        session.add_all([order_a, order_b])
        session.flush()

        payment_a = Payment(
            order_id=order_a.id,
            provider="razorpay",
            amount=Decimal("40.00"),
            currency="INR",
            status=PaymentStatus.SUCCESS.value,
            provider_order_id="order_rzp_priv_a",
            provider_payment_id="pay_rzp_priv_a",
            provider_amount=Decimal("40.00"),
            provider_currency="INR",
            idempotency_key="priv-pay-a",
            idempotency_payload_hash="c" * 64,
        )
        session.add(payment_a)
        session.flush()

        verification_a = create_pickup_verification(
            session,
            order_id=order_a.id,
            settings=settings,
            actor_id=owner_id,
            now=datetime.now(timezone.utc),
        )
        session.commit()

        order_a_id = order_a.id
        order_b_id = order_b.id
        payment_a_id = payment_a.id
        restaurant_id = restaurant.id
        expected_code_a = decrypt_pickup_code(order_a.id, verification_a.code_ciphertext, settings)

    # 1 & 8. Legitimate User A accesses own order, order history, pickup code, and payment attempt.
    state["user_id"] = user_a_id
    assert client.get(f"/orders/{order_a_id}").status_code == 200
    assert [row["id"] for row in client.get("/orders/mine").json()] == [str(order_a_id)]
    code_res = client.get(f"/orders/{order_a_id}/pickup-code")
    assert code_res.status_code == 200
    assert code_res.json()["pickup_code"] == expected_code_a
    pay_res = client.get(f"/orders/{order_a_id}/payments/{payment_a_id}")
    assert pay_res.status_code == 200
    assert pay_res.json()["order_id"] == str(order_a_id)

    # 2, 3, 4, 5. User B cannot access User A's order, pickup code, payment attempt, or order history.
    state["user_id"] = user_b_id
    assert client.get(f"/orders/{order_a_id}").status_code == 404
    assert client.get(f"/orders/{order_a_id}/pickup-code").status_code == 404
    assert client.get(f"/orders/{order_a_id}/payments/{payment_a_id}").status_code == 404
    assert client.post(
        f"/orders/{order_a_id}/payments",
        headers={"Idempotency-Key": "cross-user-pay"},
    ).status_code == 404
    assert [row["id"] for row in client.get("/orders/mine").json()] == [str(order_b_id)]

    # 6. Unauthenticated requests cannot access private customer order resources.
    assert anon_client.get("/orders/mine").status_code == 401
    assert anon_client.get(f"/orders/{order_a_id}").status_code == 401
    assert anon_client.get(f"/orders/{order_a_id}/pickup-code").status_code == 401
    assert anon_client.get(f"/orders/{order_a_id}/payments/{payment_a_id}").status_code == 401
    assert anon_client.post(
        "/orders",
        json={
            "restaurant_slug": "privacy-cafe",
            "items": [{"menu_item_id": str(uuid4()), "quantity": 1}],
            "order_location_type": "campus",
            "customer_location": "Hostel 1",
        },
        headers={"Idempotency-Key": "anon-order"},
    ).status_code == 401

    # 7. Restaurant owner cannot access customer-private order/pickup/payment endpoints nor read phone/pickup code on restaurant APIs.
    state["user_id"] = owner_id
    assert client.get(f"/orders/{order_a_id}").status_code == 404
    assert client.get(f"/orders/{order_a_id}/pickup-code").status_code == 404
    assert client.get(f"/orders/{order_a_id}/payments/{payment_a_id}").status_code == 404
    rest_order_res = client.get(f"/restaurants/{restaurant_id}/orders/{order_a_id}")
    assert rest_order_res.status_code == 200
    assert "+919876543210" not in rest_order_res.text
    assert expected_code_a not in str(rest_order_res.json().get("pickup_code", ""))
    assert "pickup_code" not in rest_order_res.json()


def test_modified_cart_creates_separate_order_without_mutating_existing_order_snapshot(privacy_env) -> None:
    client: TestClient = privacy_env["client"]
    session_factory = privacy_env["session_factory"]
    state: dict[str, Any] = privacy_env["state"]

    with session_factory() as session:
        customer_id = _create_user(session, phone="+919876543219")
        restaurant = Restaurant(
            name="Snapshot Cafe",
            slug="snapshot-cafe",
            vendor_type=VendorType.SHOP.value,
            status=RestaurantStatus.APPROVED.value,
        )
        session.add(restaurant)
        session.flush()
        item = MenuItem(
            restaurant_id=restaurant.id,
            name="Masala Maggi",
            price=Decimal("40.00"),
            is_available=True,
        )
        session.add(item)
        session.commit()
        item_id = item.id

    state["user_id"] = customer_id
    first_order_res = client.post(
        "/orders",
        json={
            "restaurant_slug": "snapshot-cafe",
            "items": [{"menu_item_id": str(item_id), "quantity": 1}],
            "order_location_type": "campus",
            "customer_location": "Main Gate",
        },
        headers={"Idempotency-Key": "snap-order-1"},
    )
    assert first_order_res.status_code == 201
    first_order_id = first_order_res.json()["id"]

    # Reusing the same idempotency key for a modified cart fails safely (no silent update).
    conflict_res = client.post(
        "/orders",
        json={
            "restaurant_slug": "snapshot-cafe",
            "items": [{"menu_item_id": str(item_id), "quantity": 2}],
            "order_location_type": "outside",
            "customer_location": "East Gate",
        },
        headers={"Idempotency-Key": "snap-order-1"},
    )
    assert conflict_res.status_code == 409

    # A modified cart with a fresh idempotency key creates an independent order while Order 1 remains immutable.
    second_order_res = client.post(
        "/orders",
        json={
            "restaurant_slug": "snapshot-cafe",
            "items": [{"menu_item_id": str(item_id), "quantity": 2}],
            "order_location_type": "outside",
            "customer_location": "East Gate",
        },
        headers={"Idempotency-Key": "snap-order-2"},
    )
    assert second_order_res.status_code == 201
    assert second_order_res.json()["id"] != first_order_id
    assert second_order_res.json()["subtotal"] == "80.00"
    assert second_order_res.json()["order_location_type"] == "outside"
    assert second_order_res.json()["customer_location"] == "East Gate"

    first_snapshot = client.get(f"/orders/{first_order_id}").json()
    assert first_snapshot["subtotal"] == "40.00"
    assert first_snapshot["order_location_type"] == "campus"
    assert first_snapshot["customer_location"] == "Main Gate"
    assert first_snapshot["items"][0]["quantity"] == 1
