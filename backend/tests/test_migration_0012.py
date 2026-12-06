import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0012_google_oauth_profiles.py"
)
_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "migration_0012_google_oauth_profiles",
    _MIGRATION_PATH,
)
assert _MIGRATION_SPEC is not None
assert _MIGRATION_SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_MIGRATION_SPEC)
_MIGRATION_SPEC.loader.exec_module(_MIGRATION)


def _sqlite_prereq_connection():
    engine = create_engine("sqlite://")
    connection = engine.connect()
    connection.exec_driver_sql(
        """
        CREATE TABLE profiles (
            id TEXT PRIMARY KEY,
            full_name TEXT,
            email TEXT,
            phone TEXT,
            verified_phone TEXT,
            phone_verified_at TEXT,
            role TEXT NOT NULL DEFAULT 'customer'
        )
        """
    )
    connection.commit()
    return engine, connection


def test_migration_0012_metadata_and_clauses() -> None:
    source = " ".join(_MIGRATION_PATH.read_text(encoding="utf-8").split())

    assert 'revision: str = "0012_google_oauth_profiles"' in source
    assert 'down_revision: Union[str, Sequence[str], None] = "0011_phase_g_notifications"' in source
    assert "default_location_type" in source
    assert "default_location" in source
    assert "profile_completed_at" in source
    assert "disabled_at" in source
    assert "ck_profiles_default_location_type" in source
    assert "ck_profiles_default_location_nonblank" in source
    assert "ck_profiles_location_fields_paired" in source
    assert "raw_user_meta_data ->> 'name'" in source


def test_migration_0012_sqlite_upgrade_and_downgrade_round_trip() -> None:
    engine, connection = _sqlite_prereq_connection()
    try:
        connection.exec_driver_sql(
            "INSERT INTO profiles (id, full_name, phone, role) VALUES ('u-1', 'Existing User', '+919876543210', 'customer')"
        )
        connection.commit()

        context = MigrationContext.configure(connection)
        with Operations.context(context):
            _MIGRATION.upgrade()
        connection.commit()

        columns = {col["name"] for col in inspect(connection).get_columns("profiles")}
        assert {
            "default_location_type",
            "default_location",
            "profile_completed_at",
            "disabled_at",
        }.issubset(columns)

        row = connection.exec_driver_sql(
            "SELECT full_name, phone, role, default_location_type, profile_completed_at, disabled_at "
            "FROM profiles WHERE id = 'u-1'"
        ).one()
        assert row == ("Existing User", "+919876543210", "customer", None, None, None)

        context = MigrationContext.configure(connection)
        with Operations.context(context):
            _MIGRATION.downgrade()
        connection.commit()

        after_columns = {col["name"] for col in inspect(connection).get_columns("profiles")}
        assert "default_location_type" not in after_columns
        assert "profile_completed_at" not in after_columns
        assert "disabled_at" not in after_columns
    finally:
        connection.close()
        engine.dispose()
