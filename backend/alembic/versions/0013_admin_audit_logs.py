"""Add persistent admin_audit_logs table for privileged operator decisions.

Revision ID: 0013_admin_audit_logs
Revises: 0012_google_oauth_profiles
Create Date: 2026-12-11
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision: str = "0013_admin_audit_logs"
down_revision: Union[str, Sequence[str], None] = "0012_google_oauth_profiles"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    op.create_table(
        "admin_audit_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("actor_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("action_type", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("target_label", sa.String(length=200), nullable=True),
        sa.Column("previous_state", sa.String(length=64), nullable=True),
        sa.Column("new_state", sa.String(length=64), nullable=True),
        sa.Column("reason", sa.String(length=500), nullable=True),
        sa.Column(
            "details",
            sa.JSON().with_variant(
                postgresql.JSONB(astext_type=sa.Text()),
                "postgresql",
            ),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["profiles.id"],
            name="fk_admin_audit_logs_actor_id_profiles",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint(
            "length(trim(action_type)) > 0 AND length(action_type) <= 64",
            name="ck_admin_audit_logs_action_type_nonblank",
        ),
        sa.CheckConstraint(
            "target_type IN ('restaurant', 'order', 'refund')",
            name="ck_admin_audit_logs_target_type",
        ),
        sa.CheckConstraint(
            "reason IS NULL OR (length(trim(reason)) > 0 AND length(reason) <= 500)",
            name="ck_admin_audit_logs_reason_nonblank",
        ),
    )
    op.create_index(
        "ix_admin_audit_logs_created_at",
        "admin_audit_logs",
        ["created_at", "id"],
    )
    op.create_index(
        "ix_admin_audit_logs_actor_created_at",
        "admin_audit_logs",
        ["actor_id", "created_at"],
    )
    op.create_index(
        "ix_admin_audit_logs_action_created_at",
        "admin_audit_logs",
        ["action_type", "created_at"],
    )
    op.create_index(
        "ix_admin_audit_logs_target",
        "admin_audit_logs",
        ["target_type", "target_id", "created_at"],
    )

    if _is_postgresql():
        op.execute("ALTER TABLE public.admin_audit_logs ENABLE ROW LEVEL SECURITY;")


def downgrade() -> None:
    if _is_postgresql():
        op.execute("ALTER TABLE public.admin_audit_logs DISABLE ROW LEVEL SECURITY;")

    op.drop_index("ix_admin_audit_logs_target", table_name="admin_audit_logs")
    op.drop_index("ix_admin_audit_logs_action_created_at", table_name="admin_audit_logs")
    op.drop_index("ix_admin_audit_logs_actor_created_at", table_name="admin_audit_logs")
    op.drop_index("ix_admin_audit_logs_created_at", table_name="admin_audit_logs")
    op.drop_table("admin_audit_logs")
