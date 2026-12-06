"""Extend pickup_verifications for encrypted retrieval, cumulative lockout, and reissuance audit.

Revision ID: 0009_pickup_verification_security
Revises: 0008_order_location
Create Date: 2026-12-05
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0009_pickup_verification_security"
down_revision: Union[str, Sequence[str], None] = "0008_order_location"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _ensure_postgres_alembic_version_capacity() -> None:
    """Widen alembic_version.version_num on PostgreSQL so 33-char revision ID fits."""
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    mig_ctx = op.get_context()
    version_table = getattr(mig_ctx, "version_table", None) or "alembic_version"
    version_schema = getattr(mig_ctx, "version_table_schema", None)
    col_len = bind.execute(
        sa.text(
            """
            SELECT character_maximum_length
            FROM information_schema.columns
            WHERE table_schema = COALESCE(:schema_name, current_schema())
              AND table_name = :table_name
              AND column_name = 'version_num'
            """
        ),
        {"schema_name": version_schema, "table_name": version_table},
    ).scalar_one_or_none()
    if col_len is not None and col_len < 64:
        op.alter_column(
            version_table,
            "version_num",
            existing_type=sa.String(length=col_len),
            type_=sa.String(length=64),
            existing_nullable=False,
            schema=version_schema,
        )


def upgrade() -> None:
    bind = op.get_bind()
    has_existing_verifications = bind.execute(
        sa.text("SELECT 1 FROM pickup_verifications LIMIT 1")
    ).first()
    if has_existing_verifications is not None:
        raise RuntimeError(
            "Refusing upgrade: existing pickup_verifications rows require encrypted codes."
        )

    _ensure_postgres_alembic_version_capacity()

    with op.batch_alter_table("pickup_verifications") as batch_op:
        batch_op.add_column(
            sa.Column("code_ciphertext", sa.String(length=512), nullable=False),
        )
        batch_op.add_column(
            sa.Column(
                "failed_attempts",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
        )
        batch_op.add_column(
            sa.Column("last_failed_at", sa.DateTime(timezone=True), nullable=True),
        )
        batch_op.add_column(
            sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        )
        batch_op.add_column(
            sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        )
        batch_op.add_column(
            sa.Column(
                "reissue_count",
                sa.Integer(),
                nullable=False,
                server_default="0",
            ),
        )
        batch_op.add_column(
            sa.Column("reissued_at", sa.DateTime(timezone=True), nullable=True),
        )
        batch_op.add_column(
            sa.Column("reissued_by", sa.Uuid(), nullable=True),
        )
        batch_op.add_column(
            sa.Column("verified_by", sa.Uuid(), nullable=True),
        )
        batch_op.create_foreign_key(
            "fk_pickup_verifications_reissued_by_profiles",
            "profiles",
            ["reissued_by"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_pickup_verifications_verified_by_profiles",
            "profiles",
            ["verified_by"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_check_constraint(
            "ck_pickup_verifications_code_hash_nonblank",
            "length(code_hash) > 0",
        )
        batch_op.create_check_constraint(
            "ck_pickup_verifications_ciphertext_nonblank",
            "length(code_ciphertext) > 0",
        )
        batch_op.create_check_constraint(
            "ck_pickup_verifications_failed_attempts_nonnegative",
            "failed_attempts >= 0",
        )
        batch_op.create_check_constraint(
            "ck_pickup_verifications_reissue_count_nonnegative",
            "reissue_count >= 0",
        )

    op.create_table(
        "pickup_verification_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("pickup_verification_id", sa.Uuid(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=24), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name="pk_pickup_verification_events"),
        sa.ForeignKeyConstraint(
            ["pickup_verification_id"],
            ["pickup_verifications.id"],
            name="fk_pickup_verification_events_verification",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_pickup_verification_events_order",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["profiles.id"],
            name="fk_pickup_verification_events_actor",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "event_type IN ('issued', 'reissued', 'disabled', 'redeemed')",
            name="ck_pickup_verification_events_event_type",
        ),
    )
    op.create_index(
        "ix_pickup_verification_events_order_created_at",
        "pickup_verification_events",
        ["order_id", "created_at"],
    )

    op.create_index(
        "ix_orders_restaurant_payment_created_at",
        "orders",
        ["restaurant_id", "payment_status", "created_at"],
    )
    op.create_index(
        "ix_payments_order_id_status",
        "payments",
        ["order_id", "status"],
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(
            sa.text(
                "LOCK TABLE pickup_verification_events, pickup_verifications "
                "IN ACCESS EXCLUSIVE MODE"
            )
        )

    has_events = bind.execute(
        sa.text("SELECT 1 FROM pickup_verification_events LIMIT 1")
    ).first()
    if has_events is not None:
        raise RuntimeError(
            "Refusing downgrade: pickup verification audit history would be lost."
        )

    has_security_data = bind.execute(
        sa.text(
            "SELECT 1 FROM pickup_verifications "
            "WHERE failed_attempts > 0 "
            "OR last_failed_at IS NOT NULL "
            "OR locked_until IS NOT NULL "
            "OR disabled_at IS NOT NULL "
            "OR reissue_count > 0 "
            "OR reissued_at IS NOT NULL "
            "OR reissued_by IS NOT NULL "
            "OR verified_by IS NOT NULL "
            "OR length(code_ciphertext) > 0 "
            "LIMIT 1"
        )
    ).first()
    if has_security_data is not None:
        raise RuntimeError(
            "Refusing downgrade: pickup verification security data would be lost."
        )

    op.drop_index(
        "ix_pickup_verification_events_order_created_at",
        table_name="pickup_verification_events",
    )
    op.drop_table("pickup_verification_events")

    op.drop_index("ix_payments_order_id_status", table_name="payments")
    op.drop_index("ix_orders_restaurant_payment_created_at", table_name="orders")

    with op.batch_alter_table("pickup_verifications") as batch_op:
        batch_op.drop_constraint(
            "ck_pickup_verifications_reissue_count_nonnegative",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_pickup_verifications_failed_attempts_nonnegative",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_pickup_verifications_ciphertext_nonblank",
            type_="check",
        )
        batch_op.drop_constraint(
            "ck_pickup_verifications_code_hash_nonblank",
            type_="check",
        )
        batch_op.drop_constraint(
            "fk_pickup_verifications_verified_by_profiles",
            type_="foreignkey",
        )
        batch_op.drop_constraint(
            "fk_pickup_verifications_reissued_by_profiles",
            type_="foreignkey",
        )
        batch_op.drop_column("verified_by")
        batch_op.drop_column("reissued_by")
        batch_op.drop_column("reissued_at")
        batch_op.drop_column("reissue_count")
        batch_op.drop_column("disabled_at")
        batch_op.drop_column("locked_until")
        batch_op.drop_column("last_failed_at")
        batch_op.drop_column("failed_attempts")
        batch_op.drop_column("code_ciphertext")
