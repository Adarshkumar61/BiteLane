from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.api import admin as admin_api
from app.api import restaurant_orders as restaurant_orders_api
from app.api import restaurants as restaurants_api
from app.auth.dependencies import (
    AuthenticatedUser,
    get_current_user,
)
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.models import (
    CommissionLedger,
    MenuCategory,
    MenuItem,
    Order,
    OrderItem,
    OrderLocationType,
    OrderStatus,
    OrderStatusHistory,
    Payment,
    PaymentProvider,
    PaymentStatus,
    PickupVerification,
    PickupVerificationEvent,
    Profile,
    ProfileRole,
    RazorpayWebhookEvent,
    RazorpayWebhookOutcome,
    Refund,
    RefundSource,
    RefundStatus,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
)


@pytest.fixture
def phase_i_env(tmp_path: Path):
    db_path = tmp_path / "phase_i.db"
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
        expire_on_commit=False,
        future=True,
    )

    state: dict[str, UUID] = {}

    app = FastAPI()
    app.include_router(restaurants_api.router)
    app.include_router(restaurant_orders_api.router)
    app.include_router(admin_api.router)

    def override_get_db():
        with session_factory() as session:
            yield session

    def override_get_settings() -> Settings:
        return Settings(app_env="test")

    def override_current_user() -> AuthenticatedUser:
        return AuthenticatedUser(id=state["user_id"])

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = override_get_settings
    app.dependency_overrides[get_current_user] = override_current_user

    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "session_factory": session_factory,
                "state": state,
            }
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_restaurant_summary_returns_verified_order_and_menu_counts_isolated_by_member(phase_i_env) -> None:
    session_factory = phase_i_env["session_factory"]
    client: TestClient = phase_i_env["client"]
    state: dict[str, UUID] = phase_i_env["state"]

    owner_id = uuid4()
    other_owner_id = uuid4()
    customer_id = uuid4()
    rest_a_id = uuid4()
    rest_b_id = uuid4()

    with session_factory() as session:
        owner = Profile(
            id=owner_id,
            full_name="Owner One",
            email="owner1@example.com",
            role=ProfileRole.CUSTOMER.value,
            profile_completed_at=datetime.now(timezone.utc),
        )
        other_owner = Profile(
            id=other_owner_id,
            full_name="Owner Two",
            email="owner2@example.com",
            role=ProfileRole.CUSTOMER.value,
            profile_completed_at=datetime.now(timezone.utc),
        )
        customer = Profile(
            id=customer_id,
            full_name="Customer One",
            email="cust1@example.com",
            role=ProfileRole.CUSTOMER.value,
            profile_completed_at=datetime.now(timezone.utc),
        )
        rest_a = Restaurant(
            id=rest_a_id,
            name="Alpha Cafe",
            slug="alpha-cafe",
            status=RestaurantStatus.APPROVED.value,
        )
        rest_b = Restaurant(
            id=rest_b_id,
            name="Beta Kitchen",
            slug="beta-kitchen",
            status=RestaurantStatus.APPROVED.value,
        )
        session.add_all([owner, other_owner, customer, rest_a, rest_b])
        session.flush()
        session.add_all(
            [
                RestaurantMember(
                    restaurant_id=rest_a_id,
                    user_id=owner_id,
                    role=RestaurantMemberRole.OWNER.value,
                ),
                RestaurantMember(
                    restaurant_id=rest_b_id,
                    user_id=other_owner_id,
                    role=RestaurantMemberRole.OWNER.value,
                ),
            ]
        )
        cat = MenuCategory(restaurant_id=rest_a_id, name="Bowls", display_order=0)
        session.add(cat)
        session.flush()
        session.add_all(
            [
                MenuItem(
                    restaurant_id=rest_a_id,
                    category_id=cat.id,
                    name="Bowl 1",
                    price=Decimal("100.00"),
                    is_available=True,
                ),
                MenuItem(
                    restaurant_id=rest_a_id,
                    category_id=cat.id,
                    name="Bowl 2",
                    price=Decimal("120.00"),
                    is_available=False,
                ),
            ]
        )

        paid_pending = Order(
            id=uuid4(),
            order_number="BL-I-1",
            customer_id=customer_id,
            restaurant_id=rest_a_id,
            subtotal=Decimal("100.00"),
            commission_amount=Decimal("5.00"),
            restaurant_amount=Decimal("95.00"),
            total_amount=Decimal("100.00"),
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.SUCCESS.value,
            order_location_type=OrderLocationType.CAMPUS.value,
            customer_location="Hostel 1",
            paid_at=datetime.now(timezone.utc),
        )
        unpaid_order = Order(
            id=uuid4(),
            order_number="BL-I-UNPAID",
            customer_id=customer_id,
            restaurant_id=rest_a_id,
            subtotal=Decimal("100.00"),
            commission_amount=Decimal("5.00"),
            restaurant_amount=Decimal("95.00"),
            total_amount=Decimal("100.00"),
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.PENDING.value,
            order_location_type=OrderLocationType.CAMPUS.value,
            customer_location="Hostel 1",
        )
        cancelled_refunded = Order(
            id=uuid4(),
            order_number="BL-I-REFUND",
            customer_id=customer_id,
            restaurant_id=rest_a_id,
            subtotal=Decimal("100.00"),
            commission_amount=Decimal("5.00"),
            restaurant_amount=Decimal("95.00"),
            total_amount=Decimal("100.00"),
            order_status=OrderStatus.CANCELLED.value,
            payment_status=PaymentStatus.REFUNDED.value,
            order_location_type=OrderLocationType.CAMPUS.value,
            customer_location="Hostel 1",
            paid_at=datetime.now(timezone.utc),
        )
        other_rest_order = Order(
            id=uuid4(),
            order_number="BL-I-OTHER",
            customer_id=customer_id,
            restaurant_id=rest_b_id,
            subtotal=Decimal("100.00"),
            commission_amount=Decimal("5.00"),
            restaurant_amount=Decimal("95.00"),
            total_amount=Decimal("100.00"),
            order_status=OrderStatus.READY_FOR_PICKUP.value,
            payment_status=PaymentStatus.SUCCESS.value,
            order_location_type=OrderLocationType.CAMPUS.value,
            customer_location="Hostel 2",
            paid_at=datetime.now(timezone.utc),
        )
        session.add_all([paid_pending, unpaid_order, cancelled_refunded, other_rest_order])
        session.flush()
        session.add_all(
            [
                Payment(
                    order_id=paid_pending.id,
                    provider=PaymentProvider.RAZORPAY.value,
                    provider_order_id="order_p1",
                    provider_payment_id="pay_p1",
                    provider_amount=Decimal("100.00"),
                    provider_currency="INR",
                    amount=Decimal("100.00"),
                    currency="INR",
                    status=PaymentStatus.SUCCESS.value,
                    idempotency_key="idem-p1",
                ),
                Payment(
                    order_id=cancelled_refunded.id,
                    provider=PaymentProvider.RAZORPAY.value,
                    provider_order_id="order_p2",
                    provider_payment_id="pay_p2",
                    provider_amount=Decimal("100.00"),
                    provider_currency="INR",
                    amount=Decimal("100.00"),
                    currency="INR",
                    status=PaymentStatus.REFUNDED.value,
                    idempotency_key="idem-p2",
                ),
                Payment(
                    order_id=other_rest_order.id,
                    provider=PaymentProvider.RAZORPAY.value,
                    provider_order_id="order_p3",
                    provider_payment_id="pay_p3",
                    provider_amount=Decimal("100.00"),
                    provider_currency="INR",
                    amount=Decimal("100.00"),
                    currency="INR",
                    status=PaymentStatus.SUCCESS.value,
                    idempotency_key="idem-p3",
                ),
            ]
        )
        session.commit()

    state["user_id"] = owner_id
    summary_res = client.get("/restaurants/mine/summary")
    assert summary_res.status_code == 200
    assert summary_res.headers["cache-control"] == "no-store, private"
    rows = summary_res.json()
    assert len(rows) == 1
    assert rows[0]["id"] == str(rest_a_id)
    # Unpaid order is excluded; only verified paid order counts.
    assert rows[0]["pending_acceptance_count"] == 1
    assert rows[0]["ready_for_pickup_count"] == 0
    assert rows[0]["available_menu_items"] == 1
    assert rows[0]["total_menu_items"] == 2

    # Cancelled + refunded orders appear in the restaurant cancelled filter tab cleanly.
    cancelled_list = client.get(f"/restaurants/{rest_a_id}/orders?order_status=cancelled")
    assert cancelled_list.status_code == 200
    assert [row["order_number"] for row in cancelled_list.json()] == ["BL-I-REFUND"]

    # Tenant isolation: owner_id cannot read rest_b_id orders.
    forbidden_res = client.get(f"/restaurants/{rest_b_id}/orders")
    assert forbidden_res.status_code == 404


