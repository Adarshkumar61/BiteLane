import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0011_phase_g_notifications.py"
)
_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "migration_0011_phase_g_notifications",
    _MIGRATION_PATH,
)
assert _MIGRATION_SPEC is not None
assert _MIGRATION_SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_MIGRATION_SPEC)
_MIGRATION_SPEC.loader.exec_module(_MIGRATION)


def _sqlite_prereq_connection():
    engine = create_engine("sqlite://")
    connection = engine.connect()
    connection.exec_driver_sql("CREATE TABLE profiles (id TEXT PRIMARY KEY)")
    connection.exec_driver_sql("CREATE TABLE restaurants (id TEXT PRIMARY KEY)")
    connection.exec_driver_sql("CREATE TABLE orders (id TEXT PRIMARY KEY)")
    connection.commit()
    return engine, connection


def test_migration_0011_metadata_and_rls_clauses() -> None:
    source = " ".join(_MIGRATION_PATH.read_text(encoding="utf-8").split())

    assert 'revision: str = "0011_phase_g_notifications"' in source
    assert (
        'down_revision: Union[str, Sequence[str], None] = "0010_phase_f_auto_cancel_refunds"'
        in source
    )
    assert "push_subscriptions" in source
    assert "notification_outbox" in source
    assert "notification_deliveries" in source
    assert "uq_push_subscriptions_active_endpoint_hash" in source
    assert "uq_notification_outbox_dedup_key" in source
    assert "ix_notification_deliveries_pending_due" in source
    assert "bitelane_realtime_customer_select" in source
    assert "bitelane_realtime_restaurant_select" in source
    assert "realtime.messages.extension = 'broadcast'" in source
    assert "(to_jsonb(p) ->> 'disabled_at') IS NULL" in source
    assert "c.relrowsecurity" in source
    assert "Cannot enable RLS on realtime.messages" in source
    assert "lacks permission to replace or create Broadcast SELECT RLS policies" in source
    assert "failed role/command validation" in source
    assert "failed semantic validation" in source
    assert "lacks permission to drop Realtime RLS policies" in source
    assert "FOR INSERT" not in source


def test_migration_0011_sqlite_upgrade_and_downgrade_round_trip() -> None:
    engine, connection = _sqlite_prereq_connection()
    try:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            _MIGRATION.upgrade()

        table_names = set(inspect(connection).get_table_names())
        assert {
            "push_subscriptions",
            "notification_outbox",
            "notification_deliveries",
        }.issubset(table_names)

        with Operations.context(context):
            _MIGRATION.downgrade()

        after_table_names = set(inspect(connection).get_table_names())
        assert "push_subscriptions" not in after_table_names
        assert "notification_outbox" not in after_table_names
        assert "notification_deliveries" not in after_table_names
    finally:
        connection.close()
        engine.dispose()
