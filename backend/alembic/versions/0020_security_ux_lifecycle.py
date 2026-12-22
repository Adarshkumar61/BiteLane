"""Harden owner deletion lifecycle, extend notification outbox events, and add vendor KYC fields.

Revision ID: 0020_security_ux_lifecycle
Revises: 0019_public_api_rls_hardening
Create Date: 2026-12-20
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0020_security_ux_lifecycle"
down_revision: Union[str, Sequence[str], None] = "0019_public_api_rls_hardening"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_NEW_EVENT_TYPES_SQL = (
    "event_type IN ("
    "'order.paid', "
    "'order.accepted', "
    "'order.preparing', "
    "'order.ready_for_pickup', "
    "'order.completed', "
    "'order.rejected', "
    "'order.cancelled'"
    ")"
)

_OLD_EVENT_TYPES_SQL = (
    "event_type IN ('order.paid', 'order.ready_for_pickup', 'order.completed')"
)


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    op.add_column(
        "restaurants",
        sa.Column("owner_full_name", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "restaurants",
        sa.Column("fssai_number", sa.String(length=32), nullable=True),
    )
    op.add_column(
        "restaurants",
        sa.Column("pan_number", sa.String(length=20), nullable=True),
    )
    op.add_column(
        "restaurants",
        sa.Column("gst_number", sa.String(length=32), nullable=True),
    )

    if _is_postgresql():
        op.drop_constraint(
            "ck_notification_outbox_event_type",
            "notification_outbox",
            type_="check",
        )
        op.create_check_constraint(
            "ck_notification_outbox_event_type",
            "notification_outbox",
            _NEW_EVENT_TYPES_SQL,
        )

        op.execute(
            sa.text(
                r"""
                DO $block$
                DECLARE
                    v_schema name := COALESCE(NULLIF(current_schema(), ''), 'public');
                    v_schema_ident text := quote_ident(v_schema);
                    v_cleanup_fn text := v_schema_ident || '.cleanup_orphaned_restaurant';
                    v_member_fn text := v_schema_ident || '.handle_restaurant_member_owner_change';
                    v_profile_fn text := v_schema_ident || '.handle_profile_disabled_owner_change';
                    v_members_tbl text := v_schema_ident || '.restaurant_members';
                    v_profiles_tbl text := v_schema_ident || '.profiles';
                    v_role text;
                BEGIN
                    EXECUTE format(
                        $fmt$
                        CREATE OR REPLACE FUNCTION %s(
                            target_schema text,
                            target_restaurant_id uuid
                        )
                        RETURNS void
                        LANGUAGE plpgsql
                        SECURITY DEFINER
                        SET search_path = ''
                        AS $fn$
                        DECLARE
                            has_active_owner boolean;
                            has_ledger_refs boolean;
                        BEGIN
                            IF target_restaurant_id IS NULL OR NULLIF(pg_catalog.btrim(target_schema), '') IS NULL THEN
                                RETURN;
                            END IF;

                            EXECUTE pg_catalog.format(
                                'SELECT EXISTS (
                                    SELECT 1
                                    FROM %%I.restaurant_members rm
                                    JOIN %%I.profiles p ON p.id = rm.user_id
                                    WHERE rm.restaurant_id = $1
                                      AND rm.role = ''owner''
                                      AND p.disabled_at IS NULL
                                )',
                                target_schema,
                                target_schema
                            )
                            INTO has_active_owner
                            USING target_restaurant_id;

                            IF has_active_owner THEN
                                RETURN;
                            END IF;

                            EXECUTE pg_catalog.format(
                                'SELECT (
                                    EXISTS (SELECT 1 FROM %%I.orders WHERE restaurant_id = $1)
                                    OR EXISTS (SELECT 1 FROM %%I.commission_ledger WHERE restaurant_id = $1)
                                )',
                                target_schema,
                                target_schema
                            )
                            INTO has_ledger_refs
                            USING target_restaurant_id;

                            IF NOT has_ledger_refs THEN
                                EXECUTE pg_catalog.format(
                                    'DELETE FROM %%I.restaurants WHERE id = $1',
                                    target_schema
                                )
                                USING target_restaurant_id;
                            ELSE
                                EXECUTE pg_catalog.format(
                                    'UPDATE %%I.restaurants
                                     SET status = ''suspended'',
                                         is_closed = true,
                                         updated_at = pg_catalog.now()
                                     WHERE id = $1
                                       AND (status IN (''pending'', ''approved'') OR is_closed = false)',
                                    target_schema
                                )
                                USING target_restaurant_id;
                            END IF;
                        END;
                        $fn$;
                        $fmt$,
                        v_cleanup_fn
                    );

                    EXECUTE format(
                        $fmt$
                        CREATE OR REPLACE FUNCTION %s()
                        RETURNS trigger
                        LANGUAGE plpgsql
                        SECURITY DEFINER
                        SET search_path = ''
                        AS $fn$
                        BEGIN
                            IF OLD.role = 'owner' THEN
                                IF TG_OP = 'DELETE'
                                   OR NEW.role <> 'owner'
                                   OR NEW.user_id <> OLD.user_id THEN
                                    PERFORM %s(
                                        TG_TABLE_SCHEMA,
                                        OLD.restaurant_id
                                    );
                                END IF;
                            END IF;
                            RETURN NULL;
                        END;
                        $fn$;
                        $fmt$,
                        v_member_fn,
                        v_cleanup_fn
                    );

                    EXECUTE format(
                        $fmt$
                        CREATE OR REPLACE FUNCTION %s()
                        RETURNS trigger
                        LANGUAGE plpgsql
                        SECURITY DEFINER
                        SET search_path = ''
                        AS $fn$
                        DECLARE
                            rec record;
                        BEGIN
                            IF NEW.disabled_at IS NOT NULL AND OLD.disabled_at IS NULL THEN
                                FOR rec IN EXECUTE pg_catalog.format(
                                    'SELECT DISTINCT restaurant_id
                                     FROM %%I.restaurant_members
                                     WHERE user_id = $1 AND role = ''owner''',
                                    TG_TABLE_SCHEMA
                                ) USING NEW.id LOOP
                                    PERFORM %s(
                                        TG_TABLE_SCHEMA,
                                        rec.restaurant_id
                                    );
                                END LOOP;
                            END IF;
                            RETURN NULL;
                        END;
                        $fn$;
                        $fmt$,
                        v_profile_fn,
                        v_cleanup_fn
                    );

                    EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_cleanup_fn || '(text, uuid) FROM PUBLIC';
                    EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_member_fn || '() FROM PUBLIC';
                    EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_profile_fn || '() FROM PUBLIC';
                    FOREACH v_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_role) THEN
                            EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_cleanup_fn || '(text, uuid) FROM ' || quote_ident(v_role);
                            EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_member_fn || '() FROM ' || quote_ident(v_role);
                            EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_profile_fn || '() FROM ' || quote_ident(v_role);
                        END IF;
                    END LOOP;

                    EXECUTE 'DROP TRIGGER IF EXISTS trg_restaurant_members_orphan_cleanup ON ' || v_members_tbl;
                    EXECUTE
                        'CREATE TRIGGER trg_restaurant_members_orphan_cleanup '
                        'AFTER DELETE OR UPDATE OF role, user_id ON ' || v_members_tbl || ' '
                        'FOR EACH ROW EXECUTE FUNCTION ' || v_member_fn || '()';

                    EXECUTE 'DROP TRIGGER IF EXISTS trg_profiles_disable_owner_cleanup ON ' || v_profiles_tbl;
                    EXECUTE
                        'CREATE TRIGGER trg_profiles_disable_owner_cleanup '
                        'AFTER UPDATE OF disabled_at ON ' || v_profiles_tbl || ' '
                        'FOR EACH ROW EXECUTE FUNCTION ' || v_profile_fn || '()';
                END
                $block$;
                """
            )
        )
    else:
        with op.batch_alter_table("notification_outbox") as batch_op:
            batch_op.drop_constraint(
                "ck_notification_outbox_event_type",
                type_="check",
            )
            batch_op.create_check_constraint(
                "ck_notification_outbox_event_type",
                _NEW_EVENT_TYPES_SQL,
            )


def downgrade() -> None:
    bind = op.get_bind()
    has_newer_events = bind.execute(
        sa.text(
            "SELECT 1 FROM notification_outbox "
            "WHERE event_type NOT IN ('order.paid', 'order.ready_for_pickup', 'order.completed') "
            "LIMIT 1"
        )
    ).first()
    if has_newer_events is not None:
        raise RuntimeError(
            "Cannot downgrade past 0020_security_ux_lifecycle while "
            "order.accepted, order.preparing, order.rejected, or order.cancelled "
            "notification_outbox rows exist."
        )

    has_kyc_data = bind.execute(
        sa.text(
            "SELECT 1 FROM restaurants "
            "WHERE owner_full_name IS NOT NULL "
            "OR fssai_number IS NOT NULL "
            "OR pan_number IS NOT NULL "
            "OR gst_number IS NOT NULL "
            "LIMIT 1"
        )
    ).first()
    if has_kyc_data is not None:
        raise RuntimeError(
            "Cannot downgrade past 0020_security_ux_lifecycle while restaurant KYC "
            "fields (owner_full_name, fssai_number, pan_number, gst_number) contain data."
        )

    if _is_postgresql():
        op.execute(
            sa.text(
                r"""
                DO $block$
                DECLARE
                    v_schema name := COALESCE(NULLIF(current_schema(), ''), 'public');
                    v_schema_ident text := quote_ident(v_schema);
                BEGIN
                    EXECUTE 'DROP TRIGGER IF EXISTS trg_profiles_disable_owner_cleanup ON ' || v_schema_ident || '.profiles';
                    EXECUTE 'DROP TRIGGER IF EXISTS trg_restaurant_members_orphan_cleanup ON ' || v_schema_ident || '.restaurant_members';
                    EXECUTE 'DROP FUNCTION IF EXISTS ' || v_schema_ident || '.handle_profile_disabled_owner_change()';
                    EXECUTE 'DROP FUNCTION IF EXISTS ' || v_schema_ident || '.handle_restaurant_member_owner_change()';
                    EXECUTE 'DROP FUNCTION IF EXISTS ' || v_schema_ident || '.cleanup_orphaned_restaurant(text, uuid)';
                END
                $block$;
                """
            )
        )

        op.drop_constraint(
            "ck_notification_outbox_event_type",
            "notification_outbox",
            type_="check",
        )
        op.create_check_constraint(
            "ck_notification_outbox_event_type",
            "notification_outbox",
            _OLD_EVENT_TYPES_SQL,
        )
    else:
        with op.batch_alter_table("notification_outbox") as batch_op:
            batch_op.drop_constraint(
                "ck_notification_outbox_event_type",
                type_="check",
            )
            batch_op.create_check_constraint(
                "ck_notification_outbox_event_type",
                _OLD_EVENT_TYPES_SQL,
            )

    op.drop_column("restaurants", "gst_number")
    op.drop_column("restaurants", "pan_number")
    op.drop_column("restaurants", "fssai_number")
    op.drop_column("restaurants", "owner_full_name")
