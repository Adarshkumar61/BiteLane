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


# --- Step 3: Additional negative policy validation & postgres default-privileges tests ---


_CUSTOMER_SELECT_VALID_USING = """
    realtime.messages.extension = 'broadcast'
    AND (SELECT auth.uid()) IS NOT NULL
    AND realtime.topic() = ('customer:' || (SELECT auth.uid())::text)
    AND EXISTS (
        SELECT 1
        FROM public.profiles AS p
        WHERE p.id = (SELECT auth.uid())
          AND (to_jsonb(p) ->> 'disabled_at') IS NULL
    )
"""


def test_migration_0019_fails_preflight_on_non_select_command_and_with_check_policy_postgres() -> None:
    """Test A (& Test C PG DDL check): Reject polcmd != 'r' (FOR ALL + WITH CHECK) and verify PG blocks WITH CHECK on SELECT."""
    raw_url = _require_postgres_url()
    cfg, script = _alembic_config_and_script()

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, _auth_schema, rt_schema):
        with scoped_engine.begin() as conn:
            _setup_pre_0019_with_broad_grants(conn, cfg, script, pub_schema)

            # PostgreSQL 16 itself forbids WITH CHECK on FOR SELECT (ERROR: WITH CHECK cannot be applied to SELECT or DELETE),
            # so a non-NULL polwithcheck with polcmd='r' is unreachable via valid DDL; 0019 keeps polwithcheck is None
            # as defense-in-depth, while FOR ALL + WITH CHECK produces polcmd='*' + non-NULL polwithcheck.
            with pytest.raises(ProgrammingError, match="WITH CHECK cannot be applied"):
                with conn.begin_nested():
                    conn.exec_driver_sql(
                        f"""
                        CREATE POLICY illegal_select_with_check
                            ON "{rt_schema}".messages
                            AS PERMISSIVE
                            FOR SELECT
                            TO authenticated
                            USING (true)
                            WITH CHECK (true)
                        """
                    )

            conn.exec_driver_sql(
                f'DROP POLICY bitelane_realtime_customer_select ON "{rt_schema}".messages'
            )
            conn.exec_driver_sql(
                f"""
                CREATE POLICY bitelane_realtime_customer_select
                    ON "{rt_schema}".messages
                    AS PERMISSIVE
                    FOR ALL
                    TO authenticated
                    USING ({_CUSTOMER_SELECT_VALID_USING})
                    WITH CHECK (true)
                """
            )
            policy_meta = conn.execute(
                text(
                    """
                    SELECT pol.polcmd::text AS polcmd,
                           pol.polpermissive AS polpermissive,
                           pg_catalog.pg_get_expr(pol.polwithcheck, pol.polrelid) AS polwithcheck
                    FROM pg_catalog.pg_policy AS pol
                    JOIN pg_catalog.pg_class AS c ON c.oid = pol.polrelid
                    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'realtime'
                      AND c.relname = 'messages'
                      AND pol.polname = 'bitelane_realtime_customer_select'
                    """
                )
            ).mappings().one()
            assert policy_meta["polcmd"] == "*"
            assert policy_meta["polpermissive"] is True
            assert policy_meta["polwithcheck"] == "true"

        with scoped_engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(RuntimeError, match=r"must use SELECT \('r'\)"):
                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0019_public_api_rls_hardening",
                )
            trans.rollback()

        # Verify preflight did not mutate or repair the altered policy or advance Alembic revision.
        with scoped_engine.begin() as conn:
            assert (
                conn.execute(text(f'SELECT version_num FROM "{pub_schema}".alembic_version')).scalar_one()
                == "0018_catalog_seed_tracking"
            )
            polcmd_after = conn.execute(
                text(
                    """
                    SELECT pol.polcmd::text
                    FROM pg_catalog.pg_policy AS pol
                    JOIN pg_catalog.pg_class AS c ON c.oid = pol.polrelid
                    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'realtime'
                      AND c.relname = 'messages'
                      AND pol.polname = 'bitelane_realtime_customer_select'
                    """
                )
            ).scalar_one()
            assert polcmd_after == "*"


