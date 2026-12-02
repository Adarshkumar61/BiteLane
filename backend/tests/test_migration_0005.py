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
    / "0005_razorpay_webhook_events.py"
)
_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "migration_0005_razorpay_webhook_events",
    _MIGRATION_PATH,
)
assert _MIGRATION_SPEC is not None
assert _MIGRATION_SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_MIGRATION_SPEC)
_MIGRATION_SPEC.loader.exec_module(_MIGRATION)


def _sqlite_migration_connection(with_event: bool = False):
    engine = create_engine("sqlite://")
    connection = engine.connect()
    connection.exec_driver_sql(
        "CREATE TABLE razorpay_webhook_events (id INTEGER PRIMARY KEY)"
    )
    for index_name in (
        "ix_razorpay_webhook_events_received_at",
        "ix_razorpay_webhook_events_provider_order_id",
        "ix_razorpay_webhook_events_provider_payment_id",
    ):
        connection.exec_driver_sql(
            f"CREATE INDEX {index_name} ON razorpay_webhook_events (id)"
        )
    if with_event:
        connection.exec_driver_sql(
            "INSERT INTO razorpay_webhook_events (id) VALUES (1)"
        )
    connection.commit()
    return engine, connection


def _run_sqlite_downgrade(connection) -> None:
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        _MIGRATION.downgrade()


def test_downgrade_refuses_populated_event_table_without_schema_changes() -> None:
    engine, connection = _sqlite_migration_connection(with_event=True)
    try:
        with pytest.raises(RuntimeError, match="event records that would be lost"):
            _run_sqlite_downgrade(connection)

        assert connection.exec_driver_sql(
            "SELECT id FROM razorpay_webhook_events"
        ).scalar_one() == 1
        index_names = {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA index_list(razorpay_webhook_events)"
            )
        }
        assert {
            "ix_razorpay_webhook_events_received_at",
            "ix_razorpay_webhook_events_provider_order_id",
            "ix_razorpay_webhook_events_provider_payment_id",
        }.issubset(index_names)
    finally:
        connection.close()
        engine.dispose()


def test_downgrade_drops_empty_event_table() -> None:
    engine, connection = _sqlite_migration_connection()
    try:
        _run_sqlite_downgrade(connection)

        table_exists = connection.exec_driver_sql(
            "SELECT name FROM sqlite_master "
            "WHERE type = 'table' AND name = 'razorpay_webhook_events'"
        ).scalar_one_or_none()
        assert table_exists is None
    finally:
        connection.close()
        engine.dispose()


def test_postgresql_downgrade_locks_table_before_check_and_drop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actions: list[str] = []

    class FakeResult:
        def scalar(self) -> bool:
            return False

    class FakeBind:
        dialect = SimpleNamespace(name="postgresql")

        def execute(self, statement):
            actions.append(str(statement))
            return FakeResult()

    monkeypatch.setattr(
        _MIGRATION,
        "op",
        SimpleNamespace(
            get_bind=lambda: FakeBind(),
            drop_index=lambda *_args, **_kwargs: actions.append("drop_index"),
            drop_table=lambda *_args, **_kwargs: actions.append("drop_table"),
        ),
    )

    _MIGRATION.downgrade()

    assert actions[:2] == [
        "LOCK TABLE razorpay_webhook_events IN ACCESS EXCLUSIVE MODE",
        "SELECT EXISTS (SELECT 1 FROM razorpay_webhook_events)",
    ]
    assert actions[2:] == [
        "drop_index",
        "drop_index",
        "drop_index",
        "drop_table",
    ]
