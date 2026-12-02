"""Persist customer-scoped order creation idempotency.

Revision ID: 0003_order_idempotency
Revises: 0002_auth_profile
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0003_order_idempotency"
down_revision: Union[str, Sequence[str], None] = "0002_auth_profile"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "orders",
        sa.Column("idempotency_key", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "orders",
        sa.Column("idempotency_payload_hash", sa.String(length=64), nullable=True),
    )
    op.create_check_constraint(
        "ck_orders_idempotency_fields_paired",
        "orders",
        "(idempotency_key IS NULL AND idempotency_payload_hash IS NULL) OR "
        "(idempotency_key IS NOT NULL AND idempotency_payload_hash IS NOT NULL)",
    )
    op.create_check_constraint(
        "ck_orders_idempotency_hash_length",
        "orders",
        "idempotency_payload_hash IS NULL OR length(idempotency_payload_hash) = 64",
    )
    op.create_unique_constraint(
        "uq_orders_customer_idempotency_key",
        "orders",
        ["customer_id", "idempotency_key"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_orders_customer_idempotency_key",
        "orders",
        type_="unique",
    )
    op.drop_constraint(
        "ck_orders_idempotency_hash_length",
        "orders",
        type_="check",
    )
    op.drop_constraint(
        "ck_orders_idempotency_fields_paired",
        "orders",
        type_="check",
    )
    op.drop_column("orders", "idempotency_payload_hash")
    op.drop_column("orders", "idempotency_key")
