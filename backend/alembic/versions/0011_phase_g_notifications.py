"""Add push subscriptions, notification outbox, deliveries, and Realtime RLS policies.

Revision ID: 0011_phase_g_notifications
Revises: 0010_phase_f_auto_cancel_refunds
Create Date: 2026-12-05

Supabase Realtime authorization notes:
- Client SELECT policies on `realtime.messages` are created conditionally when
  `realtime.messages`, `realtime.topic()`, and `auth.uid()` exist in the PostgreSQL cluster.
- No client INSERT/UPDATE/DELETE policies are added on `realtime.messages`; server broadcasts
  use privileged credentials (service role) so clients cannot spoof order events.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0011_phase_g_notifications"
down_revision: Union[str, Sequence[str], None] = "0010_phase_f_auto_cancel_refunds"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    op.create_table(
        "push_subscriptions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("endpoint_hash", sa.String(length=64), nullable=False),
        sa.Column("endpoint_ciphertext", sa.String(length=4096), nullable=False),
        sa.Column("p256dh_ciphertext", sa.String(length=1024), nullable=False),
        sa.Column("auth_ciphertext", sa.String(length=1024), nullable=False),
        sa.Column(
            "content_encoding",
            sa.String(length=16),
            nullable=False,
            server_default="aes128gcm",
        ),
        sa.Column("user_agent", sa.String(length=256), nullable=True),
        sa.Column(
            "is_active",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoke_reason", sa.String(length=64), nullable=True),
        sa.Column(
            "last_seen_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("last_success_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_failure_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["profiles.id"],
            name="fk_push_subscriptions_user_id_profiles",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_push_subscriptions"),
        sa.UniqueConstraint(
            "user_id",
            "endpoint_hash",
            name="uq_push_subscriptions_user_endpoint_hash",
        ),
        sa.CheckConstraint(
            "length(endpoint_hash) = 64",
            name="ck_push_subscriptions_endpoint_hash_length",
        ),
        sa.CheckConstraint(
            "content_encoding IN ('aes128gcm', 'aesgcm')",
            name="ck_push_subscriptions_content_encoding",
        ),
        sa.CheckConstraint(
            "(NOT is_active OR revoked_at IS NULL) "
            "AND (is_active OR revoked_at IS NOT NULL)",
            name="ck_push_subscriptions_active_revoked_consistent",
        ),
    )
    op.create_index(
        "uq_push_subscriptions_active_endpoint_hash",
        "push_subscriptions",
        ["endpoint_hash"],
        unique=True,
        postgresql_where=sa.text("is_active = true"),
        sqlite_where=sa.text("is_active = 1"),
    )
    op.create_index(
        "ix_push_subscriptions_user_active",
        "push_subscriptions",
        ["user_id", "is_active"],
    )

    op.create_table(
        "notification_outbox",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=40), nullable=False),
        sa.Column("dedup_key", sa.String(length=160), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("restaurant_id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("topic", sa.String(length=128), nullable=False),
        sa.Column("payload_json", sa.String(length=4096), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
            name="fk_notification_outbox_order_id_orders",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
            name="fk_notification_outbox_restaurant_id_restaurants",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["profiles.id"],
            name="fk_notification_outbox_customer_id_profiles",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_notification_outbox"),
        sa.UniqueConstraint("dedup_key", name="uq_notification_outbox_dedup_key"),
        sa.CheckConstraint(
            "event_type IN ('order.paid', 'order.ready_for_pickup')",
            name="ck_notification_outbox_event_type",
        ),
        sa.CheckConstraint(
            "length(dedup_key) > 0 AND length(dedup_key) <= 160",
            name="ck_notification_outbox_dedup_key_length",
        ),
        sa.CheckConstraint(
            "length(topic) > 0 AND length(topic) <= 128",
            name="ck_notification_outbox_topic_length",
        ),
    )
    op.create_index(
        "ix_notification_outbox_order_id",
        "notification_outbox",
        ["order_id"],
    )
    op.create_index(
        "ix_notification_outbox_restaurant_id",
        "notification_outbox",
        ["restaurant_id"],
    )

    op.create_table(
        "notification_deliveries",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("outbox_id", sa.Uuid(), nullable=False),
        sa.Column("channel", sa.String(length=16), nullable=False),
        sa.Column("push_subscription_id", sa.Uuid(), nullable=True),
        sa.Column("target_key", sa.String(length=128), nullable=False),
        sa.Column(
            "status",
            sa.String(length=24),
            nullable=False,
            server_default="pending",
        ),
        sa.Column(
            "attempt_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_http_status", sa.Integer(), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["outbox_id"],
            ["notification_outbox.id"],
            name="fk_notification_deliveries_outbox_id_notification_outbox",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["push_subscription_id"],
            ["push_subscriptions.id"],
            name="fk_notification_deliveries_push_sub_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_notification_deliveries"),
        sa.UniqueConstraint(
            "outbox_id",
            "channel",
            "target_key",
            name="uq_notification_deliveries_outbox_channel_target",
        ),
        sa.CheckConstraint(
            "channel IN ('realtime', 'push')",
            name="ck_notification_deliveries_channel",
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'sent', 'dead_letter', 'obsolete')",
            name="ck_notification_deliveries_status",
        ),
        sa.CheckConstraint(
            "(channel = 'realtime' AND push_subscription_id IS NULL) "
            "OR (channel = 'push')",
            name="ck_notification_deliveries_channel_target_shape",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name="ck_notification_deliveries_attempt_count_nonnegative",
        ),
        sa.CheckConstraint(
            "(lease_token IS NULL AND lease_expires_at IS NULL) "
            "OR (lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)",
            name="ck_notification_deliveries_lease_fields_paired",
        ),
    )
    op.create_index(
        "ix_notification_deliveries_pending_due",
        "notification_deliveries",
        ["next_attempt_at", "id"],
        postgresql_where=sa.text("status = 'pending'"),
        sqlite_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "ix_notification_deliveries_outbox_id",
        "notification_deliveries",
        ["outbox_id"],
    )

    if _is_postgresql():
        op.execute("ALTER TABLE public.push_subscriptions ENABLE ROW LEVEL SECURITY;")
        op.execute("ALTER TABLE public.notification_outbox ENABLE ROW LEVEL SECURITY;")
        op.execute(
            "ALTER TABLE public.notification_deliveries ENABLE ROW LEVEL SECURITY;"
        )
        op.execute(
            """
            DO $block$
            DECLARE
                v_messages_oid oid;
                v_rls_enabled boolean;
                v_owner_role name;
                v_has_topic_fn boolean;
                v_has_uid_fn boolean;
                v_can_alter_owner boolean;
                v_preapplied_count integer;
            BEGIN
                SELECT
                    c.oid,
                    c.relrowsecurity,
                    pg_get_userbyid(c.relowner)::name
                INTO
                    v_messages_oid,
                    v_rls_enabled,
                    v_owner_role
                FROM pg_class AS c
                INNER JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'realtime'
                  AND c.relname = 'messages'
                  AND c.relkind IN ('r', 'p');

                SELECT EXISTS (
                    SELECT 1
                    FROM pg_proc AS p
                    INNER JOIN pg_namespace AS n ON n.oid = p.pronamespace
                    WHERE n.nspname = 'realtime' AND p.proname = 'topic'
                ) INTO v_has_topic_fn;

                SELECT EXISTS (
                    SELECT 1
                    FROM pg_proc AS p
                    INNER JOIN pg_namespace AS n ON n.oid = p.pronamespace
                    WHERE n.nspname = 'auth' AND p.proname = 'uid'
                ) INTO v_has_uid_fn;

                IF v_messages_oid IS NULL OR NOT v_has_topic_fn OR NOT v_has_uid_fn THEN
                    RETURN;
                END IF;

                SELECT (
                    pg_has_role(current_user, v_owner_role, 'MEMBER')
                    OR EXISTS (
                        SELECT 1
                        FROM pg_roles
                        WHERE rolname = current_user
                          AND rolsuper
                    )
                ) INTO v_can_alter_owner;

                IF NOT COALESCE(v_rls_enabled, false) THEN
                    IF NOT COALESCE(v_can_alter_owner, false) THEN
                        RAISE EXCEPTION
                            'Cannot enable RLS on realtime.messages: role % is not a member of owner role %.',
                            current_user,
                            v_owner_role
                            USING ERRCODE = '42501',
                                  HINT = 'Enable RLS on realtime.messages using an owner or Supabase admin role before running migration 0011_phase_g_notifications.';
                    END IF;

                    ALTER TABLE realtime.messages ENABLE ROW LEVEL SECURITY;
                END IF;

                IF NOT COALESCE(v_can_alter_owner, false) THEN
                    SELECT COUNT(*)
                    INTO v_preapplied_count
                    FROM pg_policies
                    WHERE schemaname = 'realtime'
                      AND tablename = 'messages'
                      AND cmd = 'SELECT'
                      AND policyname IN (
                          'bitelane_realtime_customer_select',
                          'bitelane_realtime_restaurant_select'
                      );

                    IF v_preapplied_count = 2 THEN
                        RETURN;
                    END IF;
                END IF;

                BEGIN
                    DROP POLICY IF EXISTS bitelane_realtime_customer_select
                        ON realtime.messages;
                    CREATE POLICY bitelane_realtime_customer_select
                        ON realtime.messages
                        FOR SELECT
                        TO authenticated
                        USING (
                            realtime.messages.extension = 'broadcast'
                            AND (SELECT auth.uid()) IS NOT NULL
                            AND realtime.topic() = ('customer:' || (SELECT auth.uid())::text)
                            AND EXISTS (
                                SELECT 1
                                FROM public.profiles AS p
                                WHERE p.id = (SELECT auth.uid())
                            )
                        );

                    DROP POLICY IF EXISTS bitelane_realtime_restaurant_select
                        ON realtime.messages;
                    CREATE POLICY bitelane_realtime_restaurant_select
                        ON realtime.messages
                        FOR SELECT
                        TO authenticated
                        USING (
                            realtime.messages.extension = 'broadcast'
                            AND (SELECT auth.uid()) IS NOT NULL
                            AND EXISTS (
                                SELECT 1
                                FROM public.restaurant_members AS rm
                                INNER JOIN public.restaurants AS r
                                    ON r.id = rm.restaurant_id
                                WHERE rm.user_id = (SELECT auth.uid())
                                  AND r.status = 'approved'
                                  AND rm.role IN ('owner', 'manager', 'staff')
                                  AND realtime.topic() = ('restaurant:' || rm.restaurant_id::text)
                            )
                        );
                EXCEPTION
                    WHEN insufficient_privilege THEN
                        RAISE EXCEPTION
                            'Role % lacks permission to replace or create Broadcast SELECT RLS policies on realtime.messages (table owner: %). Apply the realtime.messages SELECT policies using an owner or Supabase admin role.',
                            current_user,
                            v_owner_role
                            USING ERRCODE = '42501';
                END;
            END;
            $block$;
            """
        )


def downgrade() -> None:
    if _is_postgresql():
        op.execute(
            """
            DO $block$
            DECLARE
                v_messages_oid oid;
                v_owner_role name;
                v_has_policies boolean;
            BEGIN
                SELECT
                    c.oid,
                    pg_get_userbyid(c.relowner)::name
                INTO
                    v_messages_oid,
                    v_owner_role
                FROM pg_class AS c
                INNER JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'realtime'
                  AND c.relname = 'messages'
                  AND c.relkind IN ('r', 'p');

                IF v_messages_oid IS NULL THEN
                    RETURN;
                END IF;

                SELECT EXISTS (
                    SELECT 1
                    FROM pg_policies
                    WHERE schemaname = 'realtime'
                      AND tablename = 'messages'
                      AND policyname IN (
                          'bitelane_realtime_customer_select',
                          'bitelane_realtime_restaurant_select'
                      )
                ) INTO v_has_policies;

                IF NOT COALESCE(v_has_policies, false) THEN
                    RETURN;
                END IF;

                BEGIN
                    DROP POLICY IF EXISTS bitelane_realtime_restaurant_select
                        ON realtime.messages;
                    DROP POLICY IF EXISTS bitelane_realtime_customer_select
                        ON realtime.messages;
                EXCEPTION
                    WHEN insufficient_privilege THEN
                        RAISE EXCEPTION
                            'Role % lacks permission to drop Realtime RLS policies on realtime.messages (table owner: %). Drop bitelane_realtime_customer_select and bitelane_realtime_restaurant_select using an owner or Supabase admin role before downgrading.',
                            current_user,
                            v_owner_role
                            USING ERRCODE = '42501';
                END;
            END;
            $block$;
            """
        )
        op.execute("ALTER TABLE public.notification_deliveries DISABLE ROW LEVEL SECURITY;")
        op.execute("ALTER TABLE public.notification_outbox DISABLE ROW LEVEL SECURITY;")
        op.execute("ALTER TABLE public.push_subscriptions DISABLE ROW LEVEL SECURITY;")

    op.drop_index(
        "ix_notification_deliveries_outbox_id",
        table_name="notification_deliveries",
    )
    op.drop_index(
        "ix_notification_deliveries_pending_due",
        table_name="notification_deliveries",
    )
    op.drop_table("notification_deliveries")

    op.drop_index(
        "ix_notification_outbox_restaurant_id",
        table_name="notification_outbox",
    )
    op.drop_index(
        "ix_notification_outbox_order_id",
        table_name="notification_outbox",
    )
    op.drop_table("notification_outbox")

    op.drop_index(
        "ix_push_subscriptions_user_active",
        table_name="push_subscriptions",
    )
    op.drop_index(
        "uq_push_subscriptions_active_endpoint_hash",
        table_name="push_subscriptions",
    )
    op.drop_table("push_subscriptions")