def test_migration_0019_fails_preflight_on_restrictive_realtime_policy_postgres() -> None:
    """Test B: Reject polpermissive = false (AS RESTRICTIVE) on managed realtime.messages policy."""
    raw_url = _require_postgres_url()
    cfg, script = _alembic_config_and_script()

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, _auth_schema, rt_schema):
        with scoped_engine.begin() as conn:
            _setup_pre_0019_with_broad_grants(conn, cfg, script, pub_schema)
            conn.exec_driver_sql(
                f'DROP POLICY bitelane_realtime_customer_select ON "{rt_schema}".messages'
            )
            conn.exec_driver_sql(
                f"""
                CREATE POLICY bitelane_realtime_customer_select
                    ON "{rt_schema}".messages
                    AS RESTRICTIVE
                    FOR SELECT
                    TO authenticated
                    USING ({_CUSTOMER_SELECT_VALID_USING})
                """
            )
            polpermissive_before = conn.execute(
                text(
                    """
                    SELECT pol.polpermissive
                    FROM pg_catalog.pg_policy AS pol
                    JOIN pg_catalog.pg_class AS c ON c.oid = pol.polrelid
                    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'realtime'
                      AND c.relname = 'messages'
                      AND pol.polname = 'bitelane_realtime_customer_select'
                    """
                )
            ).scalar_one()
            assert polpermissive_before is False

        with scoped_engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(RuntimeError, match="must be AS PERMISSIVE"):
                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0019_public_api_rls_hardening",
                )
            trans.rollback()

        with scoped_engine.begin() as conn:
            assert (
                conn.execute(text(f'SELECT version_num FROM "{pub_schema}".alembic_version')).scalar_one()
                == "0018_catalog_seed_tracking"
            )
            polpermissive_after = conn.execute(
                text(
                    """
                    SELECT pol.polpermissive
                    FROM pg_catalog.pg_policy AS pol
                    JOIN pg_catalog.pg_class AS c ON c.oid = pol.polrelid
                    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'realtime'
                      AND c.relname = 'messages'
                      AND pol.polname = 'bitelane_realtime_customer_select'
                    """
                )
            ).scalar_one()
            assert polpermissive_after is False


def test_migration_0019_fails_preflight_on_unexpected_public_table_policy_postgres() -> None:
    """Test D: Reject unexpected pre-existing policy on ALL_RLS_TABLES before migration DDL runs."""
    raw_url = _require_postgres_url()
    cfg, script = _alembic_config_and_script()

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, _auth_schema, _rt_schema):
        with scoped_engine.begin() as conn:
            _setup_pre_0019_with_broad_grants(conn, cfg, script, pub_schema)
            conn.exec_driver_sql(
                f"""
                CREATE POLICY unexpected_orders_public_read
                    ON "{pub_schema}".orders
                    AS PERMISSIVE
                    FOR SELECT
                    TO anon
                    USING (true)
                """
            )
            rls_before = conn.execute(
                text(
                    """
                    SELECT c.relrowsecurity
                    FROM pg_catalog.pg_class AS c
                    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relname = 'orders'
                    """
                )
            ).scalar_one()
            assert rls_before is False

        with scoped_engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(
                RuntimeError,
                match=r"unexpected pre-existing policies found on public tables: orders\.unexpected_orders_public_read",
            ):
                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0019_public_api_rls_hardening",
                )
            trans.rollback()

        # Verify preflight failed BEFORE DDL: no RLS flip, no REVOKE, no version bump, policy untouched.
        with scoped_engine.begin() as conn:
            assert (
                conn.execute(text(f'SELECT version_num FROM "{pub_schema}".alembic_version')).scalar_one()
                == "0018_catalog_seed_tracking"
            )
            rls_after = conn.execute(
                text(
                    """
                    SELECT c.relrowsecurity
                    FROM pg_catalog.pg_class AS c
                    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'public' AND c.relname = 'orders'
                    """
                )
            ).scalar_one()
            assert rls_after is False
            assert (
                conn.execute(
                    text(
                        f"SELECT has_table_privilege('anon', '\"{pub_schema}\".orders', 'SELECT')"
                    )
                ).scalar_one()
                is True
            )
            policy_exists = conn.execute(
                text(
                    """
                    SELECT EXISTS (
                        SELECT 1
                        FROM pg_catalog.pg_policy AS pol
                        JOIN pg_catalog.pg_class AS c ON c.oid = pol.polrelid
                        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public'
                          AND c.relname = 'orders'
                          AND pol.polname = 'unexpected_orders_public_read'
                    )
                    """
                )
            ).scalar_one()
            assert policy_exists is True


