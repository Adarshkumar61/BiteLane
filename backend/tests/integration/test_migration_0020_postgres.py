"""Isolated PostgreSQL tests for migration 0020_security_ux_lifecycle."""

import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import ProgrammingError

from tests.integration.test_migration_0007_postgres import _validated_database_url
from tests.integration.test_migration_0012_postgres import (
    _EXPECTED_MIGRATION_CHAIN,
    _alembic_config_and_script,
    _run_alembic_upgrade,
)
from tests.integration.test_migration_0016_postgres import _Schema0016Operations
from tests.integration.test_migration_0019_postgres import _isolated_supabase_schemas

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_MIGRATION_0020_PATH = (
    _BACKEND_DIR
    / "alembic"
    / "versions"
    / "0020_security_ux_lifecycle.py"
)
_MIGRATION_0020_SPEC = importlib.util.spec_from_file_location(
    "migration_0020_postgres_test",
    _MIGRATION_0020_PATH,
)
assert _MIGRATION_0020_SPEC is not None
assert _MIGRATION_0020_SPEC.loader is not None
_MIGRATION_0020 = importlib.util.module_from_spec(_MIGRATION_0020_SPEC)
_MIGRATION_0020_SPEC.loader.exec_module(_MIGRATION_0020)


class _Schema0020Operations(_Schema0016Operations):
    def create_check_constraint(
        self,
        name: str,
        table_or_condition: str,
        condition: str | None = None,
    ) -> None:
        if condition is None:
            super().create_check_constraint(name, table_or_condition)
            return
        self.connection.exec_driver_sql(
            f'ALTER TABLE "{self.schema}"."{table_or_condition}" '
            f'ADD CONSTRAINT "{name}" CHECK ({condition})'
        )


