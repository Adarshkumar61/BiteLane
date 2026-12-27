"""Isolated PostgreSQL tests for migration 0017_restaurant_schedule_realtime."""

import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, ProgrammingError

from tests.integration.test_migration_0012_postgres import (
    _EXPECTED_MIGRATION_CHAIN,
    _alembic_config_and_script,
    _isolated_chain_schemas,
    _run_alembic_upgrade,
)
from tests.integration.test_migration_0016_postgres import _Schema0016Operations

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_MIGRATION_0017_PATH = (
    _BACKEND_DIR
    / "alembic"
    / "versions"
    / "0017_restaurant_schedule_realtime.py"
)
_MIGRATION_0017_SPEC = importlib.util.spec_from_file_location(
    "migration_0017_postgres_test",
    _MIGRATION_0017_PATH,
)
assert _MIGRATION_0017_SPEC is not None
assert _MIGRATION_0017_SPEC.loader is not None
_MIGRATION_0017 = importlib.util.module_from_spec(_MIGRATION_0017_SPEC)
_MIGRATION_0017_SPEC.loader.exec_module(_MIGRATION_0017)


def test_migration_chain_fresh_0001_to_0017_schedule_realtime_and_downgrade(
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
            # Upgrade to 0016 and insert a pre-existing restaurant first to verify safe defaults.
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0016_pickup_completion_bypass",
            )
            existing_rest_id = uuid4()
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurants '
                    "(id, name, slug, vendor_type, status) "
                    "VALUES (:id, 'Existing Cafe', 'existing-cafe', 'restaurant', 'approved')"
                ),
                {"id": existing_rest_id},
            )

            for role_name in ("anon", "authenticated"):
                role_present = conn.execute(
                    text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :r)"),
                    {"r": role_name},
                ).scalar_one()
                if not role_present:
                    conn.exec_driver_sql(f"CREATE ROLE {role_name} NOLOGIN")

            # Also create minimal realtime schema stub (`realtime.messages` + `realtime.topic()`)
            # when missing so 0017 policy creation & downgrade are genuinely verified in Postgres.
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
                version_num = conn.execute(
                    text(f'SELECT version_num FROM "{pub_schema}".alembic_version')
                ).scalar_one()
                assert version_num == "0017_restaurant_schedule_realtime"

                rest_cols = {
                    col["name"]
                    for col in inspect(conn).get_columns("restaurants", schema=pub_schema)
                }
                assert {
                    "opening_time",
                    "closing_time",
                    "is_closed",
                    "closed_days",
                    "timezone",
                }.issubset(rest_cols)

                row = conn.execute(
                    text(
                        f'SELECT opening_time, closing_time, is_closed, closed_days, timezone '
                        f'FROM "{pub_schema}".restaurants WHERE id = :id'
                    ),
                    {"id": existing_rest_id},
                ).one()
                assert row.opening_time is None
                assert row.closing_time is None
                assert row.is_closed is False
                assert row.closed_days == []
                assert row.timezone == "Asia/Kolkata"

                # Paired/distinct schedule constraints fail closed.
                with pytest.raises(IntegrityError):
                    with conn.begin_nested():
                        conn.execute(
                            text(
                                f'INSERT INTO "{pub_schema}".restaurants '
                                "(id, name, slug, vendor_type, status, opening_time) "
                                "VALUES (:id, 'Half Sched', 'half-sched', 'restaurant', 'approved', '09:00:00')"
                            ),
                            {"id": uuid4()},
                        )

                with pytest.raises(IntegrityError):
                    with conn.begin_nested():
                        conn.execute(
                            text(
                                f'INSERT INTO "{pub_schema}".restaurants '
                                "(id, name, slug, vendor_type, status, opening_time, closing_time) "
                                "VALUES (:id, 'Same Sched', 'same-sched', 'restaurant', 'approved', '09:00:00', '09:00:00')"
                            ),
                            {"id": uuid4()},
                        )

                with pytest.raises(IntegrityError):
                    with conn.begin_nested():
                        conn.execute(
                            text(
                                f'INSERT INTO "{pub_schema}".restaurants '
                                "(id, name, slug, vendor_type, status, timezone) "
                                "VALUES (:id, 'Blank TZ', 'blank-tz', 'restaurant', 'approved', '   ')"
                            ),
                            {"id": uuid4()},
                        )

                # Verify realtime.messages policy was created with anon + authenticated SELECT only.
                menu_policy = conn.execute(
                    text(
                        """
                        SELECT cmd, roles::text[] AS roles, qual, with_check
                        FROM pg_policies
                        WHERE schemaname = 'realtime'
                          AND tablename = 'messages'
                          AND policyname = 'bitelane_realtime_menu_select'
                        """
                    )
                ).one()
                assert menu_policy.cmd == "SELECT"
                assert sorted(menu_policy.roles) == ["anon", "authenticated"]
                assert menu_policy.with_check is None
                assert "approved" in menu_policy.qual
                assert "menu:" in menu_policy.qual

                # Verify downgrade cleanly drops policy and schedule columns.
                ops = _Schema0016Operations(conn, pub_schema)
                monkeypatch.setattr(_MIGRATION_0017, "op", ops)
                _MIGRATION_0017.downgrade()

                post_cols = {
                    col["name"]
                    for col in inspect(conn).get_columns("restaurants", schema=pub_schema)
                }
                assert {
                    "opening_time",
                    "closing_time",
                    "is_closed",
                    "closed_days",
                    "timezone",
                }.isdisjoint(post_cols)
                policy_after_downgrade = conn.execute(
                    text(
                        """
                        SELECT count(*) FROM pg_policies
                        WHERE schemaname = 'realtime'
                          AND tablename = 'messages'
                          AND policyname = 'bitelane_realtime_menu_select'
                        """
                    )
                ).scalar_one()
                assert policy_after_downgrade == 0
            finally:
                if created_realtime_stub:
                    conn.exec_driver_sql("DROP SCHEMA IF EXISTS realtime CASCADE")


