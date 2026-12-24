"""Enforce database-level immutability triggers on Phase M financial ledger and paid payout records.

Revision ID: 0023_payout_immutability_triggers
Revises: 0022_vendor_earnings_and_payouts
Create Date: 2026-12-23
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0023_payout_immutability_triggers"
down_revision: Union[str, Sequence[str], None] = "0022_vendor_earnings_and_payouts"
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
                v_fn_ledger text := v_schema_ident || '.prevent_vendor_ledger_entry_mutation';
                v_fn_audit text := v_schema_ident || '.prevent_payout_audit_log_mutation';
                v_fn_batch text := v_schema_ident || '.prevent_paid_payout_batch_mutation';
                v_fn_item text := v_schema_ident || '.prevent_paid_payout_batch_item_mutation';
                v_tbl_ledger text := v_schema_ident || '.vendor_ledger_entries';
                v_tbl_audit text := v_schema_ident || '.payout_audit_logs';
                v_tbl_batch text := v_schema_ident || '.payout_batches';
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
                    BEGIN
                        RAISE EXCEPTION
                            'vendor_ledger_entries records are append-only and cannot be modified or deleted.'
                            USING ERRCODE = '22000';
                    END;
                    $fn$;
                    $fmt$,
                    v_fn_ledger
                );

                EXECUTE format(
                    $fmt$
                    CREATE OR REPLACE FUNCTION %s()
                    RETURNS trigger
                    LANGUAGE plpgsql
                    SET search_path = ''
                    AS $fn$
                    BEGIN
                        RAISE EXCEPTION
                            'payout_audit_logs records are immutable and cannot be modified or deleted.'
                            USING ERRCODE = '22000';
                    END;
                    $fn$;
                    $fmt$,
                    v_fn_audit
                );

                EXECUTE format(
                    $fmt$
                    CREATE OR REPLACE FUNCTION %s()
                    RETURNS trigger
                    LANGUAGE plpgsql
                    SET search_path = ''
                    AS $fn$
                    BEGIN
                        IF OLD.status = 'paid' THEN
                            RAISE EXCEPTION
                                'Paid payout_batches records are immutable and cannot be modified or deleted.'
                                USING ERRCODE = '22000';
                        END IF;
                        IF TG_OP = 'DELETE' THEN
                            RETURN OLD;
                        END IF;
                        RETURN NEW;
                    END;
                    $fn$;
                    $fmt$,
                    v_fn_batch
                );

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

                EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn_ledger || '() FROM PUBLIC';
                EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn_audit || '() FROM PUBLIC';
                EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn_batch || '() FROM PUBLIC';
                EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn_item || '() FROM PUBLIC';
                FOREACH v_role IN ARRAY ARRAY['anon', 'authenticated'] LOOP
                    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = v_role) THEN
                        EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn_ledger || '() FROM ' || quote_ident(v_role);
                        EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn_audit || '() FROM ' || quote_ident(v_role);
                        EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn_batch || '() FROM ' || quote_ident(v_role);
                        EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_fn_item || '() FROM ' || quote_ident(v_role);
                    END IF;
                END LOOP;

                EXECUTE 'DROP TRIGGER IF EXISTS trg_vendor_ledger_entries_immutable ON ' || v_tbl_ledger;
                EXECUTE
                    'CREATE TRIGGER trg_vendor_ledger_entries_immutable '
                    'BEFORE UPDATE OR DELETE ON ' || v_tbl_ledger || ' '
                    'FOR EACH ROW EXECUTE FUNCTION ' || v_fn_ledger || '()';

                EXECUTE 'DROP TRIGGER IF EXISTS trg_payout_audit_logs_immutable ON ' || v_tbl_audit;
                EXECUTE
                    'CREATE TRIGGER trg_payout_audit_logs_immutable '
                    'BEFORE UPDATE OR DELETE ON ' || v_tbl_audit || ' '
                    'FOR EACH ROW EXECUTE FUNCTION ' || v_fn_audit || '()';

                EXECUTE 'DROP TRIGGER IF EXISTS trg_payout_batches_paid_immutable ON ' || v_tbl_batch;
                EXECUTE
                    'CREATE TRIGGER trg_payout_batches_paid_immutable '
                    'BEFORE UPDATE OR DELETE ON ' || v_tbl_batch || ' '
                    'FOR EACH ROW EXECUTE FUNCTION ' || v_fn_batch || '()';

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
            BEGIN
                EXECUTE 'DROP TRIGGER IF EXISTS trg_payout_batch_items_paid_immutable ON ' || v_schema_ident || '.payout_batch_items';
                EXECUTE 'DROP TRIGGER IF EXISTS trg_payout_batches_paid_immutable ON ' || v_schema_ident || '.payout_batches';
                EXECUTE 'DROP TRIGGER IF EXISTS trg_payout_audit_logs_immutable ON ' || v_schema_ident || '.payout_audit_logs';
                EXECUTE 'DROP TRIGGER IF EXISTS trg_vendor_ledger_entries_immutable ON ' || v_schema_ident || '.vendor_ledger_entries';

                EXECUTE 'DROP FUNCTION IF EXISTS ' || v_schema_ident || '.prevent_paid_payout_batch_item_mutation()';
                EXECUTE 'DROP FUNCTION IF EXISTS ' || v_schema_ident || '.prevent_paid_payout_batch_mutation()';
                EXECUTE 'DROP FUNCTION IF EXISTS ' || v_schema_ident || '.prevent_payout_audit_log_mutation()';
                EXECUTE 'DROP FUNCTION IF EXISTS ' || v_schema_ident || '.prevent_vendor_ledger_entry_mutation()';
            END
            $block$;
            """
        )
    )
