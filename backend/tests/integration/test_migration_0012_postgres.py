"""Isolated PostgreSQL tests for migration 0012 Google OAuth profile completion."""

from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.runtime.environment import EnvironmentContext
from alembic.runtime.migration import MigrationStep
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.exc import IntegrityError

from tests.integration.test_migration_0007_postgres import (
    _MIGRATION as _MIGRATION_0007,
    _SchemaOperations,
    _validated_database_url,
)

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_VERSIONS_DIR = _BACKEND_DIR / "alembic" / "versions"
_MIGRATION_0012_PATH = _VERSIONS_DIR / "0012_google_oauth_profiles.py"
_EXPECTED_MIGRATION_CHAIN = [
    "0001_phase_2a",
    "0002_auth_profile",
    "0003_order_idempotency",
    "0004_payment_attempt_safety",
    "0005_razorpay_webhook_events",
    "0006_refund_lifecycle",
    "0007_verified_phone_auth",
    "0008_order_location",
    "0009_pickup_verification_security",
    "0010_phase_f_auto_cancel_refunds",
    "0011_phase_g_notifications",
    "0012_google_oauth_profiles",
]
_MIGRATION_0012_SPEC = importlib.util.spec_from_file_location(
    "migration_0012_postgres_test",
    _MIGRATION_0012_PATH,
)
assert _MIGRATION_0012_SPEC is not None
assert _MIGRATION_0012_SPEC.loader is not None
_MIGRATION_0012 = importlib.util.module_from_spec(_MIGRATION_0012_SPEC)
_MIGRATION_0012_SPEC.loader.exec_module(_MIGRATION_0012)


def _alembic_config_and_script() -> tuple[Config, ScriptDirectory]:
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    return cfg, ScriptDirectory.from_config(cfg)


def _rewrite_sql_schema(
    statement: str,
    *,
    pub_schema: str,
    auth_schema: str,
    rt_schema: str,
    auth_role: str,
) -> str:
    # Preserve `realtime.topic()` helper inside expressions while qualifying schemas cleanly.
    rewritten = statement
    rewritten = rewritten.replace("public.", f'"{pub_schema}".')
    rewritten = rewritten.replace("'public'", f"'{pub_schema}'")
    rewritten = rewritten.replace("auth.", f'"{auth_schema}".')
    rewritten = rewritten.replace("'auth'", f"'{auth_schema}'")
    rewritten = rewritten.replace("realtime.", f'"{rt_schema}".')
    rewritten = rewritten.replace("'realtime'", f"'{rt_schema}'")
    rewritten = rewritten.replace("TO authenticated", f'TO "{auth_role}"')
    rewritten = rewritten.replace("ARRAY['authenticated']", f"ARRAY['{auth_role}']")
    return rewritten


class _Schema0012Operations(_SchemaOperations):
    def __init__(self, connection, schema: str) -> None:
        super().__init__(connection, schema)
        self._active_table: str | None = None

    def batch_alter_table(self, table_name: str):
        self._active_table = table_name
        return self

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self._active_table = None
        return False

    def add_column(self, column_or_table, column=None) -> None:
        if column is None:
            assert self._active_table == "profiles"
            super().add_column("profiles", column_or_table)
        else:
            super().add_column(column_or_table, column)

    def create_check_constraint(self, name: str, condition: str) -> None:
        assert self._active_table == "profiles"
        self.connection.exec_driver_sql(
            f'ALTER TABLE "{self.schema}".profiles '
            f'ADD CONSTRAINT "{name}" CHECK ({condition})'
        )

    def drop_constraint(self, name, table_name=None, schema=None, type_=None) -> None:
        target_table = table_name or self._active_table or "profiles"
        super().drop_constraint(name, target_table, schema=schema, type_=type_)

    def drop_column(self, column_or_table, column_name=None, schema=None) -> None:
        if column_name is None:
            assert self._active_table == "profiles"
            super().drop_column("profiles", column_or_table, schema=schema)
        else:
            super().drop_column(column_or_table, column_name, schema=schema)