def test_migration_0017_non_owner_realtime_policy_validation_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    suffix = uuid4().hex[:12]
    owner_role = f"test_rt_owner_{suffix}"
    migrator_role = f"test_pg_migrator_{suffix}"

    from sqlalchemy import create_engine as _create_engine
    from tests.integration.test_migration_0012_postgres import _validated_database_url

    with _isolated_chain_schemas(raw_url) as (scoped_engine, pub_schema, _auth_schema):
        rt_schema: str | None = None
        migrated_0016 = False
        try:
            with scoped_engine.begin() as conn:
                conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
                rt_schema = conn.execute(
                    text(
                        """
                        SELECT n.nspname
                        FROM pg_class c
                        JOIN pg_namespace n ON n.oid = c.relnamespace
                        WHERE n.nspname LIKE 'mig_chain_rt_%'
                          AND c.relname = 'messages'
                        ORDER BY n.oid DESC
                        LIMIT 1
                        """
                    )
                ).scalar_one()

                for role_name in ("anon", "authenticated"):
                    role_present = conn.execute(
                        text("SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :r)"),
                        {"r": role_name},
                    ).scalar_one()
                    if not role_present:
                        conn.exec_driver_sql(f"CREATE ROLE {role_name} NOLOGIN")

                conn.exec_driver_sql(f'CREATE ROLE "{owner_role}" NOLOGIN')
                conn.exec_driver_sql(f'CREATE ROLE "{migrator_role}" NOLOGIN')
                conn.exec_driver_sql(f'GRANT ALL ON SCHEMA "{pub_schema}" TO "{migrator_role}"')
                conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA "{pub_schema}" TO "{owner_role}"')
                conn.exec_driver_sql(
                    f'GRANT USAGE ON SCHEMA "{rt_schema}" TO "{migrator_role}", "{owner_role}", anon, authenticated'
                )

                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0016_pickup_completion_bypass",
                )
                migrated_0016 = True
                conn.exec_driver_sql(
                    f'GRANT ALL ON ALL TABLES IN SCHEMA "{pub_schema}" TO "{migrator_role}"'
                )
                conn.exec_driver_sql(
                    f'GRANT SELECT ON "{pub_schema}".restaurants TO "{owner_role}"'
                )
                conn.exec_driver_sql(
                    f'ALTER TABLE "{pub_schema}".restaurants OWNER TO "{migrator_role}"'
                )
                conn.exec_driver_sql(
                    f'ALTER TABLE "{pub_schema}".alembic_version OWNER TO "{migrator_role}"'
                )
                conn.exec_driver_sql(
                    f'ALTER TABLE "{rt_schema}".messages OWNER TO "{owner_role}"'
                )

            # 1. Missing policy fails closed when migrating as non-owner role.
            with scoped_engine.connect() as conn:
                trans = conn.begin()
                conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
                conn.exec_driver_sql(f'SET LOCAL ROLE "{migrator_role}"')
                with pytest.raises(ProgrammingError, match="bitelane_realtime_menu_select"):
                    _run_alembic_upgrade(
                        conn,
                        cfg,
                        script,
                        pub_schema=pub_schema,
                        target_rev="0017_restaurant_schedule_realtime",
                    )
                trans.rollback()

            # 2. Permissive/wrong policy fails semantic validation as non-owner role.
            with scoped_engine.begin() as conn:
                conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
                conn.exec_driver_sql(
                    """
                    CREATE POLICY bitelane_realtime_menu_select
                        ON realtime.messages
                        AS PERMISSIVE
                        FOR SELECT
                        TO anon, authenticated
                        USING (true)
                    """
                )
                conn.exec_driver_sql("RESET ROLE")

            with scoped_engine.connect() as conn:
                trans = conn.begin()
                conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
                conn.exec_driver_sql(f'SET LOCAL ROLE "{migrator_role}"')
                with pytest.raises(ProgrammingError, match="failed semantic validation"):
                    _run_alembic_upgrade(
                        conn,
                        cfg,
                        script,
                        pub_schema=pub_schema,
                        target_rev="0017_restaurant_schedule_realtime",
                    )
                trans.rollback()

            # 3. Exact documented owner policy passes validation for non-owner migrator.
            with scoped_engine.begin() as conn:
                conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
                conn.exec_driver_sql(
                    "DROP POLICY IF EXISTS bitelane_realtime_menu_select ON realtime.messages"
                )
                conn.exec_driver_sql(
                    f"""
                    CREATE POLICY bitelane_realtime_menu_select
                        ON realtime.messages
                        AS PERMISSIVE
                        FOR SELECT
                        TO anon, authenticated
                        USING (
                            extension = 'broadcast'
                            AND EXISTS (
                                SELECT 1
                                FROM "{pub_schema}".restaurants AS r
                                WHERE (r.status)::text = 'approved'
                                  AND realtime.topic() = ('menu:' || (r.slug)::text)
                            )
                        )
                    """
                )
                conn.exec_driver_sql("RESET ROLE")

            with scoped_engine.begin() as conn:
                conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
                conn.exec_driver_sql(f'SET LOCAL ROLE "{migrator_role}"')
                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0017_restaurant_schedule_realtime",
                )
                conn.exec_driver_sql("RESET ROLE")
                assert (
                    conn.execute(
                        text(f'SELECT version_num FROM "{pub_schema}".alembic_version')
                    ).scalar_one()
                    == "0017_restaurant_schedule_realtime"
                )
        finally:
            with scoped_engine.begin() as conn:
                if rt_schema is not None:
                    conn.exec_driver_sql(
                        f'ALTER TABLE "{rt_schema}".messages OWNER TO CURRENT_USER'
                    )
                    conn.exec_driver_sql(
                        f'REVOKE ALL ON SCHEMA "{rt_schema}" FROM "{migrator_role}", "{owner_role}"'
                    )
                if migrated_0016:
                    conn.exec_driver_sql(
                        f'ALTER TABLE "{pub_schema}".restaurants OWNER TO CURRENT_USER'
                    )
                    conn.exec_driver_sql(
                        f'ALTER TABLE "{pub_schema}".alembic_version OWNER TO CURRENT_USER'
                    )
                    conn.exec_driver_sql(
                        f'REVOKE ALL ON ALL TABLES IN SCHEMA "{pub_schema}" FROM "{migrator_role}", "{owner_role}"'
                    )
                conn.exec_driver_sql(
                    f'REVOKE ALL ON SCHEMA "{pub_schema}" FROM "{migrator_role}", "{owner_role}"'
                )

    cleanup_engine = _create_engine(_validated_database_url(raw_url), pool_pre_ping=True)
    try:
        with cleanup_engine.begin() as conn:
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{migrator_role}"')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{owner_role}"')
    finally:
        cleanup_engine.dispose()
