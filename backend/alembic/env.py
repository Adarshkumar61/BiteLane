from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.core.config import get_settings
from app.db.base import Base
import app.models  # noqa: F401

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = get_settings()
if settings.database_url:
    config.set_main_option("sqlalchemy.url", settings.database_url)

target_metadata = Base.metadata


def include_object(obj, name, object_type, _reflected, _compare_to) -> bool:
    if object_type == "table" and obj.info.get("external", False):
        return False
    # uq_profiles_verified_phone_key is a PostgreSQL functional partial unique
    # index created by migration 0007_verified_phone_auth using
    # public.phone_number_key(text). Excluding it here keeps it out of
    # SQLAlchemy metadata (preserving Base.metadata.create_all() in SQLite and
    # isolated Postgres tests); its definition and uniqueness are verified by
    # tests/integration/test_migration_0007_postgres.py.
    if (
        object_type == "index"
        and name == "uq_profiles_verified_phone_key"
        and getattr(obj, "table", None) is not None
        and obj.table.name == "profiles"
        and obj.table.schema in (None, "public")
    ):
        return False
    return True


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url")
    if not url or url.startswith("driver://"):
        raise RuntimeError("DATABASE_URL must be set before running Alembic.")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        include_object=include_object,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url = config.get_main_option("sqlalchemy.url")
    if not url or url.startswith("driver://"):
        raise RuntimeError("DATABASE_URL must be set before running Alembic.")
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        future=True,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            include_object=include_object,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
