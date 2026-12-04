import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine


_MIGRATION_PATH = (
    Path(__file__).parents[1]
    / "alembic"
    / "versions"
    / "0007_verified_phone_auth.py"
)
_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "migration_0007_verified_phone_auth",
    _MIGRATION_PATH,
)
assert _MIGRATION_SPEC is not None
assert _MIGRATION_SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_MIGRATION_SPEC)
_MIGRATION_SPEC.loader.exec_module(_MIGRATION)


def _migration_source() -> str:
    return _MIGRATION_PATH.read_text(encoding="utf-8")


def _sqlite_downgrade_connection(
    email: str | None,
    verified_phone: str | None,
    phone_verified_at: str | None,
):
    engine = create_engine("sqlite://")
    connection = engine.connect()
    connection.exec_driver_sql("ATTACH DATABASE ':memory:' AS public")
    connection.exec_driver_sql(
        "CREATE TABLE public.profiles ("
        "id TEXT PRIMARY KEY, email TEXT, phone TEXT, verified_phone TEXT, "
        "phone_verified_at TEXT)"
    )
    connection.exec_driver_sql(
        "INSERT INTO public.profiles "
        "(id, email, phone, verified_phone, phone_verified_at) "
        "VALUES ('profile-1', ?, 'legacy value', ?, ?)",
        (email, verified_phone, phone_verified_at),
    )
    connection.commit()
    return engine, connection


def _run_sqlite_downgrade(connection) -> None:
    context = MigrationContext.configure(connection)
    with Operations.context(context):
        _MIGRATION.downgrade()


def test_phone_migration_defines_normalized_database_uniqueness_and_auth_sync() -> None:
    migration_source = " ".join(_migration_source().split())

    assert 'down_revision: Union[str, Sequence[str], None] = "0006_refund_lifecycle"' in migration_source
    assert 'sa.Column("email", sa.String(length=320), nullable=True)' in migration_source
    assert 'sa.Column("verified_phone", sa.String(length=32), nullable=True)' in migration_source
    assert 'sa.Column("phone_verified_at", sa.DateTime(timezone=True), nullable=True)' in migration_source
    assert "CREATE UNIQUE INDEX uq_profiles_verified_phone_key" in migration_source
    assert "public.phone_number_key(verified_phone)" in migration_source
    assert "WHERE verified_phone IS NOT NULL" in migration_source
    assert "pg_advisory_xact_lock" in migration_source
    assert "public.phone_number_key(existing_profile.verified_phone)" in migration_source
    assert "public.phone_number_key(existing_profile.phone)" in migration_source
    assert "existing_profile.id <> NEW.id" in migration_source
    assert "NEW.phone IS NOT DISTINCT FROM OLD.phone" in migration_source
    assert "NEW.phone_confirmed_at IS DISTINCT FROM OLD.phone_confirmed_at" in migration_source
    assert "WHEN unique_violation THEN" in migration_source
    assert "violated_constraint = CONSTRAINT_NAME" in migration_source
    assert "Verified Auth phone number cannot be normalized" in migration_source
    assert "ADD CONSTRAINT ck_profiles_verified_phone_normalized" in migration_source
    assert (
        "Cannot backfill verified phones: a confirmed Auth phone is already associated "
        "with another profile"
    ) in migration_source
    assert (
        "Cannot backfill verified phones: duplicate normalized confirmed Auth phone "
        "numbers"
    ) in migration_source
    assert "GROUP BY normalized.phone_key" in migration_source
    assert "HAVING count(DISTINCT auth_user.id) > 1" in migration_source
    assert "NEW.phone_confirmed_at IS NOT NULL" in migration_source
    assert "AFTER UPDATE OF phone, phone_confirmed_at ON auth.users" in migration_source
    assert "AFTER UPDATE OF email ON auth.users" in migration_source
    assert "CREATE OR REPLACE FUNCTION public.handle_auth_user_email_updated()" in migration_source
    assert "raw_user_meta_data ->> 'phone_verified'" not in migration_source
    assert "ON CONFLICT (id) DO NOTHING" in migration_source


