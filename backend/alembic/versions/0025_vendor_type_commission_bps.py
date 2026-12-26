"""Add vendor-type commission_bps and integer paise columns to orders, plus vendor_type verification fields on restaurants.

Revision ID: 0025_vendor_type_commission_bps
Revises: 0024_prevent_paid_batch_item_reassignment
Create Date: 2026-12-26
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0025_vendor_type_commission_bps"
down_revision: Union[str, Sequence[str], None] = "0024_prevent_paid_batch_item_reassignment"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "restaurants",
        sa.Column("vendor_type_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "restaurants",
        sa.Column("vendor_type_verified_by", sa.Uuid(as_uuid=True), nullable=True),
    )
    with op.batch_alter_table("restaurants") as batch_op:
        batch_op.create_foreign_key(
            "fk_restaurants_vendor_type_verified_by_profiles",
            "profiles",
            ["vendor_type_verified_by"],
            ["id"],
            ondelete="SET NULL",
        )

    op.add_column("orders", sa.Column("commission_bps", sa.Integer(), nullable=True))
    op.add_column("orders", sa.Column("subtotal_paise", sa.BigInteger(), nullable=True))
    op.add_column("orders", sa.Column("commission_paise", sa.BigInteger(), nullable=True))
    op.add_column("orders", sa.Column("restaurant_amount_paise", sa.BigInteger(), nullable=True))
    op.add_column("orders", sa.Column("total_paise", sa.BigInteger(), nullable=True))

    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            sa.text(
                """
                UPDATE orders
                SET commission_bps = 500,
                    subtotal_paise = ROUND(subtotal * 100)::bigint,
                    commission_paise = ROUND(commission_amount * 100)::bigint,
                    restaurant_amount_paise = ROUND(restaurant_amount * 100)::bigint,
                    total_paise = ROUND(total_amount * 100)::bigint
                """
            )
        )
    else:
        op.execute(
            sa.text(
                """
                UPDATE orders
                SET commission_bps = 500,
                    subtotal_paise = CAST(ROUND(subtotal * 100) AS INTEGER),
                    commission_paise = CAST(ROUND(commission_amount * 100) AS INTEGER),
                    restaurant_amount_paise = CAST(ROUND(restaurant_amount * 100) AS INTEGER),
                    total_paise = CAST(ROUND(total_amount * 100) AS INTEGER)
                """
            )
        )

    with op.batch_alter_table("orders") as batch_op:
        batch_op.alter_column(
            "commission_bps",
            existing_type=sa.Integer(),
            nullable=False,
            server_default="500",
        )
        batch_op.alter_column(
            "subtotal_paise",
            existing_type=sa.BigInteger(),
            nullable=False,
            server_default="0",
        )
        batch_op.alter_column(
            "commission_paise",
            existing_type=sa.BigInteger(),
            nullable=False,
            server_default="0",
        )
        batch_op.alter_column(
            "restaurant_amount_paise",
            existing_type=sa.BigInteger(),
            nullable=False,
            server_default="0",
        )
        batch_op.alter_column(
            "total_paise",
            existing_type=sa.BigInteger(),
            nullable=False,
            server_default="0",
        )
        batch_op.create_check_constraint(
            "ck_orders_commission_bps_range",
            "commission_bps > 0 AND commission_bps <= 10000",
        )
        batch_op.create_check_constraint(
            "ck_orders_subtotal_paise_nonnegative",
            "subtotal_paise >= 0",
        )
        batch_op.create_check_constraint(
            "ck_orders_commission_paise_nonnegative",
            "commission_paise >= 0",
        )
        batch_op.create_check_constraint(
            "ck_orders_restaurant_amount_paise_nonnegative",
            "restaurant_amount_paise >= 0",
        )
        batch_op.create_check_constraint(
            "ck_orders_total_paise_nonnegative",
            "total_paise >= 0",
        )


def downgrade() -> None:
    with op.batch_alter_table("orders") as batch_op:
        batch_op.drop_constraint("ck_orders_total_paise_nonnegative", type_="check")
        batch_op.drop_constraint("ck_orders_restaurant_amount_paise_nonnegative", type_="check")
        batch_op.drop_constraint("ck_orders_commission_paise_nonnegative", type_="check")
        batch_op.drop_constraint("ck_orders_subtotal_paise_nonnegative", type_="check")
        batch_op.drop_constraint("ck_orders_commission_bps_range", type_="check")
        batch_op.drop_column("total_paise")
        batch_op.drop_column("restaurant_amount_paise")
        batch_op.drop_column("commission_paise")
        batch_op.drop_column("subtotal_paise")
        batch_op.drop_column("commission_bps")

    with op.batch_alter_table("restaurants") as batch_op:
        batch_op.drop_constraint(
            "fk_restaurants_vendor_type_verified_by_profiles",
            type_="foreignkey",
        )
        batch_op.drop_column("vendor_type_verified_by")
        batch_op.drop_column("vendor_type_verified_at")
