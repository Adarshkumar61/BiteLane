"""PostgreSQL 16 integration tests for migration 0023_payout_immutability_triggers."""

from datetime import datetime, timezone
from decimal import Decimal
import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import sessionmaker

from app.models import (
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    PayoutBatch,
    PayoutBatchItem,
    PayoutBatchStatus,
    PayoutPaymentMethod,
    Profile,
    ProfileRole,
    Restaurant,
    RestaurantStatus,
    VendorLedgerEntry,
)
from app.services.payouts import (
    confirm_payout_batch_payment,
    create_payout_batch,
    fail_or_cancel_payout_batch,
    record_order_earning_if_eligible,
)
from tests.integration.test_migration_0007_postgres import _validated_database_url
from tests.integration.test_migration_0012_postgres import (
    _EXPECTED_MIGRATION_CHAIN,
    _alembic_config_and_script,
    _run_alembic_upgrade,
)
from tests.integration.test_migration_0019_postgres import _isolated_supabase_schemas


_MIGRATION_0023_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "0023_payout_immutability_triggers.py"
)
_SPEC = importlib.util.spec_from_file_location("migration_0023_pg_test", _MIGRATION_0023_PATH)
assert _SPEC is not None and _SPEC.loader is not None
_MIGRATION_0023 = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MIGRATION_0023)

_MIGRATION_0024_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "0024_prevent_paid_batch_item_reassignment.py"
)
_SPEC_0024 = importlib.util.spec_from_file_location("migration_0024_pg_test", _MIGRATION_0024_PATH)
assert _SPEC_0024 is not None and _SPEC_0024.loader is not None
_MIGRATION_0024 = importlib.util.module_from_spec(_SPEC_0024)
_SPEC_0024.loader.exec_module(_MIGRATION_0024)

_TRIGGER_NAMES = (
    "trg_vendor_ledger_entries_immutable",
    "trg_payout_audit_logs_immutable",
    "trg_payout_batches_paid_immutable",
    "trg_payout_batch_items_paid_immutable",
)

_FUNCTION_NAMES = (
    "prevent_vendor_ledger_entry_mutation",
    "prevent_payout_audit_log_mutation",
    "prevent_paid_payout_batch_mutation",
    "prevent_paid_payout_batch_item_mutation",
)


def test_migration_0023_immutability_triggers_downgrade_and_reupgrade_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    assert script.get_heads() == ["0026_vendor_onboarding_fssai"]
    ordered = [rev.revision for rev in reversed(list(script.walk_revisions("base", "heads")))]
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
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0022_vendor_earnings_and_payouts",
            )

            ctx = MigrationContext.configure(conn)
            ops = Operations(ctx)
            monkeypatch.setattr(_MIGRATION_0023, "op", ops)
            _MIGRATION_0023.upgrade()

            trigger_count = conn.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM pg_trigger t
                    JOIN pg_class c ON c.oid = t.tgrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = :schema
                      AND NOT t.tgisinternal
                      AND t.tgname = ANY(:names)
                    """
                ),
                {"schema": pub_schema, "names": list(_TRIGGER_NAMES)},
            ).scalar_one()
            assert trigger_count == 4

            for fn_name in _FUNCTION_NAMES:
                for role in ("public", "anon", "authenticated"):
                    can_exec = conn.execute(
                        text(
                            f"SELECT has_function_privilege(:role, '\"{pub_schema}\".{fn_name}()', 'EXECUTE')"
                        ),
                        {"role": role},
                    ).scalar_one()
                    assert can_exec is False, f"{role} should not execute {fn_name}"

            # Downgrade 0023 -> 0022 removes triggers and functions cleanly.
            _MIGRATION_0023.downgrade()
            remaining_triggers = conn.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM pg_trigger t
                    JOIN pg_class c ON c.oid = t.tgrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = :schema
                      AND NOT t.tgisinternal
                      AND t.tgname = ANY(:names)
                    """
                ),
                {"schema": pub_schema, "names": list(_TRIGGER_NAMES)},
            ).scalar_one()
            assert remaining_triggers == 0

            remaining_funcs = conn.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM pg_proc p
                    JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname = :schema
                      AND p.proname = ANY(:names)
                    """
                ),
                {"schema": pub_schema, "names": list(_FUNCTION_NAMES)},
            ).scalar_one()
            assert remaining_funcs == 0

            # Re-upgrade 0022 -> 0023 restores protections.
            _MIGRATION_0023.upgrade()
            restored_triggers = conn.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM pg_trigger t
                    JOIN pg_class c ON c.oid = t.tgrelid
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = :schema
                      AND NOT t.tgisinternal
                      AND t.tgname = ANY(:names)
                    """
                ),
                {"schema": pub_schema, "names": list(_TRIGGER_NAMES)},
            ).scalar_one()
            assert restored_triggers == 4


