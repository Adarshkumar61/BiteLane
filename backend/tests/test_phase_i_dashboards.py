from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import Session, sessionmaker

from app.api import admin as admin_api
from app.api import admin_restaurant_applications as admin_apps_api
from app.api import payments as payments_api
from app.api import refunds as refunds_api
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
    AdminAuditLog,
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
from app.services.razorpay_client import RazorpayRefund


class FakeRazorpayRefundClient:
    def __init__(self, status_value: str = "processed") -> None:
        self.status_value = status_value
        self.calls: list[dict[str, object]] = []

    def create_refund(
        self,
        *,
        payment_id: str,
        amount_paise: int,
        idempotency_key: str,
    ) -> RazorpayRefund:
        self.calls.append(
            {
                "payment_id": payment_id,
                "amount_paise": amount_paise,
                "idempotency_key": idempotency_key,
            }
        )
        return RazorpayRefund(
            id=f"rfnd_{len(self.calls):06d}",
            payment_id=payment_id,
            amount=amount_paise,
            currency="INR",
            status=self.status_value,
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
    fake_razorpay = FakeRazorpayRefundClient()

    app = FastAPI()
    app.include_router(restaurants_api.router)
    app.include_router(restaurant_orders_api.router)
    app.include_router(admin_api.router)
    app.include_router(admin_apps_api.router)
    app.include_router(refunds_api.router)

    def override_get_db():
        with session_factory() as session:
            yield session

    def override_get_settings() -> Settings:
        return Settings(app_env="test")

    def override_current_user() -> AuthenticatedUser:
        return AuthenticatedUser(id=state["user_id"])

    def override_razorpay_client():
        return fake_razorpay

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = override_get_settings
    app.dependency_overrides[get_current_user] = override_current_user
    app.dependency_overrides[payments_api.get_razorpay_client] = override_razorpay_client

    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "session_factory": session_factory,
                "state": state,
                "fake_razorpay": fake_razorpay,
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
    assert audit_res.headers["cache-control"] == "no-store, private"
    audit_payload = audit_res.json()
    assert {ev["category"] for ev in audit_payload["events"]} == {
        "order_status",
        "pickup_verification",
        "webhook",
    }
    assert "AdminAuditLog" in audit_payload["supported_sources"]
    assert audit_payload["unsupported_sources"] == []
    assert "0013_admin_audit_logs" in audit_payload["historical_gap_notice"]

    # Suspend & reactivate restaurant lifecycle with conflict checks and persisted audit rows.
    assert client.post(f"/admin/restaurants/{rest_id}/reactivate").status_code == 409
    suspend_res = client.post(f"/admin/restaurants/{rest_id}/suspend")
    assert suspend_res.status_code == 200
    assert suspend_res.json()["status"] == RestaurantStatus.SUSPENDED.value
    assert client.post(f"/admin/restaurants/{rest_id}/suspend").status_code == 409

    reactivate_res = client.post(f"/admin/restaurants/{rest_id}/reactivate")
    assert reactivate_res.status_code == 200
    assert reactivate_res.json()["status"] == RestaurantStatus.APPROVED.value

    admin_actions = client.get("/admin/audit?category=admin_action")
    assert admin_actions.status_code == 200
    action_names = [ev["event_name"] for ev in admin_actions.json()["events"]]
    # Failed 409 calls produced zero audit records; only the two succeeded transitions are logged.
    assert sorted(action_names) == ["restaurant.reactivate", "restaurant.suspend"]

    assert client.get("/admin/restaurants?limit=101").status_code == 422


def test_admin_refund_eligibility_retry_invariants_headers_and_persistent_audit(phase_i_env) -> None:
    session_factory = phase_i_env["session_factory"]
    client: TestClient = phase_i_env["client"]
    state: dict[str, UUID] = phase_i_env["state"]
    fake_razorpay: FakeRazorpayRefundClient = phase_i_env["fake_razorpay"]

    admin_id = uuid4()
    customer_id = uuid4()
    rest_id = uuid4()
    pending_app_approve_id = uuid4()
    pending_app_reject_id = uuid4()

    eligible_order_id = uuid4()
    completed_order_id = uuid4()
    recon_payment_order_id = uuid4()
    pending_retry_order_id = uuid4()
    broken_pending_order_id = uuid4()

    with session_factory() as session:
        session.add_all(
            [
                Profile(
                    id=admin_id,
                    full_name="Ops Admin",
                    email="ops@example.com",
                    role=ProfileRole.ADMIN.value,
                    profile_completed_at=datetime.now(timezone.utc),
                ),
                Profile(
                    id=customer_id,
                    full_name="Buyer Two",
                    email="buyer2@example.com",
                    role=ProfileRole.CUSTOMER.value,
                    profile_completed_at=datetime.now(timezone.utc),
                ),
                Restaurant(
                    id=rest_id,
                    name="Approved Kitchen",
                    slug="approved-kitchen",
                    status=RestaurantStatus.APPROVED.value,
                ),
                Restaurant(
                    id=pending_app_approve_id,
                    name="Hostel Snacks",
                    slug="hostel-snacks",
                    status=RestaurantStatus.PENDING.value,
                ),
                Restaurant(
                    id=pending_app_reject_id,
                    name="Dorm Cafe",
                    slug="dorm-cafe",
                    status=RestaurantStatus.PENDING.value,
                ),
            ]
        )
        session.flush()

        def make_order(
            order_id: UUID,
            order_number: str,
            order_status_val: str,
            payment_status_val: str,
        ) -> Order:
            return Order(
                id=order_id,
                order_number=order_number,
                customer_id=customer_id,
                restaurant_id=rest_id,
                subtotal=Decimal("100.00"),
                commission_amount=Decimal("5.00"),
                restaurant_amount=Decimal("95.00"),
                total_amount=Decimal("100.00"),
                order_status=order_status_val,
                payment_status=payment_status_val,
                order_location_type=OrderLocationType.CAMPUS.value,
                customer_location="Block B",
                paid_at=datetime.now(timezone.utc),
            )

        orders = [
            make_order(
                eligible_order_id,
                "BL-ELIG-1",
                OrderStatus.PENDING_ACCEPTANCE.value,
                PaymentStatus.SUCCESS.value,
            ),
            make_order(
                completed_order_id,
                "BL-DONE-2",
                OrderStatus.COMPLETED.value,
                PaymentStatus.SUCCESS.value,
            ),
            make_order(
                recon_payment_order_id,
                "BL-RECON-3",
                OrderStatus.PENDING_ACCEPTANCE.value,
                PaymentStatus.RECONCILIATION_REQUIRED.value,
            ),
            make_order(
                pending_retry_order_id,
                "BL-RETRY-4",
                OrderStatus.CANCELLED.value,
                PaymentStatus.SUCCESS.value,
            ),
            make_order(
                broken_pending_order_id,
                "BL-BROKEN-5",
                OrderStatus.COMPLETED.value,
                PaymentStatus.SUCCESS.value,
            ),
        ]
        session.add_all(orders)
        session.flush()

        pay_eligible_id = uuid4()
        pay_completed_id = uuid4()
        pay_recon_id = uuid4()
        pay_retry_id = uuid4()
        pay_broken_id = uuid4()
        retry_refund_id = uuid4()
        broken_refund_id = uuid4()

        session.add_all(
            [
                Payment(
                    id=pay_eligible_id,
                    order_id=eligible_order_id,
                    provider=PaymentProvider.RAZORPAY.value,
                    provider_order_id="order_e1",
                    provider_payment_id="pay_e1",
                    provider_amount=Decimal("100.00"),
                    provider_currency="INR",
                    amount=Decimal("100.00"),
                    currency="INR",
                    status=PaymentStatus.SUCCESS.value,
                    idempotency_key="idem-e1",
                ),
                Payment(
                    id=pay_completed_id,
                    order_id=completed_order_id,
                    provider=PaymentProvider.RAZORPAY.value,
                    provider_order_id="order_c2",
                    provider_payment_id="pay_c2",
                    provider_amount=Decimal("100.00"),
                    provider_currency="INR",
                    amount=Decimal("100.00"),
                    currency="INR",
                    status=PaymentStatus.SUCCESS.value,
                    idempotency_key="idem-c2",
                ),
                Payment(
                    id=pay_recon_id,
                    order_id=recon_payment_order_id,
                    provider=PaymentProvider.RAZORPAY.value,
                    provider_order_id="order_r3",
                    provider_payment_id="pay_r3",
                    provider_amount=Decimal("100.00"),
                    provider_currency="INR",
                    amount=Decimal("100.00"),
                    currency="INR",
                    status=PaymentStatus.PENDING.value,
                    idempotency_key="idem-r3",
                ),
                Payment(
                    id=pay_retry_id,
                    order_id=pending_retry_order_id,
                    provider=PaymentProvider.RAZORPAY.value,
                    provider_order_id="order_t4",
                    provider_payment_id="pay_t4",
                    provider_amount=Decimal("100.00"),
                    provider_currency="INR",
                    amount=Decimal("100.00"),
                    currency="INR",
                    status=PaymentStatus.SUCCESS.value,
                    idempotency_key="idem-t4",
                ),
                Payment(
                    id=pay_broken_id,
                    order_id=broken_pending_order_id,
                    provider=PaymentProvider.RAZORPAY.value,
                    provider_order_id="order_b5",
                    provider_payment_id="pay_b5",
                    provider_amount=Decimal("100.00"),
                    provider_currency="INR",
                    amount=Decimal("100.00"),
                    currency="INR",
                    status=PaymentStatus.SUCCESS.value,
                    idempotency_key="idem-b5",
                ),
            ]
        )
        session.flush()
        session.add_all(
            [
                CommissionLedger(
                    order_id=eligible_order_id,
                    restaurant_id=rest_id,
                    payment_id=pay_eligible_id,
                    entry_type="commission",
                    amount=Decimal("5.00"),
                ),
                CommissionLedger(
                    order_id=completed_order_id,
                    restaurant_id=rest_id,
                    payment_id=pay_completed_id,
                    entry_type="commission",
                    amount=Decimal("5.00"),
                ),
                CommissionLedger(
                    order_id=pending_retry_order_id,
                    restaurant_id=rest_id,
                    payment_id=pay_retry_id,
                    entry_type="commission",
                    amount=Decimal("5.00"),
                ),
                CommissionLedger(
                    order_id=broken_pending_order_id,
                    restaurant_id=rest_id,
                    payment_id=pay_broken_id,
                    entry_type="commission",
                    amount=Decimal("5.00"),
                ),
                Refund(
                    id=retry_refund_id,
                    payment_id=pay_retry_id,
                    order_id=pending_retry_order_id,
                    amount=Decimal("100.00"),
                    currency="INR",
                    status=RefundStatus.PENDING.value,
                    source=RefundSource.AUTO_CANCEL_TIMEOUT.value,
                    reason="Timed out waiting for kitchen acceptance",
                    initiated_by=customer_id,
                    provider_idempotency_key="retry-idem-4",
                ),
                Refund(
                    id=broken_refund_id,
                    payment_id=pay_broken_id,
                    order_id=broken_pending_order_id,
                    amount=Decimal("100.00"),
                    currency="INR",
                    status=RefundStatus.PENDING.value,
                    source=RefundSource.ADMIN_MANUAL.value,
                    reason="Corrupted order status edge case",
                    initiated_by=admin_id,
                    provider_idempotency_key="broken-idem-5",
                ),
            ]
        )
        session.commit()

    # Non-admin customer is blocked from applications approve/reject and refund endpoints.
    state["user_id"] = customer_id
    assert (
        client.post(
            f"/admin/restaurant-applications/{pending_app_approve_id}/approve",
            json={"verified_vendor_type": "restaurant"},
        ).status_code
        == 403
    )
    assert client.post(f"/admin/restaurant-applications/{pending_app_reject_id}/reject").status_code == 403
    assert (
        client.post(
            f"/admin/orders/{eligible_order_id}/refund",
            json={"reason": "Customer unauthorized test"},
        ).status_code
        == 403
    )
    assert client.post(f"/admin/refunds/{retry_refund_id}/retry").status_code == 403
    assert client.get(f"/admin/refunds/{retry_refund_id}").status_code == 403

    state["user_id"] = admin_id

    # Verify backend-computed refund_eligibility across all order scenarios.
    orders_res = client.get("/admin/orders?search=BL-")
    assert orders_res.status_code == 200
    by_number = {row["order_number"]: row for row in orders_res.json()}

    assert by_number["BL-ELIG-1"]["refund_eligibility"] == {
        "eligible": True,
        "action_type": "initiate",
        "reason": None,
    }
    assert by_number["BL-DONE-2"]["refund_eligibility"] == {
        "eligible": False,
        "action_type": "none",
        "reason": "Completed orders are not eligible for manual refund.",
    }
    assert by_number["BL-RECON-3"]["refund_eligibility"] == {
        "eligible": False,
        "action_type": "none",
        "reason": "Payment requires manual reconciliation.",
    }
    assert by_number["BL-RETRY-4"]["refund_eligibility"] == {
        "eligible": True,
        "action_type": "retry",
        "reason": None,
    }
    assert by_number["BL-BROKEN-5"]["refund_eligibility"]["eligible"] is False
    assert "mismatch" in (by_number["BL-BROKEN-5"]["refund_eligibility"]["reason"] or "").lower()

    # Verify refunds-and-commissions flags mirror eligibility & include updated_at.
    rc_before = client.get("/admin/refunds-and-commissions")
    assert rc_before.status_code == 200
    rc_by_order = {row["order_number"]: row for row in rc_before.json()["refunds"]}
    assert rc_by_order["BL-RETRY-4"]["retry_eligible"] is True
    assert rc_by_order["BL-RETRY-4"]["updated_at"]
    assert rc_by_order["BL-BROKEN-5"]["retry_eligible"] is False
    assert "mismatch" in (rc_by_order["BL-BROKEN-5"]["retry_ineligible_reason"] or "").lower()

    # Attempting retry on invariant-violating pending refund moves it safely to reconciliation_required
    # WITHOUT calling Razorpay and still commits an audit event with no-store header.
    broken_retry = client.post(f"/admin/refunds/{broken_refund_id}/retry")
    assert broken_retry.status_code == 202
    assert broken_retry.headers["cache-control"] == "no-store, private"
    assert broken_retry.json()["status"] == "reconciliation_required"
    assert len(fake_razorpay.calls) == 0

    # Retrying a valid pending refund sends provider call and logs audit row.
    good_retry = client.post(f"/admin/refunds/{retry_refund_id}/retry")
    assert good_retry.status_code == 200
    assert good_retry.headers["cache-control"] == "no-store, private"
    assert good_retry.json()["status"] == "processed"
    assert len(fake_razorpay.calls) == 1

    # Single refund read also returns no-store headers.
    detail_res = client.get(f"/admin/refunds/{retry_refund_id}")
    assert detail_res.status_code == 200
    assert detail_res.headers["cache-control"] == "no-store, private"

    # Manual refund initiation rejects completed orders (409) without writing an audit entry.
    failed_manual = client.post(
        f"/admin/orders/{completed_order_id}/refund",
        json={"reason": "Invalid completed order refund"},
    )
    assert failed_manual.status_code == 409

    # Valid manual refund initiation succeeds, sets no-store, and logs audit entry.
    manual_res = client.post(
        f"/admin/orders/{eligible_order_id}/refund",
        json={"reason": "Kitchen closed early"},
    )
    assert manual_res.status_code == 201
    assert manual_res.headers["cache-control"] == "no-store, private"
    assert manual_res.json()["status"] == "processed"

    # Mark FSSAI verified before approval
    with session_factory() as session:
        pending_rest = session.get(Restaurant, pending_app_approve_id)
        assert pending_rest is not None
        pending_rest.fssai_status = "verified"
        session.commit()

    # Approve and reject applications set no-store and log persistent audit rows.
    app_approve = client.post(
        f"/admin/restaurant-applications/{pending_app_approve_id}/approve",
        json={"verified_vendor_type": "restaurant"},
    )
    assert app_approve.status_code == 200
    assert app_approve.headers["cache-control"] == "no-store, private"
    app_reject = client.post(f"/admin/restaurant-applications/{pending_app_reject_id}/reject")
    assert app_reject.status_code == 200
    assert app_reject.headers["cache-control"] == "no-store, private"
    # Repeated decision fails with 409 and writes no duplicate audit row.
    assert (
        client.post(
            f"/admin/restaurant-applications/{pending_app_approve_id}/approve",
            json={"verified_vendor_type": "restaurant"},
        ).status_code
        == 409
    )

    # Suspend & reactivate also persist audit rows.
    assert client.post(f"/admin/restaurants/{rest_id}/suspend").status_code == 200
    assert client.post(f"/admin/restaurants/{rest_id}/reactivate").status_code == 200

    # Verify all persisted AdminAuditLog entries, filters, search, date range, and pagination.
    today_iso = datetime.now(timezone.utc).date().isoformat()
    all_admin_audit = client.get(
        f"/admin/audit?category=admin_action&date_from={today_iso}&date_to={today_iso}&limit=5&offset=0"
    )
    assert all_admin_audit.status_code == 200
    page1 = all_admin_audit.json()
    assert page1["total_count"] == 7
    assert page1["has_more"] is True
    assert len(page1["events"]) == 5
    assert page1["events"][0]["actor_label"] == "Ops Admin (ops@example.com)"

    page2 = client.get(
        f"/admin/audit?category=admin_action&date_from={today_iso}&date_to={today_iso}&limit=5&offset=5"
    )
    assert page2.status_code == 200
    assert page2.json()["has_more"] is False
    assert len(page2.json()["events"]) == 2

    all_events = page1["events"] + page2.json()["events"]
    assert {ev["event_name"] for ev in all_events} == {
        "restaurant_application.approve",
        "restaurant_application.reject",
        "restaurant.suspend",
        "restaurant.reactivate",
        "refund.initiate",
        "refund.retry",
    }

    # Verify target_type + action_type + search filters and invalid date range rejection.
    filtered_refunds = client.get(
        "/admin/audit?category=admin_action&action_type=refund.initiate&target_type=order&search=BL-ELIG-1"
    )
    assert filtered_refunds.status_code == 200
    assert len(filtered_refunds.json()["events"]) == 1
    assert filtered_refunds.json()["events"][0]["reason"] == "Kitchen closed early"

    future_day = (datetime.now(timezone.utc) + timedelta(days=2)).date().isoformat()
    assert (
        client.get(
            f"/admin/audit?date_from={future_day}&date_to={today_iso}"
        ).status_code
        == 422
    )

    with session_factory() as session:
        persisted_count = len(session.scalars(select(AdminAuditLog)).all())
        assert persisted_count == 7
