"""Isolated PostgreSQL tests for migration 0015_revoke_security_definer_exec."""

import importlib.util
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import ProgrammingError

from tests.integration.test_migration_0007_postgres import (
    _SchemaOperations,
    _validated_database_url,
)
from tests.integration.test_migration_0012_postgres import (
    _EXPECTED_MIGRATION_CHAIN,
    _alembic_config_and_script,
    _isolated_chain_schemas,
    _run_alembic_upgrade,
)

_MIGRATION_0015_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "0015_revoke_security_definer_exec.py"
)
_MIGRATION_0015_SPEC = importlib.util.spec_from_file_location(
    "migration_0015_postgres_test",
    _MIGRATION_0015_PATH,
)
assert _MIGRATION_0015_SPEC is not None
assert _MIGRATION_0015_SPEC.loader is not None
_MIGRATION_0015 = importlib.util.module_from_spec(_MIGRATION_0015_SPEC)
_MIGRATION_0015_SPEC.loader.exec_module(_MIGRATION_0015)


def test_migration_chain_fresh_0001_to_0015_isolated_schema() -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    assert script.get_heads() == ["0024_prevent_paid_batch_item_reassignment"]
    expected = [
        *_EXPECTED_MIGRATION_CHAIN,
        "0013_admin_audit_logs",
        "0014_vendor_types",
        "0015_revoke_security_definer_exec",
    ]
    ordered = [
        rev.revision
        for rev in reversed(list(script.walk_revisions("base", "0015_revoke_security_definer_exec")))
    ]
    assert ordered == expected

    with _isolated_chain_schemas(raw_url) as (scoped_engine, pub_schema, _auth_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            applied = _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0015_revoke_security_definer_exec",
            )
            assert applied == expected
            version_num = conn.execute(
                text(f'SELECT version_num FROM "{pub_schema}".alembic_version')
            ).scalar_one()
            assert version_num == "0015_revoke_security_definer_exec"

            for fn_name in ("handle_new_user", "handle_auth_user_email_updated"):
                fn_sig = f'"{pub_schema}".{fn_name}()'
                assert conn.execute(
                    text("SELECT to_regprocedure(:sig)"), {"sig": fn_sig}
                ).scalar_one() is not None
                assert (
                    conn.execute(
                        text("SELECT has_function_privilege(:role, :sig, 'EXECUTE')"),
                        {"role": "public", "sig": fn_sig},
                    ).scalar_one()
                    is False
                )

            # Unrelated SECURITY INVOKER helper function remains intact.
            unrelated_sig = f'"{pub_schema}".phone_number_key(text)'
            assert (
                conn.execute(
                    text("SELECT has_function_privilege(:role, :sig, 'EXECUTE')"),
                    {"role": "public", "sig": unrelated_sig},
                ).scalar_one()
                is True
            )


