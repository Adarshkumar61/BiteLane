"""Add vendor_invites table, onboarding/FSSAI fields, agreement fields, and encrypted PAN columns with verified backfill.

WARNING — PRODUCTION DOWNGRADE PROHIBITED ONCE PANS ARE SAVED:
Do NOT run `alembic downgrade` on production after Phase B vendors have saved encrypted PANs.
New/updated Phase B vendors store PANs only in `pan_ciphertext` / `pan_masked` / `pan_hmac` (`pan_number` is NULL);
downgrading drops those columns and permanently loses their encrypted PAN data.

Revision ID: 0026_vendor_onboarding_fssai
Revises: 0025_vendor_type_commission_bps
Create Date: 2026-12-27
"""

import os
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.core.config import get_settings
from app.services.pan_security import decrypt_pan, encrypt_pan, normalize_pan


revision: str = "0026_vendor_onboarding_fssai"
down_revision: Union[str, Sequence[str], None] = "0025_vendor_type_commission_bps"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _resolve_pan_keys() -> tuple[str, str]:
    settings = get_settings()
    enc_key = (os.environ.get("PAN_ENCRYPTION_KEY") or settings.pan_encryption_key or "").strip()
    hmac_key = (os.environ.get("PAN_HMAC_KEY") or settings.pan_hmac_key or "").strip()
    if not enc_key or not hmac_key:
        raise RuntimeError(
            "PAN_ENCRYPTION_KEY and PAN_HMAC_KEY must be set before running migration 0026 when plaintext PAN rows exist."
        )
    return enc_key, hmac_key