def test_migration_0012_postgres_google_trigger_and_location_constraints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    engine = create_engine(_validated_database_url(raw_url), pool_pre_ping=True)
    schema = f"mig12_pg_{uuid4().hex[:12]}"

    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            conn.exec_driver_sql(
                f"""
                CREATE TABLE "{schema}".auth_users (
                    id uuid PRIMARY KEY,
                    phone text NULL,
                    phone_confirmed_at timestamptz NULL,
                    email text NULL,
                    raw_user_meta_data jsonb NOT NULL DEFAULT '{{}}'::jsonb
                );
                CREATE TABLE "{schema}".profiles (
                    id uuid PRIMARY KEY REFERENCES "{schema}".auth_users(id) ON DELETE CASCADE,
                    full_name varchar(200) NULL,
                    phone varchar(32) NULL,
                    role varchar(16) NOT NULL DEFAULT 'customer',
                    created_at timestamptz NOT NULL DEFAULT now(),
                    updated_at timestamptz NOT NULL DEFAULT now()
                );
                """
            )
            legacy_uid = uuid4()
            conn.execute(
                text(
                    f'INSERT INTO "{schema}".auth_users (id, phone, phone_confirmed_at, email, raw_user_meta_data) '
                    f"VALUES (:id, '+919876543210', now(), 'shared@example.com', CAST(:meta AS jsonb))"
                ),
                {"id": legacy_uid, "meta": json.dumps({"full_name": "Legacy Phone User"})},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{schema}".profiles (id, full_name, phone, role) '
                    f"VALUES (:id, 'Legacy Phone User', '+919876543210', 'customer')"
                ),
                {"id": legacy_uid},
            )

            # Apply 0007 then 0012 inside isolated schema.
            ops_0007 = _SchemaOperations(conn, schema)
            monkeypatch.setattr(_MIGRATION_0007, "op", ops_0007)
            _MIGRATION_0007.upgrade()
            conn.exec_driver_sql(
                f"""
                CREATE TRIGGER on_auth_user_created
                AFTER INSERT ON "{schema}".auth_users
                FOR EACH ROW
                EXECUTE FUNCTION "{schema}".handle_new_user();
                """
            )

            ops_0012 = _Schema0012Operations(conn, schema)
            monkeypatch.setattr(_MIGRATION_0012, "op", ops_0012)
            _MIGRATION_0012.upgrade()

            # Insert a brand-new Google OAuth user using `name` metadata claim -> gets customer role + initial name.
            # Even if email matches legacy_uid, separate auth.users.id stays separate.
            google_uid = uuid4()
            conn.execute(
                text(
                    f'INSERT INTO "{schema}".auth_users (id, email, raw_user_meta_data) '
                    f"VALUES (:id, 'shared@example.com', CAST(:meta AS jsonb))"
                ),
                {
                    "id": google_uid,
                    "meta": json.dumps({"name": "Google Shopper", "role": "admin"}),
                },
            )
            google_profile = conn.execute(
                text(
                    f'SELECT full_name, email, phone, verified_phone, default_location_type, profile_completed_at, role '
                    f'FROM "{schema}".profiles WHERE id = :id'
                ),
                {"id": google_uid},
            ).one()
            assert google_profile == (
                "Google Shopper",
                "shared@example.com",
                None,
                None,
                None,
                None,
                "customer",
            )

            # Verify legacy OTP-verified user kept its verified_phone intact.
            legacy_profile = conn.execute(
                text(
                    f'SELECT verified_phone, phone_verified_at IS NOT NULL FROM "{schema}".profiles WHERE id = :id'
                ),
                {"id": legacy_uid},
            ).one()
            assert legacy_profile == ("+919876543210", True)

            # Paired location constraint must block incomplete location pairs.
            with pytest.raises(IntegrityError):
                with conn.begin_nested():
                    conn.execute(
                        text(
                            f'UPDATE "{schema}".profiles '
                            f"SET default_location_type = 'campus' WHERE id = :id"
                        ),
                        {"id": google_uid},
                    )

            # Complete profile data succeeds and downgrade fails safely while data is present.
            conn.execute(
                text(
                    f'UPDATE "{schema}".profiles '
                    f"SET default_location_type = 'outside', default_location = 'Gate 2 Road', profile_completed_at = now() "
                    f"WHERE id = :id"
                ),
                {"id": google_uid},
            )
            with pytest.raises(RuntimeError, match="Refusing downgrade"):
                _MIGRATION_0012.downgrade()

            # Once Phase data is cleared cleanly, downgrade succeeds cleanly.
            conn.execute(
                text(
                    f'UPDATE "{schema}".profiles '
                    f"SET default_location_type = NULL, default_location = NULL, profile_completed_at = NULL"
                )
            )
            _MIGRATION_0012.downgrade()
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        engine.dispose()