def test_migration_0015_revokes_roles_preserves_triggers_and_downgrades_cleanly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    engine = create_engine(_validated_database_url(raw_url), pool_pre_ping=True)
    schema = f"mig15_priv_{uuid4().hex[:10]}"
    event_trigger_name = f"ensure_rls_test_{uuid4().hex[:10]}"
    created_roles: list[str] = []

    try:
        with engine.begin() as conn:
            for role_name in ("anon", "authenticated", "supabase_auth_admin"):
                exists = conn.execute(
                    text("SELECT 1 FROM pg_roles WHERE rolname = :r"),
                    {"r": role_name},
                ).first()
                if exists is None:
                    conn.exec_driver_sql(f'CREATE ROLE "{role_name}" NOLOGIN')
                    created_roles.append(role_name)

            conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            conn.exec_driver_sql(
                f'GRANT USAGE ON SCHEMA "{schema}" TO anon, authenticated, supabase_auth_admin'
            )
            conn.exec_driver_sql(
                f"""
                CREATE TABLE "{schema}".auth_users (
                    id uuid PRIMARY KEY,
                    phone text NULL,
                    phone_confirmed_at timestamptz NULL,
                    email text NULL,
                    raw_user_meta_data jsonb NOT NULL DEFAULT '{{}}'::jsonb
                );
                ALTER TABLE "{schema}".auth_users OWNER TO supabase_auth_admin;
                GRANT ALL ON TABLE "{schema}".auth_users TO supabase_auth_admin;

                CREATE TABLE "{schema}".profiles (
                    id uuid PRIMARY KEY REFERENCES "{schema}".auth_users(id) ON DELETE CASCADE,
                    full_name text NULL,
                    email text NULL,
                    role text NOT NULL DEFAULT 'customer',
                    updated_at timestamptz NOT NULL DEFAULT now()
                );

                CREATE FUNCTION "{schema}".handle_new_user()
                RETURNS trigger
                LANGUAGE plpgsql
                SECURITY DEFINER
                SET search_path = ''
                AS $$
                BEGIN
                    INSERT INTO "{schema}".profiles (id, full_name, email, role)
                    VALUES (
                        NEW.id,
                        COALESCE(NULLIF(btrim(NEW.raw_user_meta_data ->> 'full_name'), ''), NULLIF(btrim(NEW.raw_user_meta_data ->> 'name'), '')),
                        NULLIF(NEW.email, ''),
                        'customer'
                    )
                    ON CONFLICT (id) DO NOTHING;
                    RETURN NEW;
                END;
                $$;

                CREATE FUNCTION "{schema}".handle_auth_user_email_updated()
                RETURNS trigger
                LANGUAGE plpgsql
                SECURITY DEFINER
                SET search_path = ''
                AS $$
                BEGIN
                    IF NULLIF(NEW.email, '') IS NOT NULL THEN
                        UPDATE "{schema}".profiles
                        SET email = NEW.email, updated_at = now()
                        WHERE id = NEW.id AND email IS DISTINCT FROM NEW.email;
                    END IF;
                    RETURN NEW;
                END;
                $$;

                CREATE FUNCTION "{schema}".rls_auto_enable()
                RETURNS event_trigger
                LANGUAGE plpgsql
                SECURITY DEFINER
                SET search_path = 'pg_catalog'
                AS $$
                DECLARE
                    cmd record;
                    tbl name;
                BEGIN
                    FOR cmd IN
                        SELECT * FROM pg_event_trigger_ddl_commands()
                        WHERE command_tag = 'CREATE TABLE'
                          AND object_type = 'table'
                    LOOP
                        IF cmd.schema_name = '{schema}' THEN
                            SELECT c.relname INTO tbl FROM pg_catalog.pg_class c WHERE c.oid = cmd.objid;
                            EXECUTE 'ALTER TABLE IF EXISTS ' || quote_ident(cmd.schema_name) || '.' || quote_ident(tbl) || ' ENABLE ROW LEVEL SECURITY';
                        END IF;
                    END LOOP;
                END;
                $$;

                CREATE FUNCTION "{schema}".unrelated_helper()
                RETURNS text
                LANGUAGE sql
                SECURITY DEFINER
                SET search_path = ''
                AS $$ SELECT 'ok'::text; $$;

                GRANT EXECUTE ON FUNCTION "{schema}".handle_new_user() TO PUBLIC, anon, authenticated;
                GRANT EXECUTE ON FUNCTION "{schema}".handle_auth_user_email_updated() TO PUBLIC, anon, authenticated;
                GRANT EXECUTE ON FUNCTION "{schema}".rls_auto_enable() TO PUBLIC, anon, authenticated;
                GRANT EXECUTE ON FUNCTION "{schema}".unrelated_helper() TO PUBLIC, anon, authenticated;

                CREATE TRIGGER on_auth_user_created
                AFTER INSERT ON "{schema}".auth_users
                FOR EACH ROW
                EXECUTE FUNCTION "{schema}".handle_new_user();

                CREATE TRIGGER on_auth_user_email_updated
                AFTER UPDATE OF email ON "{schema}".auth_users
                FOR EACH ROW
                EXECUTE FUNCTION "{schema}".handle_auth_user_email_updated();

                CREATE EVENT TRIGGER "{event_trigger_name}"
                ON ddl_command_end
                EXECUTE FUNCTION "{schema}".rls_auto_enable();
                """
            )

            # Verify before upgrade: PUBLIC, anon, and authenticated can execute all target functions.
            all_sigs = [
                f'"{schema}".handle_new_user()',
                f'"{schema}".handle_auth_user_email_updated()',
                f'"{schema}".rls_auto_enable()',
                f'"{schema}".unrelated_helper()',
            ]
            for fn_sig in all_sigs:
                for role_name in ("public", "anon", "authenticated"):
                    assert (
                        conn.execute(
                            text("SELECT has_function_privilege(:role, :sig, 'EXECUTE')"),
                            {"role": role_name, "sig": fn_sig},
                        ).scalar_one()
                        is True
                    )

            conn.exec_driver_sql(f'SET LOCAL search_path TO "{schema}"')
            trigger_defs_before = conn.execute(
                text(
                    """
                    SELECT t.tgname, pg_get_triggerdef(t.oid)
                    FROM pg_trigger t
                    JOIN pg_class c ON c.oid = t.tgrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = :schema_name AND NOT t.tgisinternal
                    ORDER BY t.tgname
                    """
                ),
                {"schema_name": schema},
            ).all()
            event_trigger_before = conn.execute(
                text(
                    """
                    SELECT evtname, evtevent, evtenabled, evtfoid::regprocedure::text
                    FROM pg_event_trigger
                    WHERE evtname = :evt_name
                    """
                ),
                {"evt_name": event_trigger_name},
            ).one()

            ops = _SchemaOperations(conn, schema)
            monkeypatch.setattr(_MIGRATION_0015, "op", ops)
            _MIGRATION_0015.upgrade()

            target_sigs = all_sigs[:3]
            for fn_sig in target_sigs:
                for denied_role in ("public", "anon", "authenticated"):
                    assert (
                        conn.execute(
                            text("SELECT has_function_privilege(:role, :sig, 'EXECUTE')"),
                            {"role": denied_role, "sig": fn_sig},
                        ).scalar_one()
                        is False
                    )

            # Direct invocation by anon and authenticated must fail with permission denied.
            for role_name in ("anon", "authenticated"):
                for fn_sig in target_sigs:
                    with pytest.raises(ProgrammingError) as exc_info:
                        with conn.begin_nested():
                            conn.exec_driver_sql(f'SET LOCAL ROLE "{role_name}"')
                            conn.exec_driver_sql(f"SELECT {fn_sig}")
                    conn.exec_driver_sql("RESET ROLE")
                    assert "permission denied for function" in str(exc_info.value).lower()

            # Owner and supabase_auth_admin retain trigger execution privileges.
            for auth_fn_sig in target_sigs[:2]:
                assert (
                    conn.execute(
                        text("SELECT has_function_privilege('supabase_auth_admin', :sig, 'EXECUTE')"),
                        {"sig": auth_fn_sig},
                    ).scalar_one()
                    is True
                )
            assert (
                conn.execute(
                    text("SELECT has_function_privilege(current_user, :sig, 'EXECUTE')"),
                    {"sig": target_sigs[2]},
                ).scalar_one()
                is True
            )

            # Unrelated function and trigger definitions remain untouched.
            unrelated_sig = f'"{schema}".unrelated_helper()'
            for allowed_role in ("public", "anon", "authenticated"):
                assert (
                    conn.execute(
                        text("SELECT has_function_privilege(:role, :sig, 'EXECUTE')"),
                        {"role": allowed_role, "sig": unrelated_sig},
                    ).scalar_one()
                    is True
                )
            trigger_defs_after = conn.execute(
                text(
                    """
                    SELECT t.tgname, pg_get_triggerdef(t.oid)
                    FROM pg_trigger t
                    JOIN pg_class c ON c.oid = t.tgrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = :schema_name AND NOT t.tgisinternal
                    ORDER BY t.tgname
                    """
                ),
                {"schema_name": schema},
            ).all()
            event_trigger_after = conn.execute(
                text(
                    """
                    SELECT evtname, evtevent, evtenabled, evtfoid::regprocedure::text
                    FROM pg_event_trigger
                    WHERE evtname = :evt_name
                    """
                ),
                {"evt_name": event_trigger_name},
            ).one()
            assert trigger_defs_after == trigger_defs_before
            assert event_trigger_after == event_trigger_before

            # Triggers actually fire when supabase_auth_admin inserts and updates auth_users.
            user_id = uuid4()
            with conn.begin_nested():
                conn.exec_driver_sql("SET LOCAL ROLE supabase_auth_admin")
                conn.execute(
                    text(
                        f'INSERT INTO "{schema}".auth_users (id, email, raw_user_meta_data) '
                        f"VALUES (:id, 'first@example.com', CAST(:meta AS jsonb))"
                    ),
                    {"id": user_id, "meta": json.dumps({"name": "Trigger Test User"})},
                )
                conn.execute(
                    text(
                        f'UPDATE "{schema}".auth_users SET email = :email WHERE id = :id'
                    ),
                    {"id": user_id, "email": "updated@example.com"},
                )
            conn.exec_driver_sql("RESET ROLE")

            profile_row = conn.execute(
                text(
                    f'SELECT full_name, email, role FROM "{schema}".profiles WHERE id = :id'
                ),
                {"id": user_id},
            ).one()
            assert profile_row == ("Trigger Test User", "updated@example.com", "customer")

            # Event trigger actually enables RLS on a newly created table in this schema.
            conn.exec_driver_sql(f'CREATE TABLE "{schema}".ddl_probe_tbl (id int PRIMARY KEY)')
            rls_enabled = conn.execute(
                text(
                    """
                    SELECT c.relrowsecurity
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = :schema_name AND c.relname = 'ddl_probe_tbl'
                    """
                ),
                {"schema_name": schema},
            ).scalar_one()
            assert rls_enabled is True

            # Downgrade cleanly restores PUBLIC, anon, and authenticated EXECUTE grants.
            _MIGRATION_0015.downgrade()
            for fn_sig in target_sigs:
                for restored_role in ("public", "anon", "authenticated"):
                    assert (
                        conn.execute(
                            text("SELECT has_function_privilege(:role, :sig, 'EXECUTE')"),
                            {"role": restored_role, "sig": fn_sig},
                        ).scalar_one()
                        is True
                    )
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP EVENT TRIGGER IF EXISTS "{event_trigger_name}"')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
            for role_name in reversed(created_roles):
                conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{role_name}"')
        engine.dispose()
