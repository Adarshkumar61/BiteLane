"""Add pickup_bypass_audit_logs and order.completed notification event support.

Revision ID: 0016_pickup_completion_bypass
Revises: 0015_revoke_security_definer_exec
Create Date: 2026-12-18
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0016_pickup_completion_bypass"
down_revision: Union[str, Sequence[str], None] = "0015_revoke_security_definer_exec"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    op.create_table(
        "pickup_bypass_audit_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("order_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("restaurant_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("actor_id", sa.Uuid(as_uuid=True), nullable=False),
        sa.Column("actor_role", sa.String(length=32), nullable=False),
        sa.Column(
            "action_type",
            sa.String(length=32),
            nullable=False,
            server_default="OTP_BYPASS",
        ),
        sa.Column("reason", sa.String(length=500), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_pickup_bypass_audit_logs_order_id_orders",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
            name="fk_pickup_bypass_audit_logs_restaurant_id_restaurants",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"],
            ["profiles.id"],
            name="fk_pickup_bypass_audit_logs_actor_id_profiles",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_pickup_bypass_audit_logs"),
        sa.UniqueConstraint("order_id", name="uq_pickup_bypass_audit_logs_order_id"),
        sa.CheckConstraint(
            "actor_role IN ('owner', 'manager', 'staff')",
            name="ck_pickup_bypass_audit_logs_actor_role",
        ),
        sa.CheckConstraint(
            "action_type = 'OTP_BYPASS'",
            name="ck_pickup_bypass_audit_logs_action_type",
        ),
        sa.CheckConstraint(
            "length(trim(reason)) > 0 AND length(reason) <= 500",
            name="ck_pickup_bypass_audit_logs_reason_nonblank",
        ),
    )
    op.create_index(
        "ix_pickup_bypass_audit_logs_restaurant_created_at",
        "pickup_bypass_audit_logs",
        ["restaurant_id", "created_at"],
    )
    op.create_index(
        "ix_pickup_bypass_audit_logs_actor_created_at",
        "pickup_bypass_audit_logs",
        ["actor_id", "created_at"],
    )

    with op.batch_alter_table("notification_outbox") as batch_op:
        batch_op.drop_constraint(
            "ck_notification_outbox_event_type",
            type_="check",
        )
        batch_op.create_check_constraint(
            "ck_notification_outbox_event_type",
            "event_type IN ('order.paid', 'order.ready_for_pickup', 'order.completed')",
        )

    if _is_postgresql():
        op.execute(
            r"""
            DO $block$
            DECLARE
                v_schema name := COALESCE(NULLIF(current_schema(), ''), 'public');
                v_table text := quote_ident(v_schema) || '.pickup_bypass_audit_logs';
                v_fn text := quote_ident(v_schema) || '.prevent_pickup_bypass_audit_log_mutation';
                v_role text;
            BEGIN
                EXECUTE 'ALTER TABLE ' || v_table || ' ENABLE ROW LEVEL SECURITY';
                EXECUTE 'REVOKE ALL ON TABLE ' || v_table || ' FROM PUBLIC';
                FOREACH v_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = v_role) THEN
                        EXECUTE 'REVOKE ALL ON TABLE ' || v_table || ' FROM ' || quote_ident(v_role);
                    END IF;
                END LOOP;

                EXECUTE
                    'CREATE OR REPLACE FUNCTION ' || v_fn || '() RETURNS trigger '
                    'LANGUAGE plpgsql SECURITY INVOKER SET search_path TO ' || quote_literal('') || ' AS $fn$ '
                    'BEGIN '
                    '  RAISE EXCEPTION ''pickup_bypass_audit_logs records are immutable'' USING ERRCODE = ''42501''; '
                    'END; $fn$';

                EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn || '() FROM PUBLIC';
                FOREACH v_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = v_role) THEN
                        EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn || '() FROM ' || quote_ident(v_role);
                    END IF;
                END LOOP;

                EXECUTE
                    'DROP TRIGGER IF EXISTS trg_pickup_bypass_audit_logs_immutable ON ' || v_table;
                EXECUTE
                    'CREATE TRIGGER trg_pickup_bypass_audit_logs_immutable '
                    'BEFORE UPDATE OR DELETE ON ' || v_table || ' '
                    'FOR EACH ROW EXECUTE FUNCTION ' || v_fn || '()';

                EXECUTE
                    'DROP TRIGGER IF EXISTS trg_pickup_bypass_audit_logs_immutable_truncate ON ' || v_table;
                EXECUTE
                    'CREATE TRIGGER trg_pickup_bypass_audit_logs_immutable_truncate '
                    'BEFORE TRUNCATE ON ' || v_table || ' '
                    'FOR EACH STATEMENT EXECUTE FUNCTION ' || v_fn || '()';
            END
            $block$;
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    has_bypass_audits = bind.execute(
        sa.text("SELECT 1 FROM pickup_bypass_audit_logs LIMIT 1")
    ).first()
    if has_bypass_audits is not None:
        raise RuntimeError(
            "Cannot downgrade past 0016_pickup_completion_bypass while pickup_bypass_audit_logs records exist."
        )

    has_completed_events = bind.execute(
        sa.text(
            "SELECT 1 FROM notification_outbox WHERE event_type = 'order.completed' LIMIT 1"
        )
    ).first()
    if has_completed_events is not None:
        raise RuntimeError(
            "Cannot downgrade past 0016_pickup_completion_bypass while order.completed outbox rows exist."
        )

    if _is_postgresql():
        op.execute(
            r"""
            DO $block$
            DECLARE
                v_schema name := COALESCE(NULLIF(current_schema(), ''), 'public');
                v_table text := quote_ident(v_schema) || '.pickup_bypass_audit_logs';
                v_fn text := quote_ident(v_schema) || '.prevent_pickup_bypass_audit_log_mutation';
            BEGIN
                EXECUTE 'DROP TRIGGER IF EXISTS trg_pickup_bypass_audit_logs_immutable ON ' || v_table;
                EXECUTE 'DROP TRIGGER IF EXISTS trg_pickup_bypass_audit_logs_immutable_truncate ON ' || v_table;
                EXECUTE 'DROP FUNCTION IF EXISTS ' || v_fn || '()';
                EXECUTE 'ALTER TABLE ' || v_table || ' DISABLE ROW LEVEL SECURITY';
            END
            $block$;
            """
        )

    with op.batch_alter_table("notification_outbox") as batch_op:
        batch_op.drop_constraint(
            "ck_notification_outbox_event_type",
            type_="check",
        )
        batch_op.create_check_constraint(
            "ck_notification_outbox_event_type",
            "event_type IN ('order.paid', 'order.ready_for_pickup')",
        )

    op.drop_index(
        "ix_pickup_bypass_audit_logs_actor_created_at",
        table_name="pickup_bypass_audit_logs",
    )
    op.drop_index(
        "ix_pickup_bypass_audit_logs_restaurant_created_at",
        table_name="pickup_bypass_audit_logs",
    )
    op.drop_table("pickup_bypass_audit_logs")
