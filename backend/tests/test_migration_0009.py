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
    / "0009_pickup_verification_security.py"
)
_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "migration_0009_pickup_verification_security",
    _MIGRATION_PATH,
)
assert _MIGRATION_SPEC is not None
assert _MIGRATION_SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_MIGRATION_SPEC)
_MIGRATION_SPEC.loader.exec_module(_MIGRATION)


def _sqlite_pickup_connection():
    engine = create_engine("sqlite://")
    connection = engine.connect()
    connection.exec_driver_sql("CREATE TABLE profiles (id TEXT PRIMARY KEY)")
    connection.exec_driver_sql(
        """
        CREATE TABLE orders (
            id TEXT PRIMARY KEY,
            restaurant_id TEXT NOT NULL,
            payment_status VARCHAR(16) NOT NULL,
            created_at DATETIME NOT NULL
        )
        """
    )
    connection.exec_driver_sql(
        """
        CREATE TABLE payments (
            id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL,
            status VARCHAR(16) NOT NULL
        )
        """
    )
    connection.exec_driver_sql(
        """
        CREATE TABLE pickup_verifications (
            id TEXT PRIMARY KEY,
            order_id TEXT NOT NULL UNIQUE,
            code_hash VARCHAR(255) NOT NULL,
            expires_at DATETIME NOT NULL,
            redeemed_at DATETIME NULL,
            created_at DATETIME NOT NULL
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


def test_migration_0009_metadata_and_constraints() -> None:
    source = " ".join(_MIGRATION_PATH.read_text(encoding="utf-8").split())

    assert 'revision: str = "0009_pickup_verification_security"' in source
    assert (
        'down_revision: Union[str, Sequence[str], None] = "0008_order_location"'
        in source
    )
    assert "ck_pickup_verifications_code_hash_nonblank" in source
    assert "ck_pickup_verifications_ciphertext_nonblank" in source
    assert "ck_pickup_verifications_failed_attempts_nonnegative" in source
    assert "ck_pickup_verifications_reissue_count_nonnegative" in source
    assert "fk_pickup_verifications_verified_by_profiles" in source
    assert "fk_pickup_verifications_reissued_by_profiles" in source
    assert "pickup_verification_events" in source
    assert "ix_pickup_verification_events_order_created_at" in source
    assert "ix_orders_restaurant_payment_created_at" in source
    assert "ix_payments_order_id_status" in source


def test_upgrade_and_empty_downgrade_on_sqlite() -> None:
    engine, connection = _sqlite_pickup_connection()
    try:
        _run_sqlite_upgrade(connection)
        columns = {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(pickup_verifications)"
            )
        }
        assert {
            "code_ciphertext",
            "failed_attempts",
            "last_failed_at",
            "locked_until",
            "disabled_at",
            "reissue_count",
            "reissued_at",
            "reissued_by",
            "verified_by",
        }.issubset(columns)
        events_table = connection.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='pickup_verification_events'"
        ).first()
        assert events_table is not None

        _run_sqlite_downgrade(connection)
        columns_after = {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(pickup_verifications)"
            )
        }
        assert "code_ciphertext" not in columns_after
        assert "failed_attempts" not in columns_after
        assert "last_failed_at" not in columns_after
        assert "locked_until" not in columns_after
        assert "disabled_at" not in columns_after
        assert "reissue_count" not in columns_after
        assert "reissued_at" not in columns_after
        assert "reissued_by" not in columns_after
        assert "verified_by" not in columns_after
        events_table_after = connection.exec_driver_sql(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='pickup_verification_events'"
        ).first()
        assert events_table_after is None
    finally:
        connection.close()
        engine.dispose()


def test_upgrade_refuses_preexisting_rows_without_encrypted_codes() -> None:
    engine, connection = _sqlite_pickup_connection()
    try:
        connection.exec_driver_sql(
            "INSERT INTO pickup_verifications "
            "(id, order_id, code_hash, expires_at, redeemed_at, created_at) "
            "VALUES ('pv-1', 'order-1', 'legacy-hash', '2026-12-06T00:00:00Z', NULL, '2026-12-05T00:00:00Z')"
        )
        connection.commit()

        with pytest.raises(RuntimeError, match="require encrypted codes"):
            _run_sqlite_upgrade(connection)
    finally:
        connection.close()
        engine.dispose()


def test_downgrade_refuses_pickup_security_data_loss() -> None:
    engine, connection = _sqlite_pickup_connection()
    try:
        _run_sqlite_upgrade(connection)
        connection.exec_driver_sql(
            "INSERT INTO pickup_verifications "
            "(id, order_id, code_hash, code_ciphertext, failed_attempts, expires_at, redeemed_at, created_at) "
            "VALUES ('pv-1', 'order-1', 'hash', 'cipher', 0, '2026-12-06T00:00:00Z', NULL, '2026-12-05T00:00:00Z')"
        )
        connection.commit()

        with pytest.raises(RuntimeError, match="pickup verification security data"):
            _run_sqlite_downgrade(connection)

        columns = {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA table_info(pickup_verifications)"
            )
        }
        assert {"code_ciphertext", "failed_attempts", "verified_by"}.issubset(columns)
    finally:
        connection.close()
        engine.dispose()


def test_postgresql_downgrade_locks_pickup_verifications_before_data_guard(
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
            drop_index=lambda name, table_name=None: actions.append(
                f"drop_index:{table_name}:{name}"
            ),
            drop_table=lambda name: actions.append(f"drop_table:{name}"),
            batch_alter_table=lambda table: actions.append(f"batch:{table}")
            or FakeBatch(),
        ),
    )

    _MIGRATION.downgrade()

    assert actions[:7] == [
        "LOCK TABLE pickup_verification_events, pickup_verifications IN ACCESS EXCLUSIVE MODE",
        "SELECT 1 FROM pickup_verification_events LIMIT 1",
        (
            "SELECT 1 FROM pickup_verifications "
            "WHERE failed_attempts > 0 "
            "OR last_failed_at IS NOT NULL "
            "OR locked_until IS NOT NULL "
            "OR disabled_at IS NOT NULL "
            "OR reissue_count > 0 "
            "OR reissued_at IS NOT NULL "
            "OR reissued_by IS NOT NULL "
            "OR verified_by IS NOT NULL "
            "OR length(code_ciphertext) > 0 "
            "LIMIT 1"
        ),
        "drop_index:pickup_verification_events:ix_pickup_verification_events_order_created_at",
        "drop_table:pickup_verification_events",
        "drop_index:payments:ix_payments_order_id_status",
        "drop_index:orders:ix_orders_restaurant_payment_created_at",
    ]
    assert actions[7:] == [
        "batch:pickup_verifications",
        "drop_constraint:ck_pickup_verifications_reissue_count_nonnegative",
        "drop_constraint:ck_pickup_verifications_failed_attempts_nonnegative",
        "drop_constraint:ck_pickup_verifications_ciphertext_nonblank",
        "drop_constraint:ck_pickup_verifications_code_hash_nonblank",
        "drop_constraint:fk_pickup_verifications_verified_by_profiles",
        "drop_constraint:fk_pickup_verifications_reissued_by_profiles",
        "drop_column:verified_by",
        "drop_column:reissued_by",
        "drop_column:reissued_at",
        "drop_column:reissue_count",
        "drop_column:disabled_at",
        "drop_column:locked_until",
        "drop_column:last_failed_at",
        "drop_column:failed_attempts",
        "drop_column:code_ciphertext",
    ]
