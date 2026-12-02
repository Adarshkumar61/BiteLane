"""Add payment attempt and commission posting safety.

Revision ID: 0004_payment_attempt_safety
Revises: 0003_order_idempotency
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0004_payment_attempt_safety"
down_revision: Union[str, Sequence[str], None] = "0003_order_idempotency"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_ORDER_STATUSES = (
    "'pending_acceptance', 'accepted', 'preparing', 'ready_for_pickup', "
    "'completed', 'rejected', 'cancelled', 'expired'"
)


def upgrade() -> None:
    op.drop_constraint("ck_orders_order_status", "orders", type_="check")
    op.create_check_constraint(
        "ck_orders_order_status",
        "orders",
        f"order_status IN ({_ORDER_STATUSES})",
    )
    op.drop_constraint("ck_orders_payment_status", "orders", type_="check")
    op.alter_column(
        "orders",
        "payment_status",
        existing_type=sa.String(length=16),
        type_=sa.String(length=32),
        existing_nullable=False,
        existing_server_default="pending",
    )
    op.create_check_constraint(
        "ck_orders_payment_status",
        "orders",
        "payment_status IN ('pending', 'success', 'failed', 'refunded', "
        "'reconciliation_required')",
    )
    op.drop_constraint(
        "ck_order_status_history_old_status",
        "order_status_history",
        type_="check",
    )
    op.create_check_constraint(
        "ck_order_status_history_old_status",
        "order_status_history",
        f"old_status IS NULL OR old_status IN ({_ORDER_STATUSES})",
    )
    op.drop_constraint(
        "ck_order_status_history_new_status",
        "order_status_history",
        type_="check",
    )
    op.create_check_constraint(
        "ck_order_status_history_new_status",
        "order_status_history",
        f"new_status IN ({_ORDER_STATUSES})",
    )

    op.drop_constraint("ck_payments_status", "payments", type_="check")
    op.create_check_constraint(
        "ck_payments_status",
        "payments",
        "status IN ('pending', 'success', 'failed', 'refunded', 'expired', "
        "'late_captured')",
    )
    op.add_column(
        "payments",
        sa.Column("idempotency_payload_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "payments",
        sa.Column("provider_amount", sa.Numeric(precision=14, scale=2), nullable=True),
    )
    op.add_column(
        "payments",
        sa.Column("provider_currency", sa.String(length=3), nullable=True),
    )
    op.add_column(
        "payments",
        sa.Column("provider_receipt", sa.String(length=40), nullable=True),
    )
    op.create_check_constraint(
        "ck_payments_idempotency_hash_length",
        "payments",
        "idempotency_payload_hash IS NULL OR "
        "length(idempotency_payload_hash) = 64",
    )
    op.create_check_constraint(
        "ck_payments_provider_amount_nonnegative",
        "payments",
        "provider_amount IS NULL OR provider_amount >= 0",
    )
    op.create_check_constraint(
        "ck_payments_provider_receipt_length",
        "payments",
        "provider_receipt IS NULL OR "
        "(length(provider_receipt) > 0 AND length(provider_receipt) <= 40)",
    )
    op.create_unique_constraint(
        "uq_payments_provider_receipt",
        "payments",
        ["provider_receipt"],
    )
    op.create_index(
        "uq_payments_one_pending_or_success_per_order",
        "payments",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('pending', 'success')"),
        sqlite_where=sa.text("status IN ('pending', 'success')"),
    )

    op.add_column(
        "commission_ledger",
        sa.Column("payment_id", sa.Uuid(), nullable=True),
    )
    op.create_foreign_key(
        "fk_commission_ledger_payment_id",
        "commission_ledger",
        "payments",
        ["payment_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_unique_constraint(
        "uq_commission_ledger_payment_id",
        "commission_ledger",
        ["payment_id"],
    )


def downgrade() -> None:
    has_phase_3d2b_status = op.get_bind().execute(
        sa.text(
            "SELECT 1 FROM orders "
            "WHERE order_status = 'expired' "
            "OR payment_status = 'reconciliation_required' "
            "UNION ALL "
            "SELECT 1 FROM order_status_history "
            "WHERE old_status = 'expired' OR new_status = 'expired' "
            "UNION ALL "
            "SELECT 1 FROM payments "
            "WHERE status IN ('expired', 'late_captured') "
            "UNION ALL "
            "SELECT 1 FROM payments "
            "WHERE idempotency_payload_hash IS NOT NULL "
            "OR provider_amount IS NOT NULL "
            "OR provider_currency IS NOT NULL "
            "OR provider_receipt IS NOT NULL "
            "UNION ALL "
            "SELECT 1 FROM commission_ledger "
            "WHERE payment_id IS NOT NULL "
            "LIMIT 1"
        )
    ).first()
    if has_phase_3d2b_status is not None:
        raise RuntimeError(
            "Cannot downgrade while Phase 3D-2B payment states are in use."
        )

    op.drop_constraint(
        "uq_commission_ledger_payment_id",
        "commission_ledger",
        type_="unique",
    )
    op.drop_constraint(
        "fk_commission_ledger_payment_id",
        "commission_ledger",
        type_="foreignkey",
    )
    op.drop_column("commission_ledger", "payment_id")

    op.drop_index(
        "uq_payments_one_pending_or_success_per_order",
        table_name="payments",
    )
    op.drop_constraint(
        "ck_payments_provider_amount_nonnegative",
        "payments",
        type_="check",
    )
    op.drop_constraint(
        "uq_payments_provider_receipt",
        "payments",
        type_="unique",
    )
    op.drop_constraint(
        "ck_payments_provider_receipt_length",
        "payments",
        type_="check",
    )
    op.drop_constraint(
        "ck_payments_idempotency_hash_length",
        "payments",
        type_="check",
    )
    op.drop_column("payments", "provider_currency")
    op.drop_column("payments", "provider_receipt")
    op.drop_column("payments", "provider_amount")
    op.drop_column("payments", "idempotency_payload_hash")
    op.drop_constraint("ck_payments_status", "payments", type_="check")
    op.create_check_constraint(
        "ck_payments_status",
        "payments",
        "status IN ('pending', 'success', 'failed', 'refunded')",
    )

    op.drop_constraint(
        "ck_order_status_history_new_status",
        "order_status_history",
        type_="check",
    )
    op.create_check_constraint(
        "ck_order_status_history_new_status",
        "order_status_history",
        "new_status IN ('pending_acceptance', 'accepted', 'preparing', "
        "'ready_for_pickup', 'completed', 'rejected', 'cancelled')",
    )
    op.drop_constraint(
        "ck_order_status_history_old_status",
        "order_status_history",
        type_="check",
    )
    op.create_check_constraint(
        "ck_order_status_history_old_status",
        "order_status_history",
        "old_status IS NULL OR old_status IN ('pending_acceptance', 'accepted', "
        "'preparing', 'ready_for_pickup', 'completed', 'rejected', 'cancelled')",
    )
    op.drop_constraint("ck_orders_order_status", "orders", type_="check")
    op.create_check_constraint(
        "ck_orders_order_status",
        "orders",
        "order_status IN ('pending_acceptance', 'accepted', 'preparing', "
        "'ready_for_pickup', 'completed', 'rejected', 'cancelled')",
    )
    op.drop_constraint("ck_orders_payment_status", "orders", type_="check")
    op.create_check_constraint(
        "ck_orders_payment_status",
        "orders",
        "payment_status IN ('pending', 'success', 'failed', 'refunded')",
    )
    op.alter_column(
        "orders",
        "payment_status",
        existing_type=sa.String(length=32),
        type_=sa.String(length=16),
        existing_nullable=False,
        existing_server_default="pending",
    )
