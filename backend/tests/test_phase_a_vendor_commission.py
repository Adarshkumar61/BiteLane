from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from importlib.util import module_from_spec, spec_from_file_location
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.api.admin_vendor_invites import hash_invite_token
from app.api.router import api_router
from app.core.config import get_settings
from app.db.session import get_db
from app.models import (
    AdminAuditLog,
    MenuCategory,
    MenuItem,
    Order,
    OrderLocationType,
    OrderStatus,
    Payment,
    PaymentProvider,
    PaymentStatus,
    Profile,
    ProfileRole,
    Refund,
    RefundSource,
    RefundStatus,
    Restaurant,
    RestaurantStatus,
    VendorInvite,
    VendorType,
)
from app.services.commission import (
    calculate_order_commission_paise,
    get_commission_bps_for_vendor_type,
    round_half_up_bps,
)
from app.services.payouts import (
    calculate_order_earning_amounts,
    calculate_refund_adjustment_amounts,
    record_order_earning_if_eligible,
    record_refund_adjustment_if_eligible,
)
from tests.test_auth import bearer, db_session, token_factory  # noqa: F401


@pytest.fixture
def client(db_session: Session):
    app = FastAPI()
    app.include_router(api_router)
    app.dependency_overrides[get_db] = lambda: db_session
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _create_customer(db_session: Session) -> Profile:
    customer = Profile(
        id=uuid4(),
        full_name="Customer User",
        email=f"cust-{uuid4().hex[:8]}@bitelane.test",
        phone="9876543210",
        default_location_type="campus",
        default_location="Main Gate",
        profile_completed_at=datetime.now(timezone.utc),
        role=ProfileRole.CUSTOMER.value,
    )
    db_session.add(customer)
    db_session.flush()
    return customer


def _create_restaurant(
    db_session: Session,
    *,
    slug: str,
    name: str,
    vendor_type: str,
    verified: bool = True,
) -> Restaurant:
    restaurant = Restaurant(
        name=name,
        slug=slug,
        status=RestaurantStatus.APPROVED.value,
        vendor_type=vendor_type,
        vendor_type_verified_at=datetime.now(timezone.utc) if verified else None,
    )
    db_session.add(restaurant)
    db_session.flush()
    return restaurant


def _create_menu_item(
    db_session: Session,
    restaurant_id: UUID,
    *,
    name: str,
    price: Decimal,
) -> MenuItem:
    category = MenuCategory(
        restaurant_id=restaurant_id,
        name="Default",
        display_order=1,
        is_active=True,
    )
    db_session.add(category)
    db_session.flush()
    item = MenuItem(
        restaurant_id=restaurant_id,
        category_id=category.id,
        name=name,
        price=price,
        is_available=True,
    )
    db_session.add(item)
    db_session.flush()
    return item


def test_commission_bps_mapping_and_round_half_up_paise():
    assert get_commission_bps_for_vendor_type("shop") == 500
    assert get_commission_bps_for_vendor_type("restaurant") == 800
    assert get_commission_bps_for_vendor_type("street_food") == 800

    # 100.00 INR -> 500 paise (shop), 800 paise (restaurant/street_food)
    assert calculate_order_commission_paise(10000, 500) == (500, 9500)
    assert calculate_order_commission_paise(10000, 800) == (800, 9200)

    # Half-paise rounding: 10 paise * 500 bps = 0.5 paise -> rounds UP to 1 paise
    assert round_half_up_bps(10, 500) == 1
    # 999.99 INR (99999 paise) * 500 bps = 4999.95 paise -> 5000 paise
    assert round_half_up_bps(99999, 500) == 5000
    # 999.99 INR (99999 paise) * 800 bps = 7999.92 paise -> 8000 paise
    assert calculate_order_commission_paise(99999, 800) == (8000, 91999)


