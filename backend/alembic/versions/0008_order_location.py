"""Add order pickup location fields for campus and outside-campus orders.

Revision ID: 0008_order_location
Revises: 0007_verified_phone_auth
Create Date: 2026-12-05
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0008_order_location"
down_revision: Union[str, Sequence[str], None] = "0007_verified_phone_auth"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("orders") as batch_op:
        batch_op.add_column(
            sa.Column("order_location_type", sa.String(length=16), nullable=True),
        )
        batch_op.add_column(
            sa.Column("customer_location", sa.String(length=500), nullable=True),
        )
        batch_op.create_check_constraint(
            "ck_orders_order_location_type",
            "order_location_type IS NULL OR order_location_type IN ('campus', 'outside')",
        )
        batch_op.create_check_constraint(
            "ck_orders_customer_location_nonblank",
            "customer_location IS NULL OR (length(trim(customer_location)) > 0 "
            "AND length(customer_location) <= 500)",
        )
        batch_op.create_check_constraint(
            "ck_orders_location_fields_paired",
            "(order_location_type IS NULL AND customer_location IS NULL) "
            "OR (order_location_type IS NOT NULL AND customer_location IS NOT NULL)",
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("LOCK TABLE orders IN ACCESS EXCLUSIVE MODE"))

    has_location_data = bind.execute(
        sa.text(
            "SELECT 1 FROM orders "
            "WHERE order_location_type IS NOT NULL "
            "OR customer_location IS NOT NULL "
            "LIMIT 1"
        )
    ).first()
    if has_location_data is not None:
        raise RuntimeError(
            "Refusing downgrade: order location data would be lost."
        )

    with op.batch_alter_table("orders") as batch_op:
        batch_op.drop_constraint("ck_orders_location_fields_paired", type_="check")
        batch_op.drop_constraint("ck_orders_customer_location_nonblank", type_="check")
        batch_op.drop_constraint("ck_orders_order_location_type", type_="check")
        batch_op.drop_column("customer_location")
        batch_op.drop_column("order_location_type")