@pytest.mark.parametrize(
    ("email", "verified_phone", "phone_verified_at"),
    [
        ("metadata@example.test", None, None),
        ("", None, None),
        (None, "+919876543210", None),
        (None, None, "2026-12-01T10:00:00+00:00"),
    ],
)
def test_downgrade_refuses_profile_auth_data_before_schema_changes(
    email: str | None,
    verified_phone: str | None,
    phone_verified_at: str | None,
) -> None:
    engine, connection = _sqlite_downgrade_connection(
        email,
        verified_phone,
        phone_verified_at,
    )
    try:
        with pytest.raises(
            RuntimeError,
            match="profile email or verified-phone data would be lost",
        ):
            _run_sqlite_downgrade(connection)

        assert {
            row[1]
            for row in connection.exec_driver_sql(
                "PRAGMA public.table_info(profiles)"
            )
        } == {"id", "email", "phone", "verified_phone", "phone_verified_at"}
        assert connection.exec_driver_sql(
            "SELECT email, phone, verified_phone, phone_verified_at "
            "FROM public.profiles "
            "WHERE id = 'profile-1'"
        ).one() == (email, "legacy value", verified_phone, phone_verified_at)
    finally:
        connection.close()
        engine.dispose()


def test_postgresql_downgrade_locks_auth_and_profile_tables_before_guard(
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

    monkeypatch.setattr(
        _MIGRATION,
        "op",
        SimpleNamespace(
            get_bind=lambda: FakeBind(),
            execute=lambda statement: actions.append(
                f"execute:{str(statement).strip().splitlines()[0]}"
            ),
            drop_index=lambda *args, **kwargs: actions.append("drop_index"),
            drop_constraint=lambda *args, **kwargs: actions.append("drop_constraint"),
            drop_column=lambda *args, **kwargs: actions.append("drop_column"),
        ),
    )

    _MIGRATION.downgrade()

    assert actions[:2] == [
        "LOCK TABLE auth.users, public.profiles IN ACCESS EXCLUSIVE MODE",
        (
            "SELECT 1 FROM public.profiles WHERE email IS NOT NULL "
            "OR verified_phone IS NOT NULL OR phone_verified_at IS NOT NULL "
            "LIMIT 1"
        ),
    ]
    assert actions[2:] == [
        "execute:DROP TRIGGER IF EXISTS on_auth_user_email_updated ON auth.users;",
        "execute:DROP FUNCTION IF EXISTS public.handle_auth_user_email_updated();",
        "execute:DROP TRIGGER IF EXISTS on_auth_user_phone_updated ON auth.users;",
        "execute:CREATE OR REPLACE FUNCTION public.handle_new_user()",
        "drop_index",
        "drop_constraint",
        "execute:DROP FUNCTION IF EXISTS public.phone_number_key(text);",
        "drop_column",
        "drop_column",
        "drop_column",
    ]


def test_postgresql_downgrade_with_data_stops_before_cleanup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actions: list[str] = []

    class FakeResult:
        def first(self):
            return ("profile-1",)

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
            execute=lambda statement: actions.append(
                f"execute:{str(statement).strip().splitlines()[0]}"
            ),
            drop_index=lambda *args, **kwargs: actions.append("drop_index"),
            drop_constraint=lambda *args, **kwargs: actions.append("drop_constraint"),
            drop_column=lambda *args, **kwargs: actions.append("drop_column"),
        ),
    )

    with pytest.raises(
        RuntimeError,
        match="profile email or verified-phone data would be lost",
    ):
        _MIGRATION.downgrade()

    assert actions == [
        "LOCK TABLE auth.users, public.profiles IN ACCESS EXCLUSIVE MODE",
        (
            "SELECT 1 FROM public.profiles WHERE email IS NOT NULL "
            "OR verified_phone IS NOT NULL OR phone_verified_at IS NOT NULL "
            "LIMIT 1"
        ),
    ]
