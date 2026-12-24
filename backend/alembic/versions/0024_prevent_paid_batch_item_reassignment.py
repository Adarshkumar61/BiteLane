"""Prevent inserting or reassigning payout_batch_items into paid payout batches.

Revision ID: 0024_prevent_paid_batch_item_reassignment
Revises: 0023_payout_immutability_triggers
Create Date: 2026-12-23
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0024_prevent_paid_batch_item_reassignment"
down_revision: Union[str, Sequence[str], None] = "0023_payout_immutability_triggers"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    if not _is_postgresql():
        return

    op.execute(
        sa.text(
            r"""
            DO $block$
            DECLARE
                v_schema name := COALESCE(NULLIF(current_schema(), ''), 'public');
                v_schema_ident text := quote_ident(v_schema);
                v_fn_item text := v_schema_ident || '.prevent_paid_payout_batch_item_mutation';
                v_tbl_item text := v_schema_ident || '.payout_batch_items';
                v_role text;
            BEGIN
                EXECUTE format(
                    $fmt$
                    CREATE OR REPLACE FUNCTION %s()
                    RETURNS trigger
                    LANGUAGE plpgsql
                    SET search_path = ''
                    AS $fn$
                    DECLARE
                        v_old_status text;
                        v_new_status text;
                    BEGIN
                        IF TG_OP IN ('UPDATE', 'DELETE') THEN
                            EXECUTE pg_catalog.format(
                                'SELECT status FROM %%I.payout_batches WHERE id = $1',
                                TG_TABLE_SCHEMA
                            )
                            INTO v_old_status
                            USING OLD.payout_batch_id;

                            IF v_old_status IS NULL THEN
                                RAISE EXCEPTION
                                    'Parent payout_batch for payout_batch_items record was not found.'
                                    USING ERRCODE = '22000';
                            END IF;

                            IF v_old_status = 'paid' THEN
                                RAISE EXCEPTION
                                    'payout_batch_items belonging to a paid batch cannot be modified or deleted.'
                                    USING ERRCODE = '22000';
                            END IF;
                        END IF;

                        IF TG_OP = 'INSERT' OR (TG_OP = 'UPDATE' AND NEW.payout_batch_id IS DISTINCT FROM OLD.payout_batch_id) THEN
                            EXECUTE pg_catalog.format(
                                'SELECT status FROM %%I.payout_batches WHERE id = $1',
                                TG_TABLE_SCHEMA
                            )
                            INTO v_new_status
                            USING NEW.payout_batch_id;

                            IF v_new_status IS NULL THEN
                                RAISE EXCEPTION
                                    'Target payout_batch for payout_batch_items record was not found.'
                                    USING ERRCODE = '22000';
                            END IF;

                            IF v_new_status = 'paid' THEN
                                RAISE EXCEPTION
                                    'payout_batch_items cannot be inserted into or reassigned to a paid batch.'
                                    USING ERRCODE = '22000';
                            END IF;
                        END IF;

                        IF TG_OP = 'DELETE' THEN
                            RETURN OLD;
                        END IF;
                        RETURN NEW;
                    END;
                    $fn$;
                    $fmt$,
                    v_fn_item
                );

                EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn_item || '() FROM PUBLIC';
                FOREACH v_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_role) THEN
                        EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn_item || '() FROM ' || quote_ident(v_role);
                    END IF;
                END LOOP;

                EXECUTE 'DROP TRIGGER IF EXISTS trg_payout_batch_items_paid_immutable ON ' || v_tbl_item;
                EXECUTE
                    'CREATE TRIGGER trg_payout_batch_items_paid_immutable '
                    'BEFORE INSERT OR UPDATE OR DELETE ON ' || v_tbl_item || ' '
                    'FOR EACH ROW EXECUTE FUNCTION ' || v_fn_item || '()';
            END
            $block$;
            """
        )
    )


def downgrade() -> None:
    if not _is_postgresql():
        return

    op.execute(
        sa.text(
            r"""
            DO $block$
            DECLARE
                v_schema name := COALESCE(NULLIF(current_schema(), ''), 'public');
                v_schema_ident text := quote_ident(v_schema);
                v_fn_item text := v_schema_ident || '.prevent_paid_payout_batch_item_mutation';
                v_tbl_item text := v_schema_ident || '.payout_batch_items';
                v_role text;
            BEGIN
                EXECUTE format(
                    $fmt$
                    CREATE OR REPLACE FUNCTION %s()
                    RETURNS trigger
                    LANGUAGE plpgsql
                    SET search_path = ''
                    AS $fn$
                    DECLARE
                        v_batch_status text;
                    BEGIN
                        EXECUTE pg_catalog.format(
                            'SELECT status FROM %%I.payout_batches WHERE id = $1',
                            TG_TABLE_SCHEMA
                        )
                        INTO v_batch_status
                        USING OLD.payout_batch_id;

                        IF v_batch_status = 'paid' THEN
                            RAISE EXCEPTION
                                'payout_batch_items belonging to a paid batch cannot be modified or deleted.'
                                USING ERRCODE = '22000';
                        END IF;
                        IF TG_OP = 'DELETE' THEN
                            RETURN OLD;
                        END IF;
                        RETURN NEW;
                    END;
                    $fn$;
                    $fmt$,
                    v_fn_item
                );

                EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn_item || '() FROM PUBLIC';
                FOREACH v_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_role) THEN
                        EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn_item || '() FROM ' || quote_ident(v_role);
                    END IF;
                END LOOP;

                EXECUTE 'DROP TRIGGER IF EXISTS trg_payout_batch_items_paid_immutable ON ' || v_tbl_item;
                EXECUTE
                    'CREATE TRIGGER trg_payout_batch_items_paid_immutable '
                    'BEFORE UPDATE OR DELETE ON ' || v_tbl_item || ' '
                    'FOR EACH ROW EXECUTE FUNCTION ' || v_fn_item || '()';
            END
            $block$;
            """
        )
    )
