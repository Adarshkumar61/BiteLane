import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0010_phase_f_auto_cancel_refunds.py"
)
_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "migration_0010_phase_f_auto_cancel_refunds",
    _MIGRATION_PATH,
)
assert _MIGRATION_SPEC is not None
assert _MIGRATION_SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_MIGRATION_SPEC)
_MIGRATION_SPEC.loader.exec_module(_MIGRATION)


def _sqlite_orders_and_refunds_connection():
    engine = create_engine("sqlite://")
    connection = engine.connect()
    connection.exec_driver_sql("CREATE TABLE profiles (id TEXT PRIMARY KEY)")
    connection.exec_driver_sql("CREATE TABLE payments (id TEXT PRIMARY KEY)")
    connection.exec_driver_sql(
        """
        CREATE TABLE orders (
            id TEXT PRIMARY KEY,
            order_status VARCHAR(32) NOT NULL,
            payment_status VARCHAR(32) NOT NULL
        )
        """
    )
    connection.exec_driver_sql(
        """
        CREATE TABLE refunds (
            id TEXT PRIMARY KEY,
            payment_id TEXT NOT NULL,
            order_id TEXT NOT NULL,
            amount NUMERIC(14, 2) NOT NULL,
            status VARCHAR(32) NOT NULL,
            reason VARCHAR(500) NOT NULL,
            initiated_by TEXT NOT NULL,
            provider_idempotency_key VARCHAR(128) NOT NULL
        )
        """
    )
    connection.commit()
    return engine, connection


def _run_sqlite_upgrade(connection) -> None:
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        _MIGRATION.upgrade()


def _run_sqlite_downgrade(connection) -> None:
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        _MIGRATION.downgrade()


def test_migration_0010_metadata_and_constraints() -> None:
    source = " ".join(_MIGRATION_PATH.read_text(encoding="utf-8").split())

    assert 'revision: str = "0010_phase_f_auto_cancel_refunds"' in source
    assert (
        'down_revision: Union[str, Sequence[str], None] = "0009_pickup_verification_security"'
        in source
    )
    assert "ix_orders_auto_cancel_due" in source
    assert "ix_refunds_pending_due" in source
    assert "ck_refunds_source" in source
    assert "ck_refunds_actor_or_system_source" in source
    assert "ck_refunds_attempt_count_nonnegative" in source
    assert "ck_refunds_lease_fields_paired" in source


def test_upgrade_preserves_historical_orders_and_downgrade_succeeds_when_clean() -> None:
    engine, connection = _sqlite_orders_and_refunds_connection()
    try:
        connection.exec_driver_sql(
            "INSERT INTO profiles (id) VALUES ('prof-1')"
        )
        connection.exec_driver_sql(
            "INSERT INTO payments (id) VALUES ('pay-1')"
        )
        connection.exec_driver_sql(
            "INSERT INTO orders (id, order_status, payment_status) "
            "VALUES ('hist-1', 'pending_acceptance', 'success')"
        )
        connection.exec_driver_sql(
            "INSERT INTO refunds (id, payment_id, order_id, amount, status, reason, initiated_by, provider_idempotency_key) "
            "VALUES ('ref-1', 'pay-1', 'hist-1', 10.00, 'pending', 'Rejected', 'prof-1', 'blref_1')"
        )
        connection.commit()

        _run_sqlite_upgrade(connection)

        order_cols = {
            row[1]
            for row in connection.exec_driver_sql("PRAGMA table_info(orders)")
        }
        assert {"paid_at", "cancellation_reason", "reconciliation_reason"}.issubset(
            order_cols
        )
        assert (
            connection.exec_driver_sql(
                "SELECT paid_at FROM orders WHERE id = 'hist-1'"
            ).scalar_one()
            is None
        )

        refund_cols = {
            row[1]
            for row in connection.exec_driver_sql("PRAGMA table_info(refunds)")
        }
        assert {
            "source",
            "attempt_count",
            "last_attempt_at",
            "next_attempt_at",
            "lease_token",
            "lease_expires_at",
        }.issubset(refund_cols)

        _run_sqlite_downgrade(connection)
        order_cols_after = {
            row[1]
            for row in connection.exec_driver_sql("PRAGMA table_info(orders)")
        }
        assert "paid_at" not in order_cols_after
    finally:
        connection.close()
        engine.dispose()


def test_downgrade_refuses_to_drop_paid_at_or_system_refund_data() -> None:
    engine, connection = _sqlite_orders_and_refunds_connection()
    try:
        _run_sqlite_upgrade(connection)
        connection.exec_driver_sql(
            "INSERT INTO orders (id, order_status, payment_status, paid_at) "
            "VALUES ('ord-1', 'pending_acceptance', 'success', '2026-12-05T10:00:00Z')"
        )
        connection.commit()

        with pytest.raises(RuntimeError, match="paid_at"):
            _run_sqlite_downgrade(connection)

        connection.exec_driver_sql("DELETE FROM orders WHERE id = 'ord-1'")
        connection.exec_driver_sql(
            "INSERT INTO refunds (id, payment_id, order_id, amount, status, source, reason, initiated_by, provider_idempotency_key, attempt_count) "
            "VALUES ('ref-sys', 'pay-1', 'ord-1', 10.00, 'pending', 'auto_cancel_timeout', 'Timeout', NULL, 'blref_sys', 1)"
        )
        connection.commit()

        with pytest.raises(RuntimeError, match="refund source, retry, or lease data"):
            _run_sqlite_downgrade(connection)
    finally:
        connection.close()
        engine.dispose()


def test_postgresql_downgrade_locks_tables_before_data_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actions: list[str] = []

    class FakeResult:
        def first(self):
            return None

    class FakeBind:
        dialect = SimpleNamespace(name="postgresql")

        def execute(self, statement):
            actions.append(str(statement))
            return FakeResult()

    class FakeBatch:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def alter_column(self, name, *_args, **_kwargs):
            actions.append(f"alter_column:{name}")

        def drop_constraint(self, name, *_args, **_kwargs):
            actions.append(f"drop_constraint:{name}")

        def drop_column(self, name, *_args, **_kwargs):
            actions.append(f"drop_column:{name}")

    monkeypatch.setattr(
        _MIGRATION,
        "op",
        SimpleNamespace(
            get_bind=lambda: FakeBind(),
            drop_index=lambda name, table_name=None: actions.append(
                f"drop_index:{table_name}:{name}"
            ),
            batch_alter_table=lambda table: actions.append(f"batch:{table}")
            or FakeBatch(),
        ),
    )

    _MIGRATION.downgrade()

    assert actions[0] == "LOCK TABLE orders, refunds IN ACCESS EXCLUSIVE MODE"
    assert "FROM orders" in actions[1]
    assert "FROM refunds" in actions[2]
    assert "drop_index:refunds:ix_refunds_pending_due" in actions
    assert "drop_index:orders:ix_orders_auto_cancel_due" in actions
