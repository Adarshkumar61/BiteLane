"""PostgreSQL 16 integration & concurrency tests for migration 0021_single_vendor_owner_lock."""

from concurrent.futures import ThreadPoolExecutor
import importlib.util
import os
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from datetime import datetime, timedelta, timezone
from app.api.admin_vendor_invites import hash_invite_token
from app.api.restaurant_applications import RestaurantApplicationCreate, create_restaurant_application
from app.core.config import get_settings
from app.models import Profile
from tests.integration.test_migration_0007_postgres import _validated_database_url
from tests.integration.test_migration_0012_postgres import (
    _EXPECTED_MIGRATION_CHAIN,
    _alembic_config_and_script,
    _run_alembic_upgrade,
)
from tests.integration.test_migration_0019_postgres import _isolated_supabase_schemas

_BACKEND_DIR = Path(__file__).resolve().parents[2]
_MIGRATION_0021_PATH = (
    _BACKEND_DIR / "alembic" / "versions" / "0021_single_vendor_owner_lock.py"
)
_SPEC = importlib.util.spec_from_file_location(
    "migration_0021_postgres_test",
    _MIGRATION_0021_PATH,
)
assert _SPEC is not None
assert _SPEC.loader is not None
_MIGRATION_0021 = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MIGRATION_0021)


def test_migration_0021_preflight_upgrade_triggers_and_downgrade_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    assert script.get_heads() == ["0026_vendor_onboarding_fssai"]
    ordered = [
        rev.revision
        for rev in reversed(list(script.walk_revisions("base", "heads")))
    ]
    assert ordered == [
        *_EXPECTED_MIGRATION_CHAIN,
        "0013_admin_audit_logs",
        "0014_vendor_types",
        "0015_revoke_security_definer_exec",
        "0016_pickup_completion_bypass",
        "0017_restaurant_schedule_realtime",
        "0018_catalog_seed_tracking",
        "0019_public_api_rls_hardening",
        "0020_security_ux_lifecycle",
        "0021_single_vendor_owner_lock",
        "0022_vendor_earnings_and_payouts",
        "0023_payout_immutability_triggers",
        "0024_prevent_paid_batch_item_reassignment",
        "0025_vendor_type_commission_bps",
        "0026_vendor_onboarding_fssai",
    ]

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, auth_schema, _rt_schema):
        # 1. Preflight rejects pre-existing duplicate non-rejected owner memberships without altering schema.
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0020_security_ux_lifecycle",
            )
            dup_uid = uuid4()
            r1, r2 = uuid4(), uuid4()
            conn.execute(
                text(f'INSERT INTO "{auth_schema}".users (id) VALUES (:id)'),
                {"id": dup_uid},
            )
            for rid, slug in ((r1, "dup-1"), (r2, "dup-2")):
                conn.execute(
                    text(
                        f'INSERT INTO "{pub_schema}".restaurants (id, name, slug, vendor_type, status) '
                        "VALUES (:id, :slug, :slug, 'shop', 'pending')"
                    ),
                    {"id": rid, "slug": slug},
                )
                conn.execute(
                    text(
                        f'INSERT INTO "{pub_schema}".restaurant_members (id, restaurant_id, user_id, role) '
                        "VALUES (:id, :rid, :uid, 'owner')"
                    ),
                    {"id": uuid4(), "rid": rid, "uid": dup_uid},
                )

            with pytest.raises(RuntimeError, match="multiple non-rejected owner memberships"):
                _run_alembic_upgrade(
                    conn,
                    cfg,
                    script,
                    pub_schema=pub_schema,
                    target_rev="0021_single_vendor_owner_lock",
                )

        # Clean up one duplicate, upgrade to 0021, and verify triggers + constraints.
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            conn.execute(
                text(f'DELETE FROM "{pub_schema}".restaurants WHERE id = :rid'),
                {"rid": r2},
            )
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0021_single_vendor_owner_lock",
            )
            assert (
                conn.execute(text(f'SELECT version_num FROM "{pub_schema}".alembic_version')).scalar_one()
                == "0021_single_vendor_owner_lock"
            )
            cols = {
                col["name"]
                for col in inspect(conn).get_columns("restaurant_members", schema=pub_schema)
            }
            assert "is_active_owner" in cols

            # Direct DB insert bypassing API pre-check must reject second non-rejected owner for dup_uid.
            r3 = uuid4()
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurants (id, name, slug, vendor_type, status) '
                    "VALUES (:id, 'Direct Bypass Shop', 'direct-bypass-shop', 'shop', 'pending')"
                ),
                {"id": r3},
            )
            with pytest.raises(IntegrityError) as exc_info:
                with conn.begin_nested():
                    conn.execute(
                        text(
                            f'INSERT INTO "{pub_schema}".restaurant_members (id, restaurant_id, user_id, role) '
                            "VALUES (:id, :rid, :uid, 'owner')"
                        ),
                        {"id": uuid4(), "rid": r3, "uid": dup_uid},
                    )
            assert getattr(exc_info.value.orig, "sqlstate", None) == "23505"

            # Manager/staff memberships on r3 for dup_uid remain allowed.
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurant_members (id, restaurant_id, user_id, role) '
                    "VALUES (:id, :rid, :uid, 'manager')"
                ),
                {"id": uuid4(), "rid": r3, "uid": dup_uid},
            )

            # Rejecting r1 clears is_active_owner via trigger and allows dup_uid to own a new shop.
            conn.execute(
                text(f'UPDATE "{pub_schema}".restaurants SET status = \'rejected\' WHERE id = :rid'),
                {"rid": r1},
            )
            assert (
                conn.execute(
                    text(
                        f'SELECT is_active_owner FROM "{pub_schema}".restaurant_members '
                        "WHERE restaurant_id = :rid AND user_id = :uid"
                    ),
                    {"rid": r1, "uid": dup_uid},
                ).scalar_one()
                is False
            )
            r4 = uuid4()
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurants (id, name, slug, vendor_type, status) '
                    "VALUES (:id, 'Retry Shop', 'retry-shop', 'shop', 'pending')"
                ),
                {"id": r4},
            )
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".restaurant_members (id, restaurant_id, user_id, role) '
                    "VALUES (:id, :rid, :uid, 'owner')"
                ),
                {"id": uuid4(), "rid": r4, "uid": dup_uid},
            )
            assert (
                conn.execute(
                    text(
                        f'SELECT is_active_owner FROM "{pub_schema}".restaurant_members '
                        "WHERE restaurant_id = :rid AND user_id = :uid"
                    ),
                    {"rid": r4, "uid": dup_uid},
                ).scalar_one()
                is True
            )

            # Downgrade 0021 -> 0020 cleanly removes triggers, index, and column.
            from tests.integration.test_migration_0020_postgres import _Schema0020Operations

            ops = _Schema0020Operations(conn, pub_schema)
            monkeypatch.setattr(_MIGRATION_0021, "op", ops)
            _MIGRATION_0021.downgrade()
            cols_after = {
                col["name"]
                for col in inspect(conn).get_columns("restaurant_members", schema=pub_schema)
            }
            assert "is_active_owner" not in cols_after


