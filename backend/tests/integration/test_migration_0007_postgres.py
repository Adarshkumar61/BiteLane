"""PostgreSQL trigger/index tests isolated to a loopback bitelane_test schema.

Set BITELANE_TEST_DATABASE_URL only for a dedicated local PostgreSQL database
named bitelane_test. Each test creates and drops its own schema. Migration SQL
is run with only its public/auth qualifiers mapped into that schema.
"""

import importlib.util
import json
import os
import re
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import URL, make_url
from sqlalchemy.exc import ArgumentError, IntegrityError, SQLAlchemyError


_DATABASE_NAME = "bitelane_test"
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_MIGRATION_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "0007_verified_phone_auth.py"
)
_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "migration_0007_verified_phone_auth_postgres_test",
    _MIGRATION_PATH,
)
assert _MIGRATION_SPEC is not None
assert _MIGRATION_SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_MIGRATION_SPEC)
_MIGRATION_SPEC.loader.exec_module(_MIGRATION)


def _validated_database_url(raw_url: str) -> URL:
    try:
        database_url = make_url(raw_url)
    except (ArgumentError, ValueError):
        raise ValueError(
            "BITELANE_TEST_DATABASE_URL must be a valid PostgreSQL URL; value redacted."
        )

    if database_url.drivername not in {"postgresql", "postgresql+psycopg"}:
        raise ValueError(
            "BITELANE_TEST_DATABASE_URL must use PostgreSQL with the psycopg driver."
        )
    if (database_url.host or "").lower().rstrip(".") not in _LOOPBACK_HOSTS:
        raise ValueError(
            "Refusing migration integration tests: host must be loopback."
        )
    if database_url.port not in {None, 5432}:
        raise ValueError(
            "Refusing migration integration tests: only port 5432 is permitted."
        )
    if database_url.database != _DATABASE_NAME:
        raise ValueError(
            "Refusing migration integration tests: database must be bitelane_test."
        )
    unsafe_options = {
        "database",
        "dbname",
        "host",
        "hostaddr",
        "options",
        "port",
        "service",
        "servicefile",
    }
    if unsafe_options.intersection(key.lower() for key in database_url.query):
        raise ValueError(
            "Refusing migration integration tests: URL routing overrides are not allowed."
        )
    return database_url.set(drivername="postgresql+psycopg")


@pytest.mark.parametrize(
    ("raw_url", "expected_host"),
    [
        ("postgresql://127.0.0.1:5432/bitelane_test", "127.0.0.1"),
        ("postgresql://localhost/bitelane_test", "localhost"),
        ("postgresql+psycopg://[::1]:5432/bitelane_test", "::1"),
    ],
)
def test_validated_database_url_accepts_permitted_loopback_urls(
    raw_url: str,
    expected_host: str,
) -> None:
    database_url = _validated_database_url(raw_url)

    assert database_url.drivername == "postgresql+psycopg"
    assert database_url.host == expected_host
    assert database_url.database == _DATABASE_NAME


def test_validated_database_url_rejects_non_loopback_host() -> None:
    with pytest.raises(ValueError, match="host must be loopback"):
        _validated_database_url("postgresql://db.example.test:5432/bitelane_test")


def test_validated_database_url_rejects_incorrect_port() -> None:
    with pytest.raises(ValueError, match="only port 5432"):
        _validated_database_url("postgresql://127.0.0.1:5433/bitelane_test")


def test_validated_database_url_rejects_incorrect_database_name() -> None:
    with pytest.raises(ValueError, match="database must be bitelane_test"):
        _validated_database_url("postgresql://127.0.0.1:5432/other_database")


@pytest.mark.parametrize(
    "query_parameter",
    [
        "database=other_database",
        "dbname=other_database",
        "host=db.example.test",
        "hostaddr=203.0.113.10",
        "options=-c%20search_path%3Dpublic",
        "port=5433",
        "service=remote",
        "servicefile=/tmp/pg_service.conf",
    ],
)
def test_validated_database_url_rejects_routing_override_query_parameters(
    query_parameter: str,
) -> None:
    with pytest.raises(ValueError, match="routing overrides are not allowed"):
        _validated_database_url(
            f"postgresql://127.0.0.1:5432/bitelane_test?{query_parameter}"
        )


@pytest.mark.parametrize(
    "raw_url",
    [
        "mysql://127.0.0.1:5432/bitelane_test",
        "postgresql+asyncpg://127.0.0.1:5432/bitelane_test",
    ],
)
def test_validated_database_url_rejects_non_psycopg_drivers(raw_url: str) -> None:
    with pytest.raises(ValueError, match="PostgreSQL with the psycopg driver"):
        _validated_database_url(raw_url)


@pytest.mark.parametrize("raw_url", ["postgresql://[::1", "://not-a-url"])
def test_validated_database_url_rejects_malformed_urls(raw_url: str) -> None:
    with pytest.raises(ValueError):
        _validated_database_url(raw_url)


