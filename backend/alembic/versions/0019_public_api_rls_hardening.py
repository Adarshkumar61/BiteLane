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
import re
from typing import Optional, Sequence, Union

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


ALL_RLS_TABLES = tuple(
    dict.fromkeys(
        (
            *TABLES_TO_ENABLE_RLS,
            "profiles",
            "push_subscriptions",
            "notification_outbox",
            "notification_deliveries",
            "admin_audit_logs",
            "pickup_bypass_audit_logs",
            "menu_seed_tombstones",
        )
    )
)

_CANONICAL_REALTIME_QUALS: dict[str, str] = {
    "bitelane_realtime_customer_select": (
        "((extension = 'broadcast'::text) and (( select auth.uid() as uid) is not null) "
        "and (realtime.topic() = ('customer:'::text || (( select auth.uid() as uid))::text)) "
        "and (exists ( select 1 from profiles p where ((p.id = ( select auth.uid() as uid)) "
        "and ((to_jsonb(p.*) ->> 'disabled_at'::text) is null)))))"
    ),
    "bitelane_realtime_restaurant_select": (
        "((extension = 'broadcast'::text) and (( select auth.uid() as uid) is not null) "
        "and (exists ( select 1 from ((restaurant_members rm join restaurants r on "
        "((r.id = rm.restaurant_id))) join profiles p on ((p.id = rm.user_id))) where "
        "((rm.user_id = ( select auth.uid() as uid)) and ((to_jsonb(p.*) ->> "
        "'disabled_at'::text) is null) and ((r.status)::text = 'approved'::text) and "
        "((rm.role)::text = any ((array['owner'::character varying, 'manager'::character "
        "varying, 'staff'::character varying])::text[])) and (realtime.topic() = "
        "('restaurant:'::text || (rm.restaurant_id)::text))))))"
    ),
    "bitelane_realtime_menu_select": (
        "((extension = 'broadcast'::text) and (exists ( select 1 from restaurants r where "
        "(((r.status)::text = 'approved'::text) and (realtime.topic() = ('menu:'::text || "
        "(r.slug)::text))))))"
    ),
}

_UNRESTRICTED_QUAL_TOKENS = {"true", "(true)", "1=1", "(1=1)", "1 = 1", "(1 = 1)"}


def _normalize_policy_expr(
    expr: Optional[str],
    *,
    pub_schema_prefixes: Sequence[str] = ("public",),
    realtime_schema: str = "realtime",
    auth_schema: str = "auth",
) -> Optional[str]:
    """Normalize harmless PostgreSQL deparse whitespace/schema formatting without relaxing logic."""
    if expr is None:
        return None
    cleaned = expr.strip()
    if not cleaned:
        return None
    normalized = cleaned.replace('"', "").lower()
    normalized = re.sub(r"\s+", " ", normalized)
    normalized = re.sub(r"\(\s+", "(", normalized)
    normalized = re.sub(r"\s+\)", ")", normalized)

    rt_prefix = re.escape(realtime_schema.strip().lower())
    au_prefix = re.escape(auth_schema.strip().lower())
    normalized = re.sub(
        rf"\b(?:{rt_prefix}\.)?messages\.extension\b",
        "extension",
        normalized,
    )
    if rt_prefix != "realtime":
        normalized = re.sub(rf"\b{rt_prefix}\.topic\b", "realtime.topic", normalized)
    if au_prefix != "auth":
        normalized = re.sub(rf"\b{au_prefix}\.uid\b", "auth.uid", normalized)

    for schema_name in dict.fromkeys((*pub_schema_prefixes, "public")):
        prefix = re.escape(schema_name.strip().lower())
        normalized = re.sub(
            rf"\b{prefix}\.(profiles|restaurants|restaurant_members)\b",
            r"\1",
            normalized,
        )
    return normalized


