"""Add full-refund lifecycle support.

Revision ID: 0006_refund_lifecycle
Revises: 0005_razorpay_webhook_events
Create Date: 2026-12-03
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0006_refund_lifecycle"
down_revision: Union[str, Sequence[str], None] = "0005_razorpay_webhook_events"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "refunds",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("payment_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("provider_refund_id", sa.String(length=128), nullable=True),
        sa.Column("amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column(
            "currency",
            sa.String(length=3),
            server_default="INR",
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default="pending",
            nullable=False,
        ),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column("initiated_by", sa.Uuid(), nullable=False),
        sa.Column("provider_idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("provider_status", sa.String(length=32), nullable=True),
        sa.Column("provider_error_code", sa.String(length=64), nullable=True),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint("amount > 0", name="ck_refunds_amount_positive"),
        sa.CheckConstraint("currency = 'INR'", name="ck_refunds_currency_inr"),
        sa.CheckConstraint(
            "status IN ('pending', 'processed', 'failed', "
            "'reconciliation_required')",
            name="ck_refunds_status",
        ),
        sa.CheckConstraint(
            "provider_status IS NULL OR provider_status IN "
            "('created', 'pending', 'processed', 'failed')",
            name="ck_refunds_provider_status",
        ),
        sa.CheckConstraint(
            "length(reason) > 0 AND length(reason) <= 500",
            name="ck_refunds_reason_length",
        ),
        sa.CheckConstraint(
            "length(provider_idempotency_key) > 0 "
            "AND length(provider_idempotency_key) <= 128",
            name="ck_refunds_idempotency_key_length",
        ),
        sa.CheckConstraint(
            "provider_refund_id IS NULL OR "
            "(length(provider_refund_id) > 0 AND length(provider_refund_id) <= 128)",
            name="ck_refunds_provider_refund_id_length",
        ),
        sa.CheckConstraint(
            "provider_error_code IS NULL OR length(provider_error_code) <= 64",
            name="ck_refunds_provider_error_code_length",
        ),
        sa.ForeignKeyConstraint(
            ["payment_id"],
            ["payments.id"],
            name="fk_refunds_payment_id_payments",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_refunds_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["initiated_by"],
            ["profiles.id"],
            name="fk_refunds_initiated_by_profiles",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("payment_id", name="uq_refunds_payment_id"),
        sa.UniqueConstraint(
            "provider_refund_id",
            name="uq_refunds_provider_refund_id",
        ),
        sa.UniqueConstraint(
            "provider_idempotency_key",
            name="uq_refunds_provider_idempotency_key",
        ),
    )
    op.create_index("ix_refunds_order_id", "refunds", ["order_id"])
    op.create_index("ix_refunds_status", "refunds", ["status"])

    with op.batch_alter_table("commission_ledger") as batch_op:
        batch_op.add_column(sa.Column("refund_id", sa.Uuid(), nullable=True))
        batch_op.create_foreign_key(
            "fk_commission_ledger_refund_id_refunds",
            "refunds",
            ["refund_id"],
            ["id"],
            ondelete="RESTRICT",
        )
        batch_op.create_unique_constraint(
            "uq_commission_ledger_refund_id",
            ["refund_id"],
        )
        batch_op.create_check_constraint(
            "ck_commission_ledger_entry_type",
            "entry_type IN ('commission', 'commission_reversal')",
        )
        batch_op.create_check_constraint(
            "ck_commission_ledger_refund_linkage",
            "(entry_type = 'commission' AND refund_id IS NULL) OR "
            "(entry_type = 'commission_reversal' AND refund_id IS NOT NULL "
            "AND payment_id IS NULL)",
        )

    with op.batch_alter_table("razorpay_webhook_events") as batch_op:
        batch_op.add_column(
            sa.Column("provider_refund_id", sa.String(length=128), nullable=True)
        )
        batch_op.add_column(
            sa.Column(
                "provider_refund_amount_paise",
                sa.BigInteger(),
                nullable=True,
            )
        )
        batch_op.add_column(
            sa.Column("provider_refund_currency", sa.String(length=3), nullable=True)
        )
        batch_op.add_column(
            sa.Column("provider_refund_status", sa.String(length=32), nullable=True)
        )
        batch_op.create_check_constraint(
            "ck_razorpay_webhook_events_refund_amount_nonnegative",
            "provider_refund_amount_paise IS NULL "
            "OR provider_refund_amount_paise >= 0",
        )
        batch_op.create_check_constraint(
            "ck_razorpay_webhook_events_refund_currency_length",
            "provider_refund_currency IS NULL "
            "OR length(provider_refund_currency) = 3",
        )
        batch_op.create_check_constraint(
            "ck_razorpay_webhook_events_refund_id_length",
            "provider_refund_id IS NULL OR "
            "(length(provider_refund_id) > 0 AND length(provider_refund_id) <= 128)",
        )
        batch_op.create_check_constraint(
            "ck_razorpay_webhook_events_refund_status_length",
            "provider_refund_status IS NULL OR "
            "(length(provider_refund_status) > 0 "
            "AND length(provider_refund_status) <= 32)",
        )
    op.create_index(
        "ix_razorpay_webhook_events_provider_refund_id",
        "razorpay_webhook_events",
        ["provider_refund_id"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(
            sa.text(
                "LOCK TABLE razorpay_webhook_events, refunds, commission_ledger "
                "IN ACCESS EXCLUSIVE MODE"
            )
        )

    has_refund_data = bind.execute(
        sa.text(
            "SELECT 1 FROM refunds "
            "UNION ALL "
            "SELECT 1 FROM commission_ledger "
            "WHERE refund_id IS NOT NULL OR entry_type = 'commission_reversal' "
            "UNION ALL "
            "SELECT 1 FROM razorpay_webhook_events "
            "WHERE provider_refund_id IS NOT NULL "
            "OR provider_refund_amount_paise IS NOT NULL "
            "OR provider_refund_currency IS NOT NULL "
            "OR provider_refund_status IS NOT NULL "
            "LIMIT 1"
        )
    ).first()
    if has_refund_data is not None:
        raise RuntimeError(
            "Refusing downgrade: refund or refund-webhook data would be lost."
        )

    op.drop_index(
        "ix_razorpay_webhook_events_provider_refund_id",
        table_name="razorpay_webhook_events",
    )
    with op.batch_alter_table("razorpay_webhook_events") as batch_op:
        batch_op.drop_constraint(
            "ck_razorpay_webhook_events_refund_status_length",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_razorpay_webhook_events_refund_id_length",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_razorpay_webhook_events_refund_currency_length",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_razorpay_webhook_events_refund_amount_nonnegative",
            type_="check",
        )
        batch_op.drop_column("provider_refund_status")
        batch_op.drop_column("provider_refund_currency")
        batch_op.drop_column("provider_refund_amount_paise")
        batch_op.drop_column("provider_refund_id")

    with op.batch_alter_table("commission_ledger") as batch_op:
        batch_op.drop_constraint(
            "ck_commission_ledger_refund_linkage",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_commission_ledger_entry_type",
            type_="check",
        )
        batch_op.drop_constraint(
            "uq_commission_ledger_refund_id",
            type_="unique",
        )
        batch_op.drop_constraint(
            "fk_commission_ledger_refund_id_refunds",
            type_="foreignkey",
        )
        batch_op.drop_column("refund_id")

    op.drop_index("ix_refunds_status", table_name="refunds")
    op.drop_index("ix_refunds_order_id", table_name="refunds")
    op.drop_table("refunds")