def test_migration_chain_fresh_0001_to_0020_orphan_trigger_and_downgrade(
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

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin_engine, pub_schema, auth_schema, _rt_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0020_security_ux_lifecycle",
            )

            cols = {
                col["name"]
                for col in inspect(conn).get_columns("restaurants", schema=pub_schema)
            }
            assert {"owner_full_name", "fssai_number", "pan_number", "gst_number"} <= cols

            # 1. Owner deleted with NO orders -> orphaned shop deleted automatically.
            owner_a = uuid4()
            shop_a = uuid4()
            conn.execute(
                text(f'INSERT INTO "{auth_schema}".users (id) VALUES (:id)'),
                {"id": owner_a},
            )
            conn.execute(
                text(
                    f'UPDATE "{pub_schema}".profiles SET email = \'ownera@campus.edu\' WHERE id = :id'
                ),
                {"id": owner_a},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurants '
                    "(id, name, slug, vendor_type, status) "
                    "VALUES (:id, 'No Orders Shop', 'no-orders-shop', 'shop', 'approved')"
                ),
                {"id": shop_a},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurant_members '
                    "(id, restaurant_id, user_id, role) "
                    "VALUES (:id, :rid, :uid, 'owner')"
                ),
                {"id": uuid4(), "rid": shop_a, "uid": owner_a},
            )
            conn.execute(
                text(f'DELETE FROM "{auth_schema}".users WHERE id = :id'),
                {"id": owner_a},
            )
            still_there = conn.execute(
                text(f'SELECT count(*) FROM "{pub_schema}".restaurants WHERE id = :rid'),
                {"rid": shop_a},
            ).scalar_one()
            assert still_there == 0

            # 2. Owner deleted/disabled WITH orders -> shop suspended + closed immediately.
            owner_b = uuid4()
            cust_id = uuid4()
            shop_b = uuid4()
            for uid, mail in ((owner_b, "ownerb@campus.edu"), (cust_id, "custb@campus.edu")):
                conn.execute(
                    text(f'INSERT INTO "{auth_schema}".users (id) VALUES (:id)'),
                    {"id": uid},
                )
                conn.execute(
                    text(
                        f'UPDATE "{pub_schema}".profiles SET email = :mail WHERE id = :id'
                    ),
                    {"id": uid, "mail": mail},
                )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurants '
                    "(id, name, slug, vendor_type, status, is_closed) "
                    "VALUES (:id, 'Ledger Cafe', 'ledger-cafe', 'restaurant', 'approved', false)"
                ),
                {"id": shop_b},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurant_members '
                    "(id, restaurant_id, user_id, role) "
                    "VALUES (:id, :rid, :uid, 'owner')"
                ),
                {"id": uuid4(), "rid": shop_b, "uid": owner_b},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".orders '
                    "(id, customer_id, restaurant_id, order_number, "
                    "subtotal, commission_amount, restaurant_amount, total_amount) "
                    "VALUES (:id, :cid, :rid, 'BL-0020', 100.00, 5.00, 95.00, 100.00)"
                ),
                {"id": uuid4(), "cid": cust_id, "rid": shop_b},
            )
            conn.execute(
                text(f'DELETE FROM "{auth_schema}".users WHERE id = :id'),
                {"id": owner_b},
            )
            row = conn.execute(
                text(
                    f'SELECT status, is_closed FROM "{pub_schema}".restaurants WHERE id = :rid'
                ),
                {"rid": shop_b},
            ).one()
            assert row[0] == "suspended"
            assert row[1] is True

            # 3. Extended notification_outbox event_types accepted.
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".orders '
                    "(id, customer_id, restaurant_id, order_number, "
                    "subtotal, commission_amount, restaurant_amount, total_amount) "
                    "VALUES (:id, :cid, :rid, 'BL-0020-2', 50.00, 2.50, 47.50, 50.00)"
                ),
                {"id": (oid := uuid4()), "cid": cust_id, "rid": shop_b},
            )
            for ev in ("order.accepted", "order.rejected", "order.cancelled"):
                conn.execute(
                    text(
                        f'INSERT INTO "{pub_schema}".notification_outbox '
                        "(id, event_type, dedup_key, order_id, restaurant_id, customer_id, topic, payload_json) "
                        "VALUES (:id, :ev, :dk, :oid, :rid, :cid, :topic, '{}')"
                    ),
                    {
                        "id": uuid4(),
                        "ev": ev,
                        "dk": f"{ev}:{oid}",
                        "oid": oid,
                        "rid": shop_b,
                        "cid": cust_id,
                        "topic": f"customer:{cust_id}",
                    },
                )

            # Downgrade 0020 -> 0019 cleans triggers and KYC columns.
            conn.execute(
                text(
                    f'DELETE FROM "{pub_schema}".notification_outbox '
                    "WHERE event_type NOT IN ('order.paid', 'order.ready_for_pickup', 'order.completed')"
                )
            )
            ops = _Schema0020Operations(conn, pub_schema)
            monkeypatch.setattr(_MIGRATION_0020, "op", ops)
            _MIGRATION_0020.downgrade()
            cols_after = {
                col["name"]
                for col in inspect(conn).get_columns("restaurants", schema=pub_schema)
            }
            assert "owner_full_name" not in cols_after
            assert "pan_number" not in cols_after


