"""Add stable seed_key tracking and deletion tombstones for vendor catalogs.

Revision ID: 0018_catalog_seed_tracking
Revises: 0017_restaurant_schedule_realtime
Create Date: 2026-12-18
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0018_catalog_seed_tracking"
down_revision: Union[str, Sequence[str], None] = "0017_restaurant_schedule_realtime"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    op.add_column(
        "menu_categories",
        sa.Column("seed_key", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "menu_items",
        sa.Column("seed_key", sa.String(length=160), nullable=True),
    )
    op.create_index(
        "uq_menu_categories_restaurant_seed_key",
        "menu_categories",
        ["restaurant_id", "seed_key"],
        unique=True,
        postgresql_where=sa.text("seed_key IS NOT NULL"),
        sqlite_where=sa.text("seed_key IS NOT NULL"),
    )
    op.create_index(
        "uq_menu_items_restaurant_seed_key",
        "menu_items",
        ["restaurant_id", "seed_key"],
        unique=True,
        postgresql_where=sa.text("seed_key IS NOT NULL"),
        sqlite_where=sa.text("seed_key IS NOT NULL"),
    )

    op.create_table(
        "menu_seed_tombstones",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("restaurant_id", sa.Uuid(), nullable=False),
        sa.Column("entity_type", sa.String(length=16), nullable=False),
        sa.Column("seed_key", sa.String(length=160), nullable=False),
        sa.Column(
            "deleted_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "restaurant_id",
            "entity_type",
            "seed_key",
            name="uq_menu_seed_tombstones_rest_entity_key",
        ),
        sa.CheckConstraint(
            "entity_type IN ('category', 'item')",
            name="ck_menu_seed_tombstones_entity_type",
        ),
    )
    op.create_index(
        "ix_menu_seed_tombstones_restaurant",
        "menu_seed_tombstones",
        ["restaurant_id"],
    )

    if _is_postgresql():
        op.execute("ALTER TABLE menu_seed_tombstones ENABLE ROW LEVEL SECURITY;")


def downgrade() -> None:
    if _is_postgresql():
        op.execute("ALTER TABLE menu_seed_tombstones DISABLE ROW LEVEL SECURITY;")

    op.drop_index("ix_menu_seed_tombstones_restaurant", table_name="menu_seed_tombstones")
    op.drop_table("menu_seed_tombstones")
    op.drop_index("uq_menu_items_restaurant_seed_key", table_name="menu_items")
    op.drop_index("uq_menu_categories_restaurant_seed_key", table_name="menu_categories")
    op.drop_column("menu_items", "seed_key")
    op.drop_column("menu_categories", "seed_key")