class _SchemaOperations:
    def __init__(
        self,
        connection,
        schema: str,
        after_column_added: Callable[[str], None] | None = None,
    ) -> None:
        self.connection = connection
        self.schema = schema
        self.after_column_added = after_column_added

    def add_column(self, table_name, column) -> None:
        if table_name != "profiles":
            raise AssertionError("Unexpected table in migration test adapter.")
        type_sql = column.type.compile(dialect=self.connection.dialect)
        nullable_sql = "" if column.nullable else " NOT NULL"
        self.connection.exec_driver_sql(
            f'ALTER TABLE "{self.schema}".profiles '
            f'ADD COLUMN "{column.name}" {type_sql}{nullable_sql}'
        )
        if self.after_column_added is not None:
            self.after_column_added(column.name)

    def execute(self, statement) -> None:
        scoped_sql = (
            str(statement)
            .replace("public.", f'"{self.schema}".')
            .replace("auth.users", f'"{self.schema}".auth_users')
        )
        for sql_statement in _split_statements(scoped_sql):
            self.connection.exec_driver_sql(sql_statement)

    def get_bind(self):
        return _SchemaBind(self.connection, self.schema)

    def drop_index(self, name, table_name=None, schema=None) -> None:
        self.connection.exec_driver_sql(
            f'DROP INDEX "{self.schema}"."{name}"'
        )

    def drop_constraint(self, name, table_name, schema=None, type_=None) -> None:
        self.connection.exec_driver_sql(
            f'ALTER TABLE "{self.schema}"."{table_name}" '
            f'DROP CONSTRAINT "{name}"'
        )

    def drop_column(self, table_name, column_name, schema=None) -> None:
        self.connection.exec_driver_sql(
            f'ALTER TABLE "{self.schema}"."{table_name}" '
            f'DROP COLUMN "{column_name}"'
        )


class _SchemaBind:
    def __init__(self, connection, schema: str) -> None:
        self.connection = connection
        self.schema = schema
        self.dialect = connection.dialect

    def execute(self, statement):
        scoped_sql = (
            str(statement)
            .replace("public.", f'"{self.schema}".')
            .replace("auth.users", f'"{self.schema}".auth_users')
        )
        return self.connection.execute(text(scoped_sql))


def _split_statements(script: str) -> list[str]:
    statements: list[str] = []
    dollar_quote: str | None = None
    start = 0
    position = 0
    while position < len(script):
        if dollar_quote is not None and script.startswith(dollar_quote, position):
            position += len(dollar_quote)
            dollar_quote = None
            continue
        if dollar_quote is None and script[position] == "$":
            match = re.match(r"\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$", script[position:])
            if match:
                dollar_quote = match.group()
                position += len(dollar_quote)
                continue
        if script[position] == ";" and dollar_quote is None:
            statement = script[start:position].strip()
            if statement:
                statements.append(statement)
            start = position + 1
        position += 1
    remainder = script[start:].strip()
    if remainder:
        statements.append(remainder)
    return statements


def _migration_operations(
    connection,
    schema: str,
    after_column_added: Callable[[str], None] | None = None,
) -> _SchemaOperations:
    return _SchemaOperations(connection, schema, after_column_added)


def _apply_migration(
    connection,
    schema: str,
    monkeypatch: pytest.MonkeyPatch,
    after_column_added: Callable[[str], None] | None = None,
) -> None:
    monkeypatch.setattr(
        _MIGRATION,
        "op",
        _migration_operations(connection, schema, after_column_added),
    )
    _MIGRATION.upgrade()


def _insert_auth_user(
    connection,
    schema: str,
    user_id: UUID,
    *,
    phone: str | None = None,
    phone_confirmed_at=None,
    email: str | None = None,
    metadata: dict[str, object] | None = None,
) -> None:
    connection.execute(
        text(
            f'INSERT INTO "{schema}".auth_users '
            "(id, phone, phone_confirmed_at, email, raw_user_meta_data) "
            "VALUES (:id, :phone, :confirmed_at, :email, CAST(:metadata AS jsonb))"
        ),
        {
            "id": user_id,
            "phone": phone,
            "confirmed_at": phone_confirmed_at,
            "email": email,
            "metadata": json.dumps(metadata or {}),
        },
    )


def _new_unverified_user(connection, schema: str) -> UUID:
    user_id = uuid4()
    _insert_auth_user(connection, schema, user_id)
    return user_id


def _insert_profile(connection, schema: str, user_id: UUID, phone: str | None = None):
    connection.execute(
        text(
            f'INSERT INTO "{schema}".profiles (id, phone) '
            "VALUES (:id, :phone)"
        ),
        {"id": user_id, "phone": phone},
    )


def _read_profile(connection, schema: str, user_id: UUID):
    return connection.execute(
        text(
            f'SELECT id, full_name, email, phone, verified_phone, phone_verified_at '
            f'FROM "{schema}".profiles WHERE id = :id'
        ),
        {"id": user_id},
    ).one()