def test_migration_0019_postgres_and_current_user_default_privileges_postgres() -> None:
    """Section 3: Exercise ALTER DEFAULT PRIVILEGES FOR ROLE postgres and current_user != 'postgres'."""
    raw_url = _require_postgres_url()
    db_url = _validated_database_url(raw_url)
    cfg, script = _alembic_config_and_script()
    unrelated_role = f"test_unrelated_acl_{uuid4().hex[:10]}"

    outer_admin = create_engine(db_url, pool_pre_ping=True)
    created_postgres_role = False
    created_unrelated_role = False
    current_exec_before = ""
    granted_pg_membership = False

    try:
        with outer_admin.begin() as conn:
            current_exec_before = str(conn.execute(text("SELECT current_user")).scalar_one())
            has_pg = conn.execute(
                text("SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'postgres')")
            ).scalar_one()
            if not has_pg:
                conn.exec_driver_sql(
                    "CREATE ROLE postgres NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE"
                )
                created_postgres_role = True
            if current_exec_before != "postgres":
                conn.exec_driver_sql(f'GRANT postgres TO "{current_exec_before}"')
                granted_pg_membership = True

            conn.exec_driver_sql(
                f'CREATE ROLE "{unrelated_role}" NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE'
            )
            created_unrelated_role = True
            conn.exec_driver_sql(f'GRANT "{unrelated_role}" TO "{current_exec_before}"')

        with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin_engine, pub_schema, auth_schema, rt_schema):
            with scoped_engine.begin() as conn:
                _setup_pre_0019_with_broad_grants(conn, cfg, script, pub_schema)

                # Transfer isolated schema objects to non-superuser role `postgres` so 0019 runs purely as `postgres`.
                conn.exec_driver_sql(f'ALTER SCHEMA "{pub_schema}" OWNER TO postgres')
                conn.exec_driver_sql(f'GRANT USAGE, CREATE ON SCHEMA "{pub_schema}" TO "{unrelated_role}"')
                conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA "{auth_schema}" TO postgres')
                conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA "{rt_schema}" TO postgres')

                for tbl in conn.execute(
                    text(
                        """
                        SELECT c.relname::text
                        FROM pg_catalog.pg_class AS c
                        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                        """
                    )
                ).scalars():
                    conn.exec_driver_sql(f'ALTER TABLE "{pub_schema}"."{tbl}" OWNER TO postgres')
                for seq in conn.execute(
                    text(
                        """
                        SELECT c.relname::text
                        FROM pg_catalog.pg_class AS c
                        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public' AND c.relkind = 'S'
                        """
                    )
                ).scalars():
                    conn.exec_driver_sql(f'ALTER SEQUENCE "{pub_schema}"."{seq}" OWNER TO postgres')

                # Pre-existing permissive default ACLs for postgres and unrelated default ACL for unrelated_role.
                conn.exec_driver_sql("SET LOCAL ROLE postgres")
                conn.exec_driver_sql(
                    f'ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA "{pub_schema}" '
                    "GRANT ALL ON TABLES TO PUBLIC, anon, authenticated"
                )
                conn.exec_driver_sql(
                    f'ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA "{pub_schema}" '
                    "GRANT ALL ON SEQUENCES TO PUBLIC, anon, authenticated"
                )
                conn.exec_driver_sql("RESET ROLE")

                conn.exec_driver_sql(f'SET LOCAL ROLE "{unrelated_role}"')
                conn.exec_driver_sql(
                    f'ALTER DEFAULT PRIVILEGES FOR ROLE "{unrelated_role}" IN SCHEMA "{pub_schema}" '
                    "GRANT SELECT ON TABLES TO anon"
                )
                conn.exec_driver_sql("RESET ROLE")

                def _read_defacl() -> dict[tuple[str, str], list[str]]:
                    return {
                        (row["role_name"], row["objtype"]): list(row["acl_entries"])
                        for row in conn.execute(
                            text(
                                """
                                SELECT pg_catalog.pg_get_userbyid(d.defaclrole)::text AS role_name,
                                       d.defaclobjtype::text AS objtype,
                                       COALESCE(
                                           ARRAY(SELECT a::text FROM unnest(d.defaclacl) AS a ORDER BY 1),
                                           ARRAY[]::text[]
                                       ) AS acl_entries
                                FROM pg_catalog.pg_default_acl AS d
                                INNER JOIN pg_catalog.pg_namespace AS n ON n.oid = d.defaclnamespace
                                WHERE n.nspname = 'public'
                                ORDER BY role_name, objtype
                                """
                            )
                        ).mappings()
                    }

                defacl_before = _read_defacl()
                for objtype in ("r", "S"):
                    assert ("postgres", objtype) in defacl_before
                    assert any(
                        entry.startswith("anon=")
                        for entry in defacl_before[("postgres", objtype)]
                    )
                    assert any(
                        entry.startswith("authenticated=")
                        for entry in defacl_before[("postgres", objtype)]
                    )
                    assert any(
                        entry.startswith("=")
                        for entry in defacl_before[("postgres", objtype)]
                    )

                # Execute migration 0019 specifically as role `postgres`.
                conn.exec_driver_sql("SET LOCAL ROLE postgres")
                applied = _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0019_public_api_rls_hardening",
                )
                assert applied == ["0019_public_api_rls_hardening"]
                conn.exec_driver_sql("RESET ROLE")

                # Inspect pg_default_acl: postgres entries are either deleted back to PostgreSQL's
                # owner-only default or retain zero PUBLIC/anon/authenticated grants;
                # unrelated_role entry must remain intact.
                defacl_rows = _read_defacl()
                for objtype in ("r", "S"):
                    entries = defacl_rows.get(("postgres", objtype), [])
                    assert not any(
                        entry.startswith(("anon=", "authenticated=", "="))
                        for entry in entries
                    )
                assert (unrelated_role, "r") in defacl_rows
                assert any(
                    entry.startswith("anon=r/") for entry in defacl_rows[(unrelated_role, "r")]
                )

                # Verify future objects created by `postgres` in pub_schema receive zero client privileges.
                conn.exec_driver_sql("SET LOCAL ROLE postgres")
                conn.exec_driver_sql(
                    f'CREATE TABLE "{pub_schema}".future_pg_table (id serial PRIMARY KEY, secret text)'
                )
                conn.exec_driver_sql("RESET ROLE")

                for role_name in ("public", "anon", "authenticated"):
                    assert (
                        conn.execute(
                            text(
                                f"SELECT has_table_privilege(:role_name, '\"{pub_schema}\".future_pg_table', 'SELECT')"
                            ),
                            {"role_name": role_name},
                        ).scalar_one()
                        is False
                    )
                    assert (
                        conn.execute(
                            text(
                                f"SELECT has_sequence_privilege(:role_name, '\"{pub_schema}\".future_pg_table_id_seq', 'USAGE,SELECT')"
                            ),
                            {"role_name": role_name},
                        ).scalar_one()
                        is False
                    )

                # Verify runtime 42501 denial as anon and authenticated on the newly created future table.
                for client_role in ("anon", "authenticated"):
                    conn.exec_driver_sql(f"SET LOCAL ROLE {client_role}")
                    with pytest.raises(ProgrammingError) as exc_info:
                        with conn.begin_nested():
                            conn.exec_driver_sql(f'SELECT * FROM "{pub_schema}".future_pg_table')
                    assert getattr(exc_info.value.orig, "sqlstate", None) == "42501"
                    conn.exec_driver_sql("RESET ROLE")

                # Reclaim object ownership before schema teardown if postgres role will be dropped.
                for tbl in conn.execute(
                    text(
                        """
                        SELECT c.relname::text
                        FROM pg_catalog.pg_class AS c
                        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
                        """
                    )
                ).scalars():
                    conn.exec_driver_sql(
                        f'ALTER TABLE "{pub_schema}"."{tbl}" OWNER TO "{current_exec_before}"'
                    )
                for seq in conn.execute(
                    text(
                        """
                        SELECT c.relname::text
                        FROM pg_catalog.pg_class AS c
                        JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                        WHERE n.nspname = 'public' AND c.relkind = 'S'
                        """
                    )
                ).scalars():
                    conn.exec_driver_sql(
                        f'ALTER SEQUENCE "{pub_schema}"."{seq}" OWNER TO "{current_exec_before}"'
                    )
                conn.exec_driver_sql(
                    f'ALTER SCHEMA "{pub_schema}" OWNER TO "{current_exec_before}"'
                )
                conn.exec_driver_sql(
                    f'REVOKE ALL ON SCHEMA "{pub_schema}" FROM "{unrelated_role}", postgres'
                )

        # Part B: Separately verify the `current_user != 'postgres'` default-privileges path
        # while `postgres` role ALSO exists in the cluster.
        if current_exec_before != "postgres":
            with _isolated_supabase_schemas(raw_url) as (
                scoped_engine_cu,
                _admin_cu,
                pub_schema_cu,
                _auth_schema_cu,
                _rt_schema_cu,
            ):
                with scoped_engine_cu.begin() as conn_cu:
                    _setup_pre_0019_with_broad_grants(conn_cu, cfg, script, pub_schema_cu)
                    conn_cu.exec_driver_sql(
                        f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{pub_schema_cu}" '
                        "GRANT ALL ON TABLES TO PUBLIC, anon, authenticated"
                    )
                    conn_cu.exec_driver_sql(
                        f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{pub_schema_cu}" '
                        "GRANT ALL ON SEQUENCES TO PUBLIC, anon, authenticated"
                    )
                    applied_cu = _run_alembic_upgrade(
                        conn_cu,
                        cfg,
                        script,
                        pub_schema=pub_schema_cu,
                        target_rev="0019_public_api_rls_hardening",
                    )
                    assert applied_cu == ["0019_public_api_rls_hardening"]
                    conn_cu.exec_driver_sql(
                        f'CREATE TABLE "{pub_schema_cu}".future_cu_table (id serial PRIMARY KEY, note text)'
                    )
                    for role_name in ("public", "anon", "authenticated"):
                        assert (
                            conn_cu.execute(
                                text(
                                    f"SELECT has_table_privilege(:role_name, '\"{pub_schema_cu}\".future_cu_table', 'SELECT')"
                                ),
                                {"role_name": role_name},
                            ).scalar_one()
                            is False
                        )
                        assert (
                            conn_cu.execute(
                                text(
                                    f"SELECT has_sequence_privilege(:role_name, '\"{pub_schema_cu}\".future_cu_table_id_seq', 'USAGE,SELECT')"
                                ),
                                {"role_name": role_name},
                            ).scalar_one()
                            is False
                        )
    finally:
        with outer_admin.begin() as conn:
            if created_unrelated_role:
                conn.exec_driver_sql(f'REVOKE "{unrelated_role}" FROM "{current_exec_before}"')
                conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{unrelated_role}"')
            if granted_pg_membership:
                conn.exec_driver_sql(f'REVOKE postgres FROM "{current_exec_before}"')
            if created_postgres_role:
                conn.exec_driver_sql("DROP ROLE IF EXISTS postgres")
        outer_admin.dispose()