def upgrade() -> None:
    op.create_table(
        "vendor_invites",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False),
        sa.Column("vendor_type_hint", sa.String(24), nullable=True),
        sa.Column(
            "created_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("profiles.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "used_by",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("profiles.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "restaurant_id",
            sa.Uuid(as_uuid=True),
            sa.ForeignKey("restaurants.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("token_hash", name="uq_vendor_invites_token_hash"),
        sa.CheckConstraint("length(token_hash) = 64", name="ck_vendor_invites_token_hash_length"),
        sa.CheckConstraint(
            "vendor_type_hint IS NULL OR vendor_type_hint IN ('shop', 'restaurant', 'street_food')",
            name="ck_vendor_invites_vendor_type_hint",
        ),
    )
    op.create_index("ix_vendor_invites_expires_at", "vendor_invites", ["expires_at"])

    if _is_postgresql():
        op.execute(sa.text("ALTER TABLE vendor_invites ENABLE ROW LEVEL SECURITY"))
        op.execute(
            sa.text("REVOKE ALL ON TABLE vendor_invites FROM PUBLIC, anon, authenticated")
        )

    op.add_column("restaurants", sa.Column("invite_id", sa.Uuid(as_uuid=True), nullable=True))
    op.add_column("restaurants", sa.Column("onboarding_step", sa.String(32), nullable=True))
    op.add_column(
        "restaurants",
        sa.Column("onboarding_submitted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "restaurants",
        sa.Column("preferred_language", sa.String(8), nullable=False, server_default="en"),
    )
    op.add_column("restaurants", sa.Column("fssai_mode", sa.String(24), nullable=True))
    op.add_column(
        "restaurants",
        sa.Column("fssai_status", sa.String(24), nullable=False, server_default="not_started"),
    )
    op.add_column("restaurants", sa.Column("fssai_holder_name", sa.String(200), nullable=True))
    op.add_column("restaurants", sa.Column("fssai_doc_path", sa.String(512), nullable=True))
    op.add_column(
        "restaurants",
        sa.Column("fssai_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("restaurants", sa.Column("fssai_verified_by", sa.Uuid(as_uuid=True), nullable=True))
    op.add_column("restaurants", sa.Column("pan_ciphertext", sa.Text(), nullable=True))
    op.add_column("restaurants", sa.Column("pan_masked", sa.String(16), nullable=True))
    op.add_column("restaurants", sa.Column("pan_hmac", sa.String(64), nullable=True))
    op.add_column("restaurants", sa.Column("agreement_version", sa.String(32), nullable=True))
    op.add_column(
        "restaurants",
        sa.Column("agreement_accepted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("restaurants", sa.Column("agreement_commission_bps", sa.Integer(), nullable=True))

    with op.batch_alter_table("restaurants") as batch_op:
        batch_op.create_foreign_key(
            "fk_restaurants_invite_id_vendor_invites",
            "vendor_invites",
            ["invite_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_foreign_key(
            "fk_restaurants_fssai_verified_by_profiles",
            "profiles",
            ["fssai_verified_by"],
            ["id"],
            ondelete="SET NULL",
        )
        batch_op.create_check_constraint(
            "ck_restaurants_preferred_language",
            "preferred_language IN ('en', 'hi')",
        )
        batch_op.create_check_constraint(
            "ck_restaurants_fssai_mode",
            "fssai_mode IS NULL OR fssai_mode IN ('fssai_number', 'street_vending_cert', 'help_apply')",
        )
        batch_op.create_check_constraint(
            "ck_restaurants_fssai_status",
            "fssai_status IN ('not_started', 'pending_verification', 'help_requested', 'help_in_progress', 'verified', 'rejected')",
        )
        batch_op.create_index("ix_restaurants_fssai_status", ["fssai_status"])
        batch_op.create_index("ix_restaurants_pan_hmac", ["pan_hmac"])

    # Backfill existing plaintext PANs into encrypted columns and verify every row decrypts.
    # Plaintext pan_number is intentionally preserved until a later separate migration after confirmation.
    conn = op.get_bind()
    rows = conn.execute(
        sa.text(
            "SELECT id, pan_number FROM restaurants "
            "WHERE pan_number IS NOT NULL AND length(trim(pan_number)) > 0"
        )
    ).fetchall()
    if rows:
        enc_key, hmac_key = _resolve_pan_keys()
        for rest_id, raw_pan in rows:
            normalized = normalize_pan(str(raw_pan))
            ciphertext, masked, pan_hmac = encrypt_pan(
                normalized,
                encryption_key=enc_key,
                hmac_key=hmac_key,
            )
            if decrypt_pan(ciphertext, encryption_key=enc_key) != normalized:
                raise RuntimeError(
                    f"PAN encryption verification failed during migration 0026 for restaurant {rest_id}."
                )
            conn.execute(
                sa.text(
                    "UPDATE restaurants "
                    "SET pan_ciphertext = :ct, pan_masked = :masked, pan_hmac = :hmac "
                    "WHERE id = :id"
                ),
                {"ct": ciphertext, "masked": masked, "hmac": pan_hmac, "id": rest_id},
            )


def downgrade() -> None:
    # WARNING: Never run this downgrade in production once Phase B PANs have been saved;
    # dropping pan_ciphertext / pan_masked / pan_hmac will permanently lose encrypted PAN data.
    with op.batch_alter_table("restaurants") as batch_op:
        batch_op.drop_index("ix_restaurants_pan_hmac")
        batch_op.drop_index("ix_restaurants_fssai_status")
        batch_op.drop_constraint("ck_restaurants_fssai_status", type_="check")
        batch_op.drop_constraint("ck_restaurants_fssai_mode", type_="check")
        batch_op.drop_constraint("ck_restaurants_preferred_language", type_="check")
        batch_op.drop_constraint("fk_restaurants_fssai_verified_by_profiles", type_="foreignkey")
        batch_op.drop_constraint("fk_restaurants_invite_id_vendor_invites", type_="foreignkey")
        batch_op.drop_column("agreement_commission_bps")
        batch_op.drop_column("agreement_accepted_at")
        batch_op.drop_column("agreement_version")
        batch_op.drop_column("pan_hmac")
        batch_op.drop_column("pan_masked")
        batch_op.drop_column("pan_ciphertext")
        batch_op.drop_column("fssai_verified_by")
        batch_op.drop_column("fssai_verified_at")
        batch_op.drop_column("fssai_doc_path")
        batch_op.drop_column("fssai_holder_name")
        batch_op.drop_column("fssai_status")
        batch_op.drop_column("fssai_mode")
        batch_op.drop_column("preferred_language")
        batch_op.drop_column("onboarding_submitted_at")
        batch_op.drop_column("onboarding_step")
        batch_op.drop_column("invite_id")

    op.drop_index("ix_vendor_invites_expires_at", table_name="vendor_invites")
    op.drop_table("vendor_invites")
