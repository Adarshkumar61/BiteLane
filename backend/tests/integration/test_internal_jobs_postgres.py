"""PostgreSQL concurrency & overlap tests for POST /internal/jobs/tick."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import os
from threading import Barrier
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker

from app.api.router import api_router
from app.core.config import Settings, get_settings
from app.models import (
    CommissionLedger,
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    Profile,
    ProfileRole,
    Refund,
    Restaurant,
    RestaurantStatus,
    VendorType,
)
from tests.integration.test_migration_0007_postgres import _validated_database_url
from tests.integration.test_migration_0012_postgres import (
    _alembic_config_and_script,
    _run_alembic_upgrade,
)
from tests.integration.test_migration_0019_postgres import _isolated_supabase_schemas


def test_internal_jobs_tick_overlap_is_safe_on_postgres() -> None:
    raw_url = _validated_database_url(os.environ.get("BITELANE_TEST_DATABASE_URL"))
    if raw_url is None:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL overlap tests.")

    cfg, script = _alembic_config_and_script()

    with _isolated_supabase_schemas(raw_url) as (
        scoped_engine,
        _admin,
        pub_schema,
        auth_schema,
        _rt_schema,
    ):
        customer_id = uuid4()
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0026_vendor_onboarding_fssai",
            )
            conn.execute(
                text(f'INSERT INTO "{auth_schema}".users (id) VALUES (:uid)'),
                {"uid": str(customer_id)},
            )

        app_engine = create_engine(
            raw_url,
            connect_args={"options": f"-c search_path={pub_schema},{auth_schema},public"},
            future=True,
        )
        try:
            SessionLocal = sessionmaker(
                bind=app_engine,
                autoflush=False,
                autocommit=False,
                future=True,
            )
            now = datetime.now(timezone.utc)
            with SessionLocal() as db:
                customer = db.get(Profile, customer_id)
                assert customer is not None
                restaurant = Restaurant(
                    name="Overlap Kitchen",
                    slug="overlap-kitchen",
                    vendor_type=VendorType.RESTAURANT.value,
                    status=RestaurantStatus.APPROVED.value,
                )
                db.add(restaurant)
                db.flush()

                order = Order(
                    customer_id=customer.id,
                    restaurant_id=restaurant.id,
                    order_number=f"BLPG-{uuid4().hex[:8]}",
                    order_status=OrderStatus.PENDING_ACCEPTANCE.value,
                    payment_status=PaymentStatus.SUCCESS.value,
                    subtotal=Decimal("100.00"),
                    commission_bps=800,
                    commission_amount=Decimal("8.00"),
                    restaurant_amount=Decimal("92.00"),
                    total_amount=Decimal("100.00"),
                    subtotal_paise=10000,
                    commission_paise=800,
                    restaurant_amount_paise=9200,
                    total_paise=10000,
                    order_location_type="campus",
                    customer_location="Main Gate",
                    paid_at=now - timedelta(minutes=10),
                )
                db.add(order)
                db.flush()
                payment = Payment(
                    order_id=order.id,
                    provider="razorpay",
                    provider_order_id="order_pg_overlap",
                    provider_payment_id="pay_pg_overlap",
                    provider_amount=Decimal("100.00"),
                    provider_currency="INR",
                    amount=Decimal("100.00"),
                    status=PaymentStatus.SUCCESS.value,
                    idempotency_key=f"pay-pg-{uuid4().hex}",
                )
                db.add(payment)
                db.flush()
                db.add(
                    CommissionLedger(
                        order_id=order.id,
                        payment_id=payment.id,
                        restaurant_id=restaurant.id,
                        entry_type="commission",
                        amount=Decimal("8.00"),
                    )
                )
                db.commit()
                order_id = order.id

            from app.api import internal_jobs as internal_jobs_api

            internal_jobs_api._internal_job_rate_limiter._buckets.clear()
            settings = Settings(
                _env_file=None,
                database_url=raw_url.render_as_string(hide_password=False),
                internal_job_secret="pg-overlap-secret",
                internal_job_rate_limit_max=20,
                internal_job_rate_limit_window_seconds=60,
                internal_job_max_seconds=25.0,
                order_acceptance_timeout_seconds=300,
            )

            app = FastAPI()
            app.include_router(api_router)
            app.dependency_overrides[get_settings] = lambda: settings
            app.dependency_overrides[internal_jobs_api._get_session_factory] = lambda: SessionLocal

            barrier = Barrier(2)

            def call_tick() -> tuple[int, dict]:
                with TestClient(app) as client:
                    barrier.wait(timeout=5)
                    res = client.post(
                        "/internal/jobs/tick",
                        headers={"X-Internal-Job-Secret": "pg-overlap-secret"},
                    )
                    return res.status_code, res.json()

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(call_tick)
                f2 = pool.submit(call_tick)
                r1 = f1.result(timeout=15)
                r2 = f2.result(timeout=15)

            assert r1[0] == 200
            assert r2[0] == 200
            total_cancelled = r1[1]["cancelled_orders"] + r2[1]["cancelled_orders"]
            assert total_cancelled == 1

            with SessionLocal() as db:
                refunds = db.scalars(select(Refund).where(Refund.order_id == order_id)).all()
                assert len(refunds) == 1
                refreshed = db.get(Order, order_id)
                assert refreshed is not None
                assert refreshed.order_status == OrderStatus.CANCELLED.value
        finally:
            app_engine.dispose()
