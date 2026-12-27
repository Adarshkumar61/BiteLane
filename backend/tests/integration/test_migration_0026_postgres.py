"""PostgreSQL 16 integration tests for migration 0026_vendor_onboarding_fssai."""

import importlib.util
import os
from pathlib import Path
from uuid import uuid4

from alembic.migration import MigrationContext
from alembic.operations import Operations
from cryptography.fernet import Fernet
import pytest
from sqlalchemy import text

from app.core.config import get_settings
from app.services.pan_security import decrypt_pan
from tests.integration.test_migration_0007_postgres import _validated_database_url
from tests.integration.test_migration_0012_postgres import (
    _alembic_config_and_script,
    _run_alembic_upgrade,
)
from tests.integration.test_migration_0019_postgres import _isolated_supabase_schemas


def test_migration_0026_pan_backfill_rls_and_downgrade_postgres(monkeypatch) -> None:
    raw_url = _validated_database_url(os.environ.get("BITELANE_TEST_DATABASE_URL"))
    if raw_url is None:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL migration tests.")

    cfg, script = _alembic_config_and_script()
    assert script.get_heads() == ["0026_vendor_onboarding_fssai"]

    enc_key = Fernet.generate_key().decode("ascii")
    hmac_key = "pg-test-pan-hmac-key-32-bytes-long!"

    with _isolated_supabase_schemas(raw_url) as (
        scoped_engine,
        _admin,
        pub_schema,
        _auth_schema,
        _rt_schema,
    ):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0025_vendor_type_commission_bps",
            )
            rest_id = str(uuid4())
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurants '
                    "(id, name, slug, status, vendor_type, pan_number) "
                    "VALUES (:id, 'PG Legacy PAN', 'pg-legacy-pan', 'approved', 'restaurant', 'ABCDE1234F')"
                ),
                {"id": rest_id},
            )

        # Missing PAN keys must fail loudly when plaintext PAN rows exist
        monkeypatch.delenv("PAN_ENCRYPTION_KEY", raising=False)
        monkeypatch.delenv("PAN_HMAC_KEY", raising=False)
        get_settings.cache_clear()
        with pytest.raises(RuntimeError, match="PAN_ENCRYPTION_KEY"):
            with scoped_engine.begin() as conn:
                conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0026_vendor_onboarding_fssai",
                )

        # Set keys and run 0026 upgrade -> backfills encrypted PAN & preserves plaintext pan_number
        monkeypatch.setenv("PAN_ENCRYPTION_KEY", enc_key)
        monkeypatch.setenv("PAN_HMAC_KEY", hmac_key)
        get_settings.cache_clear()
        try:
            with scoped_engine.begin() as conn:
                conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
                applied = _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0026_vendor_onboarding_fssai",
                )
                assert applied[-1] == "0026_vendor_onboarding_fssai"

                row = conn.execute(
                    text(
                        f'SELECT pan_number, pan_ciphertext, pan_masked, pan_hmac '
                        f'FROM "{pub_schema}".restaurants WHERE id = :id'
                    ),
                    {"id": rest_id},
                ).one()
                assert row[0] == "ABCDE1234F"
                assert row[1] is not None
                assert decrypt_pan(row[1], encryption_key=enc_key) == "ABCDE1234F"
                assert row[2] == "ABCDE****F"
                assert row[3] is not None and len(row[3]) == 64

                rls_enabled = conn.execute(
                    text(
                        "SELECT relrowsecurity FROM pg_class c "
                        "JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = :s AND c.relname = 'vendor_invites'"
                    ),
                    {"s": pub_schema},
                ).scalar_one()
                assert rls_enabled is True

            # Downgrade 0026 -> 0025 cleanly removes new columns & vendor_invites
            with scoped_engine.begin() as conn:
                conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
                mig_path = (
                    Path(__file__).resolve().parents[2]
                    / "alembic"
                    / "versions"
                    / "0026_vendor_onboarding_fssai.py"
                )
                spec = importlib.util.spec_from_file_location("mig_0026_pg", mig_path)
                assert spec is not None and spec.loader is not None
                mig_0026 = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mig_0026)
                ctx = MigrationContext.configure(conn)
                with Operations.context(ctx):
                    mig_0026.downgrade()

                table_exists = conn.execute(
                    text(
                        "SELECT COUNT(*) FROM information_schema.tables "
                        "WHERE table_schema = :s AND table_name = 'vendor_invites'"
                    ),
                    {"s": pub_schema},
                ).scalar_one()
                assert table_exists == 0
        finally:
            get_settings.cache_clear()
