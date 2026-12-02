"""Provision profiles for Supabase Auth users.

Revision ID: 0002_auth_profile
Revises: 0001_phase_2a
Create Date: 2026-12-02
"""
from typing import Sequence, Union

from alembic import op


revision: str = "0002_auth_profile"
down_revision: Union[str, Sequence[str], None] = "0001_phase_2a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.handle_new_user()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = ''
        AS $function$
        BEGIN
            INSERT INTO public.profiles (id, full_name, phone, role)
            VALUES (
                NEW.id,
                NULLIF(NEW.raw_user_meta_data ->> 'full_name', ''),
                NULLIF(NEW.phone, ''),
                'customer'
            )
            ON CONFLICT (id) DO NOTHING;
            RETURN NEW;
        END;
        $function$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER on_auth_user_created
        AFTER INSERT ON auth.users
        FOR EACH ROW
        EXECUTE FUNCTION public.handle_new_user();
        """
    )
    op.execute(
        """
        INSERT INTO public.profiles (id, full_name, phone, role)
        SELECT
            users.id,
            NULLIF(users.raw_user_meta_data ->> 'full_name', ''),
            NULLIF(users.phone, ''),
            'customer'
        FROM auth.users AS users
        ON CONFLICT (id) DO NOTHING;
        """
    )
    op.execute("ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY;")


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS on_auth_user_created ON auth.users;"
    )
    op.execute("DROP FUNCTION IF EXISTS public.handle_new_user();")
    op.execute("ALTER TABLE public.profiles DISABLE ROW LEVEL SECURITY;")
