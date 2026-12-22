"""PostgreSQL RLS, privilege, and preflight tests for migration 0019_public_api_rls_hardening."""

from contextlib import contextmanager
import importlib.util
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic.config import Config
from alembic.runtime.environment import EnvironmentContext
from alembic.runtime.migration import MigrationStep
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import ProgrammingError

from tests.integration.test_migration_0007_postgres import _validated_database_url

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_MIGRATION_0019_PATH = (
    _BACKEND_DIR / "alembic" / "versions" / "0019_public_api_rls_hardening.py"
)
_SPEC = importlib.util.spec_from_file_location(
    "migration_0019_postgres_test",
    _MIGRATION_0019_PATH,
)
assert _SPEC is not None
assert _SPEC.loader is not None
_MIGRATION_0019 = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MIGRATION_0019)


def _alembic_config_and_script() -> tuple[Config, ScriptDirectory]:
    cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
    return cfg, ScriptDirectory.from_config(cfg)


def _rewrite_schemas_preserve_roles(
    statement: str,
    *,
    pub_schema: str,
    auth_schema: str,
    rt_schema: str,
) -> str:
    rewritten = statement
    rewritten = rewritten.replace("SCHEMA public", f'SCHEMA "{pub_schema}"')
    rewritten = rewritten.replace("public.", f'"{pub_schema}".')
    rewritten = rewritten.replace("'public'", f"'{pub_schema}'")
    rewritten = rewritten.replace("auth.", f'"{auth_schema}".')
    rewritten = rewritten.replace("'auth'", f"'{auth_schema}'")
    rewritten = rewritten.replace("realtime.", f'"{rt_schema}".')
    rewritten = rewritten.replace("'realtime'", f"'{rt_schema}'")
    return rewritten


