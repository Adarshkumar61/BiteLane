"""Isolated PostgreSQL tests for migration 0013_admin_audit_logs."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text

from tests.integration.test_migration_0007_postgres import _validated_database_url
from tests.integration.test_migration_0012_postgres import (
    _EXPECTED_MIGRATION_CHAIN,
    _alembic_config_and_script,
    _isolated_chain_schemas,
    _run_alembic_upgrade,
)


def test_migration_chain_fresh_0001_to_0013_postgres_and_rls() -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    assert script.get_heads() == ["0024_prevent_paid_batch_item_reassignment"]
    expected = [*_EXPECTED_MIGRATION_CHAIN, "0013_admin_audit_logs"]
    ordered = [rev.revision for rev in reversed(list(script.walk_revisions("base", "0013_admin_audit_logs")))]
    assert ordered == expected

    with _isolated_chain_schemas(raw_url) as (scoped_engine, pub_schema, auth_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            applied = _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0013_admin_audit_logs",
            )
            assert applied == expected
            version_num = conn.execute(
                text(f'SELECT version_num FROM "{pub_schema}".alembic_version')
            ).scalar_one()
            assert version_num == "0013_admin_audit_logs"

            cols = {
                col["name"]
                for col in inspect(conn).get_columns("admin_audit_logs", schema=pub_schema)
            }
            assert {
                "id",
                "actor_id",
                "action_type",
                "target_type",
                "target_id",
                "target_label",
                "previous_state",
                "new_state",
                "reason",
                "details",
                "created_at",
            }.issubset(cols)

            indexes = {
                idx["name"]
                for idx in inspect(conn).get_indexes("admin_audit_logs", schema=pub_schema)
            }
            assert {
                "ix_admin_audit_logs_created_at",
                "ix_admin_audit_logs_actor_created_at",
                "ix_admin_audit_logs_action_created_at",
                "ix_admin_audit_logs_target",
            }.issubset(indexes)

            rls_enabled = conn.execute(
                text(
                    """
                    SELECT c.relrowsecurity
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = :schema_name AND c.relname = 'admin_audit_logs'
                    """
                ),
                {"schema_name": pub_schema},
            ).scalar_one()
            assert rls_enabled is True