def test_migration_0023_financial_immutability_enforcement_postgres() -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, auth_schema, _rt_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0026_vendor_onboarding_fssai",
            )

        db_url = _validated_database_url(raw_url)
        app_engine = create_engine(
            db_url,
            pool_pre_ping=True,
            connect_args={"options": f"-c search_path={pub_schema},{auth_schema}"},
        )
        SessionLocal = sessionmaker(bind=app_engine, autoflush=False, autocommit=False, future=True)

        admin_id = uuid4()
        cust_id = uuid4()
        rest_id = uuid4()
        order1_id = uuid4()
        order2_id = uuid4()

        with SessionLocal() as db:
            db.execute(
                text(f'INSERT INTO "{auth_schema}".users (id) VALUES (:a), (:c)'),
                {"a": admin_id, "c": cust_id},
            )
            db.execute(
                text(f'UPDATE "{pub_schema}".profiles SET role = \'admin\' WHERE id = :a'),
                {"a": admin_id},
            )
            admin_profile = db.get(Profile, admin_id)
            assert admin_profile is not None and admin_profile.role == ProfileRole.ADMIN

            rest = Restaurant(
                id=rest_id,
                name="Campus Kitchen",
                slug=f"campus-kitchen-{rest_id.hex[:8]}",
                vendor_type="restaurant",
                status=RestaurantStatus.APPROVED.value,
            )
            db.add(rest)
            db.flush()

            for oid, num in ((order1_id, "BL-0023-1"), (order2_id, "BL-0023-2")):
                order = Order(
                    id=oid,
                    order_number=num,
                    customer_id=cust_id,
                    restaurant_id=rest_id,
                    idempotency_key=f"ik-{oid}",
                    idempotency_payload_hash="a" * 64,
                    order_status=OrderStatus.COMPLETED.value,
                    payment_status=PaymentStatus.SUCCESS.value,
                    subtotal=Decimal("200.00"),
                    total_amount=Decimal("200.00"),
                    commission_amount=Decimal("10.00"),
                    restaurant_amount=Decimal("190.00"),
                )
                db.add(order)
                db.flush()
                db.add(
                    Payment(
                        order_id=oid,
                        provider="razorpay",
                        provider_order_id=f"ord_{oid.hex[:10]}",
                        provider_payment_id=f"pay_{oid.hex[:10]}",
                        amount=Decimal("200.00"),
                        currency="INR",
                        provider_amount=Decimal("200.00"),
                        provider_currency="INR",
                        status=PaymentStatus.SUCCESS.value,
                        idempotency_key=f"pk-{oid}",
                    )
                )
                db.flush()
                record_order_earning_if_eligible(db, oid)
            db.commit()

            ledger_entry = db.query(VendorLedgerEntry).filter(VendorLedgerEntry.order_id == order1_id).one()

            # 1. Direct SQL UPDATE and DELETE on vendor_ledger_entries must fail.
            with pytest.raises(DBAPIError, match="append-only"):
                with db.begin_nested():
                    db.execute(
                        text(f'UPDATE "{pub_schema}".vendor_ledger_entries SET net_amount = 999.00 WHERE id = :id'),
                        {"id": ledger_entry.id},
                    )
            with pytest.raises(DBAPIError, match="append-only"):
                with db.begin_nested():
                    db.execute(
                        text(f'DELETE FROM "{pub_schema}".vendor_ledger_entries WHERE id = :id'),
                        {"id": ledger_entry.id},
                    )

            # 2. Create batch for order 1 & 2 and verify non-paid batch + item mutations & cancellation still work.
            batch_cancel, _ = create_payout_batch(
                db,
                admin_id=admin_id,
                restaurant_id=rest_id,
                idempotency_key=f"cancel-test-{uuid4()}",
            )
            db.flush()

            # Direct SQL UPDATE on a non-paid batch_item and non-paid batch is allowed.
            with db.begin_nested():
                db.execute(
                    text(
                        f'UPDATE "{pub_schema}".payout_batches SET admin_note = :note WHERE id = :id'
                    ),
                    {"note": "Checked before cancel", "id": batch_cancel.id},
                )
                db.execute(
                    text(
                        f'UPDATE "{pub_schema}".payout_batch_items SET is_active_reservation = is_active_reservation WHERE payout_batch_id = :id'
                    ),
                    {"id": batch_cancel.id},
                )

            # Cancellation works cleanly on pending_payment batch (deletes payout_batch_items).
            cancelled = fail_or_cancel_payout_batch(
                db,
                admin_id=admin_id,
                batch_id=batch_cancel.id,
                target_status=PayoutBatchStatus.CANCELLED,
                reason="Rechecking bank details",
            )
            assert cancelled.status == "cancelled"
            db.commit()

            # 3. Direct SQL UPDATE and DELETE on payout_audit_logs must fail.
            audit_id = db.execute(
                text(f'SELECT id FROM "{pub_schema}".payout_audit_logs WHERE payout_batch_id = :id LIMIT 1'),
                {"id": batch_cancel.id},
            ).scalar_one()
            with pytest.raises(DBAPIError, match="immutable"):
                with db.begin_nested():
                    db.execute(
                        text(f'UPDATE "{pub_schema}".payout_audit_logs SET action = \'tampered\' WHERE id = :id'),
                        {"id": audit_id},
                    )
            with pytest.raises(DBAPIError, match="immutable"):
                with db.begin_nested():
                    db.execute(
                        text(f'DELETE FROM "{pub_schema}".payout_audit_logs WHERE id = :id'),
                        {"id": audit_id},
                    )

            # 4. Legitimate pending_payment -> paid confirmation succeeds.
            paid_batch, _ = create_payout_batch(
                db,
                admin_id=admin_id,
                restaurant_id=rest_id,
                idempotency_key=f"pay-test-{uuid4()}",
            )
            paid_batch, _ = confirm_payout_batch_payment(
                db,
                admin_id=admin_id,
                batch_id=paid_batch.id,
                payment_method=PayoutPaymentMethod.UPI,
                payment_reference="UTR0023TEST999",
                paid_at=datetime.now(timezone.utc),
                admin_note="Settled via UPI",
            )
            db.commit()
            assert paid_batch.status == "paid"

            # 5. Once paid, direct SQL UPDATE and DELETE on payout_batches and payout_batch_items must fail.
            with pytest.raises(DBAPIError, match="immutable"):
                with db.begin_nested():
                    db.execute(
                        text(f'UPDATE "{pub_schema}".payout_batches SET total_amount = 1.00 WHERE id = :id'),
                        {"id": paid_batch.id},
                    )
            with pytest.raises(DBAPIError, match="immutable"):
                with db.begin_nested():
                    db.execute(
                        text(f'DELETE FROM "{pub_schema}".payout_batches WHERE id = :id'),
                        {"id": paid_batch.id},
                    )
            with pytest.raises(DBAPIError, match="cannot be modified or deleted"):
                with db.begin_nested():
                    db.execute(
                        text(
                            f'UPDATE "{pub_schema}".payout_batch_items SET is_active_reservation = false WHERE payout_batch_id = :id'
                        ),
                        {"id": paid_batch.id},
                    )
            with pytest.raises(DBAPIError, match="cannot be modified or deleted"):
                with db.begin_nested():
                    db.execute(
                        text(
                            f'DELETE FROM "{pub_schema}".payout_batch_items WHERE payout_batch_id = :id'
                        ),
                        {"id": paid_batch.id},
                    )

            # Verify no partial state occurred on paid batch.
            refreshed = db.get(PayoutBatch, paid_batch.id)
            assert refreshed is not None
            assert refreshed.total_amount == Decimal("380.00")
            assert refreshed.status == "paid"

            # 6. App-layer ORM before_update guard also blocks mutating a paid PayoutBatch.
            refreshed.admin_note = "Attempted ORM tamper"
            with pytest.raises(ValueError, match="immutable"):
                db.flush()
            db.rollback()