@pytest.fixture
def postgres_migration_schema() -> Iterator[tuple[Engine, str]]:
    raw_url = os.environ.get("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip(
            "BITELANE_TEST_DATABASE_URL is unset; PostgreSQL migration tests skipped."
        )
    try:
        database_url = _validated_database_url(raw_url)
    except ValueError as error:
        pytest.fail(str(error), pytrace=False)

    try:
        engine = create_engine(
            database_url,
            pool_pre_ping=True,
            pool_size=4,
            max_overflow=4,
        )
    except (ArgumentError, ImportError):
        pytest.skip(
            "Local PostgreSQL migration test environment is unavailable; details redacted."
        )

    schema = f"bl_mig_0007_{uuid4().hex}"
    schema_created = False
    try:
        try:
            with engine.connect() as connection:
                connected_database = connection.execute(
                    text("SELECT current_database()")
                ).scalar_one()
        except SQLAlchemyError:
            pytest.skip(
                "Could not connect to the isolated local PostgreSQL test database; "
                "details redacted."
            )
        if connected_database != _DATABASE_NAME:
            pytest.fail(
                "Refusing migration integration tests: connected database is not "
                "bitelane_test.",
                pytrace=False,
            )
        with engine.begin() as connection:
            connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            schema_created = True
            connection.exec_driver_sql(
                f"""
                CREATE TABLE "{schema}".auth_users (
                    id uuid PRIMARY KEY,
                    phone text,
                    phone_confirmed_at timestamptz,
                    email text,
                    raw_user_meta_data jsonb NOT NULL DEFAULT '{{}}'::jsonb
                )
                """
            )
            connection.exec_driver_sql(
                f"""
                CREATE TABLE "{schema}".profiles (
                    id uuid PRIMARY KEY
                        REFERENCES "{schema}".auth_users(id) ON DELETE CASCADE,
                    full_name varchar(200),
                    phone varchar(32),
                    role varchar(16) NOT NULL DEFAULT 'customer',
                    created_at timestamptz NOT NULL DEFAULT now(),
                    updated_at timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            connection.exec_driver_sql(
                f"""
                CREATE FUNCTION "{schema}".handle_new_user()
                RETURNS trigger LANGUAGE plpgsql
                AS $function$ BEGIN RETURN NEW; END; $function$
                """
            )
            connection.exec_driver_sql(
                f"""
                CREATE TRIGGER on_auth_user_created
                AFTER INSERT ON "{schema}".auth_users
                FOR EACH ROW EXECUTE FUNCTION "{schema}".handle_new_user()
                """
            )

        yield engine, schema
    finally:
        try:
            if schema_created:
                try:
                    with engine.begin() as connection:
                        connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
                except SQLAlchemyError:
                    pytest.fail(
                        "Could not remove the isolated PostgreSQL migration test schema; "
                        "manual cleanup may be required.",
                        pytrace=False,
                    )
        finally:
            engine.dispose()


def test_existing_profile_and_legacy_phone_survive_migration(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    user_id = uuid4()
    confirmed_at = "2026-12-01T10:00:00+00:00"
    with engine.begin() as connection:
        _insert_auth_user(
            connection,
            schema,
            user_id,
            phone="+919876543210",
            phone_confirmed_at=confirmed_at,
            email="legacy-auth@example.test",
        )
        connection.execute(
            text(
                f'INSERT INTO "{schema}".profiles (id, full_name, phone, role) '
                "VALUES (:id, 'Existing customer', 'legacy phone text', 'customer')"
            ),
            {"id": user_id},
        )
        _apply_migration(connection, schema, monkeypatch)

        profile = _read_profile(connection, schema, user_id)
        assert profile.id == user_id
        assert profile.full_name == "Existing customer"
        assert profile.email == "legacy-auth@example.test"
        assert profile.phone == "legacy phone text"
        assert profile.verified_phone == "+919876543210"
        assert profile.phone_verified_at is not None


def test_migration_rejects_confirmed_phone_matching_another_legacy_phone(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    claimant_id, legacy_id = uuid4(), uuid4()

    with pytest.raises(IntegrityError, match="already associated with another profile"):
        with engine.begin() as connection:
            _insert_auth_user(
                connection,
                schema,
                claimant_id,
                phone="+91 98765-43210",
                phone_confirmed_at="2026-12-01T10:00:00+00:00",
            )
            _insert_auth_user(connection, schema, legacy_id)
            _insert_profile(connection, schema, claimant_id)
            _insert_profile(connection, schema, legacy_id, "09876543210")
            _apply_migration(connection, schema, monkeypatch)


def test_migration_rejects_duplicate_normalized_confirmed_auth_phones(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema

    with pytest.raises(
        IntegrityError,
        match="duplicate normalized confirmed Auth phone numbers",
    ):
        with engine.begin() as connection:
            _insert_auth_user(
                connection,
                schema,
                uuid4(),
                phone="+919876543210",
                phone_confirmed_at="2026-12-01T10:00:00+00:00",
            )
            _insert_auth_user(
                connection,
                schema,
                uuid4(),
                phone="+91 98765-43210",
                phone_confirmed_at="2026-12-01T10:00:00+00:00",
            )
            _apply_migration(connection, schema, monkeypatch)


def test_migration_allows_confirmed_phone_matching_own_legacy_phone(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    user_id = uuid4()

    with engine.begin() as connection:
        _insert_auth_user(
            connection,
            schema,
            user_id,
            phone="+919876543210",
            phone_confirmed_at="2026-12-01T10:00:00+00:00",
        )
        _insert_profile(connection, schema, user_id, "09876543210")
        _apply_migration(connection, schema, monkeypatch)

        profile = _read_profile(connection, schema, user_id)
        assert profile.phone == "09876543210"
        assert profile.verified_phone == "+919876543210"
        assert profile.phone_verified_at is not None


def test_migration_rejects_confirmed_phone_matching_another_verified_phone(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    claimant_id, verified_id = uuid4(), uuid4()

    with pytest.raises(IntegrityError, match="already associated with another profile"):
        with engine.begin() as connection:
            _insert_auth_user(
                connection,
                schema,
                claimant_id,
                phone="+919876543210",
                phone_confirmed_at="2026-12-01T10:00:00+00:00",
            )
            _insert_auth_user(connection, schema, verified_id)
            _insert_profile(connection, schema, claimant_id)
            _insert_profile(connection, schema, verified_id)

            def seed_existing_verified_phone(column_name: str) -> None:
                if column_name == "phone_verified_at":
                    connection.execute(
                        text(
                            f'UPDATE "{schema}".profiles '
                            "SET verified_phone = '+919876543210' WHERE id = :id"
                        ),
                        {"id": verified_id},
                    )

            _apply_migration(
                connection,
                schema,
                monkeypatch,
                after_column_added=seed_existing_verified_phone,
            )


def test_legacy_phone_collision_is_rejected_but_own_phone_can_be_verified(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        legacy_id = _new_unverified_user(connection, schema)
        own_legacy_id = _new_unverified_user(connection, schema)
        claimant_id = _new_unverified_user(connection, schema)
        connection.execute(
            text(
                f'UPDATE "{schema}".profiles SET phone = :phone WHERE id = :id'
            ),
            [
                {"phone": "09876543210", "id": legacy_id},
                {"phone": "09123456789", "id": own_legacy_id},
            ],
        )

    with engine.begin() as connection:
        with pytest.raises(IntegrityError, match="already associated"):
            connection.execute(
                text(
                    f'UPDATE "{schema}".auth_users '
                    "SET phone = :phone, phone_confirmed_at = now() WHERE id = :id"
                ),
                {"phone": "+919876543210", "id": claimant_id},
            )

    with engine.begin() as connection:
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users '
                "SET phone = :phone, phone_confirmed_at = now() WHERE id = :id"
            ),
            {"phone": "+919123456789", "id": own_legacy_id},
        )
        own_profile = _read_profile(connection, schema, own_legacy_id)
        assert own_profile.phone == "09123456789"
        assert own_profile.verified_phone == "+919123456789"
        assert own_profile.phone_verified_at is not None
        assert _read_profile(connection, schema, legacy_id).phone == "09876543210"


def test_unverified_auth_phone_and_client_metadata_do_not_verify_profile(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    user_id = uuid4()
    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        _insert_auth_user(
            connection,
            schema,
            user_id,
            phone="+919876543210",
            metadata={"phone_verified": True, "profile_email": "contact@example.test"},
        )

        profile = _read_profile(connection, schema, user_id)
        assert profile.email == "contact@example.test"
        assert profile.phone is None
        assert profile.verified_phone is None
        assert profile.phone_verified_at is None


def test_removing_phone_confirmation_clears_verified_profile_fields(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    user_id = uuid4()
    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        _insert_auth_user(
            connection,
            schema,
            user_id,
            phone="+919876543210",
            phone_confirmed_at="2026-12-01T10:00:00+00:00",
        )
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users '
                "SET phone_confirmed_at = NULL WHERE id = :id"
            ),
            {"id": user_id},
        )
        profile = _read_profile(connection, schema, user_id)
        assert profile.verified_phone is None
        assert profile.phone_verified_at is None
        assert profile.phone == "+919876543210"


def test_newly_verified_phone_change_updates_verified_profile_fields(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    user_id = uuid4()
    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        _insert_auth_user(
            connection,
            schema,
            user_id,
            phone="+919876543210",
            phone_confirmed_at="2026-12-01T10:00:00+00:00",
        )
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users '
                "SET phone = :phone, phone_confirmed_at = :confirmed_at "
                "WHERE id = :id"
            ),
            {
                "phone": "+14155552671",
                "confirmed_at": "2026-12-02T10:00:00+00:00",
                "id": user_id,
            },
        )
        profile = _read_profile(connection, schema, user_id)
        assert profile.phone == "+919876543210"
        assert profile.verified_phone == "+14155552671"
        assert profile.phone_verified_at.isoformat().startswith("2026-12-02")


def test_concurrent_normalized_phone_claims_have_one_winner(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    user_ids = (uuid4(), uuid4())
    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        for user_id in user_ids:
            _insert_auth_user(connection, schema, user_id)

    barrier = Barrier(2)

    def claim(user_id: UUID, phone: str) -> bool:
        try:
            with engine.begin() as connection:
                barrier.wait(timeout=15)
                connection.execute(
                    text(
                        f'UPDATE "{schema}".auth_users '
                        "SET phone = :phone, phone_confirmed_at = now() "
                        "WHERE id = :id"
                    ),
                    {"phone": phone, "id": user_id},
                )
            return True
        except IntegrityError:
            return False

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(
            executor.map(
                claim,
                user_ids,
                ("+919876543210", "+91 98765-43210"),
            )
        )

    assert sorted(outcomes) == [False, True]
    with engine.begin() as connection:
        verified_count = connection.execute(
            text(
                f'SELECT count(*) FROM "{schema}".profiles '
                f'WHERE "{schema}".phone_number_key(verified_phone) = '
                f'"{schema}".phone_number_key(\'+919876543210\')'
            )
        ).scalar_one()
        assert verified_count == 1


def test_unique_index_rejects_normalized_duplicates_without_auth_trigger(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    verified_id, duplicate_id = uuid4(), uuid4()
    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        _insert_auth_user(connection, schema, verified_id)
        _insert_auth_user(connection, schema, duplicate_id)
        connection.execute(
            text(
                f'UPDATE "{schema}".profiles '
                "SET verified_phone = '+919876543210', "
                "phone_verified_at = now() WHERE id = :id"
            ),
            {"id": verified_id},
        )

    with pytest.raises(IntegrityError):
        with engine.begin() as connection:
            connection.execute(
                text(
                    f'UPDATE "{schema}".profiles '
                    "SET verified_phone = '+91 98765-43210', "
                    "phone_verified_at = now() WHERE id = :id"
                ),
                {"id": duplicate_id},
            )

    with engine.begin() as connection:
        rows = connection.execute(
            text(
                f'SELECT id, verified_phone FROM "{schema}".profiles '
                "WHERE verified_phone IS NOT NULL"
            )
        ).all()
        assert rows == [(verified_id, "+919876543210")]


def test_verified_phone_check_rejects_unnormalizable_values_and_allows_null(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    user_id = uuid4()

    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        _insert_auth_user(connection, schema, user_id)

    with engine.begin() as connection:
        connection.execute(
            text(
                f'UPDATE "{schema}".profiles '
                "SET verified_phone = '+919876543210' WHERE id = :id"
            ),
            {"id": user_id},
        )
        connection.execute(
            text(
                f'UPDATE "{schema}".profiles '
                "SET verified_phone = NULL WHERE id = :id"
            ),
            {"id": user_id},
        )
        assert _read_profile(connection, schema, user_id).verified_phone is None

    with pytest.raises(IntegrityError, match="ck_profiles_verified_phone_normalized"):
        with engine.begin() as connection:
            connection.execute(
                text(
                    f'UPDATE "{schema}".profiles '
                    "SET verified_phone = 'not a phone' WHERE id = :id"
                ),
                {"id": user_id},
            )


def test_downgrade_drops_verified_phone_check_only_after_data_guard(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    user_id = uuid4()

    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        _insert_auth_user(
            connection,
            schema,
            user_id,
            metadata={"profile_email": "keep-until-guard@example.test"},
        )

    with pytest.raises(
        RuntimeError,
        match="profile email or verified-phone data would be lost",
    ):
        with engine.begin() as connection:
            monkeypatch.setattr(
                _MIGRATION,
                "op",
                _migration_operations(connection, schema),
            )
            _MIGRATION.downgrade()

    with engine.begin() as connection:
        constraint_exists = connection.execute(
            text(
                "SELECT EXISTS ("
                "SELECT 1 FROM pg_constraint "
                "WHERE conname = :constraint_name "
                "AND conrelid = to_regclass(:profiles_relation))"
            ),
            {
                "constraint_name": "ck_profiles_verified_phone_normalized",
                "profiles_relation": f'"{schema}".profiles',
            },
        ).scalar_one()
        assert constraint_exists
        connection.execute(
            text(
                f'UPDATE "{schema}".profiles SET email = NULL WHERE id = :id'
            ),
            {"id": user_id},
        )

    with engine.begin() as connection:
        monkeypatch.setattr(
            _MIGRATION,
            "op",
            _migration_operations(connection, schema),
        )
        _MIGRATION.downgrade()

    with engine.begin() as connection:
        constraint_exists = connection.execute(
            text(
                "SELECT EXISTS ("
                "SELECT 1 FROM pg_constraint "
                "WHERE conname = :constraint_name "
                "AND conrelid = to_regclass(:profiles_relation))"
            ),
            {
                "constraint_name": "ck_profiles_verified_phone_normalized",
                "profiles_relation": f'"{schema}".profiles',
            },
        ).scalar_one()
        assert not constraint_exists


def test_unverified_phone_change_clears_previous_verified_value(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    user_id = uuid4()
    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        _insert_auth_user(
            connection,
            schema,
            user_id,
            phone="+919876543210",
            phone_confirmed_at="2026-12-01T10:00:00+00:00",
        )
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users SET phone = :phone WHERE id = :id'
            ),
            {"phone": "+919123456789", "id": user_id},
        )
        profile = _read_profile(connection, schema, user_id)
        assert profile.verified_phone is None
        assert profile.phone_verified_at is None


def test_verified_phone_unique_partial_functional_index_metadata(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    first_user_id, second_user_id = uuid4(), uuid4()
    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        _insert_auth_user(connection, schema, first_user_id)
        _insert_auth_user(connection, schema, second_user_id)

        row = connection.execute(
            text(
                "SELECT "
                "idx.indisunique, "
                "pg_get_indexdef(idx.indexrelid) AS indexdef, "
                "pg_get_expr(idx.indexprs, idx.indrelid) AS indexprs, "
                "pg_get_expr(idx.indpred, idx.indrelid) AS indpred "
                "FROM pg_index AS idx "
                "JOIN pg_class AS ic ON ic.oid = idx.indexrelid "
                "WHERE idx.indrelid = to_regclass(:profiles_relation) "
                "AND ic.relname = :index_name"
            ),
            {
                "profiles_relation": f'"{schema}".profiles',
                "index_name": "uq_profiles_verified_phone_key",
            },
        ).one_or_none()

        assert row is not None
        assert row.indisunique is True
        assert row.indexdef.startswith(
            "CREATE UNIQUE INDEX uq_profiles_verified_phone_key "
        )
        assert row.indexprs is not None
        assert "phone_number_key" in row.indexprs
        assert "verified_phone" in row.indexprs
        assert row.indpred is not None
        assert "verified_phone IS NOT NULL" in row.indpred
        assert "phone_number_key" in row.indpred
        assert "IS NOT NULL" in row.indpred

        assert _read_profile(connection, schema, first_user_id).verified_phone is None
        assert _read_profile(connection, schema, second_user_id).verified_phone is None


def test_email_password_and_phone_signups_sync_profile_email_safely(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    email_user_id, phone_with_email_id, phone_only_id = uuid4(), uuid4(), uuid4()
    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        _insert_auth_user(
            connection,
            schema,
            email_user_id,
            email="email-signup@example.test",
            metadata={"full_name": "Email User"},
        )
        _insert_auth_user(
            connection,
            schema,
            phone_with_email_id,
            phone="+919876543210",
            phone_confirmed_at="2026-12-01T10:00:00+00:00",
            metadata={
                "full_name": "Phone With Email",
                "profile_email": "phone-optional@example.test",
            },
        )
        _insert_auth_user(
            connection,
            schema,
            phone_only_id,
            phone="+919123456789",
            phone_confirmed_at="2026-12-01T10:00:00+00:00",
            metadata={"full_name": "Phone Only"},
        )

        email_profile = _read_profile(connection, schema, email_user_id)
        assert email_profile.email == "email-signup@example.test"
        assert email_profile.verified_phone is None

        phone_email_profile = _read_profile(connection, schema, phone_with_email_id)
        assert phone_email_profile.email == "phone-optional@example.test"
        assert phone_email_profile.verified_phone == "+919876543210"

        phone_only_profile = _read_profile(connection, schema, phone_only_id)
        assert phone_only_profile.email is None
        assert phone_only_profile.verified_phone == "+919123456789"

        # Phone update with NULL auth.users.email must not clear existing profile email.
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users '
                "SET email = NULL, phone = :phone, phone_confirmed_at = now() "
                "WHERE id = :id"
            ),
            {"phone": "+919876500001", "id": phone_with_email_id},
        )
        updated_phone_email_profile = _read_profile(
            connection, schema, phone_with_email_id
        )
        assert updated_phone_email_profile.email == "phone-optional@example.test"
        assert updated_phone_email_profile.verified_phone == "+919876500001"


def test_verified_phone_linking_preserves_profile_uuid_orders_and_memberships(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    existing_id, competitor_id = uuid4(), uuid4()
    restaurant_id, order_id, membership_id = uuid4(), uuid4(), uuid4()
    confirmed_at = "2026-12-04T10:00:00+00:00"

    with engine.begin() as connection:
        _insert_auth_user(
            connection,
            schema,
            existing_id,
            email="existing@example.test",
            metadata={"full_name": "Existing Account"},
        )
        _insert_profile(connection, schema, existing_id)
        _apply_migration(connection, schema, monkeypatch)
        connection.exec_driver_sql(
            f"""
            CREATE TABLE "{schema}".restaurants (
                id uuid PRIMARY KEY
            );
            CREATE TABLE "{schema}".orders (
                id uuid PRIMARY KEY,
                customer_id uuid NOT NULL
                    REFERENCES "{schema}".profiles(id) ON DELETE RESTRICT
            );
            CREATE TABLE "{schema}".restaurant_members (
                id uuid PRIMARY KEY,
                restaurant_id uuid NOT NULL
                    REFERENCES "{schema}".restaurants(id) ON DELETE CASCADE,
                user_id uuid NOT NULL
                    REFERENCES "{schema}".profiles(id) ON DELETE CASCADE
            );
            """
        )
        connection.execute(
            text(f'INSERT INTO "{schema}".restaurants (id) VALUES (:id)'),
            {"id": restaurant_id},
        )
        connection.execute(
            text(
                f'INSERT INTO "{schema}".orders (id, customer_id) '
                "VALUES (:order_id, :customer_id)"
            ),
            {"order_id": order_id, "customer_id": existing_id},
        )
        connection.execute(
            text(
                f'INSERT INTO "{schema}".restaurant_members '
                "(id, restaurant_id, user_id) "
                "VALUES (:membership_id, :restaurant_id, :user_id)"
            ),
            {
                "membership_id": membership_id,
                "restaurant_id": restaurant_id,
                "user_id": existing_id,
            },
        )

        # Link verified phone to the existing account.
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users '
                "SET phone = '+919876543210', phone_confirmed_at = :confirmed_at "
                "WHERE id = :id"
            ),
            {"confirmed_at": confirmed_at, "id": existing_id},
        )
        # Repeat update with the same confirmed phone (idempotent re-link).
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users '
                "SET phone = '+919876543210', phone_confirmed_at = :confirmed_at "
                "WHERE id = :id"
            ),
            {"confirmed_at": confirmed_at, "id": existing_id},
        )

        profile_count = connection.execute(
            text(f'SELECT count(*) FROM "{schema}".profiles')
        ).scalar_one()
        assert profile_count == 1
        profile = _read_profile(connection, schema, existing_id)
        assert profile.id == existing_id
        assert profile.email == "existing@example.test"
        assert profile.verified_phone == "+919876543210"
        assert profile.phone_verified_at is not None

        order_customer_id = connection.execute(
            text(
                f'SELECT customer_id FROM "{schema}".orders WHERE id = :order_id'
            ),
            {"order_id": order_id},
        ).scalar_one()
        member_user_id = connection.execute(
            text(
                f'SELECT user_id FROM "{schema}".restaurant_members '
                "WHERE id = :membership_id"
            ),
            {"membership_id": membership_id},
        ).scalar_one()
        assert order_customer_id == existing_id
        assert member_user_id == existing_id

        _insert_auth_user(connection, schema, competitor_id)

    with pytest.raises(IntegrityError, match="already associated with another profile"):
        with engine.begin() as connection:
            connection.execute(
                text(
                    f'UPDATE "{schema}".auth_users '
                    "SET phone = '+91 98765-43210', phone_confirmed_at = now() "
                    "WHERE id = :id"
                ),
                {"id": competitor_id},
            )


def test_auth_email_change_updates_profile_email_while_phone_updates_preserve_it(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    email_user_id, phone_user_id = uuid4(), uuid4()

    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        _insert_auth_user(
            connection,
            schema,
            email_user_id,
            phone="+919876543210",
            phone_confirmed_at="2026-12-01T10:00:00+00:00",
            email="initial@example.test",
            metadata={"full_name": "Email Change User"},
        )
        _insert_auth_user(
            connection,
            schema,
            phone_user_id,
            phone="+919123456789",
            phone_confirmed_at="2026-12-01T10:00:00+00:00",
            metadata={
                "full_name": "Phone User",
                "profile_email": "phone-optional@example.test",
            },
        )

        # Auth user's email changes -> profiles.email updates while verified phone stays intact.
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users '
                "SET email = 'updated@example.test' WHERE id = :id"
            ),
            {"id": email_user_id},
        )
        updated_email_profile = _read_profile(connection, schema, email_user_id)
        assert updated_email_profile.email == "updated@example.test"
        assert updated_email_profile.verified_phone == "+919876543210"

        # Clearing Auth email during an update must not overwrite existing profile email with NULL.
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users SET email = NULL WHERE id = :id'
            ),
            {"id": email_user_id},
        )
        assert _read_profile(connection, schema, email_user_id).email == "updated@example.test"

        # Phone-only update on phone user must preserve optional profile_email.
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users '
                "SET phone = '+919123450000', phone_confirmed_at = now() "
                "WHERE id = :id"
            ),
            {"id": phone_user_id},
        )
        updated_phone_profile = _read_profile(connection, schema, phone_user_id)
        assert updated_phone_profile.email == "phone-optional@example.test"
        assert updated_phone_profile.verified_phone == "+919123450000"


@pytest.mark.parametrize(
    ("raw_phone", "expected_key"),
    [
        # Indian regression cases (E.164, +91 without +, 0-prefixed, 10-digit mobile)
        ("+919876543210", "+919876543210"),
        ("+91 98765-43210", "+919876543210"),
        ("919876543210", "+919876543210"),
        ("09876543210", "+919876543210"),
        ("9876543210", "+919876543210"),
        ("  (987) 654-3210  ", "+919876543210"),
        # International E.164 with and without leading '+'
        ("+14155552671", "+14155552671"),
        ("+1 (415) 555-2671", "+14155552671"),
        ("14155552671", "+14155552671"),
        ("1 415 555 2671", "+14155552671"),
        ("+44 7911 123456", "+447911123456"),
        ("447911123456", "+447911123456"),
        ("+61412345678", "+61412345678"),
        ("61412345678", "+61412345678"),
        ("+4915123456789", "+4915123456789"),
        ("4915123456789", "+4915123456789"),
        ("+50012345", "+50012345"),
        ("+123456789012345", "+123456789012345"),
        ("123456789012345", "+123456789012345"),
        # Malformed or ambiguous inputs must return NULL
        ("", None),
        ("   ", None),
        ("not a phone", None),
        ("+1-abc-5552671", None),
        ("98765t43210", None),
        ("phone 9876543210", None),
        ("++919876543210", None),
        ("+1+4155552671", None),
        ("+012345678", None),
        ("00987654321", None),
        ("+1234567", None),
        ("+1234567890123456", None),
        ("1234567890123456", None),
        ("98765432", None),
        ("987654321", None),
        ("4512345678", None),
        ("0123456789", None),
        ("91987654321", None),
        ("9198765432100", None),
    ],
)
def test_phone_number_key_normalizes_indian_and_international_numbers_safely(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
    raw_phone: str,
    expected_key: str | None,
) -> None:
    engine, schema = postgres_migration_schema
    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        actual_key = connection.execute(
            text(f'SELECT "{schema}".phone_number_key(:raw_phone)'),
            {"raw_phone": raw_phone},
        ).scalar_one()
        assert actual_key == expected_key


def test_international_phone_without_plus_collides_with_e164_representation(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    first_id, second_id = uuid4(), uuid4()
    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        _insert_auth_user(
            connection,
            schema,
            first_id,
            phone="+14155552671",
            phone_confirmed_at="2026-12-01T10:00:00+00:00",
        )
        _insert_auth_user(connection, schema, second_id)

    with pytest.raises(IntegrityError, match="already associated with another profile"):
        with engine.begin() as connection:
            connection.execute(
                text(
                    f'UPDATE "{schema}".auth_users '
                    "SET phone = '14155552671', phone_confirmed_at = now() "
                    "WHERE id = :id"
                ),
                {"id": second_id},
            )


def test_email_only_update_does_not_reverify_unconfirmed_changed_phone(
    postgres_migration_schema,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine, schema = postgres_migration_schema
    unconfirmed_change_id, verified_user_id = uuid4(), uuid4()
    initial_confirmed_at = "2026-12-01T10:00:00+00:00"

    with engine.begin() as connection:
        _apply_migration(connection, schema, monkeypatch)
        _insert_auth_user(
            connection,
            schema,
            unconfirmed_change_id,
            phone="+919876543210",
            phone_confirmed_at=initial_confirmed_at,
            email="first@example.test",
        )
        _insert_auth_user(
            connection,
            schema,
            verified_user_id,
            phone="+919876500001",
            phone_confirmed_at=initial_confirmed_at,
            email="verified-initial@example.test",
        )

        # Change phone A -> B without updating phone_confirmed_at: verified fields must clear.
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users '
                "SET phone = '+919123456789' WHERE id = :id"
            ),
            {"id": unconfirmed_change_id},
        )
        after_phone_change = _read_profile(connection, schema, unconfirmed_change_id)
        assert after_phone_change.verified_phone is None
        assert after_phone_change.phone_verified_at is None

        # Now change only email: phone B must remain unverified and phone A must not return.
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users '
                "SET email = 'second@example.test' WHERE id = :id"
            ),
            {"id": unconfirmed_change_id},
        )
        after_email_change = _read_profile(connection, schema, unconfirmed_change_id)
        assert after_email_change.email == "second@example.test"
        assert after_email_change.verified_phone is None
        assert after_email_change.phone_verified_at is None

        # Normal email update on an already-verified phone keeps it verified.
        connection.execute(
            text(
                f'UPDATE "{schema}".auth_users '
                "SET email = 'verified-updated@example.test' WHERE id = :id"
            ),
            {"id": verified_user_id},
        )
        verified_profile = _read_profile(connection, schema, verified_user_id)
        assert verified_profile.email == "verified-updated@example.test"
        assert verified_profile.verified_phone == "+919876500001"
        assert verified_profile.phone_verified_at is not None