@contextmanager
def _isolated_supabase_schemas(raw_url: str):
    """Create isolated public/auth/realtime schemas with real Supabase role semantics."""
    db_url = _validated_database_url(raw_url)
    admin_engine = create_engine(db_url, pool_pre_ping=True)
    pub_schema = f"mig19_pub_{uuid4().hex[:10]}"
    auth_schema = f"mig19_auth_{uuid4().hex[:10]}"
    rt_schema = f"mig19_rt_{uuid4().hex[:10]}"

    scoped_engine = create_engine(db_url, pool_pre_ping=True)

    @event.listens_for(scoped_engine, "before_cursor_execute", retval=True)
    def _rewrite(_conn, _cursor, statement, parameters, _context, _executemany):
        return (
            _rewrite_schemas_preserve_roles(
                statement,
                pub_schema=pub_schema,
                auth_schema=auth_schema,
                rt_schema=rt_schema,
            ),
            parameters,
        )

    try:
        with admin_engine.begin() as conn:
            for role_name, attrs in (
                ("anon", "NOLOGIN"),
                ("authenticated", "NOLOGIN"),
                ("service_role", "NOLOGIN BYPASSRLS"),
            ):
                exists = conn.execute(
                    text("SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = :r)"),
                    {"r": role_name},
                ).scalar_one()
                if not exists:
                    conn.exec_driver_sql(f"CREATE ROLE {role_name} {attrs}")

            conn.exec_driver_sql(f'CREATE SCHEMA "{pub_schema}"')
            conn.exec_driver_sql(f'CREATE SCHEMA "{auth_schema}"')
            conn.exec_driver_sql(f'CREATE SCHEMA "{rt_schema}"')
            conn.exec_driver_sql(
                f'GRANT USAGE ON SCHEMA "{pub_schema}" TO anon, authenticated, service_role'
            )
            conn.exec_driver_sql(
                f'GRANT USAGE ON SCHEMA "{rt_schema}" TO anon, authenticated, service_role'
            )
            conn.exec_driver_sql(
                f'GRANT USAGE ON SCHEMA "{auth_schema}" TO anon, authenticated, service_role'
            )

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
                    SELECT NULLIF(
                        COALESCE(
                            (NULLIF(current_setting('request.jwt.claims', true), '')::jsonb ->> 'sub'),
                            current_setting('bitelane.test_uid', true)
                        ),
                        ''
                    )::uuid;
                $$;
                CREATE TABLE "{rt_schema}".messages (
                    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
                    topic text NOT NULL,
                    extension text NOT NULL DEFAULT 'broadcast',
                    event text NULL,
                    payload jsonb NULL
                );
                ALTER TABLE "{rt_schema}".messages ENABLE ROW LEVEL SECURITY;
                GRANT SELECT ON "{rt_schema}".messages TO anon, authenticated;
                GRANT ALL ON "{rt_schema}".messages TO service_role;
                CREATE FUNCTION "{rt_schema}".topic() RETURNS text LANGUAGE sql STABLE AS $$
                    SELECT COALESCE(current_setting('bitelane.test_topic', true), '');
                $$;
                """
            )
        yield scoped_engine, admin_engine, pub_schema, auth_schema, rt_schema
    finally:
        scoped_engine.dispose()
        with admin_engine.begin() as conn:
            conn.exec_driver_sql(
                f'REVOKE ALL ON SCHEMA "{pub_schema}" FROM PUBLIC, anon, authenticated, service_role'
            )
            conn.exec_driver_sql(
                f'REVOKE ALL ON SCHEMA "{rt_schema}" FROM PUBLIC, anon, authenticated, service_role'
            )
            conn.exec_driver_sql(
                f'REVOKE ALL ON SCHEMA "{auth_schema}" FROM PUBLIC, anon, authenticated, service_role'
            )
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{pub_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{auth_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{rt_schema}" CASCADE')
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
        del ctx, heads, run_args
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


def _require_postgres_url() -> str:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")
    return raw_url


def _setup_pre_0019_with_broad_grants(conn, cfg: Config, script: ScriptDirectory, pub_schema: str) -> None:
    conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
    _run_alembic_upgrade(
        conn,
        cfg,
        script,
        pub_schema=pub_schema,
        target_rev="0018_catalog_seed_tracking",
    )
    # Simulate legacy overly broad Supabase table/sequence grants prior to 0019 hardening.
    conn.exec_driver_sql(
        f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA "{pub_schema}" TO anon, authenticated'
    )
    conn.exec_driver_sql(
        f'GRANT ALL ON ALL TABLES IN SCHEMA "{pub_schema}" TO service_role'
    )
    conn.exec_driver_sql(
        f'GRANT ALL ON ALL SEQUENCES IN SCHEMA "{pub_schema}" TO anon, authenticated, service_role'
    )


# --- Offline checks verifying normalization & irreversible downgrade contract ---


def test_migration_0019_policy_normalizer_and_irreversible_downgrade() -> None:
    assert (
        _MIGRATION_0019._normalize_policy_expr(
            '  (( "messages"."extension" = \'broadcast\'::text ) AND ( EXISTS ( SELECT 1 FROM "mig19_pub_x"."restaurants" "r" WHERE ((( "r"."status" )::text = \'approved\'::text ) AND ( "mig19_rt_y".topic() = ( \'menu:\'::text || ( "r"."slug" )::text ) )) ) ) ) ',
            pub_schema_prefixes=("mig19_pub_x",),
            realtime_schema="mig19_rt_y",
        )
        == _MIGRATION_0019._normalize_policy_expr(
            _MIGRATION_0019._CANONICAL_REALTIME_QUALS["bitelane_realtime_menu_select"]
        )
    )
    assert (
        _MIGRATION_0019._normalize_policy_expr(
            '((extension = \'broadcast\'::text) AND ((SELECT "mig19_auth_z".uid() AS uid) IS NOT NULL) AND ("mig19_rt_y".topic() = (\'customer:\'::text || ((SELECT "mig19_auth_z".uid() AS uid))::text)) AND (EXISTS (SELECT 1 FROM "mig19_pub_x"."profiles" p WHERE ((p.id = (SELECT "mig19_auth_z".uid() AS uid)) AND ((to_jsonb(p.*) ->> \'disabled_at\'::text) IS NULL)))))',
            pub_schema_prefixes=("mig19_pub_x",),
            realtime_schema="mig19_rt_y",
            auth_schema="mig19_auth_z",
        )
        == _MIGRATION_0019._normalize_policy_expr(
            _MIGRATION_0019._CANONICAL_REALTIME_QUALS["bitelane_realtime_customer_select"]
        )
    )
    assert (
        _MIGRATION_0019._normalize_policy_expr(
            '((extension = \'broadcast\'::text) AND ((SELECT "mig19_auth_z".uid() AS uid) IS NOT NULL) AND (EXISTS (SELECT 1 FROM (("mig19_pub_x"."restaurant_members" rm JOIN "mig19_pub_x"."restaurants" r ON ((r.id = rm.restaurant_id))) JOIN "mig19_pub_x"."profiles" p ON ((p.id = rm.user_id))) WHERE ((rm.user_id = (SELECT "mig19_auth_z".uid() AS uid)) AND ((to_jsonb(p.*) ->> \'disabled_at\'::text) IS NULL) AND ((r.status)::text = \'approved\'::text) AND ((rm.role)::text = ANY ((ARRAY[\'owner\'::character varying, \'manager\'::character varying, \'staff\'::character varying])::text[])) AND ("mig19_rt_y".topic() = (\'restaurant:\'::text || (rm.restaurant_id)::text))))))',
            pub_schema_prefixes=("mig19_pub_x",),
            realtime_schema="mig19_rt_y",
            auth_schema="mig19_auth_z",
        )
        == _MIGRATION_0019._normalize_policy_expr(
            _MIGRATION_0019._CANONICAL_REALTIME_QUALS["bitelane_realtime_restaurant_select"]
        )
    )
    for unrestricted in ("true", "(true)", " ( true ) ", "1=1", None, "   "):
        norm = _MIGRATION_0019._normalize_policy_expr(unrestricted)
        assert norm is None or norm in _MIGRATION_0019._UNRESTRICTED_QUAL_TOKENS

    with pytest.raises(RuntimeError, match="Refusing to downgrade 0019_public_api_rls_hardening"):
        _MIGRATION_0019.downgrade()


# --- PostgreSQL integration tests (Cases 1 to 6) ---


def test_migration_0019_fails_preflight_when_realtime_rls_disabled_postgres() -> None:
    raw_url = _require_postgres_url()
    cfg, script = _alembic_config_and_script()

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, _auth_schema, rt_schema):
        with scoped_engine.begin() as conn:
            _setup_pre_0019_with_broad_grants(conn, cfg, script, pub_schema)
            conn.exec_driver_sql(
                f'ALTER TABLE "{rt_schema}".messages DISABLE ROW LEVEL SECURITY'
            )

        with scoped_engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(RuntimeError, match="RLS is disabled on realtime.messages"):
                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0019_public_api_rls_hardening",
                )
            trans.rollback()

        # Verify preflight did NOT silently re-enable RLS.
        with scoped_engine.begin() as conn:
            rls_after = conn.execute(
                text(
                    """
                    SELECT c.relrowsecurity
                    FROM pg_catalog.pg_class AS c
                    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'realtime' AND c.relname = 'messages'
                    """
                )
            ).scalar_one()
            assert rls_after is False


def test_migration_0019_fails_preflight_on_altered_or_unexpected_policies_postgres() -> None:
    raw_url = _require_postgres_url()
    cfg, script = _alembic_config_and_script()

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, _auth_schema, rt_schema):
        with scoped_engine.begin() as conn:
            _setup_pre_0019_with_broad_grants(conn, cfg, script, pub_schema)

        # Case A: Overly permissive predicate USING (true) on an existing managed policy.
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(
                f'DROP POLICY bitelane_realtime_customer_select ON "{rt_schema}".messages'
            )
            conn.exec_driver_sql(
                f"""
                CREATE POLICY bitelane_realtime_customer_select
                    ON "{rt_schema}".messages
                    AS PERMISSIVE
                    FOR SELECT
                    TO authenticated
                    USING (true)
                """
            )

        with scoped_engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(RuntimeError, match="missing or unrestricted USING expression"):
                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0019_public_api_rls_hardening",
                )
            trans.rollback()

        # Case B: Policy granted TO PUBLIC is rejected.
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(
                f'DROP POLICY bitelane_realtime_customer_select ON "{rt_schema}".messages'
            )
            conn.exec_driver_sql(
                f"""
                CREATE POLICY bitelane_realtime_customer_select
                    ON "{rt_schema}".messages
                    AS PERMISSIVE
                    FOR SELECT
                    TO PUBLIC
                    USING (
                        realtime.messages.extension = 'broadcast'
                        AND (SELECT auth.uid()) IS NOT NULL
                        AND realtime.topic() = ('customer:' || (SELECT auth.uid())::text)
                        AND EXISTS (
                            SELECT 1
                            FROM public.profiles AS p
                            WHERE p.id = (SELECT auth.uid())
                              AND (to_jsonb(p) ->> 'disabled_at') IS NULL
                        )
                    )
                """
            )

        with scoped_engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(RuntimeError, match="invalid roles"):
                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0019_public_api_rls_hardening",
                )
            trans.rollback()

        # Case C: Restore valid customer policy, add unexpected extra permissive policy.
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(
                f'DROP POLICY bitelane_realtime_customer_select ON "{rt_schema}".messages'
            )
            conn.exec_driver_sql(
                f"""
                CREATE POLICY bitelane_realtime_customer_select
                    ON "{rt_schema}".messages
                    AS PERMISSIVE
                    FOR SELECT
                    TO authenticated
                    USING (
                        realtime.messages.extension = 'broadcast'
                        AND (SELECT auth.uid()) IS NOT NULL
                        AND realtime.topic() = ('customer:' || (SELECT auth.uid())::text)
                        AND EXISTS (
                            SELECT 1
                            FROM public.profiles AS p
                            WHERE p.id = (SELECT auth.uid())
                              AND (to_jsonb(p) ->> 'disabled_at') IS NULL
                        )
                    )
                """
            )
            conn.exec_driver_sql(
                f"""
                CREATE POLICY unexpected_permissive_select
                    ON "{rt_schema}".messages
                    AS PERMISSIVE
                    FOR SELECT
                    TO anon
                    USING (true)
                """
            )

        with scoped_engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(RuntimeError, match="unexpected policies found on realtime.messages"):
                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0019_public_api_rls_hardening",
                )
            trans.rollback()


def test_migration_0019_successful_upgrade_grants_and_rls_state_postgres() -> None:
    raw_url = _require_postgres_url()
    cfg, script = _alembic_config_and_script()

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, _auth_schema, _rt_schema):
        with scoped_engine.begin() as conn:
            _setup_pre_0019_with_broad_grants(conn, cfg, script, pub_schema)
            applied = _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0019_public_api_rls_hardening",
            )
            assert applied == ["0019_public_api_rls_hardening"]
            assert (
                conn.execute(text(f'SELECT version_num FROM "{pub_schema}".alembic_version')).scalar_one()
                == "0019_public_api_rls_hardening"
            )

            # Verify RLS enabled on every public table covered by 0019 + prior migrations.
            rls_rows = conn.execute(
                text(
                    """
                    SELECT c.relname::text, c.relrowsecurity
                    FROM pg_catalog.pg_class AS c
                    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public'
                      AND c.relname = ANY(:tables)
                    """
                ),
                {"tables": list(_MIGRATION_0019.ALL_RLS_TABLES)},
            ).all()
            assert {name for name, _ in rls_rows} == set(_MIGRATION_0019.ALL_RLS_TABLES)
            assert all(enabled is True for _, enabled in rls_rows)

            # Verify expected public policies exist cleanly.
            public_policies = {
                (row["tablename"], row["policyname"]): row
                for row in conn.execute(
                    text(
                        """
                        SELECT c.relname::text AS tablename,
                               pol.polname::text AS policyname,
                               pol.polpermissive AS permissive,
                               pol.polcmd::text AS polcmd,
                               pg_catalog.pg_get_expr(pol.polqual, pol.polrelid) AS polqual,
                               pg_catalog.pg_get_expr(pol.polwithcheck, pol.polrelid) AS polwithcheck
                        FROM pg_catalog.pg_policy AS pol
                        JOIN pg_catalog.pg_class AS c ON c.oid = pol.polrelid
                        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public'
                        """
                    )
                ).mappings()
            }
            assert set(public_policies) == {
                ("profiles", "bitelane_profile_self_select"),
                ("restaurants", "bitelane_approved_restaurant_metadata_select"),
                ("restaurant_members", "bitelane_restaurant_member_self_select"),
            }
            for policy in public_policies.values():
                assert policy["permissive"] is True
                assert policy["polcmd"] == "r"
                assert policy["polqual"] is not None
                assert policy["polwithcheck"] is None

            with pytest.raises(RuntimeError, match="Refusing to downgrade 0019_public_api_rls_hardening"):
                _MIGRATION_0019.downgrade()


def _seed_post_0019_fixture(
    conn,
    cfg: Config,
    script: ScriptDirectory,
    *,
    pub_schema: str,
    auth_schema: str,
    rt_schema: str,
) -> dict[str, UUID]:
    cust_a = uuid4()
    cust_b = uuid4()
    owner_disabled = uuid4()
    approved_rest = uuid4()
    pending_rest = uuid4()
    order_id = uuid4()

    _setup_pre_0019_with_broad_grants(conn, cfg, script, pub_schema)
    conn.exec_driver_sql(
        f'CREATE SEQUENCE "{pub_schema}".test_private_seq START 1'
    )
    conn.exec_driver_sql(
        f'GRANT USAGE, SELECT ON SEQUENCE "{pub_schema}".test_private_seq TO anon, authenticated, service_role'
    )
    _run_alembic_upgrade(
        conn,
        cfg,
        script,
        pub_schema=pub_schema,
        target_rev="0019_public_api_rls_hardening",
    )

    for uid, email, disabled in (
        (cust_a, "a@campus.edu", None),
        (cust_b, "b@campus.edu", None),
        (owner_disabled, "disabled@campus.edu", "2026-12-19T10:00:00+00:00"),
    ):
        conn.execute(
            text(f'INSERT INTO "{auth_schema}".users (id, email) VALUES (:id, :email)'),
            {"id": uid, "email": email},
        )
        updated = conn.execute(
            text(
                f'UPDATE "{pub_schema}".profiles '
                "SET email = :email, phone = '+919999999999', "
                "disabled_at = CAST(:disabled AS timestamptz) "
                "WHERE id = :id"
            ),
            {"id": uid, "email": email, "disabled": disabled},
        )
        assert updated.rowcount == 1

    conn.execute(
        text(
            f'INSERT INTO "{pub_schema}".restaurants (id, name, slug, vendor_type, status, phone) '
            "VALUES (:id, 'Approved Cafe', 'approved-cafe', 'restaurant', 'approved', '+911111111111')"
        ),
        {"id": approved_rest},
    )
    conn.execute(
        text(
            f'INSERT INTO "{pub_schema}".restaurants (id, name, slug, vendor_type, status, phone) '
            "VALUES (:id, 'Pending Cafe', 'pending-cafe', 'restaurant', 'pending', '+912222222222')"
        ),
        {"id": pending_rest},
    )
    conn.execute(
        text(
            f'INSERT INTO "{pub_schema}".restaurant_members (id, restaurant_id, user_id, role) '
            "VALUES (:m1, :r1, :u1, 'owner'), (:m2, :r1, :u2, 'staff')"
        ),
        {
            "m1": uuid4(),
            "r1": approved_rest,
            "u1": cust_b,
            "m2": uuid4(),
            "u2": owner_disabled,
        },
    )
    conn.execute(
        text(
            f'INSERT INTO "{pub_schema}".orders '
            "(id, customer_id, restaurant_id, order_number, subtotal, commission_amount, restaurant_amount, total_amount, order_location_type, customer_location) "
            "VALUES (:oid, :cid, :rid, 'BL-19', 100.00, 5.00, 95.00, 100.00, 'campus', 'University Main Gate')"
        ),
        {"oid": order_id, "cid": cust_a, "rid": approved_rest},
    )
    conn.execute(
        text(
            f'INSERT INTO "{rt_schema}".messages (id, topic, extension) '
            "VALUES (:m_cust_a, :t_cust_a, 'broadcast'), "
            "(:m_cust_b, :t_cust_b, 'broadcast'), "
            "(:m_rest_ok, :t_rest_ok, 'broadcast'), "
            "(:m_menu_ok, 'menu:approved-cafe', 'broadcast'), "
            "(:m_menu_pending, 'menu:pending-cafe', 'broadcast')"
        ),
        {
            "m_cust_a": uuid4(),
            "t_cust_a": f"customer:{cust_a}",
            "m_cust_b": uuid4(),
            "t_cust_b": f"customer:{cust_b}",
            "m_rest_ok": uuid4(),
            "t_rest_ok": f"restaurant:{approved_rest}",
            "m_menu_ok": uuid4(),
            "m_menu_pending": uuid4(),
        },
    )
    return {
        "cust_a": cust_a,
        "cust_b": cust_b,
        "owner_disabled": owner_disabled,
        "approved_rest": approved_rest,
        "pending_rest": pending_rest,
        "order_id": order_id,
    }


def test_migration_0019_restricted_table_access_for_anon_and_authenticated_postgres() -> None:
    """Test 4: Verify unauthorized reads/writes/sequence usage fail for anon and authenticated."""
    raw_url = _require_postgres_url()
    cfg, script = _alembic_config_and_script()

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, auth_schema, rt_schema):
        with scoped_engine.begin() as conn:
            ids = _seed_post_0019_fixture(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                auth_schema=auth_schema,
                rt_schema=rt_schema,
            )

        with scoped_engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL ROLE anon")
            for denied_sql in (
                f'SELECT * FROM "{pub_schema}".profiles',
                f'SELECT * FROM "{pub_schema}".orders',
                f'SELECT * FROM "{pub_schema}".order_items',
                f'SELECT * FROM "{pub_schema}".payments',
                f'SELECT * FROM "{pub_schema}".commission_ledger',
                f'SELECT * FROM "{pub_schema}".pickup_verifications',
                f'SELECT * FROM "{pub_schema}".refunds',
                f'SELECT * FROM "{pub_schema}".push_subscriptions',
                f'SELECT * FROM "{pub_schema}".notification_outbox',
                f'SELECT * FROM "{pub_schema}".admin_audit_logs',
                f'SELECT * FROM "{pub_schema}".menu_items',
                f'SELECT * FROM "{pub_schema}".restaurant_members',
                f'SELECT * FROM "{pub_schema}".alembic_version',
                f'SELECT phone FROM "{pub_schema}".restaurants',
                f'SELECT nextval(\'"{pub_schema}".test_private_seq\')',
                f'INSERT INTO "{pub_schema}".restaurants (id, name, slug) VALUES (\'{uuid4()}\', \'X\', \'x\')',
                f'UPDATE "{pub_schema}".restaurants SET name = \'Hacked\'',
                f'DELETE FROM "{pub_schema}".restaurants',
            ):
                with pytest.raises(ProgrammingError) as exc_info:
                    with conn.begin_nested():
                        conn.exec_driver_sql(denied_sql)
                assert getattr(exc_info.value.orig, "sqlstate", None) == "42501"
            conn.exec_driver_sql("RESET ROLE")

        with scoped_engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL ROLE authenticated")
            conn.execute(
                text("SELECT set_config('request.jwt.claims', :claims, true)"),
                {"claims": json.dumps({"sub": str(ids["cust_a"]), "role": "authenticated"})},
            )
            for denied_sql in (
                f'SELECT * FROM "{pub_schema}".orders',
                f'SELECT * FROM "{pub_schema}".order_items',
                f'SELECT * FROM "{pub_schema}".payments',
                f'SELECT * FROM "{pub_schema}".pickup_verifications',
                f'SELECT * FROM "{pub_schema}".pickup_bypass_audit_logs',
                f'SELECT * FROM "{pub_schema}".admin_audit_logs',
                f'SELECT * FROM "{pub_schema}".menu_items',
                f'SELECT * FROM "{pub_schema}".alembic_version',
                f'SELECT phone FROM "{pub_schema}".restaurants',
                f'SELECT id FROM "{pub_schema}".restaurant_members',
                f'SELECT nextval(\'"{pub_schema}".test_private_seq\')',
                f'INSERT INTO "{pub_schema}".orders (id, customer_id, restaurant_id, idempotency_key, order_number, subtotal, commission_amount, restaurant_amount, total_amount) VALUES (\'{uuid4()}\', \'{ids["cust_a"]}\', \'{ids["approved_rest"]}\', \'k\', \'BL-X\', 10, 1, 9, 10)',
                f'UPDATE "{pub_schema}".profiles SET role = \'admin\' WHERE id = \'{ids["cust_a"]}\'',
                f'DELETE FROM "{pub_schema}".profiles WHERE id = \'{ids["cust_a"]}\'',
            ):
                with pytest.raises(ProgrammingError) as exc_info:
                    with conn.begin_nested():
                        conn.exec_driver_sql(denied_sql)
                assert getattr(exc_info.value.orig, "sqlstate", None) == "42501"
            conn.exec_driver_sql("RESET ROLE")


def test_migration_0019_authorized_access_with_realistic_jwt_claims_postgres() -> None:
    """Test 5: Verify authorized metadata/profile/membership/realtime reads and cross-tenant isolation."""
    raw_url = _require_postgres_url()
    cfg, script = _alembic_config_and_script()

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, auth_schema, rt_schema):
        with scoped_engine.begin() as conn:
            ids = _seed_post_0019_fixture(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                auth_schema=auth_schema,
                rt_schema=rt_schema,
            )

        with scoped_engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL ROLE anon")
            slugs = conn.execute(
                text(f'SELECT id, slug, status FROM "{pub_schema}".restaurants')
            ).all()
            assert [(r.id, r.slug, r.status) for r in slugs] == [
                (ids["approved_rest"], "approved-cafe", "approved")
            ]
            conn.execute(text("SELECT set_config('bitelane.test_topic', 'menu:approved-cafe', true)"))
            assert (
                conn.execute(
                    text(f'SELECT count(*) FROM "{rt_schema}".messages WHERE topic = \'menu:approved-cafe\'')
                ).scalar_one()
                == 1
            )
            conn.execute(text("SELECT set_config('bitelane.test_topic', 'menu:pending-cafe', true)"))
            assert (
                conn.execute(
                    text(f'SELECT count(*) FROM "{rt_schema}".messages WHERE topic = \'menu:pending-cafe\'')
                ).scalar_one()
                == 0
            )
            conn.exec_driver_sql("RESET ROLE")

        with scoped_engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL ROLE authenticated")
            # Enabled customer A reads own profile and own customer topic, never customer B.
            conn.execute(
                text("SELECT set_config('request.jwt.claims', :claims, true)"),
                {"claims": json.dumps({"sub": str(ids["cust_a"]), "role": "authenticated"})},
            )
            assert (
                conn.execute(text(f'SELECT id FROM "{pub_schema}".profiles')).scalars().all()
                == [UUID(str(ids["cust_a"]))]
            )
            assert (
                conn.execute(
                    text(f'SELECT restaurant_id, user_id, role FROM "{pub_schema}".restaurant_members')
                ).all()
                == []
            )
            conn.execute(
                text("SELECT set_config('bitelane.test_topic', :topic, true)"),
                {"topic": f"customer:{ids['cust_a']}"},
            )
            assert (
                conn.execute(
                    text(f'SELECT count(*) FROM "{rt_schema}".messages WHERE topic = :topic'),
                    {"topic": f"customer:{ids['cust_a']}"},
                ).scalar_one()
                == 1
            )
            conn.execute(
                text("SELECT set_config('bitelane.test_topic', :topic, true)"),
                {"topic": f"customer:{ids['cust_b']}"},
            )
            assert conn.execute(text(f'SELECT count(*) FROM "{rt_schema}".messages')).scalar_one() == 0

            # Enabled restaurant owner cust_b reads own membership and restaurant topic.
            conn.execute(
                text("SELECT set_config('request.jwt.claims', :claims, true)"),
                {"claims": json.dumps({"sub": str(ids["cust_b"]), "role": "authenticated"})},
            )
            memberships = conn.execute(
                text(f'SELECT restaurant_id, user_id, role FROM "{pub_schema}".restaurant_members')
            ).all()
            assert [(m.restaurant_id, m.user_id, m.role) for m in memberships] == [
                (ids["approved_rest"], ids["cust_b"], "owner")
            ]
            conn.execute(
                text("SELECT set_config('bitelane.test_topic', :topic, true)"),
                {"topic": f"restaurant:{ids['approved_rest']}"},
            )
            assert (
                conn.execute(
                    text(f'SELECT count(*) FROM "{rt_schema}".messages WHERE topic = :topic'),
                    {"topic": f"restaurant:{ids['approved_rest']}"},
                ).scalar_one()
                == 1
            )

            # Disabled staff user gets zero profile, membership, or Realtime rows.
            conn.execute(
                text("SELECT set_config('request.jwt.claims', :claims, true)"),
                {"claims": json.dumps({"sub": str(ids["owner_disabled"]), "role": "authenticated"})},
            )
            assert conn.execute(text(f'SELECT id FROM "{pub_schema}".profiles')).all() == []
            assert (
                conn.execute(
                    text(f'SELECT restaurant_id, user_id, role FROM "{pub_schema}".restaurant_members')
                ).all()
                == []
            )
            assert conn.execute(text(f'SELECT count(*) FROM "{rt_schema}".messages')).scalar_one() == 0
            conn.exec_driver_sql("RESET ROLE")


def test_migration_0019_service_role_retains_backend_access_postgres() -> None:
    """Test 6: Verify service_role attributes, grants, BYPASSRLS, and read/write backend operations."""
    raw_url = _require_postgres_url()
    cfg, script = _alembic_config_and_script()

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, auth_schema, rt_schema):
        with scoped_engine.begin() as conn:
            ids = _seed_post_0019_fixture(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                auth_schema=auth_schema,
                rt_schema=rt_schema,
            )

            role_attrs = conn.execute(
                text(
                    """
                    SELECT rolcanlogin, rolbypassrls, rolsuper
                    FROM pg_catalog.pg_roles
                    WHERE rolname = 'service_role'
                    """
                )
            ).one()
            assert role_attrs.rolbypassrls is True

            has_orders_privs = conn.execute(
                text(
                    f"""
                    SELECT has_table_privilege('service_role', '"{pub_schema}".orders', 'SELECT,INSERT,UPDATE,DELETE')
                    """
                )
            ).scalar_one()
            assert has_orders_privs is True

            conn.exec_driver_sql("SET LOCAL ROLE service_role")
            assert (
                conn.execute(text(f'SELECT count(*) FROM "{pub_schema}".orders')).scalar_one()
                == 1
            )
            assert (
                conn.execute(text(f'SELECT count(*) FROM "{pub_schema}".profiles')).scalar_one()
                == 3
            )
            conn.execute(
                text(
                    f'UPDATE "{pub_schema}".orders SET special_instructions = \'service-ok\' WHERE id = :oid'
                ),
                {"oid": ids["order_id"]},
            )
            assert (
                conn.execute(
                    text(
                        f'SELECT special_instructions FROM "{pub_schema}".orders WHERE id = :oid'
                    ),
                    {"oid": ids["order_id"]},
                ).scalar_one()
                == "service-ok"
            )
            conn.exec_driver_sql(
                f'INSERT INTO "{rt_schema}".messages (id, topic, extension) '
                f"VALUES ('{uuid4()}', 'customer:{ids['cust_a']}', 'broadcast')"
            )
            conn.exec_driver_sql("RESET ROLE")
