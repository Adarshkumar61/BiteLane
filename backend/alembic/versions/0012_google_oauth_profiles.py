"""Add profile completion, default location, account disablement, and Google OAuth name fallback.

Revision ID: 0012_google_oauth_profiles
Revises: 0011_phase_g_notifications
Create Date: 2026-12-06
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0012_google_oauth_profiles"
down_revision: Union[str, Sequence[str], None] = "0011_phase_g_notifications"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("profiles") as batch_op:
        batch_op.add_column(
            sa.Column("default_location_type", sa.String(length=16), nullable=True),
        )
        batch_op.add_column(
            sa.Column("default_location", sa.String(length=500), nullable=True),
        )
        batch_op.add_column(
            sa.Column("profile_completed_at", sa.DateTime(timezone=True), nullable=True),
        )
        batch_op.add_column(
            sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        )
        batch_op.create_check_constraint(
            "ck_profiles_default_location_type",
            "default_location_type IS NULL OR default_location_type IN ('campus', 'outside')",
        )
        batch_op.create_check_constraint(
            "ck_profiles_default_location_nonblank",
            "default_location IS NULL OR "
            "(length(trim(default_location)) > 0 AND length(default_location) <= 500)",
        )
        batch_op.create_check_constraint(
            "ck_profiles_location_fields_paired",
            "(default_location_type IS NULL AND default_location IS NULL) OR "
            "(default_location_type IS NOT NULL AND default_location IS NOT NULL)",
        )

    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        # Populate initial full_name from either raw_user_meta_data->>'full_name' or 'name'
        # (common for Google OAuth) without altering existing profiles or verified phone data.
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
                initial_full_name text;
            BEGIN
                initial_full_name := COALESCE(
                    NULLIF(btrim(NEW.raw_user_meta_data ->> 'full_name'), ''),
                    NULLIF(btrim(NEW.raw_user_meta_data ->> 'name'), '')
                );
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
                        initial_full_name,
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


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("LOCK TABLE public.profiles IN ACCESS EXCLUSIVE MODE"))

        has_phase_data = bind.execute(
            sa.text(
                "SELECT 1 FROM public.profiles "
                "WHERE default_location_type IS NOT NULL "
                "OR default_location IS NOT NULL "
                "OR profile_completed_at IS NOT NULL "
                "OR disabled_at IS NOT NULL "
                "LIMIT 1"
            )
        ).first()
        if has_phase_data is not None:
            raise RuntimeError(
                "Refusing downgrade: profile completion or disablement data would be lost."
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

    with op.batch_alter_table("profiles") as batch_op:
        batch_op.drop_constraint("ck_profiles_location_fields_paired", type_="check")
        batch_op.drop_constraint("ck_profiles_default_location_nonblank", type_="check")
        batch_op.drop_constraint("ck_profiles_default_location_type", type_="check")
        batch_op.drop_column("disabled_at")
        batch_op.drop_column("profile_completed_at")
        batch_op.drop_column("default_location")
        batch_op.drop_column("default_location_type")
