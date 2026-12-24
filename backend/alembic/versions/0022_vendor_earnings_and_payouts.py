"""Add Phase M vendor earnings ledger, manual payout batches, reservations, and audit logs.

Revision ID: 0022_vendor_earnings_and_payouts
Revises: 0021_single_vendor_owner_lock
Create Date: 2026-12-23
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0022_vendor_earnings_and_payouts"
down_revision: Union[str, Sequence[str], None] = "0021_single_vendor_owner_lock"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NEW_TABLES = (
    "vendor_ledger_entries",
    "payout_batches",
    "payout_batch_items",
    "payout_audit_logs",
)


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    op.create_table(
        "vendor_ledger_entries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("restaurant_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("refund_id", sa.Uuid(), nullable=True),
        sa.Column("entry_type", sa.String(length=32), nullable=False),
        sa.Column("gross_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("commission_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("net_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), server_default="INR", nullable=False),
        sa.Column("source_event", sa.String(length=64), nullable=False),
        sa.Column("description", sa.String(length=300), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "entry_type IN ('order_earning', 'refund_adjustment', 'manual_adjustment')",
            name="ck_vendor_ledger_entry_type",
        ),
        sa.CheckConstraint("currency = 'INR'", name="ck_vendor_ledger_currency_inr"),
        sa.CheckConstraint(
            "gross_amount - commission_amount = net_amount",
            name="ck_vendor_ledger_net_equals_gross_minus_commission",
        ),
        sa.CheckConstraint(
            "(entry_type <> 'order_earning') OR ("
            "order_id IS NOT NULL AND refund_id IS NULL "
            "AND gross_amount >= 0 AND commission_amount >= 0 AND net_amount >= 0)",
            name="ck_vendor_ledger_order_earning_shape",
        ),
        sa.CheckConstraint(
            "(entry_type <> 'refund_adjustment') OR ("
            "order_id IS NOT NULL AND refund_id IS NOT NULL "
            "AND gross_amount <= 0 AND commission_amount <= 0 AND net_amount <= 0 "
            "AND reason IS NOT NULL AND length(trim(reason)) > 0)",
            name="ck_vendor_ledger_refund_adjustment_shape",
        ),
        sa.CheckConstraint(
            "(entry_type <> 'manual_adjustment') OR ("
            "net_amount <> 0 AND created_by IS NOT NULL "
            "AND reason IS NOT NULL AND length(trim(reason)) > 0)",
            name="ck_vendor_ledger_manual_adjustment_shape",
        ),
        sa.CheckConstraint(
            "length(source_event) > 0 AND length(source_event) <= 64",
            name="ck_vendor_ledger_source_event_length",
        ),
        sa.ForeignKeyConstraint(["created_by"], ["profiles.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["refund_id"], ["refunds.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "uq_vendor_ledger_order_earning",
        "vendor_ledger_entries",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("entry_type = 'order_earning'"),
        sqlite_where=sa.text("entry_type = 'order_earning'"),
    )
    op.create_index(
        "uq_vendor_ledger_refund_adjustment",
        "vendor_ledger_entries",
        ["refund_id"],
        unique=True,
        postgresql_where=sa.text("entry_type = 'refund_adjustment'"),
        sqlite_where=sa.text("entry_type = 'refund_adjustment'"),
    )
    op.create_index(
        "ix_vendor_ledger_restaurant_created_at",
        "vendor_ledger_entries",
        ["restaurant_id", "created_at"],
    )
    op.create_index("ix_vendor_ledger_order_id", "vendor_ledger_entries", ["order_id"])
    op.create_index("ix_vendor_ledger_refund_id", "vendor_ledger_entries", ["refund_id"])

    op.create_table(
        "payout_batches",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("batch_reference", sa.String(length=64), nullable=False),
        sa.Column("restaurant_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=24), server_default="pending_payment", nullable=False),
        sa.Column("gross_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("commission_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("adjustment_amount", sa.Numeric(precision=14, scale=2), server_default="0.00", nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=3), server_default="INR", nullable=False),
        sa.Column("order_count", sa.Integer(), nullable=False),
        sa.Column("entry_count", sa.Integer(), nullable=False),
        sa.Column("payment_method", sa.String(length=24), nullable=True),
        sa.Column("payment_reference", sa.String(length=128), nullable=True),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("admin_note", sa.String(length=500), nullable=True),
        sa.Column("failure_reason", sa.String(length=500), nullable=True),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column("confirmed_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "status IN ('draft', 'pending_payment', 'paid', 'failed', 'cancelled')",
            name="ck_payout_batches_status",
        ),
        sa.CheckConstraint("currency = 'INR'", name="ck_payout_batches_currency_inr"),
        sa.CheckConstraint("total_amount > 0", name="ck_payout_batches_total_positive"),
        sa.CheckConstraint("order_count >= 0", name="ck_payout_batches_order_count_nonnegative"),
        sa.CheckConstraint("entry_count > 0", name="ck_payout_batches_entry_count_positive"),
        sa.CheckConstraint(
            "payment_method IS NULL OR payment_method IN ('upi', 'bank_transfer')",
            name="ck_payout_batches_payment_method",
        ),
        sa.CheckConstraint(
            "(status <> 'paid') OR ("
            "payment_method IS NOT NULL "
            "AND payment_reference IS NOT NULL AND length(trim(payment_reference)) > 0 "
            "AND paid_at IS NOT NULL AND confirmed_by IS NOT NULL)",
            name="ck_payout_batches_paid_fields_required",
        ),
        sa.CheckConstraint(
            "length(batch_reference) > 0 AND length(batch_reference) <= 64",
            name="ck_payout_batches_reference_length",
        ),
        sa.CheckConstraint(
            "length(idempotency_key) > 0 AND length(idempotency_key) <= 128",
            name="ck_payout_batches_idempotency_length",
        ),
        sa.ForeignKeyConstraint(["confirmed_by"], ["profiles.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["created_by"], ["profiles.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("batch_reference", name="uq_payout_batches_batch_reference"),
        sa.UniqueConstraint("idempotency_key", name="uq_payout_batches_idempotency_key"),
    )
    op.create_index(
        "uq_payout_batches_payment_reference",
        "payout_batches",
        [sa.text("lower(payment_reference)")],
        unique=True,
        postgresql_where=sa.text("payment_reference IS NOT NULL AND status = 'paid'"),
        sqlite_where=sa.text("payment_reference IS NOT NULL AND status = 'paid'"),
    )
    op.create_index(
        "ix_payout_batches_restaurant_created_at",
        "payout_batches",
        ["restaurant_id", "created_at"],
    )
    op.create_index(
        "ix_payout_batches_status_created_at",
        "payout_batches",
        ["status", "created_at"],
    )

    op.create_table(
        "payout_batch_items",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("payout_batch_id", sa.Uuid(), nullable=False),
        sa.Column("ledger_entry_id", sa.Uuid(), nullable=False),
        sa.Column("restaurant_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("is_active_reservation", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["ledger_entry_id"], ["vendor_ledger_entries.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["payout_batch_id"], ["payout_batches.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "payout_batch_id",
            "ledger_entry_id",
            name="uq_payout_batch_items_batch_entry",
        ),
    )
    op.create_index(
        "uq_payout_batch_items_active_ledger_entry",
        "payout_batch_items",
        ["ledger_entry_id"],
        unique=True,
        postgresql_where=sa.text("is_active_reservation = true"),
        sqlite_where=sa.text("is_active_reservation = 1"),
    )
    op.create_index("ix_payout_batch_items_batch_id", "payout_batch_items", ["payout_batch_id"])
    op.create_index("ix_payout_batch_items_restaurant_id", "payout_batch_items", ["restaurant_id"])

    op.create_table(
        "payout_audit_logs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("payout_batch_id", sa.Uuid(), nullable=True),
        sa.Column("restaurant_id", sa.Uuid(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("previous_status", sa.String(length=24), nullable=True),
        sa.Column("new_status", sa.String(length=24), nullable=True),
        sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=True),
        sa.Column("payment_reference", sa.String(length=128), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column("details_json", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(
            "length(action) > 0 AND length(action) <= 64",
            name="ck_payout_audit_logs_action_length",
        ),
        sa.ForeignKeyConstraint(["actor_id"], ["profiles.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["payout_batch_id"], ["payout_batches.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["restaurant_id"], ["restaurants.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_payout_audit_logs_batch_created_at",
        "payout_audit_logs",
        ["payout_batch_id", "created_at"],
    )
    op.create_index(
        "ix_payout_audit_logs_restaurant_created_at",
        "payout_audit_logs",
        ["restaurant_id", "created_at"],
    )

    if _is_postgresql():
        for table_name in _NEW_TABLES:
            op.execute(sa.text(f"ALTER TABLE public.{table_name} ENABLE ROW LEVEL SECURITY"))
            op.execute(
                sa.text(
                    f"REVOKE ALL ON TABLE public.{table_name} FROM PUBLIC, anon, authenticated"
                )
            )


def downgrade() -> None:
    if _is_postgresql():
        for table_name in reversed(_NEW_TABLES):
            op.execute(sa.text(f"ALTER TABLE public.{table_name} DISABLE ROW LEVEL SECURITY"))

    op.drop_index("ix_payout_audit_logs_restaurant_created_at", table_name="payout_audit_logs")
    op.drop_index("ix_payout_audit_logs_batch_created_at", table_name="payout_audit_logs")
    op.drop_table("payout_audit_logs")

    op.drop_index("ix_payout_batch_items_restaurant_id", table_name="payout_batch_items")
    op.drop_index("ix_payout_batch_items_batch_id", table_name="payout_batch_items")
    op.drop_index("uq_payout_batch_items_active_ledger_entry", table_name="payout_batch_items")
    op.drop_table("payout_batch_items")

    op.drop_index("ix_payout_batches_status_created_at", table_name="payout_batches")
    op.drop_index("ix_payout_batches_restaurant_created_at", table_name="payout_batches")
    op.drop_index("uq_payout_batches_payment_reference", table_name="payout_batches")
    op.drop_table("payout_batches")

    op.drop_index("ix_vendor_ledger_refund_id", table_name="vendor_ledger_entries")
    op.drop_index("ix_vendor_ledger_order_id", table_name="vendor_ledger_entries")
    op.drop_index("ix_vendor_ledger_restaurant_created_at", table_name="vendor_ledger_entries")
    op.drop_index("uq_vendor_ledger_refund_adjustment", table_name="vendor_ledger_entries")
    op.drop_index("uq_vendor_ledger_order_earning", table_name="vendor_ledger_entries")
    op.drop_table("vendor_ledger_entries")
