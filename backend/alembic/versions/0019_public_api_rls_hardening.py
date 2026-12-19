"""Lock down Supabase public Data API access and preserve private Realtime authorization.

Revision ID: 0019_public_api_rls_hardening
Revises: 0018_catalog_seed_tracking
Create Date: 2026-12-19

FastAPI is the only business-data API. The browser uses Supabase Auth and
private Realtime channels, not direct PostgREST table access. Keep the three
minimal SELECT paths needed by the existing Realtime policies:
- an authenticated user can read only their own enabled profile;
- anon/authenticated can read only approved restaurant id/slug/status metadata;
- an authenticated user can read only their own restaurant membership fields.

All other public tables and sequences are inaccessible to anon/authenticated.
The FastAPI DATABASE_URL role (postgres, BYPASSRLS) and service_role retain
their existing trusted-server access.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "0019_public_api_rls_hardening"
down_revision: Union[str, Sequence[str], None] = "0018_catalog_seed_tracking"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


TABLES_TO_ENABLE_RLS = (
    "alembic_version",
    "restaurants",
    "restaurant_members",
    "menu_categories",
    "menu_items",
    "orders",
    "order_items",
    "payments",
    "commission_ledger",
    "pickup_verifications",
    "order_status_history",
    "razorpay_webhook_events",
    "refunds",
    "pickup_verification_events",
)


def _preflight(bind) -> None:
    """Fail before DDL if this is not the expected managed Supabase schema."""
    missing_roles = bind.execute(
        sa.text(
            """
            SELECT required.role_name
            FROM (VALUES ('anon'), ('authenticated')) AS required(role_name)
            WHERE NOT EXISTS (
                SELECT 1 FROM pg_roles AS r WHERE r.rolname = required.role_name
            )
            ORDER BY required.role_name
            """
        )
    ).scalars().all()
    if missing_roles:
        raise RuntimeError(
            "Migration 0019 requires Supabase roles: " + ", ".join(missing_roles)
        )

    if bind.execute(sa.text("SELECT to_regprocedure('auth.uid()')")).scalar_one() is None:
        raise RuntimeError(
            "Migration 0019 requires auth.uid(); refusing to enable RLS without "
            "the Supabase Auth context used by the Realtime policies."
        )

    required_tables = set(TABLES_TO_ENABLE_RLS) | {
        "profiles",
        "restaurants",
        "restaurant_members",
    }
    existing_tables = set(
        bind.execute(
            sa.text(
                """
                SELECT table_name
                FROM information_schema.tables
                WHERE table_schema = 'public'
                  AND table_type = 'BASE TABLE'
                """
            )
        ).scalars().all()
    )
    missing_tables = sorted(required_tables - existing_tables)
    if missing_tables:
        raise RuntimeError(
            "Migration 0019 is missing expected public tables: "
            + ", ".join(missing_tables)
        )

    required_columns = {
        ("profiles", "id"),
        ("profiles", "disabled_at"),
        ("restaurants", "id"),
        ("restaurants", "slug"),
        ("restaurants", "status"),
        ("restaurant_members", "restaurant_id"),
        ("restaurant_members", "user_id"),
        ("restaurant_members", "role"),
    }
    existing_columns = set(
        bind.execute(
            sa.text(
                """
                SELECT table_name, column_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name IN ('profiles', 'restaurants', 'restaurant_members')
                """
            )
        ).tuples().all()
    )
    missing_columns = sorted(required_columns - existing_columns)
    if missing_columns:
        formatted = ", ".join(f"{table}.{column}" for table, column in missing_columns)
        raise RuntimeError(
            "Migration 0019 is missing expected columns: " + formatted
        )

    # On Supabase, migration 0011 and 0017 have already validated the exact
    # customer, restaurant, and public-menu SELECT policies. Do not silently
    # harden the base tables if their dependent Realtime policies are absent.
    if bind.execute(sa.text("SELECT to_regclass('realtime.messages')")).scalar_one():
        policy_rows = bind.execute(
            sa.text(
                """
                SELECT policyname, permissive, roles, cmd
                FROM pg_policies
                WHERE schemaname = 'realtime'
                  AND tablename = 'messages'
                """
            )
        ).mappings().all()
        expected_policies = {
            "bitelane_realtime_customer_select": {"authenticated"},
            "bitelane_realtime_restaurant_select": {"authenticated"},
            "bitelane_realtime_menu_select": {"anon", "authenticated"},
        }
        actual_names = {row["policyname"] for row in policy_rows}
        if actual_names != set(expected_policies):
            raise RuntimeError(
                "Migration 0019 requires exactly the documented three "
                "Realtime SELECT policies; found: " + ", ".join(sorted(actual_names))
            )
        for row in policy_rows:
            expected_roles = expected_policies[row["policyname"]]
            actual_roles = set(row["roles"] or [])
            if (
                row["permissive"] != "PERMISSIVE"
                or row["cmd"] != "SELECT"
                or actual_roles != expected_roles
            ):
                raise RuntimeError(
                    "Migration 0019 found an unexpected Realtime policy definition: "
                    + row["policyname"]
                )


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    _preflight(bind)

    # Ensure all previously unprotected business and metadata tables enforce RLS.
    for table_name in TABLES_TO_ENABLE_RLS:
        op.execute(
            sa.text(
                f'ALTER TABLE public."{table_name}" ENABLE ROW LEVEL SECURITY'
            )
        )

    # profiles was already RLS-enabled; make that requirement explicit.
    op.execute("ALTER TABLE public.profiles ENABLE ROW LEVEL SECURITY")

    # Remove the broad Supabase Data API grants from every current public table
    # and sequence, including tables that already had RLS but no client policies.
    op.execute(
        "REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public "
        "FROM PUBLIC, anon, authenticated"
    )
    op.execute(
        "REVOKE ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA public "
        "FROM PUBLIC, anon, authenticated"
    )

    # Future Alembic-created objects are private by default too. Alembic runs as
    # postgres in this deployment, so scope the default-ACL change to that owner.
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public "
        "REVOKE ALL PRIVILEGES ON TABLES FROM PUBLIC, anon, authenticated"
    )
    op.execute(
        "ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public "
        "REVOKE ALL PRIVILEGES ON SEQUENCES FROM PUBLIC, anon, authenticated"
    )

    # Minimal read access required by the existing Realtime authorization
    # policies. No client INSERT/UPDATE/DELETE/ALL policies are created.
    op.execute("GRANT SELECT ON TABLE public.profiles TO authenticated")
    op.execute(
        "GRANT SELECT (id, slug, status) "
        "ON TABLE public.restaurants TO anon, authenticated"
    )
    op.execute(
        "GRANT SELECT (restaurant_id, user_id, role) "
        "ON TABLE public.restaurant_members TO authenticated"
    )

    op.execute(
        """
        CREATE POLICY bitelane_profile_self_select
            ON public.profiles
            AS PERMISSIVE
            FOR SELECT
            TO authenticated
            USING (
                id = (SELECT auth.uid())
                AND disabled_at IS NULL
            )
        """
    )
    op.execute(
        """
        CREATE POLICY bitelane_approved_restaurant_metadata_select
            ON public.restaurants
            AS PERMISSIVE
            FOR SELECT
            TO anon, authenticated
            USING (status = 'approved')
        """
    )
    op.execute(
        """
        CREATE POLICY bitelane_restaurant_member_self_select
            ON public.restaurant_members
            AS PERMISSIVE
            FOR SELECT
            TO authenticated
            USING (
                user_id = (SELECT auth.uid())
                AND EXISTS (
                    SELECT 1
                    FROM public.profiles AS p
                    WHERE p.id = (SELECT auth.uid())
                      AND p.disabled_at IS NULL
                )
            )
        """
    )


def downgrade() -> None:
    raise RuntimeError(
        "Refusing to downgrade 0019_public_api_rls_hardening automatically: "
        "the previous grants expose public business tables through the Supabase "
        "Data API. Recover forward with a reviewed security migration instead."
    )
