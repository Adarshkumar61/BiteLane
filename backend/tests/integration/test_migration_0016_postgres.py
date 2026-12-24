"""Isolated PostgreSQL tests for migration 0016_pickup_completion_bypass."""

import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from tests.integration.test_migration_0007_postgres import _SchemaOperations
from tests.integration.test_migration_0012_postgres import (
    _EXPECTED_MIGRATION_CHAIN,
    _alembic_config_and_script,
    _isolated_chain_schemas,
    _run_alembic_upgrade,
)

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_MIGRATION_0016_PATH = (
    _BACKEND_DIR
    / "alembic"
    / "versions"
    / "0016_pickup_completion_bypass.py"
)
_MIGRATION_0016_SPEC = importlib.util.spec_from_file_location(
    "migration_0016_postgres_test",
    _MIGRATION_0016_PATH,
)
assert _MIGRATION_0016_SPEC is not None
assert _MIGRATION_0016_SPEC.loader is not None
_MIGRATION_0016 = importlib.util.module_from_spec(_MIGRATION_0016_SPEC)
_MIGRATION_0016_SPEC.loader.exec_module(_MIGRATION_0016)


class _Schema0016Operations(_SchemaOperations):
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

    def create_check_constraint(self, name: str, condition: str) -> None:
        assert self._active_table is not None
        self.connection.exec_driver_sql(
            f'ALTER TABLE "{self.schema}"."{self._active_table}" '
            f'ADD CONSTRAINT "{name}" CHECK ({condition})'
        )

    def drop_constraint(self, name, table_name=None, schema=None, type_=None) -> None:
        target_table = table_name or self._active_table
        assert target_table is not None
        super().drop_constraint(name, target_table, schema=schema, type_=type_)

    def drop_table(self, table_name: str, schema: str | None = None) -> None:
        target_schema = schema or self.schema
        self.connection.exec_driver_sql(
            f'DROP TABLE "{target_schema}"."{table_name}"'
        )


