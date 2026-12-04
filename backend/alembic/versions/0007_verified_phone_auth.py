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
                WHEN trimmed !~ '^\\+?[0-9(][0-9().[:space:]-]*$' THEN NULL
                WHEN left(trimmed, 1) = '+'
                     AND digits ~ '^[1-9][0-9]{7,14}$'
                    THEN '+' || digits
                WHEN left(trimmed, 1) <> '+'
                     AND digits ~ '^[6-9][0-9]{9}$'
                    THEN '+91' || digits
                WHEN left(trimmed, 1) <> '+'
                     AND digits ~ '^0[1-9][0-9]{9}$'
                    THEN '+91' || right(digits, 10)
                WHEN left(trimmed, 1) <> '+'
                     AND digits ~ '^[1-9][0-9]{10,14}$'
                     AND (left(digits, 2) <> '91' OR length(digits) = 12)
                    THEN '+' || digits
                ELSE NULL
            END
            FROM (
                SELECT
                    btrim(raw_phone) AS trimmed,
                    regexp_replace(raw_phone, '[^0-9]', '', 'g') AS digits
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
        DO $block$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM auth.users AS auth_user
                CROSS JOIN LATERAL (
                    SELECT public.phone_number_key(auth_user.phone) AS phone_key
                ) AS normalized
                WHERE auth_user.phone_confirmed_at IS NOT NULL
                  AND NULLIF(auth_user.phone, '') IS NOT NULL
                  AND normalized.phone_key IS NOT NULL
                GROUP BY normalized.phone_key
                HAVING count(DISTINCT auth_user.id) > 1
            ) THEN
                RAISE EXCEPTION
                    'Cannot backfill verified phones: duplicate normalized confirmed Auth phone numbers'
                    USING ERRCODE = '23505';
            END IF;

            IF EXISTS (
                SELECT 1
                FROM auth.users AS auth_user
                CROSS JOIN LATERAL (
                    SELECT public.phone_number_key(auth_user.phone) AS phone_key
                ) AS normalized
                WHERE auth_user.phone_confirmed_at IS NOT NULL
                  AND NULLIF(auth_user.phone, '') IS NOT NULL
                  AND normalized.phone_key IS NOT NULL
                  AND EXISTS (
                      SELECT 1
                      FROM public.profiles AS existing_profile
                      WHERE existing_profile.id <> auth_user.id
                        AND (
                            public.phone_number_key(existing_profile.phone)
                                = normalized.phone_key
                            OR public.phone_number_key(existing_profile.verified_phone)
                                = normalized.phone_key
                        )
                  )
            ) THEN
                RAISE EXCEPTION
                    'Cannot backfill verified phones: a confirmed Auth phone is already associated with another profile'
                    USING ERRCODE = '23505';
            END IF;
        END;
        $block$;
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
        DO $block$
        BEGIN
            IF EXISTS (
                SELECT 1
                FROM public.profiles
                WHERE verified_phone IS NOT NULL
                  AND public.phone_number_key(verified_phone) IS NULL
            ) THEN
                RAISE EXCEPTION
                    'Cannot enforce verified-phone uniqueness: an existing verified phone cannot be normalized'
                    USING ERRCODE = '22023';
            END IF;
        END;
        $block$;
        """
    )
    op.execute(
        """
        ALTER TABLE public.profiles
        ADD CONSTRAINT ck_profiles_verified_phone_normalized
        CHECK (
            verified_phone IS NULL
            OR public.phone_number_key(verified_phone) IS NOT NULL
        );
        """
    )
    op.execute(
        """
        CREATE UNIQUE INDEX uq_profiles_verified_phone_key
        ON public.profiles (public.phone_number_key(verified_phone))
        WHERE verified_phone IS NOT NULL
          AND public.phone_number_key(verified_phone) IS NOT NULL;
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
            violated_constraint text;
        BEGIN
            IF TG_OP = 'INSERT' THEN
                has_verified_phone :=
                    NEW.phone_confirmed_at IS NOT NULL
                    AND NULLIF(NEW.phone, '') IS NOT NULL;
            ELSE
                has_verified_phone :=
                    NEW.phone_confirmed_at IS NOT NULL
                    AND NULLIF(NEW.phone, '') IS NOT NULL
                    AND (
                        NEW.phone IS NOT DISTINCT FROM OLD.phone
                        OR NEW.phone_confirmed_at
                           IS DISTINCT FROM OLD.phone_confirmed_at
                    );
            END IF;
            IF has_verified_phone THEN
                normalized_phone := public.phone_number_key(NEW.phone);
                IF normalized_phone IS NULL THEN
                    RAISE EXCEPTION
                        'Verified Auth phone number cannot be normalized'
                        USING ERRCODE = '22023';
                END IF;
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
                    COALESCE(
                        NULLIF(NEW.email, ''),
                        NULLIF(NEW.raw_user_meta_data ->> 'profile_email', '')
                    ),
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
                SET email = COALESCE(
                        NULLIF(NEW.email, ''),
                        email,
                        NULLIF(NEW.raw_user_meta_data ->> 'profile_email', '')
                    ),
                    phone = CASE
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
        EXCEPTION
            WHEN unique_violation THEN
                GET STACKED DIAGNOSTICS
                    violated_constraint = CONSTRAINT_NAME;
                IF violated_constraint = 'uq_profiles_verified_phone_key' THEN
                    RAISE EXCEPTION
                        'Verified phone number is already associated with another profile'
                        USING ERRCODE = '23505',
                              CONSTRAINT = 'uq_profiles_verified_phone_key';
                END IF;
                RAISE;
        END;
        $function$;
        """
    )
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.handle_auth_user_email_updated()
        RETURNS trigger
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = ''
        AS $function$
        BEGIN
            IF NULLIF(NEW.email, '') IS NOT NULL THEN
                UPDATE public.profiles
                SET email = NEW.email,
                    updated_at = now()
                WHERE id = NEW.id
                  AND email IS DISTINCT FROM NEW.email;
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
    op.execute(
        """
        DROP TRIGGER IF EXISTS on_auth_user_email_updated ON auth.users;
        CREATE TRIGGER on_auth_user_email_updated
        AFTER UPDATE OF email ON auth.users
        FOR EACH ROW
        EXECUTE FUNCTION public.handle_auth_user_email_updated();
        """
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(
            sa.text(
                "LOCK TABLE auth.users, public.profiles "
                "IN ACCESS EXCLUSIVE MODE"
            )
        )

    has_profile_auth_data = bind.execute(
        sa.text(
            "SELECT 1 FROM public.profiles "
            "WHERE email IS NOT NULL "
            "OR verified_phone IS NOT NULL "
            "OR phone_verified_at IS NOT NULL "
            "LIMIT 1"
        )
    ).first()
    if has_profile_auth_data is not None:
        raise RuntimeError(
            "Refusing downgrade: profile email or verified-phone data would be lost."
        )

    op.execute(
        "DROP TRIGGER IF EXISTS on_auth_user_email_updated ON auth.users;"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS public.handle_auth_user_email_updated();"
    )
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
    op.drop_index(
        "uq_profiles_verified_phone_key",
        table_name="profiles",
        schema="public",
    )
    op.drop_constraint(
        "ck_profiles_verified_phone_normalized",
        "profiles",
        schema="public",
        type_="check",
    )
    op.execute("DROP FUNCTION IF EXISTS public.phone_number_key(text);")
    op.drop_column("profiles", "phone_verified_at")
    op.drop_column("profiles", "verified_phone")
    op.drop_column("profiles", "email")
