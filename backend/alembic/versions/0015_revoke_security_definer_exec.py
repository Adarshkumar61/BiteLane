"""Revoke PUBLIC, anon, and authenticated EXECUTE on SECURITY DEFINER functions.

Revision ID: 0015_revoke_security_definer_exec
Revises: 0014_vendor_types
Create Date: 2026-12-17

Addresses Supabase database security lints:
- 0028_anon_security_definer_function_executable
- 0029_authenticated_security_definer_function_executable

Revokes unnecessary RPC/EXECUTE privileges from PUBLIC, anon, and authenticated on
trigger / event-trigger SECURITY DEFINER functions in the active target schema
(`current_schema()`, defaulting to `public`), while preserving `postgres` / owner
and `supabase_auth_admin` execution required by `auth.users` triggers and DDL
`ensure_rls` event triggers.
"""
from typing import Sequence, Union

from alembic import op


revision: str = "0015_revoke_security_definer_exec"
down_revision: Union[str, Sequence[str], None] = "0014_vendor_types"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute(
        """
        DO $block$
        DECLARE
            v_schema name := COALESCE(NULLIF(current_schema(), ''), 'public');
            v_fn_name text;
            v_qualified text;
            v_oid oid;
        BEGIN
            FOREACH v_fn_name IN ARRAY ARRAY[
                'handle_new_user',
                'handle_auth_user_email_updated',
                'rls_auto_enable'
            ]
            LOOP
                v_qualified := quote_ident(v_schema) || '.' || quote_ident(v_fn_name) || '()';
                v_oid := to_regprocedure(v_qualified);
                IF v_oid IS NOT NULL THEN
                    EXECUTE 'REVOKE ALL ON FUNCTION ' || v_qualified || ' FROM PUBLIC';
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                        EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_qualified || ' FROM anon';
                    END IF;
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                        EXECUTE 'REVOKE EXECUTE ON FUNCTION ' || v_qualified || ' FROM authenticated';
                    END IF;
                    EXECUTE 'GRANT EXECUTE ON FUNCTION ' || v_qualified || ' TO ' || quote_ident(current_user);
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'postgres') THEN
                        EXECUTE 'GRANT EXECUTE ON FUNCTION ' || v_qualified || ' TO postgres';
                    END IF;
                    IF v_fn_name IN ('handle_new_user', 'handle_auth_user_email_updated')
                       AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'supabase_auth_admin') THEN
                        EXECUTE 'GRANT EXECUTE ON FUNCTION ' || v_qualified || ' TO supabase_auth_admin';
                    END IF;
                END IF;
            END LOOP;
        END
        $block$;
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    op.execute(
        """
        DO $block$
        DECLARE
            v_schema name := COALESCE(NULLIF(current_schema(), ''), 'public');
            v_fn_name text;
            v_qualified text;
            v_oid oid;
        BEGIN
            FOREACH v_fn_name IN ARRAY ARRAY[
                'handle_new_user',
                'handle_auth_user_email_updated',
                'rls_auto_enable'
            ]
            LOOP
                v_qualified := quote_ident(v_schema) || '.' || quote_ident(v_fn_name) || '()';
                v_oid := to_regprocedure(v_qualified);
                IF v_oid IS NOT NULL THEN
                    EXECUTE 'GRANT EXECUTE ON FUNCTION ' || v_qualified || ' TO PUBLIC';
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                        EXECUTE 'GRANT EXECUTE ON FUNCTION ' || v_qualified || ' TO anon';
                    END IF;
                    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                        EXECUTE 'GRANT EXECUTE ON FUNCTION ' || v_qualified || ' TO authenticated';
                    END IF;
                END IF;
            END LOOP;
        END
        $block$;
        """
    )
