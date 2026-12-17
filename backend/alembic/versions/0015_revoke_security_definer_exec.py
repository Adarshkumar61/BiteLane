"""Revoke PUBLIC, anon, and authenticated EXECUTE on SECURITY DEFINER functions.

Revision ID: 0015_revoke_security_definer_exec
Revises: 0014_vendor_types
Create Date: 2026-12-17

Addresses Supabase database security lints:
- 0028_anon_security_definer_function_executable
- 0029_authenticated_security_definer_function_executable

Revokes unnecessary RPC/EXECUTE privileges from PUBLIC, anon, and authenticated on
trigger / event-trigger SECURITY DEFINER functions in `public`, while preserving
owner (`postgres`) and `supabase_auth_admin` execution required by `auth.users`
triggers and DDL `ensure_rls` event triggers.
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
        BEGIN
            IF to_regprocedure('public.handle_new_user()') IS NOT NULL THEN
                REVOKE ALL ON FUNCTION public.handle_new_user() FROM PUBLIC;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                    REVOKE EXECUTE ON FUNCTION public.handle_new_user() FROM anon;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                    REVOKE EXECUTE ON FUNCTION public.handle_new_user() FROM authenticated;
                END IF;
                EXECUTE format('GRANT EXECUTE ON FUNCTION public.handle_new_user() TO %I', current_user);
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'postgres') THEN
                    GRANT EXECUTE ON FUNCTION public.handle_new_user() TO postgres;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'supabase_auth_admin') THEN
                    GRANT EXECUTE ON FUNCTION public.handle_new_user() TO supabase_auth_admin;
                END IF;
            END IF;

            IF to_regprocedure('public.handle_auth_user_email_updated()') IS NOT NULL THEN
                REVOKE ALL ON FUNCTION public.handle_auth_user_email_updated() FROM PUBLIC;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                    REVOKE EXECUTE ON FUNCTION public.handle_auth_user_email_updated() FROM anon;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                    REVOKE EXECUTE ON FUNCTION public.handle_auth_user_email_updated() FROM authenticated;
                END IF;
                EXECUTE format(
                    'GRANT EXECUTE ON FUNCTION public.handle_auth_user_email_updated() TO %I',
                    current_user
                );
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'postgres') THEN
                    GRANT EXECUTE ON FUNCTION public.handle_auth_user_email_updated() TO postgres;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'supabase_auth_admin') THEN
                    GRANT EXECUTE ON FUNCTION public.handle_auth_user_email_updated() TO supabase_auth_admin;
                END IF;
            END IF;

            IF to_regprocedure('public.rls_auto_enable()') IS NOT NULL THEN
                REVOKE ALL ON FUNCTION public.rls_auto_enable() FROM PUBLIC;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                    REVOKE EXECUTE ON FUNCTION public.rls_auto_enable() FROM anon;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                    REVOKE EXECUTE ON FUNCTION public.rls_auto_enable() FROM authenticated;
                END IF;
                EXECUTE format('GRANT EXECUTE ON FUNCTION public.rls_auto_enable() TO %I', current_user);
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'postgres') THEN
                    GRANT EXECUTE ON FUNCTION public.rls_auto_enable() TO postgres;
                END IF;
            END IF;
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
        BEGIN
            IF to_regprocedure('public.handle_new_user()') IS NOT NULL THEN
                GRANT EXECUTE ON FUNCTION public.handle_new_user() TO PUBLIC;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                    GRANT EXECUTE ON FUNCTION public.handle_new_user() TO anon;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                    GRANT EXECUTE ON FUNCTION public.handle_new_user() TO authenticated;
                END IF;
            END IF;

            IF to_regprocedure('public.handle_auth_user_email_updated()') IS NOT NULL THEN
                GRANT EXECUTE ON FUNCTION public.handle_auth_user_email_updated() TO PUBLIC;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                    GRANT EXECUTE ON FUNCTION public.handle_auth_user_email_updated() TO anon;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                    GRANT EXECUTE ON FUNCTION public.handle_auth_user_email_updated() TO authenticated;
                END IF;
            END IF;

            IF to_regprocedure('public.rls_auto_enable()') IS NOT NULL THEN
                GRANT EXECUTE ON FUNCTION public.rls_auto_enable() TO PUBLIC;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'anon') THEN
                    GRANT EXECUTE ON FUNCTION public.rls_auto_enable() TO anon;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN
                    GRANT EXECUTE ON FUNCTION public.rls_auto_enable() TO authenticated;
                END IF;
            END IF;
        END
        $block$;
        """
    )