def test_migration_0024_paid_batch_item_reassignment_and_downgrade_postgres(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    cfg, script = _alembic_config_and_script()
    with _isolated_supabase_schemas(raw_url) as (scoped_engine, _admin, pub_schema, auth_schema, _rt_schema):
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_alembic_upgrade(
                conn,
                cfg,
                script,
                pub_schema=pub_schema,
                target_rev="0026_vendor_onboarding_fssai",
            )

        db_url = _validated_database_url(raw_url)
        app_engine = create_engine(
            db_url,
            pool_pre_ping=True,
            connect_args={"options": f"-c search_path={pub_schema},{auth_schema}"},
        )
        SessionLocal = sessionmaker(bind=app_engine, autoflush=False, autocommit=False, future=True)

        admin_id = uuid4()
        cust_id = uuid4()
        rest_id = uuid4()
        orders = [(uuid4(), f"BL-0024-{i}") for i in range(1, 6)]

        with SessionLocal() as db:
            db.execute(
                text(f'INSERT INTO "{auth_schema}".users (id) VALUES (:a), (:c)'),
                {"a": admin_id, "c": cust_id},
            )
            db.execute(
                text(f'UPDATE "{pub_schema}".profiles SET role = \'admin\' WHERE id = :a'),
                {"a": admin_id},
            )
            rest = Restaurant(
                id=rest_id,
                name="Trigger Guard Kitchen",
                slug=f"trigger-guard-{rest_id.hex[:8]}",
                vendor_type="restaurant",
                status=RestaurantStatus.APPROVED.value,
            )
            db.add(rest)
            db.flush()

            def _seed_earning(oid, num) -> VendorLedgerEntry:
                order = Order(
                    id=oid,
                    order_number=num,
                    customer_id=cust_id,
                    restaurant_id=rest_id,
                    idempotency_key=f"ik-{oid}",
                    idempotency_payload_hash="a" * 64,
                    order_status=OrderStatus.COMPLETED.value,
                    payment_status=PaymentStatus.SUCCESS.value,
                    subtotal=Decimal("200.00"),
                    total_amount=Decimal("200.00"),
                    commission_amount=Decimal("10.00"),
                    restaurant_amount=Decimal("190.00"),
                )
                db.add(order)
                db.flush()
                db.add(
                    Payment(
                        order_id=oid,
                        provider="razorpay",
                        provider_order_id=f"ord_{oid.hex[:10]}",
                        provider_payment_id=f"pay_{oid.hex[:10]}",
                        amount=Decimal("200.00"),
                        currency="INR",
                        provider_amount=Decimal("200.00"),
                        provider_currency="INR",
                        status=PaymentStatus.SUCCESS.value,
                        idempotency_key=f"pk-{oid}",
                    )
                )
                db.flush()
                entry = record_order_earning_if_eligible(db, oid)
                assert entry is not None
                return entry

            entry1 = _seed_earning(*orders[0])
            db.commit()

            # Paid batch 1 (order 1) via normal pending_payment -> paid workflow.
            paid_batch_1, _ = create_payout_batch(
                db,
                admin_id=admin_id,
                restaurant_id=rest_id,
                idempotency_key=f"paid-1-{uuid4()}",
            )
            paid_batch_1, _ = confirm_payout_batch_payment(
                db,
                admin_id=admin_id,
                batch_id=paid_batch_1.id,
                payment_method=PayoutPaymentMethod.UPI,
                payment_reference="UTR0024PAID1",
                paid_at=datetime.now(timezone.utc),
            )
            assert paid_batch_1.status == "paid"

            # Paid batch 2 (order 2).
            entry2 = _seed_earning(*orders[1])
            db.commit()
            paid_batch_2, _ = create_payout_batch(
                db,
                admin_id=admin_id,
                restaurant_id=rest_id,
                idempotency_key=f"paid-2-{uuid4()}",
            )
            paid_batch_2, _ = confirm_payout_batch_payment(
                db,
                admin_id=admin_id,
                batch_id=paid_batch_2.id,
                payment_method=PayoutPaymentMethod.UPI,
                payment_reference="UTR0024PAID2",
                paid_at=datetime.now(timezone.utc),
            )

            # Unpaid batch 1 (order 3).
            entry3 = _seed_earning(*orders[2])
            db.commit()
            unpaid_batch_1, _ = create_payout_batch(
                db,
                admin_id=admin_id,
                restaurant_id=rest_id,
                idempotency_key=f"unpaid-1-{uuid4()}",
            )
            unpaid_item = (
                db.query(PayoutBatchItem)
                .filter(PayoutBatchItem.payout_batch_id == unpaid_batch_1.id)
                .one()
            )
            paid_item_1 = (
                db.query(PayoutBatchItem)
                .filter(PayoutBatchItem.payout_batch_id == paid_batch_1.id)
                .one()
            )

            # Unpaid batch 2 (order 4) for cross-unpaid reassignment check, and unbatched entry5 (order 5).
            entry4 = _seed_earning(*orders[3])
            db.commit()
            unpaid_batch_2, _ = create_payout_batch(
                db,
                admin_id=admin_id,
                restaurant_id=rest_id,
                idempotency_key=f"unpaid-2-{uuid4()}",
            )
            entry5 = _seed_earning(*orders[4])
            db.commit()

            # 1. INSERT new payout item into a paid batch -> rejected.
            with pytest.raises(DBAPIError, match="inserted into or reassigned to a paid batch"):
                with db.begin_nested():
                    db.execute(
                        text(
                            f'INSERT INTO "{pub_schema}".payout_batch_items '
                            "(id, payout_batch_id, ledger_entry_id, restaurant_id, amount, is_active_reservation) "
                            "VALUES (:id, :bid, :lid, :rid, 190.00, true)"
                        ),
                        {"id": uuid4(), "bid": paid_batch_1.id, "lid": entry5.id, "rid": rest_id},
                    )

            # 2. INSERT new payout item into an unpaid batch -> allowed (rolled back after verification).
            with db.begin_nested():
                inserted_id = uuid4()
                db.execute(
                    text(
                        f'INSERT INTO "{pub_schema}".payout_batch_items '
                        "(id, payout_batch_id, ledger_entry_id, restaurant_id, amount, is_active_reservation) "
                        "VALUES (:id, :bid, :lid, :rid, 190.00, true)"
                    ),
                    {"id": inserted_id, "bid": unpaid_batch_1.id, "lid": entry5.id, "rid": rest_id},
                )
                count_inserted = db.execute(
                    text(f'SELECT COUNT(*) FROM "{pub_schema}".payout_batch_items WHERE id = :id'),
                    {"id": inserted_id},
                ).scalar_one()
                assert count_inserted == 1
                # 9. DELETE item from non-paid batch -> allowed.
                db.execute(
                    text(f'DELETE FROM "{pub_schema}".payout_batch_items WHERE id = :id'),
                    {"id": inserted_id},
                )

            # 3. UPDATE unpaid item's payout_batch_id to a paid batch -> rejected.
            with pytest.raises(DBAPIError, match="inserted into or reassigned to a paid batch"):
                with db.begin_nested():
                    db.execute(
                        text(
                            f'UPDATE "{pub_schema}".payout_batch_items '
                            "SET payout_batch_id = :paid_bid WHERE id = :id"
                        ),
                        {"paid_bid": paid_batch_1.id, "id": unpaid_item.id},
                    )

            # 4. UPDATE unpaid item into another unpaid batch -> allowed.
            with db.begin_nested() as sp:
                db.execute(
                    text(
                        f'UPDATE "{pub_schema}".payout_batch_items '
                        "SET payout_batch_id = :unpaid_bid WHERE id = :id"
                    ),
                    {"unpaid_bid": unpaid_batch_2.id, "id": unpaid_item.id},
                )
                moved_bid = db.execute(
                    text(f'SELECT payout_batch_id FROM "{pub_schema}".payout_batch_items WHERE id = :id'),
                    {"id": unpaid_item.id},
                ).scalar_one()
                assert moved_bid == unpaid_batch_2.id
                sp.rollback()

            # 5. UPDATE item in a paid batch without changing its batch ID -> rejected.
            with pytest.raises(DBAPIError, match="cannot be modified or deleted"):
                with db.begin_nested():
                    db.execute(
                        text(
                            f'UPDATE "{pub_schema}".payout_batch_items '
                            "SET amount = 1.00 WHERE id = :id"
                        ),
                        {"id": paid_item_1.id},
                    )

            # 6. UPDATE item from a paid batch to an unpaid batch -> rejected.
            with pytest.raises(DBAPIError, match="cannot be modified or deleted"):
                with db.begin_nested():
                    db.execute(
                        text(
                            f'UPDATE "{pub_schema}".payout_batch_items '
                            "SET payout_batch_id = :unpaid_bid WHERE id = :id"
                        ),
                        {"unpaid_bid": unpaid_batch_1.id, "id": paid_item_1.id},
                    )

            # 7. UPDATE item from one paid batch to another paid batch -> rejected.
            with pytest.raises(DBAPIError, match="cannot be modified or deleted"):
                with db.begin_nested():
                    db.execute(
                        text(
                            f'UPDATE "{pub_schema}".payout_batch_items '
                            "SET payout_batch_id = :other_paid_bid WHERE id = :id"
                        ),
                        {"other_paid_bid": paid_batch_2.id, "id": paid_item_1.id},
                    )

            # 8. DELETE item from a paid batch -> rejected.
            with pytest.raises(DBAPIError, match="cannot be modified or deleted"):
                with db.begin_nested():
                    db.execute(
                        text(f'DELETE FROM "{pub_schema}".payout_batch_items WHERE id = :id'),
                        {"id": paid_item_1.id},
                    )

            # 11. Cancellation cleanup on non-paid batch remains valid.
            cancelled = fail_or_cancel_payout_batch(
                db,
                admin_id=admin_id,
                batch_id=unpaid_batch_2.id,
                target_status=PayoutBatchStatus.CANCELLED,
                reason="Testing non-paid cancellation cleanup",
            )
            assert cancelled.status == "cancelled"
            db.commit()

            # Verify paid batch items are completely intact (no partial changes).
            paid_item_count = db.execute(
                text(
                    f'SELECT COUNT(*) FROM "{pub_schema}".payout_batch_items WHERE payout_batch_id = :bid'
                ),
                {"bid": paid_batch_1.id},
            ).scalar_one()
            assert paid_item_count == 1
            assert entry1.id is not None and entry2.id is not None and entry3.id is not None and entry4.id is not None
            paid_batch_1_id = paid_batch_1.id
            entry4_id = entry4.id
            entry5_id = entry5.id

        # 12 & 13. Downgrade 0024 -> 0023 restores 0023 trigger behavior, and re-upgrade restores 0024 protections.
        with scoped_engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            ctx = MigrationContext.configure(conn)
            ops = Operations(ctx)
            monkeypatch.setattr(_MIGRATION_0024, "op", ops)

            _MIGRATION_0024.downgrade()
            # Under 0023 trigger (BEFORE UPDATE OR DELETE), INSERT into paid batch is no longer blocked by trigger.
            conn.execute(
                text(
                    f'INSERT INTO "{pub_schema}".payout_batch_items '
                    "(id, payout_batch_id, ledger_entry_id, restaurant_id, amount, is_active_reservation) "
                    "VALUES (:id, :bid, :lid, :rid, 190.00, false)"
                ),
                {"id": uuid4(), "bid": paid_batch_1_id, "lid": entry5_id, "rid": rest_id},
            )

            # Re-upgrade 0023 -> 0024 restores BEFORE INSERT OR UPDATE OR DELETE protection.
            _MIGRATION_0024.upgrade()
            with pytest.raises(DBAPIError, match="inserted into or reassigned to a paid batch"):
                conn.execute(
                    text(
                        f'INSERT INTO "{pub_schema}".payout_batch_items '
                        "(id, payout_batch_id, ledger_entry_id, restaurant_id, amount, is_active_reservation) "
                        "VALUES (:id, :bid, :lid, :rid, 190.00, false)"
                    ),
                    {"id": uuid4(), "bid": paid_batch_1_id, "lid": entry4_id, "rid": rest_id},
                )
