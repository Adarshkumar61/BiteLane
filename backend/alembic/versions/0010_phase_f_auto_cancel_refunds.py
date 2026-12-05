"""Add paid_at on orders and retry/lease/source columns on refunds for Phase F.

Revision ID: 0010_phase_f_auto_cancel_refunds
Revises: 0009_pickup_verification_security
Create Date: 2026-12-05

Historical backfill policy:
- Historical pre-0010 orders keep paid_at NULL rather than fabricating a timestamp from
  created_at or updated_at. Only newly verified captured payments set paid_at.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0010_phase_f_auto_cancel_refunds"
down_revision: Union[str, Sequence[str], None] = "0009_pickup_verification_security"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("orders") as batch_op:
        batch_op.add_column(
            sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        )
        batch_op.add_column(
            sa.Column("cancellation_reason", sa.String(length=500), nullable=True),
        )
        batch_op.add_column(
            sa.Column("reconciliation_reason", sa.String(length=128), nullable=True),
        )

    op.create_index(
        "ix_orders_auto_cancel_due",
        "orders",
        ["paid_at"],
        postgresql_where=sa.text(
            "order_status = 'pending_acceptance' "
            "AND payment_status = 'success' "
            "AND paid_at IS NOT NULL"
        ),
        sqlite_where=sa.text(
            "order_status = 'pending_acceptance' "
            "AND payment_status = 'success' "
            "AND paid_at IS NOT NULL"
        ),
    )

    with op.batch_alter_table("refunds") as batch_op:
        batch_op.alter_column(
            "initiated_by",
            existing_type=sa.Uuid(),
            nullable=True,
        )
        batch_op.add_column(
            sa.Column(
                "source",
                sa.String(length=32),
                nullable=False,
                server_default="restaurant_rejection",
            ),
        )
        batch_op.add_column(
            sa.Column(
                "attempt_count",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
        )
        batch_op.add_column(
            sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        )
        batch_op.add_column(
            sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        )
        batch_op.add_column(
            sa.Column("lease_token", sa.Uuid(), nullable=True),
        )
        batch_op.add_column(
            sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        )
        batch_op.create_check_constraint(
            "ck_refunds_source",
            "source IN ('restaurant_rejection', 'auto_cancel_timeout', 'admin_manual')",
        )
        batch_op.create_check_constraint(
            "ck_refunds_actor_or_system_source",
            "(initiated_by IS NOT NULL) OR (source = 'auto_cancel_timeout')",
        )
        batch_op.create_check_constraint(
            "ck_refunds_attempt_count_nonnegative",
            "attempt_count >= 0",
        )
        batch_op.create_check_constraint(
            "ck_refunds_lease_fields_paired",
            "(lease_token IS NULL AND lease_expires_at IS NULL) "
            "OR (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
        )

    op.create_index(
        "ix_refunds_pending_due",
        "refunds",
        ["next_attempt_at", "lease_expires_at"],
        postgresql_where=sa.text("status = 'pending'"),
        sqlite_where=sa.text("status = 'pending'"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("LOCK TABLE orders, refunds IN ACCESS EXCLUSIVE MODE"))

    has_order_phase_f_data = bind.execute(
        sa.text(
            "SELECT 1 FROM orders "
            "WHERE paid_at IS NOT NULL "
            "OR cancellation_reason IS NOT NULL "
            "OR reconciliation_reason IS NOT NULL "
            "LIMIT 1"
        )
    ).first()
    if has_order_phase_f_data is not None:
        raise RuntimeError(
            "Refusing downgrade: order paid_at or cancellation data would be lost."
        )

    has_refund_phase_f_data = bind.execute(
        sa.text(
            "SELECT 1 FROM refunds "
            "WHERE initiated_by IS NULL "
            "OR source <> 'restaurant_rejection' "
            "OR attempt_count > 0 "
            "OR last_attempt_at IS NOT NULL "
            "OR next_attempt_at IS NOT NULL "
            "OR lease_token IS NOT NULL "
            "OR lease_expires_at IS NOT NULL "
            "LIMIT 1"
        )
    ).first()
    if has_refund_phase_f_data is not None:
        raise RuntimeError(
            "Refusing downgrade: refund source, retry, or lease data would be lost."
        )

    op.drop_index("ix_refunds_pending_due", table_name="refunds")

    with op.batch_alter_table("refunds") as batch_op:
        batch_op.drop_constraint("ck_refunds_lease_fields_paired", type_="check")
        batch_op.drop_constraint("ck_refunds_attempt_count_nonnegative", type_="check")
        batch_op.drop_constraint("ck_refunds_actor_or_system_source", type_="check")
        batch_op.drop_constraint("ck_refunds_source", type_="check")
        batch_op.drop_column("lease_expires_at")
        batch_op.drop_column("lease_token")
        batch_op.drop_column("next_attempt_at")
        batch_op.drop_column("last_attempt_at")
        batch_op.drop_column("attempt_count")
        batch_op.drop_column("source")
        batch_op.alter_column(
            "initiated_by",
            existing_type=sa.Uuid(),
            nullable=False,
        )

    op.drop_index("ix_orders_auto_cancel_due", table_name="orders")

    with op.batch_alter_table("orders") as batch_op:
        batch_op.drop_column("reconciliation_reason")
        batch_op.drop_column("cancellation_reason")
        batch_op.drop_column("paid_at")