def test_migration_0020_restricted_role_cascade_and_security_definer_postgres() -> None:
    """Verify 0020 triggers run safely via SECURITY DEFINER under a restricted non-owner auth role."""
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    db_url = _validated_database_url(raw_url)
    cfg, script = _alembic_config_and_script()
    suffix = uuid4().hex[:10]
    pub_owner_role = f"mig20_pub_owner_{suffix}"
    auth_admin_role = f"mig20_auth_admin_{suffix}"

    outer_admin = create_engine(db_url, pool_pre_ping=True)
    current_exec = ""
    try:
        with outer_admin.begin() as conn:
            current_exec = str(conn.execute(text("SELECT current_user")).scalar_one())
            for r in ("anon", "authenticated"):
                exists = conn.execute(
                    text("SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = :r)"),
                    {"r": r},
                ).scalar_one()
                if not exists:
                    conn.exec_driver_sql(f"CREATE ROLE {r} NOLOGIN")
            conn.exec_driver_sql(
                f'CREATE ROLE "{pub_owner_role}" NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE'
            )
            conn.exec_driver_sql(
                f'CREATE ROLE "{auth_admin_role}" NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE'
            )
            conn.exec_driver_sql(f'GRANT "{pub_owner_role}" TO "{current_exec}"')
            conn.exec_driver_sql(f'GRANT "{auth_admin_role}" TO "{current_exec}"')

        with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin_engine, pub_schema, auth_schema, _rt_schema):
            with scoped_engine.begin() as conn:
                conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0020_security_ux_lifecycle",
                )

                # Verify SECURITY DEFINER + empty search_path + revoked PUBLIC/anon/authenticated EXECUTE.
                fn_rows = {
                    row["proname"]: row
                    for row in conn.execute(
                        text(
                            """
                            SELECT p.proname::text AS proname,
                                   p.prosecdef AS prosecdef,
                                   p.proconfig AS proconfig
                            FROM pg_catalog.pg_proc AS p
                            INNER JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
                            WHERE n.nspname = :pub_schema
                              AND p.proname IN (
                                  'cleanup_orphaned_restaurant',
                                  'handle_restaurant_member_owner_change',
                                  'handle_profile_disabled_owner_change'
                              )
                            """
                        ),
                        {"pub_schema": pub_schema},
                    ).mappings()
                }
                assert set(fn_rows) == {
                    "cleanup_orphaned_restaurant",
                    "handle_restaurant_member_owner_change",
                    "handle_profile_disabled_owner_change",
                }
                for fn_row in fn_rows.values():
                    assert fn_row["prosecdef"] is True
                    assert fn_row["proconfig"] is not None
                    assert any("search_path=" in cfg_item for cfg_item in fn_row["proconfig"])

                for role_name in ("public", "anon", "authenticated"):
                    assert (
                        conn.execute(
                            text(
                                f"SELECT has_function_privilege(:role_name, '\"{pub_schema}\".cleanup_orphaned_restaurant(text, uuid)', 'EXECUTE')"
                            ),
                            {"role_name": role_name},
                        ).scalar_one()
                        is False
                    )

                # Simulate restricted non-owner auth_admin role vs public table owner role + RLS.
                conn.exec_driver_sql(f'ALTER SCHEMA "{pub_schema}" OWNER TO "{pub_owner_role}"')
                conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA "{pub_schema}" TO "{auth_admin_role}"')
                conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA "{auth_schema}" TO "{auth_admin_role}", "{pub_owner_role}"')
                for tbl in (
                    "profiles",
                    "restaurants",
                    "restaurant_members",
                    "orders",
                    "commission_ledger",
                    "menu_categories",
                    "menu_items",
                    "menu_seed_tombstones",
                ):
                    conn.exec_driver_sql(
                        f'ALTER TABLE "{pub_schema}"."{tbl}" OWNER TO "{pub_owner_role}"'
                    )
                    conn.exec_driver_sql(
                        f'ALTER TABLE "{pub_schema}"."{tbl}" ENABLE ROW LEVEL SECURITY'
                    )
                for fn_sig in (
                    "cleanup_orphaned_restaurant(text, uuid)",
                    "handle_restaurant_member_owner_change()",
                    "handle_profile_disabled_owner_change()",
                ):
                    conn.exec_driver_sql(
                        f'ALTER FUNCTION "{pub_schema}".{fn_sig} OWNER TO "{pub_owner_role}"'
                    )
                conn.exec_driver_sql(
                    f'ALTER TABLE "{auth_schema}".users OWNER TO "{auth_admin_role}"'
                )
                # auth_admin_role has NO privileges on restaurants/orders/commission_ledger;
                # only FK-cascade DELETE on profiles & restaurant_members.
                conn.exec_driver_sql(
                    f'GRANT DELETE ON "{pub_schema}".profiles, "{pub_schema}".restaurant_members TO "{auth_admin_role}"'
                )

                # Seed 3 restaurants:
                # - rest_no_orders: single owner deleted from auth.users -> deleted cleanly.
                # - rest_with_order: single owner deleted from auth.users -> suspended + closed.
                # - rest_disabled_owner: owner disabled via profiles.disabled_at -> suspended + closed.
                # - rest_co_owned: one owner disabled, second active owner remains -> stays approved.
                owner_del_clean = uuid4()
                owner_del_ledger = uuid4()
                owner_disabled = uuid4()
                owner_co_1 = uuid4()
                owner_co_2 = uuid4()
                cust_id = uuid4()

                for uid, mail in (
                    (owner_del_clean, "delclean@campus.edu"),
                    (owner_del_ledger, "delledger@campus.edu"),
                    (owner_disabled, "disabled@campus.edu"),
                    (owner_co_1, "co1@campus.edu"),
                    (owner_co_2, "co2@campus.edu"),
                    (cust_id, "cust@campus.edu"),
                ):
                    conn.execute(
                        text(f'INSERT INTO "{auth_schema}".users (id, email) VALUES (:id, :mail)'),
                        {"id": uid, "mail": mail},
                    )
                    conn.execute(
                        text(
                            f'UPDATE "{pub_schema}".profiles SET email = :mail WHERE id = :id'
                        ),
                        {"id": uid, "mail": mail},
                    )

                rest_no_orders = uuid4()
                rest_with_order = uuid4()
                rest_disabled_owner = uuid4()
                rest_co_owned = uuid4()
                for rid, name, slug in (
                    (rest_no_orders, "Clean Orphan", "clean-orphan"),
                    (rest_with_order, "Order Orphan", "order-orphan"),
                    (rest_disabled_owner, "Disabled Owner", "disabled-owner"),
                    (rest_co_owned, "Co Owned", "co-owned"),
                ):
                    conn.execute(
                        text(
                            f'INSERT INTO "{pub_schema}".restaurants '
                            "(id, name, slug, vendor_type, status, is_closed) "
                            "VALUES (:id, :name, :slug, 'shop', 'approved', false)"
                        ),
                        {"id": rid, "name": name, "slug": slug},
                    )

                for rid, uid in (
                    (rest_no_orders, owner_del_clean),
                    (rest_with_order, owner_del_ledger),
                    (rest_disabled_owner, owner_disabled),
                    (rest_co_owned, owner_co_1),
                    (rest_co_owned, owner_co_2),
                ):
                    conn.execute(
                        text(
                            f'INSERT INTO "{pub_schema}".restaurant_members '
                            "(id, restaurant_id, user_id, role) "
                            "VALUES (:id, :rid, :uid, 'owner')"
                        ),
                        {"id": uuid4(), "rid": rid, "uid": uid},
                    )

                for rid, idx in ((rest_with_order, 1), (rest_disabled_owner, 2)):
                    conn.execute(
                        text(
                            f'INSERT INTO "{pub_schema}".orders '
                            "(id, customer_id, restaurant_id, order_number, "
                            "subtotal, commission_amount, restaurant_amount, total_amount) "
                            f"VALUES (:id, :cid, :rid, 'BL-R-{idx}', 100.00, 5.00, 95.00, 100.00)"
                        ),
                        {"id": uuid4(), "cid": cust_id, "rid": rid},
                    )

                # Test 3: Verify restricted auth_admin_role CANNOT directly touch restaurants/orders
                # or directly call cleanup_orphaned_restaurant() -> fails with 42501.
                conn.exec_driver_sql(f'SET LOCAL ROLE "{auth_admin_role}"')
                for denied_sql in (
                    f'SELECT * FROM "{pub_schema}".restaurants',
                    f'DELETE FROM "{pub_schema}".restaurants WHERE id = \'{rest_no_orders}\'',
                    f'SELECT * FROM "{pub_schema}".orders',
                    f'SELECT "{pub_schema}".cleanup_orphaned_restaurant(\'{pub_schema}\', \'{rest_no_orders}\'::uuid)',
                ):
                    with pytest.raises(ProgrammingError) as exc_info:
                        with conn.begin_nested():
                            conn.exec_driver_sql(denied_sql)
                    assert getattr(exc_info.value.orig, "sqlstate", None) == "42501"

                # Test 2/4/6/7: Same restricted auth_admin_role deletes auth.users rows -> cascade succeeds via SECURITY DEFINER!
                conn.execute(
                    text(f'DELETE FROM "{auth_schema}".users WHERE id = :id'),
                    {"id": owner_del_clean},
                )
                conn.execute(
                    text(f'DELETE FROM "{auth_schema}".users WHERE id = :id'),
                    {"id": owner_del_ledger},
                )
                conn.exec_driver_sql("RESET ROLE")

                # Verify clean orphan deleted & ledger orphan suspended/closed.
                assert (
                    conn.execute(
                        text(f'SELECT count(*) FROM "{pub_schema}".restaurants WHERE id = :rid'),
                        {"rid": rest_no_orders},
                    ).scalar_one()
                    == 0
                )
                assert conn.execute(
                    text(f'SELECT status, is_closed FROM "{pub_schema}".restaurants WHERE id = :rid'),
                    {"rid": rest_with_order},
                ).one() == ("suspended", True)

                # Test 5: Disabling owner profile suspends/closes single-owner shop, keeps co-owned shop approved.
                conn.execute(
                    text(f'UPDATE "{pub_schema}".profiles SET disabled_at = now() WHERE id = :id'),
                    {"id": owner_disabled},
                )
                conn.execute(
                    text(f'UPDATE "{pub_schema}".profiles SET disabled_at = now() WHERE id = :id'),
                    {"id": owner_co_1},
                )
                assert conn.execute(
                    text(f'SELECT status, is_closed FROM "{pub_schema}".restaurants WHERE id = :rid'),
                    {"rid": rest_disabled_owner},
                ).one() == ("suspended", True)
                assert conn.execute(
                    text(f'SELECT status, is_closed FROM "{pub_schema}".restaurants WHERE id = :rid'),
                    {"rid": rest_co_owned},
                ).one() == ("approved", False)

                # Test 3b: Verify actual permission failure if SECURITY DEFINER function owner loses DELETE privilege.
                conn.exec_driver_sql(
                    f'REVOKE DELETE ON "{pub_schema}".restaurants FROM "{pub_owner_role}"'
                )
                extra_owner = uuid4()
                extra_rest = uuid4()
                conn.execute(
                    text(f'INSERT INTO "{auth_schema}".users (id, email) VALUES (:id, :mail)'),
                    {"id": extra_owner, "mail": "extra@campus.edu"},
                )
                conn.execute(
                    text(
                        f'INSERT INTO "{pub_schema}".restaurants '
                        "(id, name, slug, vendor_type, status, is_closed) "
                        "VALUES (:id, 'Perm Fail Shop', 'perm-fail-shop', 'shop', 'approved', false)"
                    ),
                    {"id": extra_rest},
                )
                conn.execute(
                    text(
                        f'INSERT INTO "{pub_schema}".restaurant_members '
                        "(id, restaurant_id, user_id, role) "
                        "VALUES (:id, :rid, :uid, 'owner')"
                    ),
                    {"id": uuid4(), "rid": extra_rest, "uid": extra_owner},
                )
                conn.exec_driver_sql(f'SET LOCAL ROLE "{auth_admin_role}"')
                with pytest.raises(ProgrammingError) as exc_info:
                    with conn.begin_nested():
                        conn.execute(
                            text(f'DELETE FROM "{auth_schema}".users WHERE id = :id'),
                            {"id": extra_owner},
                        )
                assert getattr(exc_info.value.orig, "sqlstate", None) == "42501"
                conn.exec_driver_sql("RESET ROLE")

                # Reclaim schema & object ownership cleanly for fixture teardown.
                conn.exec_driver_sql(
                    f'GRANT ALL ON "{pub_schema}".restaurants TO "{pub_owner_role}"'
                )
                for tbl in (
                    "profiles",
                    "restaurants",
                    "restaurant_members",
                    "orders",
                    "commission_ledger",
                    "menu_categories",
                    "menu_items",
                    "menu_seed_tombstones",
                ):
                    conn.exec_driver_sql(
                        f'ALTER TABLE "{pub_schema}"."{tbl}" OWNER TO "{current_exec}"'
                    )
                for fn_sig in (
                    "cleanup_orphaned_restaurant(text, uuid)",
                    "handle_restaurant_member_owner_change()",
                    "handle_profile_disabled_owner_change()",
                ):
                    conn.exec_driver_sql(
                        f'ALTER FUNCTION "{pub_schema}".{fn_sig} OWNER TO "{current_exec}"'
                    )
                conn.exec_driver_sql(f'ALTER SCHEMA "{pub_schema}" OWNER TO "{current_exec}"')
                conn.exec_driver_sql(f'ALTER TABLE "{auth_schema}".users OWNER TO "{current_exec}"')
                conn.exec_driver_sql(
                    f'REVOKE ALL ON ALL TABLES IN SCHEMA "{pub_schema}" FROM "{auth_admin_role}", "{pub_owner_role}"'
                )
                conn.exec_driver_sql(
                    f'REVOKE ALL ON SCHEMA "{pub_schema}" FROM "{auth_admin_role}", "{pub_owner_role}"'
                )
                conn.exec_driver_sql(
                    f'REVOKE ALL ON SCHEMA "{auth_schema}" FROM "{auth_admin_role}", "{pub_owner_role}"'
                )
    finally:
        with outer_admin.begin() as conn:
            conn.exec_driver_sql(f'REVOKE "{auth_admin_role}" FROM "{current_exec}"')
            conn.exec_driver_sql(f'REVOKE "{pub_owner_role}" FROM "{current_exec}"')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{auth_admin_role}"')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{pub_owner_role}"')
        outer_admin.dispose()


