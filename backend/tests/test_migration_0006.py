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
    / "0006_refund_lifecycle.py"
)
_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "migration_0006_refund_lifecycle",
    _MIGRATION_PATH,
)
assert _MIGRATION_SPEC is not None
assert _MIGRATION_SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_MIGRATION_SPEC)
_MIGRATION_SPEC.loader.exec_module(_MIGRATION)


def _sqlite_migration_connection():
    engine = create_engine("sqlite://")
    connection = engine.connect()
    connection.exec_driver_sql("CREATE TABLE refunds (id TEXT PRIMARY KEY)")
    connection.exec_driver_sql(
        "CREATE INDEX ix_refunds_order_id ON refunds (id)"
    )
    connection.exec_driver_sql("CREATE INDEX ix_refunds_status ON refunds (id)")
    connection.exec_driver_sql(
        "CREATE TABLE commission_ledger ("
        "id TEXT PRIMARY KEY, entry_type TEXT NOT NULL, payment_id TEXT, "
        "refund_id TEXT, "
        "CONSTRAINT fk_commission_ledger_refund_id_refunds "
        "FOREIGN KEY(refund_id) REFERENCES refunds(id), "
        "CONSTRAINT uq_commission_ledger_refund_id UNIQUE(refund_id), "
        "CONSTRAINT ck_commission_ledger_entry_type "
        "CHECK(entry_type IN ('commission', 'commission_reversal')), "
        "CONSTRAINT ck_commission_ledger_refund_linkage "
        "CHECK((entry_type = 'commission' AND refund_id IS NULL) OR "
        "(entry_type = 'commission_reversal' AND refund_id IS NOT NULL "
        "AND payment_id IS NULL)))"
    )
    connection.exec_driver_sql(
        "CREATE TABLE razorpay_webhook_events ("
        "id TEXT PRIMARY KEY, provider_refund_id VARCHAR(128), "
        "provider_refund_amount_paise BIGINT, "
        "provider_refund_currency VARCHAR(3), "
        "provider_refund_status VARCHAR(32), "
        "CONSTRAINT ck_razorpay_webhook_events_refund_amount_nonnegative "
        "CHECK(provider_refund_amount_paise IS NULL "
        "OR provider_refund_amount_paise >= 0), "
        "CONSTRAINT ck_razorpay_webhook_events_refund_currency_length "
        "CHECK(provider_refund_currency IS NULL "
        "OR length(provider_refund_currency) = 3), "
        "CONSTRAINT ck_razorpay_webhook_events_refund_id_length "
        "CHECK(provider_refund_id IS NULL OR "
        "(length(provider_refund_id) > 0 "
        "AND length(provider_refund_id) <= 128)), "
        "CONSTRAINT ck_razorpay_webhook_events_refund_status_length "
        "CHECK(provider_refund_status IS NULL OR "
        "(length(provider_refund_status) > 0 "
        "AND length(provider_refund_status) <= 32)))"
    )
    connection.exec_driver_sql(
        "CREATE INDEX ix_razorpay_webhook_events_provider_refund_id "
        "ON razorpay_webhook_events(provider_refund_id)"
    )
    connection.commit()
    return engine, connection


def _run_sqlite_downgrade(connection) -> None:
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        _MIGRATION.downgrade()


@pytest.mark.parametrize(
    "insert_statement",
    [
        "INSERT INTO refunds (id) VALUES ('refund-1')",
        "INSERT INTO commission_ledger (id, entry_type, refund_id) "
        "VALUES ('ledger-1', 'commission_reversal', 'refund-1')",
        "INSERT INTO razorpay_webhook_events "
        "(id, provider_refund_id) VALUES ('event-1', 'rfnd_test_1')",
    ],
)
def test_downgrade_refuses_refund_data_before_schema_changes(
    insert_statement: str,
) -> None:
    engine, connection = _sqlite_migration_connection()
    try:
        connection.exec_driver_sql(insert_statement)
        connection.commit()
        original_tables = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        with pytest.raises(RuntimeError, match="refund-webhook data would be lost"):
            _run_sqlite_downgrade(connection)

        assert {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        } == original_tables
        assert connection.exec_driver_sql(
            "SELECT count(*) FROM refunds"
        ).scalar_one() == (
            1 if "refunds" in insert_statement else 0
        )
    finally:
        connection.close()
        engine.dispose()


def test_downgrade_removes_empty_refund_schema() -> None:
    engine, connection = _sqlite_migration_connection()
    try:
        _run_sqlite_downgrade(connection)
        remaining_tables = {
            row[0]
            for row in connection.exec_driver_sql(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        assert "refunds" not in remaining_tables
        assert "commission_ledger" in remaining_tables
        assert "razorpay_webhook_events" in remaining_tables
        assert "refund_id" not in {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(commission_ledger)"
            )
        }
        assert "provider_refund_id" not in {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(razorpay_webhook_events)"
            )
        }
    finally:
        connection.close()
        engine.dispose()


def test_postgresql_downgrade_locks_data_tables_before_guard(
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

        def drop_constraint(self, *_args, **_kwargs):
            actions.append("drop_constraint")

        def drop_column(self, *_args, **_kwargs):
            actions.append("drop_column")

    monkeypatch.setattr(
        _MIGRATION,
        "op",
        SimpleNamespace(
            get_bind=lambda: FakeBind(),
            drop_index=lambda *_args, **_kwargs: actions.append("drop_index"),
            batch_alter_table=lambda *_args, **_kwargs: FakeBatch(),
            drop_table=lambda *_args, **_kwargs: actions.append("drop_table"),
        ),
    )

    _MIGRATION.downgrade()

    assert actions[:2] == [
        "LOCK TABLE razorpay_webhook_events, refunds, commission_ledger "
        "IN ACCESS EXCLUSIVE MODE",
        (
            "SELECT 1 FROM refunds UNION ALL SELECT 1 FROM commission_ledger "
            "WHERE refund_id IS NOT NULL OR entry_type = 'commission_reversal' "
            "UNION ALL SELECT 1 FROM razorpay_webhook_events "
            "WHERE provider_refund_id IS NOT NULL "
            "OR provider_refund_amount_paise IS NOT NULL "
            "OR provider_refund_currency IS NOT NULL "
            "OR provider_refund_status IS NOT NULL LIMIT 1"
        ),
    ]
