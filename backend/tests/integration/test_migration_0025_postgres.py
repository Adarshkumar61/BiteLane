"""PostgreSQL 16 integration tests for migration 0025_vendor_type_commission_bps."""

import importlib.util
import os
from pathlib import Path
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
from sqlalchemy import text

from tests.integration.test_migration_0007_postgres import _validated_database_url
from tests.integration.test_migration_0012_postgres import (
    _EXPECTED_MIGRATION_CHAIN,
    _alembic_config_and_script,
    _run_alembic_upgrade,
)
from tests.integration.test_migration_0019_postgres import _isolated_supabase_schemas


def test_migration_0025_upgrade_with_existing_orders_and_downgrade_postgres() -> None:
    raw_url = _validated_database_url(os.environ.get("BITELANE_TEST_DATABASE_URL"))
    if raw_url is None:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL migration tests.")

    cfg, script = _alembic_config_and_script()
    assert script.get_heads() == ["0025_vendor_type_commission_bps"]

    with _isolated_supabase_schemas(raw_url) as (
        scoped_engine,
        _admin,
        pub_schema,
        auth_schema,
        _rt_schema,
    ):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            applied_to_0024 = _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0024_prevent_paid_batch_item_reassignment",
            )
            assert applied_to_0024 == [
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
            ]

            user_id = str(uuid4())
            rest_id = str(uuid4())
            order_id = str(uuid4())
            conn.execute(
                text(f'INSERT INTO "{auth_schema}".users (id) VALUES (:id)'),
                {"id": user_id},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurants '
                    "(id, name, slug, status, vendor_type) "
                    "VALUES (:id, 'Legacy PG Kitchen', 'legacy-pg-kitchen', 'approved', 'restaurant')"
                ),
                {"id": rest_id},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".orders '
                    "(id, customer_id, restaurant_id, order_number, subtotal, "
                    "commission_amount, restaurant_amount, total_amount, "
                    "order_status, payment_status) "
                    "VALUES (:id, :cid, :rid, 'BL-PG-LEGACY-1', 123.45, 6.17, "
                    "117.28, 123.45, 'completed', 'success')"
                ),
                {"id": order_id, "cid": user_id, "rid": rest_id},
            )

        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            applied_to_0025 = _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0025_vendor_type_commission_bps",
            )
            assert applied_to_0025[-1] == "0025_vendor_type_commission_bps"

            row = conn.execute(
                text(
                    f'SELECT commission_bps, subtotal_paise, commission_paise, '
                    f'restaurant_amount_paise, total_paise '
                    f'FROM "{pub_schema}".orders WHERE id = :id'
                ),
                {"id": order_id},
            ).one()
            assert tuple(row) == (500, 12345, 617, 11728, 12345)

            order_cols = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = :s AND table_name = 'orders'"
                    ),
                    {"s": pub_schema},
                ).fetchall()
            }
            assert {
                "commission_bps",
                "subtotal_paise",
                "commission_paise",
                "restaurant_amount_paise",
                "total_paise",
            }.issubset(order_cols)

            rest_cols = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = :s AND table_name = 'restaurants'"
                    ),
                    {"s": pub_schema},
                ).fetchall()
            }
            assert {"vendor_type_verified_at", "vendor_type_verified_by"}.issubset(rest_cols)

        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            mig_path = (
                Path(__file__).resolve().parents[2]
                / "alembic"
                / "versions"
                / "0025_vendor_type_commission_bps.py"
            )
            spec = importlib.util.spec_from_file_location("mig_0025_pg", mig_path)
            assert spec is not None and spec.loader is not None
            mig_0025 = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mig_0025)
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mig_0025.downgrade()

            order_cols_after = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = :s AND table_name = 'orders'"
                    ),
                    {"s": pub_schema},
                ).fetchall()
            }
            assert "commission_bps" not in order_cols_after
            assert "subtotal_paise" not in order_cols_after

            rest_cols_after = {
                r[0]
                for r in conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = :s AND table_name = 'restaurants'"
                    ),
                    {"s": pub_schema},
                ).fetchall()
            }
            assert "vendor_type_verified_at" not in rest_cols_after
            assert "vendor_type_verified_by" not in rest_cols_after

            # Existing order data preserved intact after downgrade
            legacy_row = conn.execute(
                text(
                    f'SELECT order_number, subtotal, commission_amount, restaurant_amount, total_amount '
                    f'FROM "{pub_schema}".orders WHERE id = :id'
                ),
                {"id": order_id},
            ).one()
            assert legacy_row[0] == "BL-PG-LEGACY-1"
            assert str(legacy_row[1]) == "123.45"
