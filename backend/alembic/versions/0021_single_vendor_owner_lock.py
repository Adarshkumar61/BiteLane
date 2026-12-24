"""Enforce at most one non-rejected owner membership per user at the database level.

Revision ID: 0021_single_vendor_owner_lock
Revises: 0020_security_ux_lifecycle
Create Date: 2026-12-22
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0021_single_vendor_owner_lock"
down_revision: Union[str, Sequence[str], None] = "0020_security_ux_lifecycle"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    bind = op.get_bind()

    # Preflight: fail closed if existing data already violates the single non-rejected owner rule.
    duplicates = bind.execute(
        sa.text(
            "SELECT rm.user_id "
            "FROM restaurant_members AS rm "
            "INNER JOIN restaurants AS r ON r.id = rm.restaurant_id "
            "WHERE rm.role = 'owner' AND r.status <> 'rejected' "
            "GROUP BY rm.user_id "
            "HAVING COUNT(*) > 1 "
            "LIMIT 5"
        )
    ).scalars().all()
    if duplicates:
        sample = ", ".join(str(uid) for uid in duplicates)
        raise RuntimeError(
            "Cannot apply 0021_single_vendor_owner_lock: existing users hold multiple "
            f"non-rejected owner memberships ({sample}). Resolve duplicates manually first."
        )

    op.add_column(
        "restaurant_members",
        sa.Column(
            "is_active_owner",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )

    if _is_postgresql():
        op.execute(
            sa.text(
                """
                UPDATE restaurant_members AS rm
                SET is_active_owner = (
                    rm.role = 'owner'
                    AND EXISTS (
                        SELECT 1
                        FROM restaurants AS r
                        WHERE r.id = rm.restaurant_id
                          AND r.status <> 'rejected'
                    )
                )
                """
            )
        )
        op.create_index(
            "uq_restaurant_members_active_owner_user",
            "restaurant_members",
            ["user_id"],
            unique=True,
            postgresql_where=sa.text("is_active_owner = true"),
        )
        op.execute(
            sa.text(
                r"""
                DO $block$
                DECLARE
                    v_schema name := COALESCE(NULLIF(current_schema(), ''), 'public');
                    v_schema_ident text := quote_ident(v_schema);
                    v_member_sync_fn text := v_schema_ident || '.sync_restaurant_member_active_owner';
                    v_rest_sync_fn text := v_schema_ident || '.sync_restaurant_members_on_restaurant_status';
                    v_members_tbl text := v_schema_ident || '.restaurant_members';
                    v_restaurants_tbl text := v_schema_ident || '.restaurants';
                    v_role text;
                BEGIN
                    EXECUTE format(
                        $fmt$
                        CREATE OR REPLACE FUNCTION %s()
                        RETURNS trigger
                        LANGUAGE plpgsql
                        SECURITY DEFINER
                        SET search_path = ''
                        AS $fn$
                        DECLARE
                            v_is_non_rejected boolean := false;
                        BEGIN
                            IF NEW.role = 'owner' THEN
                                EXECUTE pg_catalog.format(
                                    'SELECT EXISTS (
                                        SELECT 1
                                        FROM %%I.restaurants AS r
                                        WHERE r.id = $1
                                          AND r.status <> ''rejected''
                                    )',
                                    TG_TABLE_SCHEMA
                                )
                                INTO v_is_non_rejected
                                USING NEW.restaurant_id;
                            END IF;
                            NEW.is_active_owner := (NEW.role = 'owner' AND v_is_non_rejected);
                            RETURN NEW;
                        END;
                        $fn$;
                        $fmt$,
                        v_member_sync_fn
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
                            IF NEW.status IS DISTINCT FROM OLD.status THEN
                                EXECUTE pg_catalog.format(
                                    'UPDATE %%I.restaurant_members
                                     SET is_active_owner = (role = ''owner'' AND $1 <> ''rejected'')
                                     WHERE restaurant_id = $2
                                       AND is_active_owner IS DISTINCT FROM (role = ''owner'' AND $1 <> ''rejected'')',
                                    TG_TABLE_SCHEMA
                                )
                                USING NEW.status, NEW.id;
                            END IF;
                            RETURN NULL;
                        END;
                        $fn$;
                        $fmt$,
                        v_rest_sync_fn
                    );

                    EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_member_sync_fn || '() FROM PUBLIC';
                    EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_rest_sync_fn || '() FROM PUBLIC';
                    FOREACH v_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                        IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_role) THEN
                            EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_member_sync_fn || '() FROM ' || quote_ident(v_role);
                            EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_rest_sync_fn || '() FROM ' || quote_ident(v_role);
                        END IF;
                    END LOOP;

                    EXECUTE 'DROP TRIGGER IF EXISTS trg_restaurant_members_sync_active_owner ON ' || v_members_tbl;
                    EXECUTE
                        'CREATE TRIGGER trg_restaurant_members_sync_active_owner '
                        'BEFORE INSERT OR UPDATE OF restaurant_id, user_id, role ON ' || v_members_tbl || ' '
                        'FOR EACH ROW EXECUTE FUNCTION ' || v_member_sync_fn || '()';

                    EXECUTE 'DROP TRIGGER IF EXISTS trg_restaurants_sync_active_owner ON ' || v_restaurants_tbl;
                    EXECUTE
                        'CREATE TRIGGER trg_restaurants_sync_active_owner '
                        'AFTER UPDATE OF status ON ' || v_restaurants_tbl || ' '
                        'FOR EACH ROW EXECUTE FUNCTION ' || v_rest_sync_fn || '()';
                END
                $block$;
                """
            )
        )
    else:
        op.execute(
            sa.text(
                "UPDATE restaurant_members SET is_active_owner = CASE "
                "WHEN role = 'owner' AND EXISTS ("
                "  SELECT 1 FROM restaurants r "
                "  WHERE r.id = restaurant_members.restaurant_id AND r.status <> 'rejected'"
                ") THEN 1 ELSE 0 END"
            )
        )
        op.create_index(
            "uq_restaurant_members_active_owner_user",
            "restaurant_members",
            ["user_id"],
            unique=True,
            sqlite_where=sa.text("is_active_owner = 1"),
        )


def downgrade() -> None:
    if _is_postgresql():
        op.execute(
            sa.text(
                r"""
                DO $block$
                DECLARE
                    v_schema name := COALESCE(NULLIF(current_schema(), ''), 'public');
                    v_schema_ident text := quote_ident(v_schema);
                BEGIN
                    EXECUTE 'DROP TRIGGER IF EXISTS trg_restaurants_sync_active_owner ON ' || v_schema_ident || '.restaurants';
                    EXECUTE 'DROP TRIGGER IF EXISTS trg_restaurant_members_sync_active_owner ON ' || v_schema_ident || '.restaurant_members';
                    EXECUTE 'DROP FUNCTION IF EXISTS ' || v_schema_ident || '.sync_restaurant_members_on_restaurant_status()';
                    EXECUTE 'DROP FUNCTION IF EXISTS ' || v_schema_ident || '.sync_restaurant_member_active_owner()';
                END
                $block$;
                """
            )
        )

    op.drop_index(
        "uq_restaurant_members_active_owner_user",
        table_name="restaurant_members",
    )
    op.drop_column("restaurant_members", "is_active_owner")