def test_migration_chain_fresh_0001_to_0016_postgres_and_audit_immutability(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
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
        "0016_pickup_completion_bypass",
    ]
    ordered = [
        rev.revision
        for rev in reversed(list(script.walk_revisions("base", "0016_pickup_completion_bypass")))
    ]
    assert ordered == expected

    with _isolated_chain_schemas(raw_url) as (scoped_engine, pub_schema, auth_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            applied = _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0016_pickup_completion_bypass",
            )
            assert applied == expected
            version_num = conn.execute(
                text(f'SELECT version_num FROM "{pub_schema}".alembic_version')
            ).scalar_one()
            assert version_num == "0016_pickup_completion_bypass"

            cols = {
                col["name"]: col
                for col in inspect(conn).get_columns(
                    "pickup_bypass_audit_logs",
                    schema=pub_schema,
                )
            }
            assert {
                "id",
                "order_id",
                "restaurant_id",
                "actor_id",
                "actor_role",
                "action_type",
                "reason",
                "created_at",
            }.issubset(cols.keys())

            rls_enabled = conn.execute(
                text(
                    """
                    SELECT c.relrowsecurity
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = :schema_name
                      AND c.relname = 'pickup_bypass_audit_logs'
                    """
                ),
                {"schema_name": pub_schema},
            ).scalar_one()
            assert rls_enabled is True

            # Seed customer, actor, restaurant, and order to verify constraints and trigger immutability.
            actor_id = uuid4()
            customer_id = uuid4()
            restaurant_id = uuid4()
            order_id = uuid4()
            audit_id = uuid4()

            for uid, email in (
                (actor_id, "staff@example.com"),
                (customer_id, "cust@example.com"),
            ):
                conn.execute(
                    text(
                        f'INSERT INTO "{auth_schema}".users (id, email) '
                        "VALUES (:id, :email)"
                    ),
                    {"id": uid, "email": email},
                )

            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurants '
                    "(id, name, slug, vendor_type, status) "
                    "VALUES (:id, 'Campus Bistro', 'campus-bistro', 'restaurant', 'approved')"
                ),
                {"id": restaurant_id},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".orders '
                    "(id, customer_id, restaurant_id, order_number, subtotal, "
                    "commission_amount, restaurant_amount, total_amount, "
                    "order_status, payment_status) "
                    "VALUES (:id, :cust, :rest, 'BL-900', 100.00, 5.00, 95.00, "
                    "100.00, 'completed', 'success')"
                ),
                {"id": order_id, "cust": customer_id, "rest": restaurant_id},
            )

            # Blank reason is rejected by check constraint.
            with pytest.raises(IntegrityError):
                with conn.begin_nested():
                    conn.execute(
                        text(
                            f'INSERT INTO "{pub_schema}".pickup_bypass_audit_logs '
                            "(id, order_id, restaurant_id, actor_id, actor_role, action_type, reason) "
                            "VALUES (:id, :ord, :rest, :actor, 'staff', 'OTP_BYPASS', '   ')"
                        ),
                        {
                            "id": uuid4(),
                            "ord": order_id,
                            "rest": restaurant_id,
                            "actor": actor_id,
                        },
                    )

            # Verify audit immutability, blank reason rejection, and fail-closed downgrade
            # when pickup_bypass_audit_logs contains records (rolled back via savepoint
            # so clean downgrade can still run afterwards without deleting audit history).
            class _RollbackAuditProbe(Exception):
                pass

            try:
                with conn.begin_nested():
                    conn.execute(
                        text(
                            f'INSERT INTO "{pub_schema}".pickup_bypass_audit_logs '
                            "(id, order_id, restaurant_id, actor_id, actor_role, action_type, reason) "
                            "VALUES (:id, :ord, :rest, :actor, 'staff', 'OTP_BYPASS', 'Customer phone battery dead')"
                        ),
                        {
                            "id": audit_id,
                            "ord": order_id,
                            "rest": restaurant_id,
                            "actor": actor_id,
                        },
                    )

                    # Direct UPDATE and DELETE must fail due to PostgreSQL BEFORE trigger.
                    with pytest.raises(DBAPIError, match="immutable"):
                        with conn.begin_nested():
                            conn.execute(
                                text(
                                    f'UPDATE "{pub_schema}".pickup_bypass_audit_logs '
                                    "SET reason = 'Tampered' WHERE id = :id"
                                ),
                                {"id": audit_id},
                            )

                    with pytest.raises(DBAPIError, match="immutable"):
                        with conn.begin_nested():
                            conn.execute(
                                text(
                                    f'DELETE FROM "{pub_schema}".pickup_bypass_audit_logs '
                                    "WHERE id = :id"
                                ),
                                {"id": audit_id},
                            )

                    # TRUNCATE must also be blocked by the statement-level immutable trigger.
                    with pytest.raises(DBAPIError, match="immutable"):
                        with conn.begin_nested():
                            conn.execute(
                                text(f'TRUNCATE TABLE "{pub_schema}".pickup_bypass_audit_logs')
                            )

                    ops = _Schema0016Operations(conn, pub_schema)
                    monkeypatch.setattr(_MIGRATION_0016, "op", ops)
                    with pytest.raises(RuntimeError, match="pickup_bypass_audit_logs"):
                        _MIGRATION_0016.downgrade()
                    raise _RollbackAuditProbe()
            except _RollbackAuditProbe:
                pass

            trigger_config = conn.execute(
                text(
                    """
                    SELECT p.proconfig
                    FROM pg_proc p
                    JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = :schema_name
                      AND p.proname = 'prevent_pickup_bypass_audit_log_mutation'
                    """
                ),
                {"schema_name": pub_schema},
            ).scalar_one()
            assert any("search_path=\"\"" in item for item in trigger_config)

            # Verify notification_outbox accepts order.completed and downgrade fails closed while present.
            outbox_id = uuid4()

            class _RollbackTestRow(Exception):
                pass

            try:
                with conn.begin_nested():
                    conn.execute(
                        text(
                            f'INSERT INTO "{pub_schema}".notification_outbox '
                            "(id, event_type, dedup_key, order_id, restaurant_id, customer_id, topic, payload_json) "
                            "VALUES (:id, 'order.completed', :dedup, :ord, :rest, :cust, :topic, '{}')"
                        ),
                        {
                            "id": outbox_id,
                            "dedup": f"order.completed:{order_id}",
                            "ord": order_id,
                            "rest": restaurant_id,
                            "cust": customer_id,
                            "topic": f"customer:{customer_id}",
                        },
                    )
                    ops = _Schema0016Operations(conn, pub_schema)
                    monkeypatch.setattr(_MIGRATION_0016, "op", ops)
                    with pytest.raises(RuntimeError, match="order.completed"):
                        _MIGRATION_0016.downgrade()
                    raise _RollbackTestRow()
            except _RollbackTestRow:
                pass

            # Without order.completed rows, downgrade cleanly removes the audit table & trigger.
            ops = _Schema0016Operations(conn, pub_schema)
            monkeypatch.setattr(_MIGRATION_0016, "op", ops)
            _MIGRATION_0016.downgrade()

            assert inspect(conn).has_table("pickup_bypass_audit_logs", schema=pub_schema) is False
            with pytest.raises(IntegrityError):
                with conn.begin_nested():
                    conn.execute(
                        text(
                            f'INSERT INTO "{pub_schema}".notification_outbox '
                            "(id, event_type, dedup_key, order_id, restaurant_id, customer_id, topic, payload_json) "
                            "VALUES (:id, 'order.completed', :dedup, :ord, :rest, :cust, :topic, '{}')"
                        ),
                        {
                            "id": uuid4(),
                            "dedup": f"order.completed:{order_id}",
                            "ord": order_id,
                            "rest": restaurant_id,
                            "cust": customer_id,
                            "topic": f"customer:{customer_id}",
                        },
                    )