def _validate_realtime_state(bind, *, current_pub_schema: str) -> None:
    """Verify realtime.messages is an RLS-enabled table with exact Broadcast SELECT policies."""
    has_realtime_schema = bind.execute(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1
                FROM pg_catalog.pg_namespace
                WHERE nspname = 'realtime'
            )
            """
        )
    ).scalar_one()
    if not has_realtime_schema:
        raise RuntimeError(
            "Migration 0019 preflight failed: schema 'realtime' does not exist."
        )

    messages_meta = bind.execute(
        sa.text(
            """
            SELECT
                c.oid AS messages_oid,
                n.nspname::text AS schemaname,
                c.relkind::text AS relkind,
                c.relrowsecurity AS relrowsecurity,
                c.relforcerowsecurity AS relforcerowsecurity,
                pg_catalog.pg_get_userbyid(c.relowner)::text AS owner_role
            FROM pg_catalog.pg_class AS c
            INNER JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'realtime'
              AND c.relname = 'messages'
            """
        )
    ).mappings().first()
    if messages_meta is None:
        raise RuntimeError(
            "Migration 0019 preflight failed: relation realtime.messages is missing."
        )
    if messages_meta["relkind"] not in {"r", "p"}:
        raise RuntimeError(
            "Migration 0019 preflight failed: realtime.messages must be a table "
            f"or partitioned table (found relkind={messages_meta['relkind']!r})."
        )
    if not bool(messages_meta["relrowsecurity"]):
        raise RuntimeError(
            "Migration 0019 preflight failed: RLS is disabled on realtime.messages "
            "(pg_class.relrowsecurity=false). Enable ROW LEVEL SECURITY using the "
            f"table owner ({messages_meta['owner_role']}) before running migration 0019."
        )
    # Documented expectation: pg_class.relforcerowsecurity is inspected explicitly.
    # On Supabase, realtime.messages is owned by supabase_realtime_admin with
    # relforcerowsecurity=false so Realtime server internals bypass RLS while anon
    # and authenticated remain bound by RLS; true would also enforce RLS on the owner.
    if messages_meta["relforcerowsecurity"] is None:
        raise RuntimeError(
            "Migration 0019 preflight failed: could not inspect relforcerowsecurity on realtime.messages."
        )

    topic_schema = bind.execute(
        sa.text(
            """
            SELECT n.nspname::text
            FROM pg_catalog.pg_proc AS p
            INNER JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
            WHERE n.nspname = 'realtime'
              AND p.proname = 'topic'
              AND p.pronargs = 0
            LIMIT 1
            """
        )
    ).scalar_one_or_none()
    if topic_schema is None:
        raise RuntimeError(
            "Migration 0019 preflight failed: realtime.topic() function is missing."
        )
    auth_uid_schema = str(
        bind.execute(
            sa.text(
                """
                SELECT n.nspname::text
                FROM pg_catalog.pg_proc AS p
                INNER JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
                WHERE n.nspname = 'auth'
                  AND p.proname = 'uid'
                  AND p.pronargs = 0
                LIMIT 1
                """
            )
        ).scalar_one_or_none()
        or "auth"
    )
    rt_schema = str(messages_meta["schemaname"] or "realtime")

    policy_rows = bind.execute(
        sa.text(
            """
            SELECT
                n.nspname::text AS schemaname,
                c.relname::text AS tablename,
                pol.polname::text AS policyname,
                pol.polpermissive AS polpermissive,
                pol.polcmd::text AS polcmd,
                COALESCE(
                    ARRAY(
                        SELECT CASE
                            WHEN role_oid = 0::oid THEN 'PUBLIC'
                            ELSE COALESCE(r.rolname::text, role_oid::text)
                        END
                        FROM unnest(pol.polroles) AS role_oid
                        LEFT JOIN pg_catalog.pg_roles AS r ON r.oid = role_oid
                    ),
                    ARRAY[]::text[]
                ) AS roles,
                pg_catalog.pg_get_expr(pol.polqual, pol.polrelid) AS polqual,
                pg_catalog.pg_get_expr(pol.polwithcheck, pol.polrelid) AS polwithcheck
            FROM pg_catalog.pg_policy AS pol
            INNER JOIN pg_catalog.pg_class AS c ON c.oid = pol.polrelid
            INNER JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE c.oid = :messages_oid
            ORDER BY pol.polname
            """
        ),
        {"messages_oid": messages_meta["messages_oid"]},
    ).mappings().all()

    expected_policies = {
        "bitelane_realtime_customer_select": {"authenticated"},
        "bitelane_realtime_restaurant_select": {"authenticated"},
        "bitelane_realtime_menu_select": {"anon", "authenticated"},
    }
    actual_names = {row["policyname"] for row in policy_rows}
    unexpected_names = sorted(actual_names - set(expected_policies))
    if unexpected_names:
        raise RuntimeError(
            "Migration 0019 preflight failed: unexpected policies found on realtime.messages: "
            + ", ".join(unexpected_names)
        )
    missing_names = sorted(set(expected_policies) - actual_names)
    if missing_names:
        raise RuntimeError(
            "Migration 0019 preflight failed: missing required Realtime SELECT policies on realtime.messages: "
            + ", ".join(missing_names)
        )

    for row in policy_rows:
        policy_name = row["policyname"]
        expected_roles = expected_policies[policy_name]
        actual_roles = set(row["roles"] or [])
        if row["schemaname"] != rt_schema or row["tablename"] != "messages":
            raise RuntimeError(
                f"Migration 0019 preflight failed: policy {policy_name} has unexpected target "
                f"{row['schemaname']}.{row['tablename']}."
            )
        if not bool(row["polpermissive"]):
            raise RuntimeError(
                f"Migration 0019 preflight failed: policy {policy_name} on realtime.messages "
                "must be AS PERMISSIVE."
            )
        if row["polcmd"] != "r":
            raise RuntimeError(
                f"Migration 0019 preflight failed: policy {policy_name} on realtime.messages "
                f"must use SELECT ('r'), found polcmd={row['polcmd']!r}."
            )
        if "PUBLIC" in actual_roles or actual_roles != expected_roles:
            raise RuntimeError(
                f"Migration 0019 preflight failed: policy {policy_name} on realtime.messages "
                f"has invalid roles {sorted(actual_roles)} (expected {sorted(expected_roles)})."
            )
        if row["polwithcheck"] is not None:
            raise RuntimeError(
                f"Migration 0019 preflight failed: SELECT policy {policy_name} on realtime.messages "
                "must not define a WITH CHECK expression."
            )

        norm_qual = _normalize_policy_expr(
            row["polqual"],
            pub_schema_prefixes=(current_pub_schema,),
            realtime_schema=rt_schema,
            auth_schema=auth_uid_schema,
        )
        if norm_qual is None or norm_qual in _UNRESTRICTED_QUAL_TOKENS:
            raise RuntimeError(
                f"Migration 0019 preflight failed: policy {policy_name} on realtime.messages "
                "has a missing or unrestricted USING expression."
            )

        expected_qual = _normalize_policy_expr(
            _CANONICAL_REALTIME_QUALS[policy_name],
            pub_schema_prefixes=(current_pub_schema,),
            realtime_schema="realtime",
            auth_schema="auth",
        )
        if norm_qual != expected_qual:
            raise RuntimeError(
                f"Migration 0019 preflight failed: policy {policy_name} on realtime.messages "
                f"failed USING predicate verification (normalized={norm_qual})."
            )


def _preflight(bind) -> None:
    """Fail before DDL if this is not the expected managed Supabase schema."""
    missing_roles = bind.execute(
        sa.text(
            """
            SELECT required.role_name
            FROM (VALUES ('anon'), ('authenticated')) AS required(role_name)
            WHERE NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_roles AS r WHERE r.rolname = required.role_name
            )
            ORDER BY required.role_name
            """
        )
    ).scalars().all()
    if missing_roles:
        raise RuntimeError(
            "Migration 0019 requires Supabase roles: " + ", ".join(missing_roles)
        )

    has_auth_uid = bool(
        bind.execute(
            sa.text(
                """
                SELECT EXISTS (
                    SELECT 1
                    FROM pg_catalog.pg_proc AS p
                    INNER JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace
                    WHERE n.nspname = 'auth'
                      AND p.proname = 'uid'
                      AND p.pronargs = 0
                )
                """
            )
        ).scalar_one()
    )
    if not has_auth_uid:
        raise RuntimeError(
            "Migration 0019 requires auth.uid(); refusing to enable RLS without "
            "the Supabase Auth context used by the Realtime policies."
        )

    current_pub_schema = str(
        bind.execute(sa.text("SELECT current_schema()")).scalar_one() or "public"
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
                SELECT c.relname::text
                FROM pg_catalog.pg_class AS c
                INNER JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relkind IN ('r', 'p')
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

    # Ensure zero unexpected pre-existing policies exist on protected public business tables.
    existing_public_policies = bind.execute(
        sa.text(
            """
            SELECT c.relname::text AS tablename, pol.polname::text AS policyname
            FROM pg_catalog.pg_policy AS pol
            INNER JOIN pg_catalog.pg_class AS c ON c.oid = pol.polrelid
            INNER JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'public'
              AND c.relname = ANY(:protected_tables)
            ORDER BY c.relname, pol.polname
            """
        ),
        {"protected_tables": list(ALL_RLS_TABLES)},
    ).mappings().all()
    if existing_public_policies:
        summary = ", ".join(
            f"{row['tablename']}.{row['policyname']}"
            for row in existing_public_policies
        )
        raise RuntimeError(
            "Migration 0019 preflight failed: unexpected pre-existing policies found on public tables: "
            + summary
        )

    _validate_realtime_state(bind, current_pub_schema=current_pub_schema)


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
    # postgres in Supabase deployment, so revoke default ACLs on postgres when present
    # and also on the executing role if different.
    has_postgres_role = bool(
        bind.execute(
            sa.text(
                "SELECT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'postgres')"
            )
        ).scalar_one()
    )
    if has_postgres_role:
        op.execute(
            "ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public "
            "REVOKE ALL PRIVILEGES ON TABLES FROM PUBLIC, anon, authenticated"
        )
        op.execute(
            "ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public "
            "REVOKE ALL PRIVILEGES ON SEQUENCES FROM PUBLIC, anon, authenticated"
        )
    current_exec_role = str(
        bind.execute(sa.text("SELECT current_user")).scalar_one() or ""
    )
    if current_exec_role and current_exec_role != "postgres":
        op.execute(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
            "REVOKE ALL PRIVILEGES ON TABLES FROM PUBLIC, anon, authenticated"
        )
        op.execute(
            "ALTER DEFAULT PRIVILEGES IN SCHEMA public "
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