def test_create_order_snapshots_vendor_type_commission_bps(
    client,
    db_session: Session,
    token_factory,
):
    customer = _create_customer(db_session)

    shop = _create_restaurant(
        db_session,
        slug="campus-shop-a",
        name="Campus Shop A",
        vendor_type=VendorType.SHOP.value,
    )
    shop_item = _create_menu_item(db_session, shop.id, name="Maggi", price=Decimal("100.00"))

    rest = _create_restaurant(
        db_session,
        slug="campus-rest-a",
        name="Campus Rest A",
        vendor_type=VendorType.RESTAURANT.value,
    )
    rest_item = _create_menu_item(db_session, rest.id, name="Thali", price=Decimal("100.00"))

    street = _create_restaurant(
        db_session,
        slug="campus-street-a",
        name="Campus Street A",
        vendor_type=VendorType.STREET_FOOD.value,
    )
    street_item = _create_menu_item(db_session, street.id, name="Chaat", price=Decimal("100.00"))
    db_session.commit()

    headers_base = bearer(token_factory(customer.id))

    for slug, item_id, expected_bps, expected_comm, expected_rest, expected_comm_paise in [
        ("campus-shop-a", shop_item.id, 500, "5.00", "95.00", 500),
        ("campus-rest-a", rest_item.id, 800, "8.00", "92.00", 800),
        ("campus-street-a", street_item.id, 800, "8.00", "92.00", 800),
    ]:
        res = client.post(
            "/orders",
            headers={**headers_base, "Idempotency-Key": f"idem-{slug}-{uuid4().hex}"},
            json={
                "restaurant_slug": slug,
                "items": [{"menu_item_id": str(item_id), "quantity": 1}],
                "order_location_type": OrderLocationType.CAMPUS.value,
                "customer_location": "Main Gate",
            },
        )
        assert res.status_code == 201, res.text
        data = res.json()
        assert data["commission_bps"] == expected_bps
        assert data["commission_amount"] == expected_comm
        assert data["restaurant_amount"] == expected_rest

        order_row = db_session.get(Order, UUID(data["id"]))
        assert order_row is not None
        assert order_row.commission_bps == expected_bps
        assert order_row.subtotal_paise == 10000
        assert order_row.commission_paise == expected_comm_paise
        assert order_row.restaurant_amount_paise == 10000 - expected_comm_paise
        assert order_row.total_paise == 10000
        # Paise and rupee columns must always match
        assert order_row.subtotal_paise == int(order_row.subtotal * 100)
        assert order_row.commission_paise == int(order_row.commission_amount * 100)
        assert order_row.restaurant_amount_paise == int(order_row.restaurant_amount * 100)
        assert order_row.total_paise == int(order_row.total_amount * 100)
        if slug != "campus-shop-a":
            assert order_row.commission_bps != 500


def test_unverified_approved_vendor_stays_500_bps_until_admin_verifies(
    client,
    db_session: Session,
    token_factory,
):
    admin = Profile(
        id=uuid4(),
        full_name="Admin User",
        email=f"admin-{uuid4().hex[:8]}@bitelane.test",
        role=ProfileRole.ADMIN.value,
    )
    customer = _create_customer(db_session)
    restaurant = _create_restaurant(
        db_session,
        slug="unverified-rest-a",
        name="Unverified Rest A",
        vendor_type=VendorType.RESTAURANT.value,
        verified=False,
    )
    item = _create_menu_item(db_session, restaurant.id, name="Pasta", price=Decimal("100.00"))
    db_session.add(admin)
    db_session.commit()

    # Before admin verification, restaurant stays at legacy 500 bps
    res_before = client.post(
        "/orders",
        headers={**bearer(token_factory(customer.id)), "Idempotency-Key": f"before-{uuid4().hex}"},
        json={
            "restaurant_slug": restaurant.slug,
            "items": [{"menu_item_id": str(item.id), "quantity": 1}],
            "order_location_type": OrderLocationType.CAMPUS.value,
            "customer_location": "Main Gate",
        },
    )
    assert res_before.status_code == 201, res_before.text
    assert res_before.json()["commission_bps"] == 500
    assert res_before.json()["commission_amount"] == "5.00"

    # Admin verifies already-approved vendor
    verify_res = client.post(
        f"/admin/restaurants/{restaurant.id}/verify-vendor-type",
        headers=bearer(token_factory(admin.id)),
        json={"verified_vendor_type": "restaurant"},
    )
    assert verify_res.status_code == 200, verify_res.text
    assert verify_res.json()["vendor_type"] == "restaurant"
    assert verify_res.json()["vendor_type_verified_at"] is not None

    # After verification, new orders get 800 bps while old order remains 500 bps
    res_after = client.post(
        "/orders",
        headers={**bearer(token_factory(customer.id)), "Idempotency-Key": f"after-{uuid4().hex}"},
        json={
            "restaurant_slug": restaurant.slug,
            "items": [{"menu_item_id": str(item.id), "quantity": 1}],
            "order_location_type": OrderLocationType.CAMPUS.value,
            "customer_location": "Main Gate",
        },
    )
    assert res_after.status_code == 201, res_after.text
    assert res_after.json()["commission_bps"] == 800
    assert res_after.json()["commission_amount"] == "8.00"

    old_order = db_session.get(Order, UUID(res_before.json()["id"]))
    assert old_order is not None and old_order.commission_bps == 500