def test_admin_workspace_endpoints_enforce_role_boundaries_redaction_and_ledger_truth(phase_i_env) -> None:
    session_factory = phase_i_env["session_factory"]
    client: TestClient = phase_i_env["client"]
    state: dict[str, UUID] = phase_i_env["state"]

    admin_id = uuid4()
    customer_id = uuid4()
    rest_id = uuid4()
    order_id = uuid4()
    payment_id = uuid4()

    with session_factory() as session:
        admin = Profile(
            id=admin_id,
            full_name="Admin Ops",
            email="admin@example.com",
            role=ProfileRole.ADMIN.value,
            profile_completed_at=datetime.now(timezone.utc),
        )
        customer = Profile(
            id=customer_id,
            full_name="Asha Rao",
            email="asha@example.com",
            phone="+919876543210",
            default_location_type="campus",
            default_location="Private Hostel Room 42",
            role=ProfileRole.CUSTOMER.value,
            profile_completed_at=datetime.now(timezone.utc),
        )
        rest = Restaurant(
            id=rest_id,
            name="Campus Dosa",
            slug="campus-dosa",
            status=RestaurantStatus.APPROVED.value,
        )
        session.add_all([admin, customer, rest])
        session.flush()
        order = Order(
            id=order_id,
            order_number="BL-ADM-1",
            customer_id=customer_id,
            restaurant_id=rest_id,
            subtotal=Decimal("200.00"),
            commission_amount=Decimal("10.00"),
            restaurant_amount=Decimal("190.00"),
            total_amount=Decimal("200.00"),
            order_status=OrderStatus.COMPLETED.value,
            payment_status=PaymentStatus.SUCCESS.value,
            order_location_type=OrderLocationType.CAMPUS.value,
            customer_location="Private Dorm Door 99",
            paid_at=datetime.now(timezone.utc),
        )
        session.add(order)
        session.flush()
        payment = Payment(
            id=payment_id,
            order_id=order_id,
            provider=PaymentProvider.RAZORPAY.value,
            provider_order_id="order_adm1",
            provider_payment_id="pay_adm1",
            provider_amount=Decimal("200.00"),
            provider_currency="INR",
            amount=Decimal("200.00"),
            currency="INR",
            status=PaymentStatus.SUCCESS.value,
            idempotency_key="idem-adm-1",
        )
        session.add(payment)
        session.flush()
        refund = Refund(
            id=uuid4(),
            payment_id=payment_id,
            order_id=order_id,
            amount=Decimal("50.00"),
            currency="INR",
            status=RefundStatus.PROCESSED.value,
            source=RefundSource.ADMIN_MANUAL.value,
            reason="Partial adjustment test",
            initiated_by=admin_id,
            provider_idempotency_key="refund-idem-1",
        )
        verification = PickupVerification(
            id=uuid4(),
            order_id=order_id,
            code_hash="secret-hash",
            code_ciphertext="secret-cipher",
            expires_at=datetime.now(timezone.utc),
        )
        session.add_all([refund, verification])
        session.flush()
        session.add_all(
            [
                CommissionLedger(
                    order_id=order_id,
                    restaurant_id=rest_id,
                    payment_id=payment_id,
                    entry_type="commission",
                    amount=Decimal("10.00"),
                    description="Order commission",
                ),
                CommissionLedger(
                    order_id=order_id,
                    restaurant_id=rest_id,
                    refund_id=refund.id,
                    entry_type="commission_reversal",
                    amount=Decimal("2.50"),
                    description="Partial reversal",
                ),
                OrderStatusHistory(
                    order_id=order_id,
                    old_status=OrderStatus.READY_FOR_PICKUP.value,
                    new_status=OrderStatus.COMPLETED.value,
                    changed_by=admin_id,
                ),
                PickupVerificationEvent(
                    pickup_verification_id=verification.id,
                    order_id=order_id,
                    event_type="redeemed",
                    actor_id=admin_id,
                ),
                RazorpayWebhookEvent(
                    event_id="evt_adm_1",
                    event_type="payment.captured",
                    payload_sha256="a" * 64,
                    outcome=RazorpayWebhookOutcome.PROCESSED.value,
                ),
            ]
        )
        session.commit()

    # Non-admin customer is strictly rejected across all admin endpoints.
    state["user_id"] = customer_id
    for path in [
        "/admin/overview",
        "/admin/restaurants",
        "/admin/orders",
        "/admin/refunds-and-commissions",
        "/admin/customers",
        "/admin/audit",
    ]:
        assert client.get(path).status_code == 403
    assert client.post(f"/admin/restaurants/{rest_id}/suspend").status_code == 403

    # Admin reads succeed with no-store headers, accurate metrics, and zero secret/PII leakage.
    state["user_id"] = admin_id

    overview = client.get("/admin/overview")
    assert overview.status_code == 200
    assert overview.headers["cache-control"] == "no-store, private"
    ov_data = overview.json()
    assert ov_data["restaurants_by_status"]["approved"] == 1
    assert ov_data["customers"]["total"] == 1
    assert ov_data["commission_summary"]["net_commission"] == "7.50"
    assert ov_data["settlement_status"]["razorpay_route_configured"] is False

    orders_res = client.get("/admin/orders?order_status=completed")
    assert orders_res.status_code == 200
    assert orders_res.headers["cache-control"] == "no-store, private"
    order_payload = orders_res.json()
    assert len(order_payload) == 1
    serialized_order = str(order_payload[0])
    assert "Private Dorm Door 99" not in serialized_order
    assert "secret-hash" not in serialized_order
    assert "secret-cipher" not in serialized_order
    assert "+919876543210" not in serialized_order

    customers_res = client.get("/admin/customers?search=asha")
    assert customers_res.status_code == 200
    cust_payload = customers_res.json()
    assert len(cust_payload) == 1
    assert cust_payload[0]["order_count"] == 1
    assert "+919876543210" not in str(cust_payload[0])
    assert "Private Hostel Room 42" not in str(cust_payload[0])

    refunds_res = client.get("/admin/refunds-and-commissions")
    assert refunds_res.status_code == 200
    assert len(refunds_res.json()["refunds"]) == 1
    assert len(refunds_res.json()["commissions"]) == 2
    assert refunds_res.json()["settlement_status"]["razorpay_route_configured"] is False

    audit_res = client.get("/admin/audit?category=all")
    assert audit_res.status_code == 200
    audit_payload = audit_res.json()
    assert {ev["category"] for ev in audit_payload["events"]} == {
        "order_status",
        "pickup_verification",
        "webhook",
    }
    assert audit_payload["unsupported_sources"]

    # Suspend & reactivate restaurant lifecycle with conflict checks.
    assert client.post(f"/admin/restaurants/{rest_id}/reactivate").status_code == 409
    suspend_res = client.post(f"/admin/restaurants/{rest_id}/suspend")
    assert suspend_res.status_code == 200
    assert suspend_res.json()["status"] == RestaurantStatus.SUSPENDED.value
    assert client.post(f"/admin/restaurants/{rest_id}/suspend").status_code == 409

    reactivate_res = client.post(f"/admin/restaurants/{rest_id}/reactivate")
    assert reactivate_res.status_code == 200
    assert reactivate_res.json()["status"] == RestaurantStatus.APPROVED.value

    assert client.get("/admin/restaurants?limit=101").status_code == 422
