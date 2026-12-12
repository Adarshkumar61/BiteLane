"""Phase J end-to-end customer order journey and payment/pickup invariant tests."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import hmac
import json
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from app.api import payments as payments_api
from app.auth.dependencies import AuthenticatedUser, get_current_user
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.main import create_app
from app.models import (
    CommissionLedger,
    MenuCategory,
    MenuItem,
    Order,
    OrderLocationType,
    OrderStatus,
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
from app.services.pickup_verification import decrypt_pickup_code
from app.services.razorpay_client import RazorpayClient


class _MockTransportRazorpayState:
    def __init__(self) -> None:
        self.order_counter = 0
        self.order_id = "order_rzp_test_001"
        self.payment_status = "captured"
        self.payment_amount_paise = 0
        self.payment_currency = "INR"
        self.payment_order_id: str | None = None
        self.raise_timeout_on_fetch = False


def _checkout_signature(secret: str, order_id: str, payment_id: str) -> str:
    return hmac.new(
        secret.encode("utf-8"),
        f"{order_id}|{payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


@pytest.fixture()
def phase_j_e2e_env(tmp_path: Path):
    db_path = tmp_path / "phase_j_e2e.sqlite"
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
    rzp_state = _MockTransportRazorpayState()
    test_settings = Settings(
        app_env="test",
        razorpay_key_id="rzp_test_public_only",
        razorpay_key_secret="rzp_test_server_secret_never_exposed",
        razorpay_webhook_secret="rzp_test_webhook_secret_only",
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/v1/orders":
            rzp_state.order_counter += 1
            rzp_state.order_id = f"order_rzp_test_{rzp_state.order_counter:03d}"
            req_body = json.loads(request.content.decode("utf-8"))
            return httpx.Response(
                200,
                json={
                    "id": rzp_state.order_id,
                    "amount": req_body["amount"],
                    "currency": req_body["currency"],
                    "receipt": req_body["receipt"],
                },
            )
        if request.method == "GET" and request.url.path.startswith("/v1/payments/"):
            if rzp_state.raise_timeout_on_fetch:
                raise httpx.ReadTimeout("Simulated Razorpay timeout")
            payment_id = request.url.path.rsplit("/", 1)[-1]
            return httpx.Response(
                200,
                json={
                    "id": payment_id,
                    "order_id": rzp_state.payment_order_id or rzp_state.order_id,
                    "amount": rzp_state.payment_amount_paise,
                    "currency": rzp_state.payment_currency,
                    "status": rzp_state.payment_status,
                },
            )
        raise AssertionError(f"Unexpected Razorpay call: {request.method} {request.url}")

    razorpay_client = RazorpayClient(
        key_id=test_settings.razorpay_key_id or "",
        key_secret=test_settings.razorpay_key_secret or "",
        transport=httpx.MockTransport(_handler),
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

    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "session_factory": session_factory,
                "state": state,
                "rzp_state": rzp_state,
                "settings": test_settings,
            }
    finally:
        app.dependency_overrides.clear()
        razorpay_client.close()
        engine.dispose()


def _seed_user(session: Session, *, role: str = ProfileRole.CUSTOMER.value, phone: str = "+919876543210") -> UUID:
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


def _seed_vendor_with_menu(session: Session, *, staff_id: UUID, owner_id: UUID) -> tuple[Restaurant, MenuItem, MenuItem]:
    restaurant = Restaurant(
        name="Campus Mart",
        slug="campus-mart",
        vendor_type=VendorType.SHOP.value,
        description="Snacks and cold drinks",
        address="Block A",
        status=RestaurantStatus.APPROVED.value,
    )
    session.add(restaurant)
    session.flush()
    session.add_all(
        [
            RestaurantMember(
                restaurant_id=restaurant.id,
                user_id=owner_id,
                role=RestaurantMemberRole.OWNER.value,
            ),
            RestaurantMember(
                restaurant_id=restaurant.id,
                user_id=staff_id,
                role=RestaurantMemberRole.STAFF.value,
            ),
        ]
    )
    cat = MenuCategory(restaurant_id=restaurant.id, name="Maggi & Snacks", display_order=1, is_active=True)
    session.add(cat)
    session.flush()
    available_item = MenuItem(
        restaurant_id=restaurant.id,
        category_id=cat.id,
        name="Hot Prepared Masala Maggi",
        price=Decimal("40.00"),
        is_available=True,
    )
    unavailable_item = MenuItem(
        restaurant_id=restaurant.id,
        category_id=cat.id,
        name="Cold Coffee",
        price=Decimal("50.00"),
        is_available=False,
    )
    session.add_all([available_item, unavailable_item])
    session.commit()
    return restaurant, available_item, unavailable_item


@pytest.mark.parametrize(
    ("location_type", "customer_location", "instructions"),
    [
        ("campus", "Hostel 4 Gate", "No chili oil"),
        ("outside", "Opposite East Gate, Main Road", "Call at gate"),
    ],
)
def test_full_end_to_end_customer_order_journey_campus_and_outside(
    phase_j_e2e_env,
    location_type: str,
    customer_location: str,
    instructions: str,
) -> None:
    client: TestClient = phase_j_e2e_env["client"]
    session_factory = phase_j_e2e_env["session_factory"]
    state: dict[str, Any] = phase_j_e2e_env["state"]
    rzp_state: _MockTransportRazorpayState = phase_j_e2e_env["rzp_state"]
    settings: Settings = phase_j_e2e_env["settings"]

    with session_factory() as session:
        customer_id = _seed_user(session, phone="+919876543210")
        other_customer_id = _seed_user(session, phone="+919876543211")
        owner_id = _seed_user(session)
        staff_id = _seed_user(session)
        restaurant, maggi, cold_coffee = _seed_vendor_with_menu(
            session,
            owner_id=owner_id,
            staff_id=staff_id,
        )
        restaurant_id = restaurant.id
        maggi_id = maggi.id
        cold_coffee_id = cold_coffee.id

    # 1. Public discovery & menu inspection work without authentication.
    discovery = client.get("/public/restaurants?vendor_type=shop")
    assert discovery.status_code == 200
    assert [entry["slug"] for entry in discovery.json()] == ["campus-mart"]

    menu = client.get("/public/restaurants/campus-mart?include_unavailable=true")
    assert menu.status_code == 200
    items_by_id = {item["id"]: item for item in menu.json()["categories"][0]["items"]}
    assert items_by_id[str(maggi_id)]["is_available"] is True
    assert items_by_id[str(cold_coffee_id)]["is_available"] is False

    # 2. Customer creates order (unavailable rejected; tampered prices rejected; idempotency safe).
    state["user_id"] = customer_id
    unavailable_order = client.post(
        "/orders",
        json={
            "restaurant_slug": "campus-mart",
            "items": [{"menu_item_id": str(cold_coffee_id), "quantity": 1}],
            "order_location_type": location_type,
            "customer_location": customer_location,
        },
        headers={"Idempotency-Key": f"unavail-{location_type}"},
    )
    assert unavailable_order.status_code == 409

    tampered = client.post(
        "/orders",
        json={
            "restaurant_slug": "campus-mart",
            "items": [{"menu_item_id": str(maggi_id), "quantity": 2}],
            "order_location_type": location_type,
            "customer_location": customer_location,
            "total_amount": "1.00",
        },
        headers={"Idempotency-Key": f"tamper-{location_type}"},
    )
    assert tampered.status_code == 422

    order_key = f"e2e-order-{location_type}"
    order_res = client.post(
        "/orders",
        json={
            "restaurant_slug": "campus-mart",
            "items": [{"menu_item_id": str(maggi_id), "quantity": 2}],
            "order_location_type": location_type,
            "customer_location": customer_location,
            "special_instructions": instructions,
        },
        headers={"Idempotency-Key": order_key},
    )
    assert order_res.status_code == 201
    order_json = order_res.json()
    order_id = UUID(order_json["id"])
    assert order_json["subtotal"] == "80.00"
    assert order_json["commission_amount"] == "4.00"
    assert order_json["restaurant_amount"] == "76.00"
    assert order_json["total_amount"] == "80.00"
    assert order_json["order_location_type"] == location_type
    assert order_json["customer_location"] == customer_location
    assert order_json["special_instructions"] == instructions
    assert order_json["order_status"] == OrderStatus.PENDING_ACCEPTANCE.value
    assert order_json["payment_status"] == PaymentStatus.PENDING.value

    replay_res = client.post(
        "/orders",
        json={
            "restaurant_slug": "campus-mart",
            "items": [{"menu_item_id": str(maggi_id), "quantity": 2}],
            "order_location_type": location_type,
            "customer_location": customer_location,
            "special_instructions": instructions,
        },
        headers={"Idempotency-Key": order_key},
    )
    assert replay_res.status_code == 200
    assert replay_res.json()["id"] == str(order_id)

    # 3. Payment attempt & Razorpay verification (only public key reaches frontend; 5% commission posted once).
    rzp_state.payment_amount_paise = 8000
    start_res = client.post(
        f"/orders/{order_id}/payments",
        headers={"Idempotency-Key": f"pay-attempt-{location_type}"},
    )
    assert start_res.status_code == 201
    start_json = start_res.json()
    assert start_json["checkout"]["key"] == settings.razorpay_key_id
    assert start_json["checkout"]["amount"] == 8000
    assert settings.razorpay_key_secret not in start_res.text

    payment_id = start_json["id"]
    provider_order_id = start_json["checkout"]["order_id"]
    provider_payment_id = "pay_rzp_captured_001"
    sig = _checkout_signature(
        settings.razorpay_key_secret or "",
        provider_order_id,
        provider_payment_id,
    )
    verify_res = client.post(
        f"/orders/{order_id}/payments/{payment_id}/verify",
        json={
            "razorpay_order_id": provider_order_id,
            "razorpay_payment_id": provider_payment_id,
            "razorpay_signature": sig,
        },
    )
    assert verify_res.status_code == 200
    verify_json = verify_res.json()
    assert verify_json["attempt_status"] == PaymentStatus.SUCCESS.value
    assert verify_json["order_payment_status"] == PaymentStatus.SUCCESS.value
    # Payment does NOT auto-accept the order.
    assert verify_json["order_status"] == OrderStatus.PENDING_ACCEPTANCE.value

    with session_factory() as session:
        commissions = list(
            session.scalars(select(CommissionLedger).where(CommissionLedger.order_id == order_id)).all()
        )
        assert len(commissions) == 1
        assert commissions[0].amount == Decimal("4.00")

    # 4. Restaurant inbox, privacy protection, and authorized lifecycle transitions.
    state["user_id"] = staff_id
    inbox_res = client.get(f"/restaurants/{restaurant_id}/orders")
    assert inbox_res.status_code == 200
    assert len(inbox_res.json()) == 1
    inbox_order = inbox_res.json()[0]
    assert inbox_order["order_location_type"] == location_type
    assert inbox_order["customer_location"] == customer_location
    assert inbox_order["special_instructions"] == instructions
    assert "+919876543210" not in inbox_res.text
    assert "pickup_code" not in inbox_order

    accept_res = client.post(f"/restaurants/{restaurant_id}/orders/{order_id}/accept")
    assert accept_res.status_code == 200
    assert accept_res.json()["order_status"] == OrderStatus.ACCEPTED.value

    prep_res = client.post(f"/restaurants/{restaurant_id}/orders/{order_id}/preparing")
    assert prep_res.status_code == 200
    assert prep_res.json()["order_status"] == OrderStatus.PREPARING.value

    ready_res = client.post(f"/restaurants/{restaurant_id}/orders/{order_id}/ready")
    assert ready_res.status_code == 200
    assert ready_res.json()["order_status"] == OrderStatus.READY_FOR_PICKUP.value
    assert "pickup_code" not in ready_res.json()

    # 5. Customer retrieves 4-digit pickup code (blocked for unrelated customer).
    state["user_id"] = other_customer_id
    assert client.get(f"/orders/{order_id}/pickup-code").status_code == 404

    state["user_id"] = customer_id
    code_res = client.get(f"/orders/{order_id}/pickup-code")
    assert code_res.status_code == 200
    pickup_code = code_res.json()["pickup_code"]
    assert pickup_code is not None and len(pickup_code) == 4 and pickup_code.isdigit()

    # 6. Staff verifies pickup code (wrong rejected -> correct completes -> duplicate blocked).
    state["user_id"] = staff_id
    wrong_code = "0001" if pickup_code != "0001" else "0002"
    wrong_res = client.post(
        f"/restaurants/{restaurant_id}/orders/{order_id}/verify-pickup",
        json={"pickup_code": wrong_code},
    )
    assert wrong_res.status_code == 400

    ok_verify = client.post(
        f"/restaurants/{restaurant_id}/orders/{order_id}/verify-pickup",
        json={"pickup_code": pickup_code},
    )
    assert ok_verify.status_code == 200
    assert ok_verify.json()["order_status"] == OrderStatus.COMPLETED.value

    dup_verify = client.post(
        f"/restaurants/{restaurant_id}/orders/{order_id}/verify-pickup",
        json={"pickup_code": pickup_code},
    )
    assert dup_verify.status_code == 409

    # 7. Customer sees Completed status and redeemed timestamp, with pickup_code cleared.
    state["user_id"] = customer_id
    final_order = client.get(f"/orders/{order_id}")
    assert final_order.status_code == 200
    final_json = final_order.json()
    assert final_json["order_status"] == OrderStatus.COMPLETED.value
    assert final_json["pickup_code"] is None
    assert final_json["pickup_code_redeemed_at"] is not None


def test_ambiguous_provider_timeout_and_provider_order_mismatch_during_verify(
    phase_j_e2e_env,
) -> None:
    client: TestClient = phase_j_e2e_env["client"]
    session_factory = phase_j_e2e_env["session_factory"]
    state: dict[str, Any] = phase_j_e2e_env["state"]
    rzp_state: _MockTransportRazorpayState = phase_j_e2e_env["rzp_state"]
    settings: Settings = phase_j_e2e_env["settings"]

    with session_factory() as session:
        customer_id = _seed_user(session)
        owner_id = _seed_user(session)
        staff_id = _seed_user(session)
        _rest, maggi, _unavail = _seed_vendor_with_menu(session, owner_id=owner_id, staff_id=staff_id)
        maggi_id = maggi.id

    state["user_id"] = customer_id
    order_id = client.post(
        "/orders",
        json={
            "restaurant_slug": "campus-mart",
            "items": [{"menu_item_id": str(maggi_id), "quantity": 1}],
            "order_location_type": "campus",
            "customer_location": "Library Gate",
        },
        headers={"Idempotency-Key": "timeout-order-key"},
    ).json()["id"]

    rzp_state.payment_amount_paise = 4000
    start_json = client.post(
        f"/orders/{order_id}/payments",
        headers={"Idempotency-Key": "timeout-pay-key"},
    ).json()
    provider_order_id = start_json["checkout"]["order_id"]
    payment_id = start_json["id"]
    provider_payment_id = "pay_timeout_test"
    sig = _checkout_signature(settings.razorpay_key_secret or "", provider_order_id, provider_payment_id)

    # Ambiguous Razorpay fetch timeout returns 202 Pending without confirming payment or commission.
    rzp_state.raise_timeout_on_fetch = True
    timeout_res = client.post(
        f"/orders/{order_id}/payments/{payment_id}/verify",
        json={
            "razorpay_order_id": provider_order_id,
            "razorpay_payment_id": provider_payment_id,
            "razorpay_signature": sig,
        },
    )
    assert timeout_res.status_code == 202
    assert timeout_res.json()["attempt_status"] == PaymentStatus.PENDING.value
    assert timeout_res.json()["order_payment_status"] == PaymentStatus.PENDING.value

    # Fetched provider payment bound to a different Razorpay order ID is rejected even with valid signature shape.
    rzp_state.raise_timeout_on_fetch = False
    rzp_state.payment_order_id = "order_other_unrelated"
    mismatch_res = client.post(
        f"/orders/{order_id}/payments/{payment_id}/verify",
        json={
            "razorpay_order_id": provider_order_id,
            "razorpay_payment_id": provider_payment_id,
            "razorpay_signature": sig,
        },
    )
    assert mismatch_res.status_code == 400
    with session_factory() as session:
        assert session.scalars(select(CommissionLedger)).all() == []