@contextmanager
def _isolated_chain_schemas(raw_url: str):
    db_url = _validated_database_url(raw_url)
    admin_engine = create_engine(db_url, pool_pre_ping=True)
    pub_schema = f"mig_chain_pub_{uuid4().hex[:10]}"
    auth_schema = f"mig_chain_auth_{uuid4().hex[:10]}"
    rt_schema = f"mig_chain_rt_{uuid4().hex[:10]}"
    auth_role = f"mig_chain_role_{uuid4().hex[:8]}"

    scoped_engine = create_engine(db_url, pool_pre_ping=True)

    @event.listens_for(scoped_engine, "before_cursor_execute", retval=True)
    def rewrite_schemas(_conn, _cursor, statement, parameters, _context, _executemany):
        return (
            _rewrite_sql_schema(
                statement,
                pub_schema=pub_schema,
                auth_schema=auth_schema,
                rt_schema=rt_schema,
                auth_role=auth_role,
            ),
            parameters,
        )

    try:
        with admin_engine.begin() as conn:
            conn.exec_driver_sql(f'CREATE ROLE "{auth_role}" NOLOGIN')
            conn.exec_driver_sql(f'CREATE SCHEMA "{pub_schema}"')
            conn.exec_driver_sql(f'CREATE SCHEMA "{auth_schema}"')
            conn.exec_driver_sql(f'CREATE SCHEMA "{rt_schema}"')
            conn.exec_driver_sql(
                f"""
                CREATE TABLE "{auth_schema}".users (
                    id uuid PRIMARY KEY,
                    phone text NULL,
                    phone_confirmed_at timestamptz NULL,
                    email text NULL,
                    raw_user_meta_data jsonb NOT NULL DEFAULT '{{}}'::jsonb
                );
                CREATE FUNCTION "{auth_schema}".uid() RETURNS uuid LANGUAGE sql STABLE AS $$
                    SELECT NULLIF(current_setting('bitelane.test_uid', true), '')::uuid;
                $$;
                CREATE TABLE "{rt_schema}".messages (
                    id uuid PRIMARY KEY,
                    topic text NOT NULL,
                    extension text NOT NULL,
                    event text,
                    payload jsonb
                );
                ALTER TABLE "{rt_schema}".messages ENABLE ROW LEVEL SECURITY;
                CREATE FUNCTION "{rt_schema}".topic() RETURNS text LANGUAGE sql STABLE AS $$
                    SELECT 'customer:'::text;
                $$;
                """
            )
        yield scoped_engine, pub_schema, auth_schema
    finally:
        scoped_engine.dispose()
        with admin_engine.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{pub_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{auth_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{rt_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{auth_role}"')
        admin_engine.dispose()


def _run_alembic_upgrade(
    conn,
    cfg: Config,
    script: ScriptDirectory,
    *,
    pub_schema: str,
    target_rev: str,
) -> list[str]:
    applied_revs: list[str] = []

    def upgrade(rev, _context):
        revs = script.iterate_revisions(target_rev, rev, implicit_base=True)
        return [
            MigrationStep.upgrade_from_script(script.revision_map, rev_script)
            for rev_script in reversed(list(revs))
        ]

    def on_version_apply(ctx, step, heads, run_args) -> None:
        if step.up_revision_id is not None:
            applied_revs.append(step.up_revision_id)

    with EnvironmentContext(cfg, script, fn=upgrade) as env_ctx:
        env_ctx.configure(
            connection=conn,
            version_table_schema=pub_schema,
            on_version_apply=on_version_apply,
        )
        with env_ctx.begin_transaction():
            env_ctx.run_migrations()

    return applied_revs


def test_migration_chain_fresh_0001_to_0012_postgres() -> None:
    """Verify Alembic's real revision graph upgrades a fresh Postgres schema from 0001 -> 0012."""
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    assert script.get_heads() == ["0024_prevent_paid_batch_item_reassignment"]
    ordered = [
        rev.revision
        for rev in reversed(list(script.walk_revisions("base", "0012_google_oauth_profiles")))
    ]
    assert ordered == _EXPECTED_MIGRATION_CHAIN

    with _isolated_chain_schemas(raw_url) as (scoped_engine, pub_schema, auth_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            applied = _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0012_google_oauth_profiles",
            )
            assert applied == _EXPECTED_MIGRATION_CHAIN
            version_num = conn.execute(
                text(f'SELECT version_num FROM "{pub_schema}".alembic_version')
            ).scalar_one()
            assert version_num == "0012_google_oauth_profiles"

            profile_cols = {
                col["name"] for col in inspect(conn).get_columns("profiles", schema=pub_schema)
            }
            assert {
                "email",
                "verified_phone",
                "phone_verified_at",
                "default_location_type",
                "default_location",
                "profile_completed_at",
                "disabled_at",
            }.issubset(profile_cols)

            google_id = uuid4()
            conn.execute(
                text(
                    f'INSERT INTO "{auth_schema}".users (id, email, raw_user_meta_data) '
                    "VALUES (:g_id, 'freshgoogle@example.com', CAST('{\"name\":\"Fresh Google\", \"role\":\"admin\"}' AS jsonb))"
                ),
                {"g_id": google_id},
            )
            row = conn.execute(
                text(
                    f'SELECT role, full_name, verified_phone FROM "{pub_schema}".profiles WHERE id = :g_id'
                ),
                {"g_id": google_id},
            ).one()
            assert tuple(row) == ("customer", "Fresh Google", None)


def test_migration_chain_0006_baseline_to_0012_postgres() -> None:
    """Verify Alembic upgrades cleanly from live baseline 0006_refund_lifecycle through 0012."""
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    with _isolated_chain_schemas(raw_url) as (scoped_engine, pub_schema, auth_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')

            applied_to_0006 = _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0006_refund_lifecycle",
            )
            assert applied_to_0006 == _EXPECTED_MIGRATION_CHAIN[:6]
            assert (
                conn.execute(
                    text(f'SELECT version_num FROM "{pub_schema}".alembic_version')
                ).scalar_one()
                == "0006_refund_lifecycle"
            )

            # Seed pre-0007 existing accounts (customer, restaurant owner, admin) at 0006_refund_lifecycle.
            cust_id = uuid4()
            owner_id = uuid4()
            admin_id = uuid4()
            rest_id = uuid4()
            conn.execute(
                text(
                    f'INSERT INTO "{auth_schema}".users (id, email, phone, phone_confirmed_at, raw_user_meta_data) '
                    "VALUES "
                    "(:c_id, 'legacy_cust@example.com', '+919876543210', now(), CAST('{\"full_name\":\"Legacy Customer\"}' AS jsonb)), "
                    "(:o_id, 'owner@example.com', NULL, NULL, CAST('{\"full_name\":\"Cafe Owner\"}' AS jsonb)), "
                    "(:a_id, 'admin@example.com', NULL, NULL, CAST('{\"full_name\":\"Site Admin\"}' AS jsonb))"
                ),
                {"c_id": cust_id, "o_id": owner_id, "a_id": admin_id},
            )
            conn.execute(
                text(
                    f'UPDATE "{pub_schema}".profiles SET role = \'admin\' WHERE id = :a_id'
                ),
                {"a_id": admin_id},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurants (id, name, slug, status) '
                    "VALUES (:r_id, 'Existing Rest', 'existing-rest', 'approved')"
                ),
                {"r_id": rest_id},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurant_members (id, restaurant_id, user_id, role) '
                    "VALUES (:m_id, :r_id, :o_id, 'owner')"
                ),
                {"m_id": uuid4(), "r_id": rest_id, "o_id": owner_id},
            )

            # Continue upgrading 0007 -> 0012 on top of the 0006 data.
            applied_to_0012 = _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0012_google_oauth_profiles",
            )
            assert applied_to_0012 == _EXPECTED_MIGRATION_CHAIN[6:]
            assert (
                conn.execute(
                    text(f'SELECT version_num FROM "{pub_schema}".alembic_version')
                ).scalar_one()
                == "0012_google_oauth_profiles"
            )

            profile_cols = {
                col["name"] for col in inspect(conn).get_columns("profiles", schema=pub_schema)
            }
            assert {
                "email",
                "verified_phone",
                "phone_verified_at",
                "default_location_type",
                "default_location",
                "profile_completed_at",
                "disabled_at",
            }.issubset(profile_cols)

            # Verify Google OAuth insert via updated handle_new_user() on real chain.
            google_id = uuid4()
            conn.execute(
                text(
                    f'INSERT INTO "{auth_schema}".users (id, email, raw_user_meta_data) '
                    "VALUES (:g_id, 'newgoogle@example.com', CAST('{\"name\":\"New Google\", \"role\":\"admin\"}' AS jsonb))"
                ),
                {"g_id": google_id},
            )
            rows = conn.execute(
                text(
                    f'SELECT id, role, full_name, verified_phone FROM "{pub_schema}".profiles'
                )
            ).all()
            by_id = {row[0]: row for row in rows}
            assert by_id[cust_id][1] == "customer"
            assert by_id[cust_id][3] == "+919876543210"
            assert by_id[owner_id][1] == "customer"
            assert by_id[admin_id][1] == "admin"
            assert by_id[google_id][1] == "customer"
            assert by_id[google_id][2] == "New Google"
            assert by_id[google_id][3] is None