def test_partial_and_full_refunds_net_to_zero_for_500_and_800_bps(db_session: Session):
    customer = _create_customer(db_session)
    for vendor_type, bps, expected_comm in [
        (VendorType.SHOP.value, 500, Decimal("10.00")),
        (VendorType.RESTAURANT.value, 800, Decimal("16.00")),
    ]:
        restaurant = _create_restaurant(
            db_session,
            slug=f"refund-{bps}-{uuid4().hex[:6]}",
            name=f"Refund {bps}",
            vendor_type=vendor_type,
        )
        order = Order(
            customer_id=customer.id,
            restaurant_id=restaurant.id,
            order_number=f"BL-{uuid4().hex[:12].upper()}",
            subtotal=Decimal("200.00"),
            commission_bps=bps,
            commission_amount=expected_comm,
            restaurant_amount=Decimal("200.00") - expected_comm,
            total_amount=Decimal("200.00"),
            subtotal_paise=20000,
            commission_paise=int(expected_comm * 100),
            restaurant_amount_paise=20000 - int(expected_comm * 100),
            total_paise=20000,
            order_status=OrderStatus.COMPLETED.value,
            payment_status=PaymentStatus.SUCCESS.value,
            order_location_type=OrderLocationType.CAMPUS.value,
            customer_location="Main Gate",
            paid_at=datetime.now(timezone.utc),
        )
        db_session.add(order)
        db_session.flush()
        payment = Payment(
            order_id=order.id,
            provider=PaymentProvider.RAZORPAY.value,
            provider_order_id=f"order_{uuid4().hex[:12]}",
            provider_payment_id=f"pay_{uuid4().hex[:12]}",
            provider_receipt=f"rcpt_{uuid4().hex[:12]}",
            provider_amount=Decimal("200.00"),
            provider_currency="INR",
            amount=Decimal("200.00"),
            currency="INR",
            status=PaymentStatus.SUCCESS.value,
            idempotency_key=f"pay-idem-{uuid4().hex}",
        )
        db_session.add(payment)
        db_session.flush()

        earning = record_order_earning_if_eligible(db_session, order.id)
        assert earning is not None

        # Partial refund of 50.00 (25%)
        r1 = Refund(
            payment_id=payment.id,
            order_id=order.id,
            amount=Decimal("50.00"),
            currency="INR",
            status=RefundStatus.PROCESSED.value,
            source=RefundSource.ADMIN_MANUAL.value,
            reason="Partial refund 1",
            provider_idempotency_key=f"ref1-{uuid4().hex}",
            initiated_by=customer.id,
        )
        db_session.add(r1)
        db_session.flush()
        adj1 = record_refund_adjustment_if_eligible(db_session, r1.id)
        assert adj1 is not None

        # Full refund amount nets every component to zero
        r2 = Refund(
            payment_id=payment.id,
            order_id=order.id,
            amount=Decimal("200.00"),
            currency="INR",
            status=RefundStatus.PROCESSED.value,
            source=RefundSource.ADMIN_MANUAL.value,
            reason="Full refund",
            provider_idempotency_key=f"ref2-{uuid4().hex}",
            initiated_by=customer.id,
        )
        full_rev = calculate_refund_adjustment_amounts(order, r2)
        assert earning.gross_amount + full_rev[0] == Decimal("0.00")
        assert earning.commission_amount + full_rev[1] == Decimal("0.00")
        assert earning.net_amount + full_rev[2] == Decimal("0.00")


