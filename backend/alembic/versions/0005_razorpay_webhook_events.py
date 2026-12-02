"""Add durable Razorpay webhook event records.

Revision ID: 0005_razorpay_webhook_events
Revises: 0004_payment_attempt_safety
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0005_razorpay_webhook_events"
down_revision: Union[str, Sequence[str], None] = "0004_payment_attempt_safety"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "razorpay_webhook_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_id", sa.String(length=128), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("provider_payment_id", sa.String(length=128), nullable=True),
        sa.Column("provider_order_id", sa.String(length=128), nullable=True),
        sa.Column("provider_amount_paise", sa.BigInteger(), nullable=True),
        sa.Column("provider_currency", sa.String(length=3), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_reason", sa.String(length=128), nullable=True),
        sa.CheckConstraint(
            "length(event_id) > 0 AND length(event_id) <= 128",
            name="ck_razorpay_webhook_events_event_id_length",
        ),
        sa.CheckConstraint(
            "length(event_type) > 0 AND length(event_type) <= 100",
            name="ck_razorpay_webhook_events_event_type_length",
        ),
        sa.CheckConstraint(
            "length(payload_sha256) = 64",
            name="ck_razorpay_webhook_events_payload_sha256_length",
        ),
        sa.CheckConstraint(
            "provider_amount_paise IS NULL OR provider_amount_paise >= 0",
            name="ck_razorpay_webhook_events_amount_nonnegative",
        ),
        sa.CheckConstraint(
            "provider_currency IS NULL OR length(provider_currency) = 3",
            name="ck_razorpay_webhook_events_currency_length",
        ),
        sa.CheckConstraint(
            "outcome IN ('processed', 'ignored', 'reconciliation_required')",
            name="ck_razorpay_webhook_events_outcome",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("event_id", name="uq_razorpay_webhook_events_event_id"),
    )
    op.create_index(
        "ix_razorpay_webhook_events_provider_payment_id",
        "razorpay_webhook_events",
        ["provider_payment_id"],
    )
    op.create_index(
        "ix_razorpay_webhook_events_provider_order_id",
        "razorpay_webhook_events",
        ["provider_order_id"],
    )
    op.create_index(
        "ix_razorpay_webhook_events_received_at",
        "razorpay_webhook_events",
        ["received_at"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(
            sa.text(
                "LOCK TABLE razorpay_webhook_events IN ACCESS EXCLUSIVE MODE"
            )
        )

    has_events = bind.execute(
        sa.text("SELECT EXISTS (SELECT 1 FROM razorpay_webhook_events)")
    ).scalar()
    if has_events:
        raise RuntimeError(
            "Refusing downgrade: razorpay_webhook_events contains webhook event "
            "records that would be lost."
        )

    op.drop_index(
        "ix_razorpay_webhook_events_received_at",
        table_name="razorpay_webhook_events",
    )
    op.drop_index(
        "ix_razorpay_webhook_events_provider_order_id",
        table_name="razorpay_webhook_events",
    )
    op.drop_index(
        "ix_razorpay_webhook_events_provider_payment_id",
        table_name="razorpay_webhook_events",
    )
    op.drop_table("razorpay_webhook_events")
