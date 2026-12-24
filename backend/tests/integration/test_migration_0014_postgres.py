"""Isolated PostgreSQL tests for migration 0014_vendor_types."""

import os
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


def test_migration_chain_fresh_0001_to_0014_postgres_and_vendor_type_constraint() -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    assert script.get_heads() == ["0024_prevent_paid_batch_item_reassignment"]
    expected = [*_EXPECTED_MIGRATION_CHAIN, "0013_admin_audit_logs", "0014_vendor_types"]
    ordered = [rev.revision for rev in reversed(list(script.walk_revisions("base", "0014_vendor_types")))]
    assert ordered == expected

    with _isolated_chain_schemas(raw_url) as (scoped_engine, pub_schema, _auth_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            applied = _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0014_vendor_types",
            )
            assert applied == expected
            version_num = conn.execute(
                text(f'SELECT version_num FROM "{pub_schema}".alembic_version')
            ).scalar_one()
            assert version_num == "0014_vendor_types"

            cols = {
                col["name"]: col
                for col in inspect(conn).get_columns("restaurants", schema=pub_schema)
            }
            assert "vendor_type" in cols
            assert cols["vendor_type"]["nullable"] is False

            with conn.begin_nested():
                conn.execute(
                    text(
                        f'INSERT INTO "{pub_schema}".restaurants (id, name, slug, vendor_type, status) '
                        "VALUES (:id, 'Shop One', 'shop-one', 'shop', 'pending')"
                    ),
                    {"id": str(uuid4())},
                )

            with pytest.raises(IntegrityError):
                with conn.begin_nested():
                    conn.execute(
                        text(
                            f'INSERT INTO "{pub_schema}".restaurants (id, name, slug, vendor_type, status) '
                            "VALUES (:id, 'Bad Type', 'bad-type', 'invalid_vendor', 'pending')"
                        ),
                        {"id": str(uuid4())},
                    )
