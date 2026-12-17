"""Isolated PostgreSQL tests for migration 0015_revoke_security_definer_exec."""

import os

import pytest
from sqlalchemy import text

from tests.integration.test_migration_0012_postgres import (
    _EXPECTED_MIGRATION_CHAIN,
    _alembic_config_and_script,
    _isolated_chain_schemas,
    _run_alembic_upgrade,
)


def test_migration_chain_fresh_0001_to_0015_revokes_public_execute() -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    assert script.get_heads() == ["0015_revoke_security_definer_exec"]
    expected = [
        *_EXPECTED_MIGRATION_CHAIN,
        "0013_admin_audit_logs",
        "0014_vendor_types",
        "0015_revoke_security_definer_exec",
    ]
    ordered = [
        rev.revision
        for rev in reversed(list(script.walk_revisions("base", "heads")))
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
                target_rev="head",
            )
            assert applied == expected
            version_num = conn.execute(
                text(f'SELECT version_num FROM "{pub_schema}".alembic_version')
            ).scalar_one()
            assert version_num == "0015_revoke_security_definer_exec"

            for fn_sig in (
                "public.handle_new_user()",
                "public.handle_auth_user_email_updated()",
            ):
                if conn.execute(
                    text("SELECT to_regprocedure(:sig)"), {"sig": fn_sig}
                ).scalar_one() is not None:
                    public_exec = conn.execute(
                        text("SELECT has_function_privilege('public', :sig, 'EXECUTE')"),
                        {"sig": fn_sig},
                    ).scalar_one()
                    assert public_exec is False