def test_legacy_order_keeps_500_bps_for_earnings_and_partial_refund(db_session: Session):
    customer = _create_customer(db_session)
    # Restaurant is currently 800 bps, but legacy order was created at 500 bps
    restaurant = _create_restaurant(
        db_session,
        slug="legacy-rest-a",
        name="Legacy Rest A",
        vendor_type=VendorType.RESTAURANT.value,
    )
    order = Order(
        customer_id=customer.id,
        restaurant_id=restaurant.id,
        order_number=f"BL-{uuid4().hex[:12].upper()}",
        subtotal=Decimal("200.00"),
        commission_bps=500,
        commission_amount=Decimal("10.00"),
        restaurant_amount=Decimal("190.00"),
        total_amount=Decimal("200.00"),
        subtotal_paise=20000,
        commission_paise=1000,
        restaurant_amount_paise=19000,
        total_paise=20000,
        order_status=OrderStatus.COMPLETED.value,
        payment_status=PaymentStatus.SUCCESS.value,
        order_location_type=OrderLocationType.CAMPUS.value,
        customer_location="Main Gate",
        paid_at=datetime.now(timezone.utc),
    )
    db_session.add(order)
    db_session.flush()

    payment = Payment(
        order_id=order.id,
        provider=PaymentProvider.RAZORPAY.value,
        provider_order_id=f"order_{uuid4().hex[:12]}",
        provider_payment_id=f"pay_{uuid4().hex[:12]}",
        provider_receipt=f"rcpt_{uuid4().hex[:12]}",
        provider_amount=Decimal("200.00"),
        provider_currency="INR",
        amount=Decimal("200.00"),
        currency="INR",
        status=PaymentStatus.SUCCESS.value,
        idempotency_key=f"pay-idem-{uuid4().hex}",
    )
    db_session.add(payment)
    db_session.flush()

    earning = record_order_earning_if_eligible(db_session, order.id)
    assert earning is not None
    assert earning.gross_amount == Decimal("200.00")
    assert earning.commission_amount == Decimal("10.00")
    assert earning.net_amount == Decimal("190.00")

    partial_refund = Refund(
        payment_id=payment.id,
        order_id=order.id,
        amount=Decimal("100.00"),
        currency="INR",
        status=RefundStatus.PROCESSED.value,
        source=RefundSource.ADMIN_MANUAL.value,
        reason="Partial refund test",
        provider_idempotency_key=f"ref-idem-{uuid4().hex}",
        initiated_by=customer.id,
    )
    db_session.add(partial_refund)
    db_session.flush()

    assert calculate_refund_adjustment_amounts(order, partial_refund) == (
        Decimal("-100.00"),
        Decimal("-5.00"),
        Decimal("-95.00"),
    )
    adj = record_refund_adjustment_if_eligible(db_session, partial_refund.id)
    assert adj is not None
    assert adj.commission_amount == Decimal("-5.00")
    assert adj.net_amount == Decimal("-95.00")

    assert calculate_order_earning_amounts(Decimal("100.00"), commission_bps=800) == (
        Decimal("100.00"),
        Decimal("8.00"),
        Decimal("92.00"),
    )


def test_admin_verifies_vendor_type_before_approval(
    client,
    db_session: Session,
    token_factory,
):
    admin = Profile(
        id=uuid4(),
        full_name="Admin User",
        email=f"admin-{uuid4().hex[:8]}@bitelane.test",
        role=ProfileRole.ADMIN.value,
    )
    owner = _create_customer(db_session)
    db_session.add(admin)
    db_session.flush()
    db_session.add(
        VendorInvite(
            token_hash=hash_invite_token("phase-a-approve-tok"),
            created_by=admin.id,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        )
    )
    db_session.commit()

    apply_res = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(owner.id)),
        json={
            "invite_token": "phase-a-approve-tok",
            "name": "Mislabeled Cafe",
            "vendor_type": "shop",
            "address": "Campus Lane 2",
        },
    )
    assert apply_res.status_code == 201, apply_res.text
    app_id = apply_res.json()["id"]

    # Mark FSSAI verified before approval
    rest_obj = db_session.get(Restaurant, UUID(app_id))
    assert rest_obj is not None
    rest_obj.fssai_status = "verified"
    db_session.commit()

    # Approval without verified_vendor_type must fail
    missing_res = client.post(
        f"/admin/restaurant-applications/{app_id}/approve",
        headers=bearer(token_factory(admin.id)),
    )
    assert missing_res.status_code == 422

    empty_res = client.post(
        f"/admin/restaurant-applications/{app_id}/approve",
        headers=bearer(token_factory(admin.id)),
        json={},
    )
    assert empty_res.status_code == 422

    approve_res = client.post(
        f"/admin/restaurant-applications/{app_id}/approve",
        headers=bearer(token_factory(admin.id)),
        json={"verified_vendor_type": "restaurant"},
    )
    assert approve_res.status_code == 200, approve_res.text
    body = approve_res.json()
    assert body["status"] == RestaurantStatus.APPROVED.value
    assert body["vendor_type"] == VendorType.RESTAURANT.value

    restaurant = db_session.get(Restaurant, UUID(app_id))
    assert restaurant is not None
    db_session.refresh(restaurant)
    assert restaurant.vendor_type == VendorType.RESTAURANT.value
    assert restaurant.vendor_type_verified_at is not None
    assert restaurant.vendor_type_verified_by == admin.id

    audit = db_session.query(AdminAuditLog).filter(
        AdminAuditLog.target_id == restaurant.id,
        AdminAuditLog.action_type == "restaurant_application.approve",
    ).first()
    assert audit is not None
    assert audit.details["vendor_type"] == "restaurant"
    assert audit.details["vendor_type_verified"] is True


