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
    / "0008_order_location.py"
)
_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "migration_0008_order_location",
    _MIGRATION_PATH,
)
assert _MIGRATION_SPEC is not None
assert _MIGRATION_SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_MIGRATION_SPEC)
_MIGRATION_SPEC.loader.exec_module(_MIGRATION)


def _sqlite_orders_connection():
    engine = create_engine("sqlite://")
    connection = engine.connect()
    connection.exec_driver_sql(
        "CREATE TABLE orders (id TEXT PRIMARY KEY, order_number TEXT NOT NULL)"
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


def test_migration_0008_metadata_and_constraints() -> None:
    source = " ".join(_MIGRATION_PATH.read_text(encoding="utf-8").split())

    assert 'revision: str = "0008_order_location"' in source
    assert 'down_revision: Union[str, Sequence[str], None] = "0007_verified_phone_auth"' in source
    assert "ck_orders_order_location_type" in source
    assert "ck_orders_customer_location_nonblank" in source
    assert "ck_orders_location_fields_paired" in source


def test_upgrade_and_empty_downgrade_on_sqlite() -> None:
    engine, connection = _sqlite_orders_connection()
    try:
        connection.exec_driver_sql(
            "INSERT INTO orders (id, order_number) VALUES ('legacy-1', 'BL-LEGACY')"
        )
        connection.commit()

        _run_sqlite_upgrade(connection)
        columns = {
            row[1]
            for row in connection.exec_driver_sql("PRAGMA table_info(orders)")
        }
        assert {"order_location_type", "customer_location"}.issubset(columns)
        assert connection.exec_driver_sql(
            "SELECT order_location_type, customer_location FROM orders WHERE id = 'legacy-1'"
        ).one() == (None, None)

        _run_sqlite_downgrade(connection)
        columns_after = {
            row[1]
            for row in connection.exec_driver_sql("PRAGMA table_info(orders)")
        }
        assert "order_location_type" not in columns_after
        assert "customer_location" not in columns_after
    finally:
        connection.close()
        engine.dispose()


@pytest.mark.parametrize(
    ("location_type", "customer_location"),
    [
        ("'campus'", "'Hostel 4 Gate'"),
        ("NULL", "'Outside landmark'"),
        ("'outside'", "NULL"),
    ],
)
def test_downgrade_refuses_order_location_data_loss(
    location_type: str,
    customer_location: str,
) -> None:
    engine, connection = _sqlite_orders_connection()
    try:
        connection.exec_driver_sql(
            "ALTER TABLE orders ADD COLUMN order_location_type VARCHAR(16)"
        )
        connection.exec_driver_sql(
            "ALTER TABLE orders ADD COLUMN customer_location VARCHAR(500)"
        )
        connection.exec_driver_sql(
            f"INSERT INTO orders (id, order_number, order_location_type, customer_location) "
            f"VALUES ('order-1', 'BL-1', {location_type}, {customer_location})"
        )
        connection.commit()

        with pytest.raises(RuntimeError, match="order location data would be lost"):
            _run_sqlite_downgrade(connection)

        columns = {
            row[1]
            for row in connection.exec_driver_sql("PRAGMA table_info(orders)")
        }
        assert {"order_location_type", "customer_location"}.issubset(columns)
    finally:
        connection.close()
        engine.dispose()


def test_postgresql_downgrade_locks_orders_table_before_data_guard(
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

        def drop_constraint(self, name, *_args, **_kwargs):
            actions.append(f"drop_constraint:{name}")

        def drop_column(self, name, *_args, **_kwargs):
            actions.append(f"drop_column:{name}")

    monkeypatch.setattr(
        _MIGRATION,
        "op",
        SimpleNamespace(
            get_bind=lambda: FakeBind(),
            batch_alter_table=lambda table: actions.append(f"batch:{table}") or FakeBatch(),
        ),
    )

    _MIGRATION.downgrade()

    assert actions[:2] == [
        "LOCK TABLE orders IN ACCESS EXCLUSIVE MODE",
        (
            "SELECT 1 FROM orders "
            "WHERE order_location_type IS NOT NULL "
            "OR customer_location IS NOT NULL LIMIT 1"
        ),
    ]
    assert actions[2:] == [
        "batch:orders",
        "drop_constraint:ck_orders_location_fields_paired",
        "drop_constraint:ck_orders_customer_location_nonblank",
        "drop_constraint:ck_orders_order_location_type",
        "drop_column:customer_location",
        "drop_column:order_location_type",
    ]
