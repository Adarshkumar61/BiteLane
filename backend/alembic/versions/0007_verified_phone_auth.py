"""Support verified phone sign-in and optional profile email.

Revision ID: 0007_verified_phone_auth
Revises: 0006_refund_lifecycle
Create Date: 2026-12-04
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0007_verified_phone_auth"
down_revision: Union[str, Sequence[str], None] = "0006_refund_lifecycle"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("profiles", sa.Column("email", sa.String(length=320), nullable=True))
    op.add_column("profiles", sa.Column("verified_phone", sa.String(length=32), nullable=True))
    op.add_column(
        "profiles",
        sa.Column("phone_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.phone_number_key(raw_phone text)
        RETURNS text
        LANGUAGE sql
        IMMUTABLE
        STRICT
        SET search_path = ''
        AS $function$
            SELECT CASE
                WHEN left(btrim(raw_phone), 1) = '+'
                     AND length(digits) BETWEEN 8 AND 15
                    THEN '+' || digits
                WHEN length(digits) = 10 THEN '+91' || digits
                WHEN length(digits) = 11 AND left(digits, 1) = '0'
                    THEN '+91' || right(digits, 10)
                WHEN length(digits) = 12 AND left(digits, 2) = '91'
                    THEN '+' || digits
                ELSE NULL
            END
            FROM (
                SELECT regexp_replace(raw_phone, '[^0-9]', '', 'g') AS digits
            ) AS normalized;
        $function$;
        """
    )
    op.execute(
        """
        UPDATE public.profiles AS profile
        SET email = auth_user.email
        FROM auth.users AS auth_user
        WHERE profile.id = auth_user.id
          AND profile.email IS NULL
          AND NULLIF(auth_user.email, '') IS NOT NULL;
        """
    )
    op.execute(
        """
        UPDATE public.profiles AS profile
        SET verified_phone = auth_user.phone,
            phone_verified_at = auth_user.phone_confirmed_at
        FROM auth.users AS auth_user
        WHERE profile.id = auth_user.id
          AND auth_user.phone_confirmed_at IS NOT NULL
          AND NULLIF(auth_user.phone, '') IS NOT NULL;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.handle_new_user()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = ''
        AS $function$
        DECLARE
            normalized_phone text;
            has_verified_phone boolean;
        BEGIN
            has_verified_phone :=
                NEW.phone_confirmed_at IS NOT NULL
                AND NULLIF(NEW.phone, '') IS NOT NULL;
            IF has_verified_phone THEN
                normalized_phone := public.phone_number_key(NEW.phone);
                IF normalized_phone IS NOT NULL THEN
                    PERFORM pg_advisory_xact_lock(
                        hashtext(normalized_phone),
                        hashtext('profiles.phone')
                    );
                    IF EXISTS (
                        SELECT 1
                        FROM public.profiles AS existing_profile
                        WHERE existing_profile.id <> NEW.id
                          AND (
                              public.phone_number_key(existing_profile.verified_phone)
                                  = normalized_phone
                              OR public.phone_number_key(existing_profile.phone)
                                  = normalized_phone
                          )
                    ) THEN
                        RAISE EXCEPTION
                            'Verified phone number is already associated with another profile'
                            USING ERRCODE = '23505';
                    END IF;
                END IF;
            END IF;

            IF TG_OP = 'INSERT' THEN
                INSERT INTO public.profiles (
                    id,
                    full_name,
                    email,
                    phone,
                    verified_phone,
                    phone_verified_at,
                    role
                )
                VALUES (
                    NEW.id,
                    NULLIF(NEW.raw_user_meta_data ->> 'full_name', ''),
                    NULLIF(NEW.raw_user_meta_data ->> 'profile_email', ''),
                    CASE WHEN has_verified_phone THEN NEW.phone ELSE NULL END,
                    CASE WHEN has_verified_phone THEN NEW.phone ELSE NULL END,
                    CASE
                        WHEN has_verified_phone THEN NEW.phone_confirmed_at
                        ELSE NULL
                    END,
                    'customer'
                )
                ON CONFLICT (id) DO NOTHING;
            ELSE
                UPDATE public.profiles
                SET phone = CASE
                        WHEN has_verified_phone AND phone IS NULL THEN NEW.phone
                        ELSE phone
                    END,
                    verified_phone = CASE
                        WHEN has_verified_phone THEN NEW.phone
                        ELSE NULL
                    END,
                    phone_verified_at = CASE
                        WHEN has_verified_phone THEN NEW.phone_confirmed_at
                        ELSE NULL
                    END,
                    updated_at = now()
                WHERE id = NEW.id;
            END IF;
            RETURN NEW;
        END;
        $function$;
        """
    )
    op.execute(
        """
        DROP TRIGGER IF EXISTS on_auth_user_phone_updated ON auth.users;
        CREATE TRIGGER on_auth_user_phone_updated
        AFTER UPDATE OF phone, phone_confirmed_at ON auth.users
        FOR EACH ROW
        EXECUTE FUNCTION public.handle_new_user();
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TRIGGER IF EXISTS on_auth_user_phone_updated ON auth.users;"
    )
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
    op.execute("DROP FUNCTION IF EXISTS public.phone_number_key(text);")
    op.drop_column("profiles", "phone_verified_at")
    op.drop_column("profiles", "verified_phone")
    op.drop_column("profiles", "email")