def test_migration_0025_backfills_legacy_orders_and_downgrades(tmp_path: Path):
    db_file = tmp_path / "phase_a_mig.db"
    engine = create_engine(f"sqlite:///{db_file}")
    migration_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0025_vendor_type_commission_bps.py"
    )
    spec = spec_from_file_location("mig_0025", migration_path)
    assert spec is not None and spec.loader is not None
    mig_0025 = module_from_spec(spec)
    spec.loader.exec_module(mig_0025)

    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE profiles (id TEXT PRIMARY KEY, role TEXT NOT NULL)"))
        conn.execute(
            text(
                "CREATE TABLE restaurants ("
                "id TEXT PRIMARY KEY, name TEXT NOT NULL, slug TEXT NOT NULL, "
                "status TEXT NOT NULL, vendor_type TEXT NOT NULL)"
            )
        )
        conn.execute(
            text(
                "CREATE TABLE orders ("
                "id TEXT PRIMARY KEY, customer_id TEXT NOT NULL, restaurant_id TEXT NOT NULL, "
                "order_number TEXT NOT NULL, subtotal NUMERIC(14,2) NOT NULL, "
                "commission_amount NUMERIC(14,2) NOT NULL, restaurant_amount NUMERIC(14,2) NOT NULL, "
                "total_amount NUMERIC(14,2) NOT NULL, order_status TEXT NOT NULL, "
                "payment_status TEXT NOT NULL)"
            )
        )
        user_id = str(uuid4())
        rest_id = str(uuid4())
        order_id = str(uuid4())
        conn.execute(
            text("INSERT INTO profiles (id, role) VALUES (:id, 'customer')"),
            {"id": user_id},
        )
        conn.execute(
            text(
                "INSERT INTO restaurants (id, name, slug, status, vendor_type) "
                "VALUES (:id, 'Legacy Kitchen', 'legacy-kitchen', 'approved', 'restaurant')"
            ),
            {"id": rest_id},
        )
        conn.execute(
            text(
                "INSERT INTO orders "
                "(id, customer_id, restaurant_id, order_number, subtotal, commission_amount, "
                "restaurant_amount, total_amount, order_status, payment_status) "
                "VALUES (:id, :cid, :rid, 'BL-LEGACY-1', 100.00, 5.00, 95.00, 100.00, "
                "'completed', 'success')"
            ),
            {"id": order_id, "cid": user_id, "rid": rest_id},
        )

        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            mig_0025.upgrade()

        row = conn.execute(
            text(
                "SELECT commission_bps, subtotal_paise, commission_paise, "
                "restaurant_amount_paise, total_paise FROM orders WHERE id = :id"
            ),
            {"id": order_id},
        ).one()
        assert tuple(row) == (500, 10000, 500, 9500, 10000)

        with Operations.context(ctx):
            mig_0025.downgrade()

        cols = {
            r[1] for r in conn.execute(text("PRAGMA table_info(orders)")).fetchall()
        }
        assert "commission_bps" not in cols
        assert "subtotal_paise" not in cols

    engine.dispose()
