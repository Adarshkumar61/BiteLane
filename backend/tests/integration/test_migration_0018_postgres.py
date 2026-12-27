"""Isolated PostgreSQL tests for migration 0018_catalog_seed_tracking."""

import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from tests.integration.test_migration_0012_postgres import (
    _EXPECTED_MIGRATION_CHAIN,
    _alembic_config_and_script,
    _isolated_chain_schemas,
    _run_alembic_upgrade,
)
from tests.integration.test_migration_0016_postgres import _Schema0016Operations

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_MIGRATION_0018_PATH = (
    _BACKEND_DIR
    / "alembic"
    / "versions"
    / "0018_catalog_seed_tracking.py"
)
_MIGRATION_0018_SPEC = importlib.util.spec_from_file_location(
    "migration_0018_postgres_test",
    _MIGRATION_0018_PATH,
)
assert _MIGRATION_0018_SPEC is not None
assert _MIGRATION_0018_SPEC.loader is not None
_MIGRATION_0018 = importlib.util.module_from_spec(_MIGRATION_0018_SPEC)
_MIGRATION_0018_SPEC.loader.exec_module(_MIGRATION_0018)


def test_migration_chain_fresh_0001_to_0018_catalog_seed_tracking_and_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    assert script.get_heads() == ["0026_vendor_onboarding_fssai"]
    expected = [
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
    ordered = [
        rev.revision
        for rev in reversed(list(script.walk_revisions("base", "heads")))
    ]
    assert ordered == expected

    with _isolated_chain_schemas(raw_url) as (scoped_engine, pub_schema, _auth_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            for role_name in ("anon", "authenticated"):
                role_present = conn.execute(
                    text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :r)"),
                    {"r": role_name},
                ).scalar_one()
                if not role_present:
                    conn.exec_driver_sql(f"CREATE ROLE {role_name} NOLOGIN")

            realtime_exists = conn.execute(
                text(
                    "SELECT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'realtime')"
                )
            ).scalar_one()
            created_realtime_stub = False
            if not realtime_exists:
                conn.exec_driver_sql("CREATE SCHEMA realtime")
                conn.exec_driver_sql(
                    """
                    CREATE TABLE realtime.messages (
                        id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                        topic text NOT NULL,
                        extension text NOT NULL DEFAULT 'broadcast'
                    )
                    """
                )
                conn.exec_driver_sql(
                    """
                    CREATE FUNCTION realtime.topic() RETURNS text
                    LANGUAGE sql STABLE AS $$ SELECT ''::text $$
                    """
                )
                created_realtime_stub = True

            try:
                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0017_restaurant_schedule_realtime",
                )
                rest_id = uuid4()
                conn.execute(
                    text(
                        f'INSERT INTO "{pub_schema}".restaurants '
                        "(id, name, slug, vendor_type, status) "
                        "VALUES (:id, 'Pre18 Cafe', 'pre18-cafe', 'restaurant', 'approved')"
                    ),
                    {"id": rest_id},
                )
                cat_id = uuid4()
                conn.execute(
                    text(
                        f'INSERT INTO "{pub_schema}".menu_categories '
                        "(id, restaurant_id, name, display_order) "
                        "VALUES (:id, :rid, 'Legacy Category', 1)"
                    ),
                    {"id": cat_id, "rid": rest_id},
                )

                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0018_catalog_seed_tracking",
                )

                cat_cols = {
                    col["name"]
                    for col in inspect(conn).get_columns("menu_categories", schema=pub_schema)
                }
                item_cols = {
                    col["name"]
                    for col in inspect(conn).get_columns("menu_items", schema=pub_schema)
                }
                assert "seed_key" in cat_cols
                assert "seed_key" in item_cols
                assert inspect(conn).has_table("menu_seed_tombstones", schema=pub_schema)

                rls_enabled = conn.execute(
                    text(
                        """
                        SELECT c.relrowsecurity
                        FROM pg_class c
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname = :schema
                          AND c.relname = 'menu_seed_tombstones'
                        """
                    ),
                    {"schema": pub_schema},
                ).scalar_one()
                assert rls_enabled is True

                # Custom NULL seed_keys may appear multiple times per restaurant,
                # while duplicate non-null seed_keys for the same restaurant are rejected.
                for idx in range(2):
                    conn.execute(
                        text(
                            f'INSERT INTO "{pub_schema}".menu_items '
                            "(id, restaurant_id, category_id, name, price, seed_key) "
                            f"VALUES (:id, :rid, :cid, 'Custom Item {idx}', 50.00, NULL)"
                        ),
                        {"id": uuid4(), "rid": rest_id, "cid": cat_id},
                    )
                conn.execute(
                    text(
                        f'INSERT INTO "{pub_schema}".menu_items '
                        "(id, restaurant_id, category_id, name, price, seed_key) "
                        "VALUES (:id, :rid, :cid, 'Dal Tadka', 110.00, 'restaurant.main_course.dal_tadka')"
                    ),
                    {"id": uuid4(), "rid": rest_id, "cid": cat_id},
                )
                with pytest.raises(IntegrityError):
                    with conn.begin_nested():
                        conn.execute(
                            text(
                                f'INSERT INTO "{pub_schema}".menu_items '
                                "(id, restaurant_id, category_id, name, price, seed_key) "
                                "VALUES (:id, :rid, :cid, 'Dal Tadka Duplicate', 110.00, 'restaurant.main_course.dal_tadka')"
                            ),
                            {"id": uuid4(), "rid": rest_id, "cid": cat_id},
                        )

                # Invalid tombstone entity_type rejected by check constraint.
                with pytest.raises(IntegrityError):
                    with conn.begin_nested():
                        conn.execute(
                            text(
                                f'INSERT INTO "{pub_schema}".menu_seed_tombstones '
                                "(id, restaurant_id, entity_type, seed_key) "
                                "VALUES (:id, :rid, 'order', 'bad.key')"
                            ),
                            {"id": uuid4(), "rid": rest_id},
                        )

                # Downgrade 0018 -> 0017 restores prior schema cleanly without dropping menu rows.
                ops = _Schema0016Operations(conn, pub_schema)
                monkeypatch.setattr(_MIGRATION_0018, "op", ops)
                _MIGRATION_0018.downgrade()

                assert not inspect(conn).has_table("menu_seed_tombstones", schema=pub_schema)
                assert "seed_key" not in {
                    col["name"]
                    for col in inspect(conn).get_columns("menu_categories", schema=pub_schema)
                }
                assert "seed_key" not in {
                    col["name"]
                    for col in inspect(conn).get_columns("menu_items", schema=pub_schema)
                }
                remaining_items = conn.execute(
                    text(f'SELECT count(*) FROM "{pub_schema}".menu_items WHERE restaurant_id = :rid'),
                    {"rid": rest_id},
                ).scalar_one()
                assert remaining_items == 3
            finally:
                if created_realtime_stub:
                    conn.exec_driver_sql("DROP SCHEMA IF EXISTS realtime CASCADE")
