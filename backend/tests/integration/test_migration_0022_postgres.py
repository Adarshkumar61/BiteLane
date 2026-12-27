"""PostgreSQL 16 integration & concurrency tests for migration 0022_vendor_earnings_and_payouts."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from decimal import Decimal
import importlib.util
import os
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker

from app.models import (
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    PayoutBatch,
    PayoutBatchItem,
    PayoutPaymentMethod,
    Profile,
    ProfileRole,
    Restaurant,
    RestaurantStatus,
    VendorLedgerEntry,
)
from app.services.payouts import (
    PayoutServiceError,
    confirm_payout_batch_payment,
    create_payout_batch,
    record_order_earning_if_eligible,
)
from tests.integration.test_migration_0007_postgres import _validated_database_url
from tests.integration.test_migration_0012_postgres import (
    _EXPECTED_MIGRATION_CHAIN,
    _alembic_config_and_script,
    _run_alembic_upgrade,
)
from tests.integration.test_migration_0019_postgres import _isolated_supabase_schemas


_MIGRATION_0022_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "0022_vendor_earnings_and_payouts.py"
)
_SPEC = importlib.util.spec_from_file_location("migration_0022_pg_test", _MIGRATION_0022_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MIGRATION_0022 = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MIGRATION_0022)


def test_migration_0022_upgrade_rls_downgrade_and_reupgrade_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    assert script.get_heads() == ["0026_vendor_onboarding_fssai"]
    ordered = [rev.revision for rev in reversed(list(script.walk_revisions("base", "heads")))]
    assert ordered == [
        *_EXPECTED_MIGRATION_CHAIN,
        "0013_admin_audit_logs",
        "0014_vendor_types",
        "0015_revoke_security_definer_exec",
        "0016_pickup_completion_bypass",
        "0017_restaurant_schedule_realtime",
        "0018_catalog_seed_tracking",
        "0019_public_api_rls_hardening",
        "0020_security_ux_lifecycle",
        "0021_single_vendor_owner_lock",
        "0022_vendor_earnings_and_payouts",
        "0023_payout_immutability_triggers",
        "0024_prevent_paid_batch_item_reassignment",
        "0025_vendor_type_commission_bps",
        "0026_vendor_onboarding_fssai",
    ]

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, _auth_schema, _rt_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0022_vendor_earnings_and_payouts",
            )
            rls_rows = conn.execute(
                text(
                    """
                    SELECT tablename, rowsecurity
                    FROM pg_tables
                    WHERE schemaname = :schema
                      AND tablename IN (
                        'vendor_ledger_entries',
                        'payout_batches',
                        'payout_batch_items',
                        'payout_audit_logs'
                      )
                    ORDER BY tablename
                    """
                ),
                {"schema": pub_schema},
            ).fetchall()
            assert len(rls_rows) == 4
            assert all(row[1] is True for row in rls_rows)

            # Downgrade 0022 -> 0021 cleanly via migration module and re-upgrade.
            ctx = MigrationContext.configure(conn)
            ops = Operations(ctx)
            monkeypatch.setattr(_MIGRATION_0022, "op", ops)
            _MIGRATION_0022.downgrade()

            remaining = conn.execute(
                text(
                    """
                    SELECT COUNT(*) FROM pg_tables
                    WHERE schemaname = :schema
                      AND tablename IN ('vendor_ledger_entries','payout_batches','payout_batch_items','payout_audit_logs')
                    """
                ),
                {"schema": pub_schema},
            ).scalar_one()
            assert remaining == 0

            _MIGRATION_0022.upgrade()
            rls_after = conn.execute(
                text(
                    """
                    SELECT COUNT(*) FROM pg_tables
                    WHERE schemaname = :schema AND rowsecurity = true
                      AND tablename IN ('vendor_ledger_entries','payout_batches','payout_batch_items','payout_audit_logs')
                    """
                ),
                {"schema": pub_schema},
            ).scalar_one()
            assert rls_after == 4


def test_concurrent_earnings_and_admin_batch_creation_postgres() -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, auth_schema, _rt_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0026_vendor_onboarding_fssai",
            )

        db_url = _validated_database_url(raw_url)
        concurrent_engine = create_engine(
            db_url,
            pool_pre_ping=True,
            connect_args={"options": f"-c search_path={pub_schema},{auth_schema}"},
        )
        SessionLocal = sessionmaker(bind=concurrent_engine, autoflush=False, autocommit=False, future=True)
        admin_id = uuid4()
        cust_id = uuid4()
        rest_id = uuid4()
        order_id = uuid4()

        with SessionLocal() as db:
            db.execute(
                text(f'INSERT INTO "{auth_schema}".users (id) VALUES (:a), (:c)'),
                {"a": admin_id, "c": cust_id},
            )
            db.execute(
                text(f'UPDATE "{pub_schema}".profiles SET role = \'admin\' WHERE id = :a'),
                {"a": admin_id},
            )
            db.add(
                Restaurant(
                    id=rest_id,
                    name="Concurrency Kitchen",
                    slug="concurrency-kitchen",
                    vendor_type="restaurant",
                    status=RestaurantStatus.APPROVED.value,
                )
            )
            db.flush()
            db.add(
                Order(
                    id=order_id,
                    customer_id=cust_id,
                    restaurant_id=rest_id,
                    idempotency_key=f"ik-{uuid4()}",
                    idempotency_payload_hash="a" * 64,
                    order_number="BL-CONC-1",
                    subtotal=Decimal("500.00"),
                    commission_amount=Decimal("25.00"),
                    restaurant_amount=Decimal("475.00"),
                    total_amount=Decimal("500.00"),
                    order_status=OrderStatus.COMPLETED.value,
                    payment_status=PaymentStatus.SUCCESS.value,
                )
            )
            db.flush()
            db.add(
                Payment(
                    order_id=order_id,
                    provider="razorpay",
                    provider_order_id=f"ord_{uuid4().hex[:10]}",
                    provider_payment_id=f"pay_{uuid4().hex[:10]}",
                    amount=Decimal("500.00"),
                    currency="INR",
                    provider_amount=Decimal("500.00"),
                    provider_currency="INR",
                    status=PaymentStatus.SUCCESS.value,
                    idempotency_key=f"pk-{uuid4()}",
                )
            )
            db.commit()

        # 1. Two concurrent threads credit the same order -> exactly 1 ledger entry.
        b1 = Barrier(2)

        def _credit():
            with SessionLocal() as s:
                b1.wait(timeout=10)
                entry = record_order_earning_if_eligible(s, order_id)
                s.commit()
                return entry.id if entry else None

        with ThreadPoolExecutor(max_workers=2) as pool:
            ids = [f.result() for f in (pool.submit(_credit), pool.submit(_credit))]
        assert len(set(ids)) == 1

        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(VendorLedgerEntry)) == 1

        # 2. Two concurrent admins try to create a payout batch for the same restaurant -> 1 succeeds, 1 gets 409.
        b2 = Barrier(2)

        def _create_batch(idx: int):
            with SessionLocal() as s:
                b2.wait(timeout=10)
                try:
                    batch, _ = create_payout_batch(
                        s,
                        restaurant_id=rest_id,
                        admin_id=admin_id,
                        idempotency_key=f"concurrent-batch-{idx}-{uuid4()}",
                    )
                    return ("ok", batch.id)
                except PayoutServiceError as err:
                    return ("err", err.status_code)

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = [f.result() for f in (pool.submit(_create_batch, 1), pool.submit(_create_batch, 2))]

        ok_res = [r for r in results if r[0] == "ok"]
        err_res = [r for r in results if r[0] == "err"]
        assert len(ok_res) == 1
        assert len(err_res) == 1
        assert err_res[0][1] == 409

        with SessionLocal() as db:
            assert db.scalar(select(func.count()).select_from(PayoutBatch)) == 1
            assert db.scalar(select(func.count()).select_from(PayoutBatchItem)) == 1

        concurrent_engine.dispose()
