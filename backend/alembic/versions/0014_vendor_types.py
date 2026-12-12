"""Add vendor_type classification column and check constraint to restaurants.

Revision ID: 0014_vendor_types
Revises: 0013_admin_audit_logs
Create Date: 2026-12-12
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0014_vendor_types"
down_revision: Union[str, Sequence[str], None] = "0013_admin_audit_logs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "restaurants",
        sa.Column(
            "vendor_type",
            sa.String(length=24),
            nullable=False,
            server_default="restaurant",
        ),
    )
    op.create_check_constraint(
        "ck_restaurants_vendor_type",
        "restaurants",
        "vendor_type IN ('shop', 'restaurant', 'street_food')",
    )
    op.create_index("ix_restaurants_vendor_type", "restaurants", ["vendor_type"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_restaurants_vendor_type", table_name="restaurants")
    op.drop_constraint("ck_restaurants_vendor_type", "restaurants", type_="check")
    op.drop_column("restaurants", "vendor_type")
