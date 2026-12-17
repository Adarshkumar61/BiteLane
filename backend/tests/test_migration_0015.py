import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine


_MIGRATION_PATH = (
    Path(__file__).resolve().parents[1]
    / "alembic"
    / "versions"
    / "0015_revoke_security_definer_exec.py"
)
_MIGRATION_SPEC = importlib.util.spec_from_file_location(
    "migration_0015_revoke_security_definer_exec",
    _MIGRATION_PATH,
)
assert _MIGRATION_SPEC is not None
assert _MIGRATION_SPEC.loader is not None
_MIGRATION = importlib.util.module_from_spec(_MIGRATION_SPEC)
_MIGRATION_SPEC.loader.exec_module(_MIGRATION)


def test_migration_0015_metadata_and_privileges() -> None:
    source = " ".join(_MIGRATION_PATH.read_text(encoding="utf-8").split())

    assert 'revision: str = "0015_revoke_security_definer_exec"' in source
    assert 'down_revision: Union[str, Sequence[str], None] = "0014_vendor_types"' in source
    assert "current_schema()" in source
    assert "quote_ident(v_schema) || '.' || quote_ident(v_fn_name) || '()'" in source
    for fn_name in ("handle_new_user", "handle_auth_user_email_updated", "rls_auto_enable"):
        assert f"'{fn_name}'" in source
    assert "REVOKE ALL ON FUNCTION ' || v_qualified || ' FROM PUBLIC" in source
    assert "REVOKE EXECUTE ON FUNCTION ' || v_qualified || ' FROM anon" in source
    assert "REVOKE EXECUTE ON FUNCTION ' || v_qualified || ' FROM authenticated" in source
    assert "GRANT EXECUTE ON FUNCTION ' || v_qualified || ' TO supabase_auth_admin" in source
    assert "GRANT EXECUTE ON FUNCTION ' || v_qualified || ' TO PUBLIC" in source


def test_migration_0015_sqlite_noop_round_trip() -> None:
    engine = create_engine("sqlite://")
    connection = engine.connect()
    try:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            _MIGRATION.upgrade()
            _MIGRATION.downgrade()
    finally:
        connection.close()
        engine.dispose()