def test_concurrent_restaurant_applications_enforce_single_vendor_and_no_orphan_postgres() -> None:
    """Real PostgreSQL concurrency test: two simultaneous POST /restaurant-applications yield one 201 and one 409."""
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    db_url = _validated_database_url(raw_url)

    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, auth_schema, _rt_schema):
        user_id = uuid4()
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0026_vendor_onboarding_fssai",
            )
            conn.execute(
                text(f'INSERT INTO "{auth_schema}".users (id, email) VALUES (:id, :mail)'),
                {"id": user_id, "mail": "concurrent@campus.edu"},
            )
            for idx in (1, 2):
                conn.execute(text(f'INSERT INTO "{pub_schema}".vendor_invites (id, token_hash, created_by, expires_at) VALUES (:id, :th, :cb, :exp)'), {'id': str(uuid4()), 'th': hash_invite_token(f'pg-conc-{idx}'), 'cb': str(user_id), 'exp': datetime.now(timezone.utc) + timedelta(hours=24)})

        # Separate PostgreSQL connection pool scoped via search_path for concurrent worker sessions.
        concurrent_engine = create_engine(
            db_url,
            pool_pre_ping=True,
            connect_args={"options": f"-c search_path={pub_schema}"},
        )
        SessionLocal = sessionmaker(bind=concurrent_engine, autoflush=False, autocommit=False, future=True)
        barrier = Barrier(2)

        def _submit(idx: int) -> tuple[str, int]:
            with SessionLocal() as db:
                profile = db.get(Profile, user_id)
                assert profile is not None
                barrier.wait(timeout=10)
                try:
                    res = create_restaurant_application(
                        RestaurantApplicationCreate(invite_token=f"pg-conc-{idx}", name=f"Concurrent Shop {idx}", vendor_type="shop"), profile=profile, settings=get_settings(), db=db,
                    )
                    return ("ok", 201 if res.id else 500)
                except HTTPException as exc:
                    return ("http_error", exc.status_code)

        try:
            with ThreadPoolExecutor(max_workers=2) as pool:
                outcomes = list(pool.map(_submit, (1, 2)))
        finally:
            concurrent_engine.dispose()

        statuses = sorted(status_code for _kind, status_code in outcomes)
        assert statuses == [201, 409], f"Unexpected concurrent outcomes: {outcomes}"

        with scoped_engine.begin() as conn:
            rest_count = conn.execute(
                text(f'SELECT count(*) FROM "{pub_schema}".restaurants')
            ).scalar_one()
            member_count = conn.execute(
                text(f'SELECT count(*) FROM "{pub_schema}".restaurant_members WHERE user_id = :uid'),
                {"uid": user_id},
            ).scalar_one()
            assert rest_count == 1
            assert member_count == 1