def test_migration_0020_downgrade_preflight_guards_and_atomicity_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify 0020 downgrade fails closed on newer outbox events or KYC data without partial DDL."""
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin_engine, pub_schema, auth_schema, _rt_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0020_security_ux_lifecycle",
            )

            cust_id = uuid4()
            rest_id = uuid4()
            order_id = uuid4()
            conn.execute(
                text(f'INSERT INTO "{auth_schema}".users (id) VALUES (:id)'),
                {"id": cust_id},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurants '
                    "(id, name, slug, vendor_type, status, pan_number) "
                    "VALUES (:id, 'KYC Shop', 'kyc-shop', 'shop', 'approved', 'ABCDE1234F')"
                ),
                {"id": rest_id},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".orders '
                    "(id, customer_id, restaurant_id, order_number, "
                    "subtotal, commission_amount, restaurant_amount, total_amount) "
                    "VALUES (:id, :cid, :rid, 'BL-DG-1', 100.00, 5.00, 95.00, 100.00)"
                ),
                {"id": order_id, "cid": cust_id, "rid": rest_id},
            )
            outbox_id = uuid4()
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".notification_outbox '
                    "(id, event_type, dedup_key, order_id, restaurant_id, customer_id, topic, payload_json) "
                    "VALUES (:id, 'order.accepted', :dk, :oid, :rid, :cid, :topic, '{}')"
                ),
                {
                    "id": outbox_id,
                    "dk": f"order.accepted:{order_id}",
                    "oid": order_id,
                    "rid": rest_id,
                    "cid": cust_id,
                    "topic": f"customer:{cust_id}",
                },
            )

            ops = _Schema0020Operations(conn, pub_schema)
            monkeypatch.setattr(_MIGRATION_0020, "op", ops)

            # 1. Newer notification_outbox event_type blocks downgrade before any DDL.
            with pytest.raises(RuntimeError, match="notification_outbox rows exist"):
                _MIGRATION_0020.downgrade()

            # Delete incompatible outbox row; KYC column data still blocks downgrade before any DDL.
            conn.execute(
                text(f'DELETE FROM "{pub_schema}".notification_outbox WHERE id = :id'),
                {"id": outbox_id},
            )
            with pytest.raises(RuntimeError, match="restaurant KYC fields"):
                _MIGRATION_0020.downgrade()

            # Verify triggers, functions, KYC columns, data, and alembic_version are untouched.
            assert (
                conn.execute(
                    text(f'SELECT version_num FROM "{pub_schema}".alembic_version')
                ).scalar_one()
                == "0020_security_ux_lifecycle"
            )
            assert (
                conn.execute(
                    text(f'SELECT pan_number FROM "{pub_schema}".restaurants WHERE id = :rid'),
                    {"rid": rest_id},
                ).scalar_one()
                == "ABCDE1234F"
            )
            trigger_count = conn.execute(
                text(
                    """
                    SELECT count(*)
                    FROM pg_catalog.pg_trigger AS t
                    JOIN pg_catalog.pg_class AS c ON c.oid = t.tgrelid
                    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                    WHERE n.nspname = :pub_schema
                      AND t.tgname IN (
                          'trg_restaurant_members_orphan_cleanup',
                          'trg_profiles_disable_owner_cleanup'
                      )
                    """
                ),
                {"pub_schema": pub_schema},
            ).scalar_one()
            assert trigger_count == 2

            # Clear KYC data -> downgrade now succeeds cleanly.
            conn.execute(
                text(f'UPDATE "{pub_schema}".restaurants SET pan_number = NULL WHERE id = :rid'),
                {"rid": rest_id},
            )
            _MIGRATION_0020.downgrade()
            cols_after = {
                col["name"]
                for col in inspect(conn).get_columns("restaurants", schema=pub_schema)
            }
            assert {"owner_full_name", "fssai_number", "pan_number", "gst_number"}.isdisjoint(cols_after)
