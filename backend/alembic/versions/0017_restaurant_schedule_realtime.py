"""Add restaurant daily schedule columns and public-menu Broadcast RLS policy.

Revision ID: 0017_restaurant_schedule_realtime
Revises: 0016_pickup_completion_bypass
Create Date: 2026-12-18
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = "0017_restaurant_schedule_realtime"
down_revision: Union[str, Sequence[str], None] = "0016_pickup_completion_bypass"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    op.add_column("restaurants", sa.Column("opening_time", sa.Time(), nullable=True))
    op.add_column("restaurants", sa.Column("closing_time", sa.Time(), nullable=True))
    op.add_column(
        "restaurants",
        sa.Column(
            "is_closed",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.add_column(
        "restaurants",
        sa.Column(
            "closed_days",
            sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql"),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )
    op.add_column(
        "restaurants",
        sa.Column(
            "timezone",
            sa.String(length=64),
            nullable=False,
            server_default=sa.text("'Asia/Kolkata'"),
        ),
    )

    with op.batch_alter_table("restaurants") as batch_op:
        batch_op.create_check_constraint(
            "ck_restaurants_schedule_times_paired",
            "(opening_time IS NULL AND closing_time IS NULL) OR "
            "(opening_time IS NOT NULL AND closing_time IS NOT NULL)",
        )
        batch_op.create_check_constraint(
            "ck_restaurants_schedule_times_distinct",
            "opening_time IS NULL OR opening_time <> closing_time",
        )
        batch_op.create_check_constraint(
            "ck_restaurants_timezone_nonblank",
            "length(trim(timezone)) > 0",
        )

    if _is_postgresql():
        op.create_check_constraint(
            "ck_restaurants_closed_days_array",
            "restaurants",
            "jsonb_typeof(closed_days) = 'array'",
        )

        op.execute(
            r"""
            DO $block$
            DECLARE
                v_messages_oid oid;
                v_rls_enabled boolean;
                v_owner_role name;
                v_has_topic_fn boolean;
                v_can_alter_owner boolean;
                v_policy record;
                v_qual_norm text;
                v_expected_qual text;
                v_pub_prefix text;
            BEGIN
                SELECT
                    c.oid,
                    c.relrowsecurity,
                    pg_get_userbyid(c.relowner)::name
                INTO
                    v_messages_oid,
                    v_rls_enabled,
                    v_owner_role
                FROM pg_class AS c
                INNER JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'realtime'
                  AND c.relname = 'messages'
                  AND c.relkind IN ('r', 'p');

                SELECT EXISTS (
                    SELECT 1
                    FROM pg_proc AS p
                    INNER JOIN pg_namespace AS n ON n.oid = p.pronamespace
                    WHERE n.nspname = 'realtime' AND p.proname = 'topic'
                ) INTO v_has_topic_fn;

                IF v_messages_oid IS NULL OR NOT v_has_topic_fn THEN
                    RETURN;
                END IF;

                SELECT (
                    pg_has_role(current_user, v_owner_role, 'MEMBER')
                    OR EXISTS (
                        SELECT 1
                        FROM pg_roles
                        WHERE rolname = current_user
                          AND rolsuper
                    )
                ) INTO v_can_alter_owner;

                IF NOT COALESCE(v_rls_enabled, false) THEN
                    IF NOT COALESCE(v_can_alter_owner, false) THEN
                        RAISE EXCEPTION
                            'Cannot enable RLS on realtime.messages: role % is not a member of owner role %.',
                            current_user,
                            v_owner_role
                            USING ERRCODE = '42501';
                    END IF;
                    ALTER TABLE realtime.messages ENABLE ROW LEVEL SECURITY;
                END IF;

                IF COALESCE(v_can_alter_owner, false) THEN
                    DROP POLICY IF EXISTS bitelane_realtime_menu_select ON realtime.messages;
                    EXECUTE format(
                        $sql$
                        CREATE POLICY bitelane_realtime_menu_select
                            ON realtime.messages
                            FOR SELECT
                            TO anon, authenticated
                            USING (
                                extension = 'broadcast'
                                AND EXISTS (
                                    SELECT 1
                                    FROM %I.restaurants AS r
                                    WHERE (r.status)::text = 'approved'
                                      AND realtime.topic() = ('menu:' || (r.slug)::text)
                                )
                            )
                        $sql$,
                        current_schema()
                    );
                ELSE
                    SELECT policyname, permissive, roles::name[] AS roles, cmd, qual, with_check
                    INTO v_policy
                    FROM pg_policies
                    WHERE schemaname = 'realtime'
                      AND tablename = 'messages'
                      AND policyname = 'bitelane_realtime_menu_select';

                    IF v_policy.policyname IS NULL THEN
                        RAISE EXCEPTION
                            'Role % lacks permission to create bitelane_realtime_menu_select on realtime.messages (table owner: %). Create the approved SELECT policy for anon, authenticated on menu:<slug> before running migration 0017_restaurant_schedule_realtime.',
                            current_user,
                            v_owner_role
                            USING ERRCODE = '42501';
                    END IF;

                    IF v_policy.cmd <> 'SELECT'
                       OR v_policy.permissive <> 'PERMISSIVE'
                       OR NOT (v_policy.roles @> ARRAY['anon', 'authenticated']::name[])
                       OR v_policy.roles <> ARRAY(SELECT unnest(v_policy.roles) INTERSECT SELECT unnest(ARRAY['anon', 'authenticated']::name[]) ORDER BY 1)
                       OR v_policy.with_check IS NOT NULL THEN
                        RAISE EXCEPTION
                            'Pre-applied policy bitelane_realtime_menu_select on realtime.messages failed role/command validation (cmd=%, permissive=%, roles=%).',
                            v_policy.cmd,
                            v_policy.permissive,
                            v_policy.roles
                            USING ERRCODE = '42501';
                    END IF;

                    v_pub_prefix := lower(current_schema()) || '.';
                    v_qual_norm := regexp_replace(
                        lower(replace(COALESCE(v_policy.qual, ''), '"', '')),
                        '\s+',
                        ' ',
                        'g'
                    );
                    v_qual_norm := replace(v_qual_norm, 'public.restaurants', 'restaurants');
                    v_qual_norm := replace(v_qual_norm, v_pub_prefix || 'restaurants', 'restaurants');
                    v_expected_qual := regexp_replace(
                        lower(
                            replace(
                                '((extension = ''broadcast''::text) and (exists ( select 1 from restaurants r where (((r.status)::text = ''approved''::text) and (realtime.topic() = (''menu:''::text || (r.slug)::text))))))',
                                '"',
                                ''
                            )
                        ),
                        '\s+',
                        ' ',
                        'g'
                    );

                    IF v_qual_norm IS DISTINCT FROM v_expected_qual THEN
                        RAISE EXCEPTION
                            'Pre-applied policy bitelane_realtime_menu_select on realtime.messages failed semantic validation (normalized qual=%).',
                            v_qual_norm
                            USING ERRCODE = '42501';
                    END IF;
                END IF;
            END
            $block$;
            """
        )


def downgrade() -> None:
    if _is_postgresql():
        op.execute(
            r"""
            DO $block$
            DECLARE
                v_messages_oid oid;
                v_owner_role name;
                v_can_alter_owner boolean;
                v_policy_exists boolean;
            BEGIN
                SELECT
                    c.oid,
                    pg_get_userbyid(c.relowner)::name
                INTO
                    v_messages_oid,
                    v_owner_role
                FROM pg_class AS c
                INNER JOIN pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'realtime'
                  AND c.relname = 'messages'
                  AND c.relkind IN ('r', 'p');

                IF v_messages_oid IS NULL THEN
                    RETURN;
                END IF;

                SELECT EXISTS (
                    SELECT 1
                    FROM pg_policies
                    WHERE schemaname = 'realtime'
                      AND tablename = 'messages'
                      AND policyname = 'bitelane_realtime_menu_select'
                ) INTO v_policy_exists;

                IF NOT COALESCE(v_policy_exists, false) THEN
                    RETURN;
                END IF;

                SELECT (
                    pg_has_role(current_user, v_owner_role, 'MEMBER')
                    OR EXISTS (
                        SELECT 1
                        FROM pg_roles
                        WHERE rolname = current_user
                          AND rolsuper
                    )
                ) INTO v_can_alter_owner;

                IF NOT COALESCE(v_can_alter_owner, false) THEN
                    RAISE EXCEPTION
                        USING ERRCODE = '42501',
                              MESSAGE = 'Insufficient privileges for '
                                  || current_user
                                  || ' to drop bitelane_realtime_menu_select on realtime.messages during downgrade (table owner: '
                                  || v_owner_role
                                  || ').';
                END IF;

                DROP POLICY IF EXISTS bitelane_realtime_menu_select ON realtime.messages;
            END
            $block$;
            """
        )
        op.drop_constraint("ck_restaurants_closed_days_array", "restaurants", type_="check")

    with op.batch_alter_table("restaurants") as batch_op:
        batch_op.drop_constraint("ck_restaurants_timezone_nonblank", type_="check")
        batch_op.drop_constraint("ck_restaurants_schedule_times_distinct", type_="check")
        batch_op.drop_constraint("ck_restaurants_schedule_times_paired", type_="check")

    op.drop_column("restaurants", "timezone")
    op.drop_column("restaurants", "closed_days")
    op.drop_column("restaurants", "is_closed")
    op.drop_column("restaurants", "closing_time")
    op.drop_column("restaurants", "opening_time")
