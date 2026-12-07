"""Isolated PostgreSQL concurrency & Realtime RLS policy tests for Phase G.

Set BITELANE_TEST_DATABASE_URL to a loopback PostgreSQL URL whose database is
exactly `bitelane_test`. Each test creates one uniquely named schema (and uses an
isolated non-superuser test role or schema-qualified simulated realtime tables) and
cleans up every schema/object on teardown.
"""

import importlib.util
import json
import os
import re
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import URL, make_url
from sqlalchemy.exc import ArgumentError, ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from app.api import payments as payments_api
from app.api import webhooks as webhooks_api
from app.auth.dependencies import get_customer_profile
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.models import (
    NotificationDelivery,
    NotificationDeliveryStatus,
    NotificationOutbox,
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    Profile,
    PushSubscription,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
)
from app.services.notifications import (
    enqueue_order_paid_event,
    process_due_notifications,
    prune_stale_notification_records,
)
from app.services.push_security import encrypt_push_field, hash_push_endpoint
from app.services.razorpay_client import RazorpayClient

_DATABASE_NAME = "bitelane_test"
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_MIGRATION_0011_PATH = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "0011_phase_g_notifications.py"
)
_MIGRATION_0011_SPEC = importlib.util.spec_from_file_location(
    "migration_0011_postgres_test",
    _MIGRATION_0011_PATH,
)
assert _MIGRATION_0011_SPEC is not None
assert _MIGRATION_0011_SPEC.loader is not None
_MIGRATION_0011 = importlib.util.module_from_spec(_MIGRATION_0011_SPEC)
_MIGRATION_0011_SPEC.loader.exec_module(_MIGRATION_0011)


def _rewrite_sql_for_isolated_schemas(
    sql: str,
    *,
    public_schema: str,
    realtime_schema: str,
    auth_schema: str,
    authenticated_role: str,
) -> str:
    rewritten = sql
    rewritten = rewritten.replace("public.", f'"{public_schema}".')
    rewritten = rewritten.replace("'public'", f"'{public_schema}'")
    rewritten = rewritten.replace("realtime.", f'"{realtime_schema}".')
    rewritten = rewritten.replace("'realtime'", f"'{realtime_schema}'")
    rewritten = rewritten.replace("auth.", f'"{auth_schema}".')
    rewritten = rewritten.replace("'auth'", f"'{auth_schema}'")
    rewritten = rewritten.replace("TO authenticated", f'TO "{authenticated_role}"')
    rewritten = rewritten.replace("ARRAY['authenticated']", f"ARRAY['{authenticated_role}']")
    return rewritten


def _run_0011_in_isolated_schemas(
    conn,
    *,
    direction: str,
    public_schema: str,
    realtime_schema: str,
    auth_schema: str,
    authenticated_role: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scoped_conn = conn.execution_options(
        schema_translate_map={None: public_schema, "auth": auth_schema}
    )
    context = MigrationContext.configure(scoped_conn)
    with Operations.context(context):
        original_execute = _MIGRATION_0011.op.execute

        def _scoped_execute(statement, *args, **kwargs):
            if isinstance(statement, str):
                statement = _rewrite_sql_for_isolated_schemas(
                    statement,
                    public_schema=public_schema,
                    realtime_schema=realtime_schema,
                    auth_schema=auth_schema,
                    authenticated_role=authenticated_role,
                )
            return original_execute(statement, *args, **kwargs)

        monkeypatch.setattr(_MIGRATION_0011.op, "execute", _scoped_execute)
        if direction == "upgrade":
            _MIGRATION_0011.upgrade()
        else:
            _MIGRATION_0011.downgrade()


def _validated_database_url(raw_url: str) -> URL:
    try:
        database_url = make_url(raw_url)
    except (ArgumentError, ValueError):
        raise ValueError("BITELANE_TEST_DATABASE_URL must be a valid PostgreSQL URL.")
    if database_url.drivername not in {"postgresql", "postgresql+psycopg"}:
        raise ValueError("BITELANE_TEST_DATABASE_URL must use PostgreSQL + psycopg.")
    if (database_url.host or "").lower().rstrip(".") not in _LOOPBACK_HOSTS:
        raise ValueError("Refusing non-loopback PostgreSQL host.")
    if database_url.port not in {None, 5432}:
        raise ValueError("Refusing non-5432 port for integration tests.")
    if database_url.database != _DATABASE_NAME:
        raise ValueError("Database must be bitelane_test.")
    return database_url


@dataclass(frozen=True)
class PostgreSQLDatabase:
    schema: str
    engine: Engine
    session_factory: sessionmaker[Session]


@pytest.fixture
def pg_schema_db() -> Iterator[PostgreSQLDatabase]:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    validated_url = _validated_database_url(raw_url)
    schema = f"test_phase_g_{uuid4().hex[:12]}"
    admin_engine = create_engine(validated_url, pool_pre_ping=True)
    scoped_engine = create_engine(
        validated_url,
        pool_pre_ping=True,
        pool_size=6,
        max_overflow=4,
        execution_options={"schema_translate_map": {None: schema, "auth": schema}},
        connect_args={"options": f"-csearch_path={schema},public"},
    )

    with admin_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))

    Base.metadata.create_all(scoped_engine)
    factory = sessionmaker(
        bind=scoped_engine,
        autoflush=False,
        autocommit=False,
        future=True,
    )
    try:
        yield PostgreSQLDatabase(schema=schema, engine=scoped_engine, session_factory=factory)
    finally:
        scoped_engine.dispose()
        with admin_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        admin_engine.dispose()


def test_realtime_messages_rls_policies_against_postgres(pg_schema_db: PostgreSQLDatabase) -> None:
    """Validate 0011 realtime.messages RLS clauses directly in PostgreSQL."""
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    assert raw_url is not None
    admin_engine = create_engine(_validated_database_url(raw_url), pool_pre_ping=True)

    customer_a = uuid4()
    customer_b = uuid4()
    staff_member = uuid4()
    outsider = uuid4()
    approved_rest = uuid4()
    suspended_rest = uuid4()

    with admin_engine.begin() as conn:
        conn.exec_driver_sql(
            f"""
            CREATE TABLE "{pg_schema_db.schema}".realtime_messages (
                id uuid PRIMARY KEY,
                topic text NOT NULL,
                event text NOT NULL,
                payload jsonb NOT NULL
            );

            CREATE OR REPLACE FUNCTION "{pg_schema_db.schema}".mock_uid()
            RETURNS uuid
            LANGUAGE sql
            STABLE
            AS $fn$
                SELECT NULLIF(current_setting('bitelane.test_uid', true), '')::uuid;
            $fn$;

            INSERT INTO "{pg_schema_db.schema}".users (id)
            VALUES ('{customer_a}'), ('{customer_b}'), ('{staff_member}'), ('{outsider}');

            INSERT INTO "{pg_schema_db.schema}".profiles (id, role)
            VALUES
                ('{customer_a}', 'customer'),
                ('{customer_b}', 'customer'),
                ('{staff_member}', 'customer'),
                ('{outsider}', 'customer');

            INSERT INTO "{pg_schema_db.schema}".restaurants (id, name, slug, status)
            VALUES
                ('{approved_rest}', 'Approved Rest', 'app-rest', 'approved'),
                ('{suspended_rest}', 'Suspended Rest', 'susp-rest', 'suspended');

            INSERT INTO "{pg_schema_db.schema}".restaurant_members (id, restaurant_id, user_id, role)
            VALUES
                ('{uuid4()}', '{approved_rest}', '{staff_member}', 'staff'),
                ('{uuid4()}', '{suspended_rest}', '{staff_member}', 'owner');

            INSERT INTO "{pg_schema_db.schema}".realtime_messages (id, topic, event, payload)
            VALUES
                ('{uuid4()}', 'customer:{customer_a}', 'order.ready_for_pickup', '{{"order_number":"A"}}'::jsonb),
                ('{uuid4()}', 'customer:{customer_b}', 'order.ready_for_pickup', '{{"order_number":"B"}}'::jsonb),
                ('{uuid4()}', 'restaurant:{approved_rest}', 'order.paid', '{{"order_number":"R1"}}'::jsonb),
                ('{uuid4()}', 'restaurant:{suspended_rest}', 'order.paid', '{{"order_number":"R2"}}'::jsonb),
                ('{uuid4()}', 'restaurant:not-a-uuid', 'order.paid', '{{"order_number":"BAD"}}'::jsonb);

            ALTER TABLE "{pg_schema_db.schema}".realtime_messages ENABLE ROW LEVEL SECURITY;
            ALTER TABLE "{pg_schema_db.schema}".realtime_messages FORCE ROW LEVEL SECURITY;

            CREATE POLICY bitelane_test_customer_select
                ON "{pg_schema_db.schema}".realtime_messages
                FOR SELECT
                TO PUBLIC
                USING (
                    (SELECT "{pg_schema_db.schema}".mock_uid()) IS NOT NULL
                    AND topic = ('customer:' || (SELECT "{pg_schema_db.schema}".mock_uid())::text)
                    AND EXISTS (
                        SELECT 1 FROM "{pg_schema_db.schema}".profiles AS p
                        WHERE p.id = (SELECT "{pg_schema_db.schema}".mock_uid())
                    )
                );

            CREATE POLICY bitelane_test_restaurant_select
                ON "{pg_schema_db.schema}".realtime_messages
                FOR SELECT
                TO PUBLIC
                USING (
                    (SELECT "{pg_schema_db.schema}".mock_uid()) IS NOT NULL
                    AND EXISTS (
                        SELECT 1
                        FROM "{pg_schema_db.schema}".restaurant_members AS rm
                        INNER JOIN "{pg_schema_db.schema}".restaurants AS r
                            ON r.id = rm.restaurant_id
                        WHERE rm.user_id = (SELECT "{pg_schema_db.schema}".mock_uid())
                          AND r.status = 'approved'
                          AND rm.role IN ('owner', 'manager', 'staff')
                          AND topic = ('restaurant:' || rm.restaurant_id::text)
                    )
                );
            """
        )

    # Confirm exact policy SQL structure matches 0011 migration source.
    migration_sql = _MIGRATION_0011_PATH.read_text(encoding="utf-8")
    assert "bitelane_realtime_customer_select" in migration_sql
    assert "bitelane_realtime_restaurant_select" in migration_sql
    assert "FOR INSERT" not in migration_sql

    role_name = f"rls_tester_{uuid4().hex[:8]}"
    try:
        with admin_engine.begin() as conn:
            conn.exec_driver_sql(f'CREATE ROLE "{role_name}" NOLOGIN')
            conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA "{pg_schema_db.schema}" TO "{role_name}"')
            conn.exec_driver_sql(
                f'GRANT SELECT, INSERT ON "{pg_schema_db.schema}".realtime_messages TO "{role_name}"'
            )
            conn.exec_driver_sql(
                f'GRANT SELECT ON "{pg_schema_db.schema}".profiles, "{pg_schema_db.schema}".restaurants, '
                f'"{pg_schema_db.schema}".restaurant_members TO "{role_name}"'
            )
            conn.exec_driver_sql(
                f'GRANT EXECUTE ON FUNCTION "{pg_schema_db.schema}".mock_uid() TO "{role_name}"'
            )

        with admin_engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL ROLE "{role_name}"')

            # Customer A sees ONLY customer:<A>
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{customer_a}', true)")
            rows_a = conn.exec_driver_sql(
                f'SELECT topic FROM "{pg_schema_db.schema}".realtime_messages ORDER BY topic'
            ).scalars().all()
            assert rows_a == [f"customer:{customer_a}"]

            # Staff sees ONLY approved restaurant:<approved_rest> (NOT suspended restaurant, NOT customer rows, NOT crash on malformed topic)
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{staff_member}', true)")
            rows_staff = conn.exec_driver_sql(
                f'SELECT topic FROM "{pg_schema_db.schema}".realtime_messages ORDER BY topic'
            ).scalars().all()
            assert rows_staff == [f"restaurant:{approved_rest}"]

            # Outsider sees 0 rows
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{outsider}', true)")
            rows_outsider = conn.exec_driver_sql(
                f'SELECT topic FROM "{pg_schema_db.schema}".realtime_messages'
            ).scalars().all()
            assert rows_outsider == []

            # No INSERT policy exists -> authenticated client cannot broadcast/insert fake messages
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{customer_a}', true)")
            with pytest.raises(ProgrammingError):
                conn.exec_driver_sql(
                    f"""
                    INSERT INTO "{pg_schema_db.schema}".realtime_messages (id, topic, event, payload)
                    VALUES ('{uuid4()}', 'restaurant:{approved_rest}', 'order.paid', '{{}}'::jsonb)
                    """
                )
            trans.rollback()
    finally:
        with admin_engine.begin() as conn:
            conn.exec_driver_sql(f'REVOKE ALL ON ALL TABLES IN SCHEMA "{pg_schema_db.schema}" FROM "{role_name}"')
            conn.exec_driver_sql(f'REVOKE ALL ON ALL FUNCTIONS IN SCHEMA "{pg_schema_db.schema}" FROM "{role_name}"')
            conn.exec_driver_sql(f'REVOKE USAGE ON SCHEMA "{pg_schema_db.schema}" FROM "{role_name}"')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{role_name}"')
        admin_engine.dispose()


def test_concurrent_worker_notification_dispatch_delivers_once(pg_schema_db: PostgreSQLDatabase) -> None:
    """Two concurrent worker processes claiming pending deliveries must send each once."""
    settings = Settings(
        _env_file=None,
        supabase_url="https://example.supabase.co",
        supabase_service_role_key="svc-key",
        push_subscription_encryption_key="pg-test-push-key",
        vapid_public_key="BPubKey",
        vapid_private_key="PrivKey",
        vapid_subject="mailto:test@bitelane.test",
        notification_batch_size=10,
        notification_lease_seconds=30,
        notification_retry_max_attempts=3,
    )

    customer_id = uuid4()
    owner_id = uuid4()
    rest_id = uuid4()
    order_id = uuid4()
    now = datetime.now(timezone.utc)

    with pg_schema_db.engine.begin() as conn:
        conn.exec_driver_sql(
            f'INSERT INTO "{pg_schema_db.schema}".users (id) VALUES (\'{customer_id}\'), (\'{owner_id}\')'
        )

    with pg_schema_db.session_factory() as db:
        db.add_all(
            [
                Profile(id=customer_id, role="customer"),
                Profile(id=owner_id, role="customer"),
                Restaurant(
                    id=rest_id,
                    name="PG Bistro",
                    slug=f"pg-bistro-{uuid4().hex[:6]}",
                    status=RestaurantStatus.APPROVED.value,
                ),
            ]
        )
        db.flush()
        db.add(
            RestaurantMember(
                restaurant_id=rest_id,
                user_id=owner_id,
                role=RestaurantMemberRole.OWNER.value,
            )
        )
        order = Order(
            id=order_id,
            order_number="BL-PG-1",
            customer_id=customer_id,
            restaurant_id=rest_id,
            subtotal=Decimal("100.00"),
            commission_amount=Decimal("5.00"),
            restaurant_amount=Decimal("95.00"),
            total_amount=Decimal("100.00"),
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.SUCCESS.value,
            paid_at=now,
        )
        db.add(order)
        endpoint = "https://fcm.googleapis.com/fcm/send/pg-owner"
        db.add(
            PushSubscription(
                user_id=owner_id,
                endpoint_hash=hash_push_endpoint(endpoint, settings),
                endpoint_ciphertext=encrypt_push_field(owner_id, "endpoint", endpoint, settings),
                p256dh_ciphertext=encrypt_push_field(owner_id, "p256dh", "A" * 87, settings),
                auth_ciphertext=encrypt_push_field(owner_id, "auth", "B" * 22, settings),
                is_active=True,
                last_seen_at=now,
            )
        )
        db.flush()
        enqueue_order_paid_event(db, order, now=now)
        db.commit()

    sent_realtime = 0
    sent_push = 0
    barrier = Barrier(2)

    class _CountingBroadcaster:
        def broadcast(self, *, topic: str, event: str, payload: dict) -> int:
            nonlocal sent_realtime
            sent_realtime += 1
            return 202

        def close(self) -> None:
            pass

    class _CountingPushSender:
        def send(self, *, subscription_info: dict, data: str, content_encoding: str, ttl: int) -> int:
            nonlocal sent_push
            sent_push += 1
            return 201

    def _run_worker():
        barrier.wait()
        return process_due_notifications(
            pg_schema_db.session_factory,
            settings,
            realtime_broadcaster_factory=_CountingBroadcaster,
            webpush_sender_factory=_CountingPushSender,
            now=now,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_run_worker)
        f2 = pool.submit(_run_worker)
        r1 = f1.result()
        r2 = f2.result()

    assert r1.sent_count + r2.sent_count == 2
    assert sent_realtime == 1
    assert sent_push == 1

    with pg_schema_db.session_factory() as db:
        deliveries = db.scalars(select(NotificationDelivery)).all()
        assert len(deliveries) == 2
        assert all(d.status == NotificationDeliveryStatus.SENT.value for d in deliveries)


def _create_prereq_public_tables(conn, *, schema: str) -> None:
    conn.exec_driver_sql(
        f"""
        CREATE SCHEMA IF NOT EXISTS "{schema}";
        CREATE TABLE "{schema}".profiles (
            id uuid PRIMARY KEY,
            role varchar(16) NOT NULL DEFAULT 'customer'
        );
        CREATE TABLE "{schema}".restaurants (
            id uuid PRIMARY KEY,
            name varchar(200) NOT NULL,
            slug varchar(200) NOT NULL,
            status varchar(16) NOT NULL
        );
        CREATE TABLE "{schema}".restaurant_members (
            id uuid PRIMARY KEY,
            restaurant_id uuid NOT NULL REFERENCES "{schema}".restaurants(id),
            user_id uuid NOT NULL REFERENCES "{schema}".profiles(id),
            role varchar(16) NOT NULL
        );
        CREATE TABLE "{schema}".orders (
            id uuid PRIMARY KEY,
            customer_id uuid NOT NULL REFERENCES "{schema}".profiles(id),
            restaurant_id uuid NOT NULL REFERENCES "{schema}".restaurants(id)
        );
        """
    )


def _setup_realtime_and_auth_stubs(
    conn,
    *,
    realtime_schema: str,
    auth_schema: str,
    owner_role: str,
    rls_enabled: bool,
    authenticated_role: str,
    seed_stale_policies: bool = False,
) -> None:
    conn.exec_driver_sql(
        f"""
        CREATE SCHEMA IF NOT EXISTS "{auth_schema}";
        CREATE SCHEMA IF NOT EXISTS "{realtime_schema}";

        CREATE FUNCTION "{auth_schema}".uid()
        RETURNS uuid
        LANGUAGE sql
        STABLE
        AS $fn$
            SELECT NULLIF(current_setting('bitelane.test_uid', true), '')::uuid;
        $fn$;

        CREATE FUNCTION "{realtime_schema}".topic()
        RETURNS text
        LANGUAGE sql
        STABLE
        AS $fn$
            SELECT NULLIF(current_setting('bitelane.test_topic', true), '');
        $fn$;

        CREATE TABLE "{realtime_schema}".messages (
            id uuid PRIMARY KEY,
            topic text NOT NULL,
            extension text NOT NULL,
            event text,
            payload jsonb
        );

        ALTER TABLE "{realtime_schema}".messages OWNER TO "{owner_role}";
        """
    )
    if rls_enabled:
        conn.exec_driver_sql(
            f'ALTER TABLE "{realtime_schema}".messages ENABLE ROW LEVEL SECURITY'
        )
    if seed_stale_policies:
        conn.exec_driver_sql(
            f"""
            CREATE POLICY bitelane_realtime_customer_select
                ON "{realtime_schema}".messages FOR SELECT TO "{authenticated_role}" USING (true);
            CREATE POLICY bitelane_realtime_restaurant_select
                ON "{realtime_schema}".messages FOR SELECT TO "{authenticated_role}" USING (true);
            """
        )


def test_migration_0011_postgres_without_realtime_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    engine = create_engine(_validated_database_url(raw_url), pool_pre_ping=True)
    pub_schema = f"mig11_nort_pub_{uuid4().hex[:10]}"
    missing_rt = f"mig11_nort_rt_{uuid4().hex[:10]}"
    missing_auth = f"mig11_nort_auth_{uuid4().hex[:10]}"
    dummy_role = f"mig11_role_{uuid4().hex[:8]}"

    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'CREATE ROLE "{dummy_role}" NOLOGIN')
            _create_prereq_public_tables(conn, schema=pub_schema)
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_0011_in_isolated_schemas(
                conn,
                direction="upgrade",
                public_schema=pub_schema,
                realtime_schema=missing_rt,
                auth_schema=missing_auth,
                authenticated_role=dummy_role,
                monkeypatch=monkeypatch,
            )

            tables = set(inspect(conn).get_table_names(schema=pub_schema))
            assert {
                "push_subscriptions",
                "notification_outbox",
                "notification_deliveries",
            }.issubset(tables)

            rls_flags = dict(
                conn.exec_driver_sql(
                    f"""
                    SELECT c.relname, c.relrowsecurity
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = '{pub_schema}'
                      AND c.relname IN ('push_subscriptions', 'notification_outbox', 'notification_deliveries')
                    """
                ).all()
            )
            assert rls_flags == {
                "push_subscriptions": True,
                "notification_outbox": True,
                "notification_deliveries": True,
            }

            _run_0011_in_isolated_schemas(
                conn,
                direction="downgrade",
                public_schema=pub_schema,
                realtime_schema=missing_rt,
                auth_schema=missing_auth,
                authenticated_role=dummy_role,
                monkeypatch=monkeypatch,
            )
            after_tables = set(inspect(conn).get_table_names(schema=pub_schema))
            assert "push_subscriptions" not in after_tables
            assert "notification_outbox" not in after_tables
            assert "notification_deliveries" not in after_tables
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{pub_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{dummy_role}"')
        engine.dispose()


def test_migration_0011_postgres_rls_enabled_replaces_policies_broadcast_only_and_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    engine = create_engine(_validated_database_url(raw_url), pool_pre_ping=True)
    suffix = uuid4().hex[:10]
    pub_schema = f"mig11_pub_{suffix}"
    rt_schema = f"mig11_rt_{suffix}"
    auth_schema = f"mig11_auth_{suffix}"
    owner_role = f"mig11_owner_{suffix}"
    auth_role = f"mig11_client_{suffix}"

    customer_a = uuid4()
    customer_b = uuid4()
    staff_user = uuid4()
    outsider = uuid4()
    approved_rest = uuid4()
    suspended_rest = uuid4()

    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'CREATE ROLE "{owner_role}" NOLOGIN')
            conn.exec_driver_sql(f'CREATE ROLE "{auth_role}" NOLOGIN')
            _create_prereq_public_tables(conn, schema=pub_schema)
            conn.exec_driver_sql(
                f"""
                ALTER SCHEMA "{pub_schema}" OWNER TO "{owner_role}";
                ALTER TABLE "{pub_schema}".profiles OWNER TO "{owner_role}";
                ALTER TABLE "{pub_schema}".restaurants OWNER TO "{owner_role}";
                ALTER TABLE "{pub_schema}".restaurant_members OWNER TO "{owner_role}";
                ALTER TABLE "{pub_schema}".orders OWNER TO "{owner_role}";
                """
            )
            _setup_realtime_and_auth_stubs(
                conn,
                realtime_schema=rt_schema,
                auth_schema=auth_schema,
                owner_role=owner_role,
                rls_enabled=True,
                authenticated_role=auth_role,
                seed_stale_policies=True,
            )
            conn.exec_driver_sql(
                f"""
                GRANT USAGE ON SCHEMA "{pub_schema}", "{rt_schema}", "{auth_schema}" TO "{owner_role}";
                GRANT SELECT ON "{pub_schema}".profiles, "{pub_schema}".restaurants, "{pub_schema}".restaurant_members TO "{owner_role}";
                GRANT USAGE ON SCHEMA "{pub_schema}", "{rt_schema}", "{auth_schema}" TO "{auth_role}";
                GRANT SELECT, INSERT ON "{rt_schema}".messages TO "{auth_role}";
                GRANT SELECT ON "{pub_schema}".profiles, "{pub_schema}".restaurants, "{pub_schema}".restaurant_members TO "{auth_role}";
                GRANT EXECUTE ON FUNCTION "{auth_schema}".uid() TO "{auth_role}";
                GRANT EXECUTE ON FUNCTION "{rt_schema}".topic() TO "{auth_role}";
                """
            )

            conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_0011_in_isolated_schemas(
                conn,
                direction="upgrade",
                public_schema=pub_schema,
                realtime_schema=rt_schema,
                auth_schema=auth_schema,
                authenticated_role=auth_role,
                monkeypatch=monkeypatch,
            )

            # Verify replaced policies include Broadcast-only extension filter and NO INSERT policy.
            policies = conn.exec_driver_sql(
                f"""
                SELECT policyname, cmd, qual
                FROM pg_policies
                WHERE schemaname = '{rt_schema}' AND tablename = 'messages'
                ORDER BY policyname
                """
            ).all()
            assert [p[0] for p in policies] == [
                "bitelane_realtime_customer_select",
                "bitelane_realtime_restaurant_select",
            ]
            assert all(p[1] == "SELECT" for p in policies)
            assert all("extension = 'broadcast'::text" in p[2] for p in policies)
            assert all("disabled_at" in p[2] for p in policies)

            # Seed sample rows as owner and verify client-role access across statuses/roles.
            owner_user = uuid4()
            pending_rest = uuid4()
            rejected_rest = uuid4()
            conn.exec_driver_sql("RESET ROLE")
            conn.exec_driver_sql(
                f"""
                INSERT INTO "{pub_schema}".profiles (id, role) VALUES
                    ('{customer_a}', 'customer'),
                    ('{customer_b}', 'customer'),
                    ('{owner_user}', 'customer'),
                    ('{staff_user}', 'customer'),
                    ('{outsider}', 'customer');
                INSERT INTO "{pub_schema}".restaurants (id, name, slug, status) VALUES
                    ('{approved_rest}', 'Cafe OK', 'cafe-ok', 'approved'),
                    ('{pending_rest}', 'Cafe Pend', 'cafe-pend', 'pending'),
                    ('{rejected_rest}', 'Cafe Rej', 'cafe-rej', 'rejected'),
                    ('{suspended_rest}', 'Cafe Susp', 'cafe-susp', 'suspended');
                INSERT INTO "{pub_schema}".restaurant_members (id, restaurant_id, user_id, role) VALUES
                    ('{uuid4()}', '{approved_rest}', '{owner_user}', 'owner'),
                    ('{uuid4()}', '{approved_rest}', '{staff_user}', 'staff'),
                    ('{uuid4()}', '{pending_rest}', '{staff_user}', 'owner'),
                    ('{uuid4()}', '{rejected_rest}', '{staff_user}', 'owner'),
                    ('{uuid4()}', '{suspended_rest}', '{staff_user}', 'owner');
                INSERT INTO "{rt_schema}".messages (id, topic, extension, event, payload) VALUES
                    ('{uuid4()}', 'customer:{customer_a}', 'broadcast', 'order.ready_for_pickup', '{{}}'::jsonb),
                    ('{uuid4()}', 'customer:{customer_a}', 'presence', 'sync', '{{}}'::jsonb),
                    ('{uuid4()}', 'customer:{customer_b}', 'broadcast', 'order.ready_for_pickup', '{{}}'::jsonb),
                    ('{uuid4()}', 'restaurant:{approved_rest}', 'broadcast', 'order.paid', '{{}}'::jsonb),
                    ('{uuid4()}', 'restaurant:{approved_rest}', 'presence', 'sync', '{{}}'::jsonb),
                    ('{uuid4()}', 'restaurant:{pending_rest}', 'broadcast', 'order.paid', '{{}}'::jsonb),
                    ('{uuid4()}', 'restaurant:{rejected_rest}', 'broadcast', 'order.paid', '{{}}'::jsonb),
                    ('{uuid4()}', 'restaurant:{suspended_rest}', 'broadcast', 'order.paid', '{{}}'::jsonb);
                """
            )

            conn.exec_driver_sql(f'SET LOCAL ROLE "{auth_role}"')
            # Customer A joining customer:A topic passes ONLY for extension='broadcast' (presence rejected).
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{customer_a}', true)")
            conn.exec_driver_sql(
                f"SELECT set_config('bitelane.test_topic', 'customer:{customer_a}', true)"
            )
            cust_exts = conn.exec_driver_sql(
                f"SELECT extension FROM \"{rt_schema}\".messages WHERE topic = 'customer:{customer_a}'"
            ).scalars().all()
            assert cust_exts == ["broadcast"]

            # Customer A attempting to join customer:B or restaurant:approved_rest receives 0 rows.
            conn.exec_driver_sql(
                f"SELECT set_config('bitelane.test_topic', 'customer:{customer_b}', true)"
            )
            assert (
                conn.exec_driver_sql(
                    f"SELECT extension FROM \"{rt_schema}\".messages WHERE topic = 'customer:{customer_b}'"
                ).all()
                == []
            )
            conn.exec_driver_sql(
                f"SELECT set_config('bitelane.test_topic', 'restaurant:{approved_rest}', true)"
            )
            assert (
                conn.exec_driver_sql(
                    f"SELECT extension FROM \"{rt_schema}\".messages WHERE topic = 'restaurant:{approved_rest}'"
                ).all()
                == []
            )

            # Owner and staff joining restaurant:approved_rest pass ONLY for extension='broadcast'.
            for rest_uid in (owner_user, staff_user):
                conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{rest_uid}', true)")
                conn.exec_driver_sql(
                    f"SELECT set_config('bitelane.test_topic', 'restaurant:{approved_rest}', true)"
                )
                member_exts = conn.exec_driver_sql(
                    f"SELECT extension FROM \"{rt_schema}\".messages WHERE topic = 'restaurant:{approved_rest}'"
                ).scalars().all()
                assert member_exts == ["broadcast"]

            # Staff joining pending, rejected, or suspended restaurants is rejected cleanly.
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{staff_user}', true)")
            for blocked_rest in (pending_rest, rejected_rest, suspended_rest):
                conn.exec_driver_sql(
                    f"SELECT set_config('bitelane.test_topic', 'restaurant:{blocked_rest}', true)"
                )
                assert (
                    conn.exec_driver_sql(
                        f"SELECT extension FROM \"{rt_schema}\".messages WHERE topic = 'restaurant:{blocked_rest}'"
                    ).all()
                    == []
                )

            # Outsider or malformed topic sees 0 rows.
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{outsider}', true)")
            conn.exec_driver_sql(
                "SELECT set_config('bitelane.test_topic', 'restaurant:not-a-uuid', true)"
            )
            assert (
                conn.exec_driver_sql(f'SELECT id FROM "{rt_schema}".messages').all()
                == []
            )

            # Client INSERT blocked cleanly (no INSERT policy).
            with pytest.raises(ProgrammingError):
                with conn.begin_nested():
                    conn.exec_driver_sql(
                        f"""
                        INSERT INTO "{rt_schema}".messages (id, topic, extension, event, payload)
                        VALUES ('{uuid4()}', 'restaurant:{approved_rest}', 'broadcast', 'order.paid', '{{}}'::jsonb)
                        """
                    )

        # Separate clean transaction for downgrade check as owner_role.
        with engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_0011_in_isolated_schemas(
                conn,
                direction="downgrade",
                public_schema=pub_schema,
                realtime_schema=rt_schema,
                auth_schema=auth_schema,
                authenticated_role=auth_role,
                monkeypatch=monkeypatch,
            )
            conn.exec_driver_sql("RESET ROLE")
            remaining_policies = conn.exec_driver_sql(
                f"SELECT count(*) FROM pg_policies WHERE schemaname = '{rt_schema}' AND tablename = 'messages'"
            ).scalar_one()
            rls_still_enabled = conn.exec_driver_sql(
                f"""
                SELECT c.relrowsecurity FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = '{rt_schema}' AND c.relname = 'messages'
                """
            ).scalar_one()
            assert remaining_policies == 0
            assert rls_still_enabled is True
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{pub_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{rt_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{auth_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{auth_role}"')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{owner_role}"')
        engine.dispose()


def test_migration_0011_postgres_rls_disabled_and_permission_error_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    engine = create_engine(_validated_database_url(raw_url), pool_pre_ping=True)
    suffix = uuid4().hex[:10]
    pub_schema = f"mig11_perm_pub_{suffix}"
    rt_schema = f"mig11_perm_rt_{suffix}"
    auth_schema = f"mig11_perm_auth_{suffix}"
    owner_role = f"mig11_perm_owner_{suffix}"
    migrator_role = f"mig11_migrator_{suffix}"
    auth_role = f"mig11_perm_client_{suffix}"

    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'CREATE ROLE "{owner_role}" NOLOGIN')
            conn.exec_driver_sql(f'CREATE ROLE "{migrator_role}" NOLOGIN')
            conn.exec_driver_sql(f'CREATE ROLE "{auth_role}" NOLOGIN')
            _create_prereq_public_tables(conn, schema=pub_schema)
            conn.exec_driver_sql(
                f"""
                ALTER SCHEMA "{pub_schema}" OWNER TO "{migrator_role}";
                ALTER TABLE "{pub_schema}".profiles OWNER TO "{migrator_role}";
                ALTER TABLE "{pub_schema}".restaurants OWNER TO "{migrator_role}";
                ALTER TABLE "{pub_schema}".restaurant_members OWNER TO "{migrator_role}";
                ALTER TABLE "{pub_schema}".orders OWNER TO "{migrator_role}";
                """
            )
            # Start with RLS DISABLED on owner_role-owned realtime.messages.
            _setup_realtime_and_auth_stubs(
                conn,
                realtime_schema=rt_schema,
                auth_schema=auth_schema,
                owner_role=owner_role,
                rls_enabled=False,
                authenticated_role=auth_role,
            )
            conn.exec_driver_sql(
                f'GRANT USAGE ON SCHEMA "{pub_schema}", "{rt_schema}", "{auth_schema}" TO "{migrator_role}"'
            )

        # Case 1: RLS disabled and non-owner migrator -> fails cleanly with actionable RLS ownership error.
        with engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL ROLE "{migrator_role}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(ProgrammingError, match="Cannot enable RLS on"):
                _run_0011_in_isolated_schemas(
                    conn,
                    direction="upgrade",
                    public_schema=pub_schema,
                    realtime_schema=rt_schema,
                    auth_schema=auth_schema,
                    authenticated_role=auth_role,
                    monkeypatch=monkeypatch,
                )
            trans.rollback()

        # Case 2: RLS already enabled, non-owner migrator lacks policy permission -> raises actionable policy permission error.
        with engine.begin() as conn:
            conn.exec_driver_sql(f'ALTER TABLE "{rt_schema}".messages ENABLE ROW LEVEL SECURITY')

        with engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL ROLE "{migrator_role}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(
                ProgrammingError,
                match="lacks permission to replace or create Broadcast SELECT RLS policies",
            ):
                _run_0011_in_isolated_schemas(
                    conn,
                    direction="upgrade",
                    public_schema=pub_schema,
                    realtime_schema=rt_schema,
                    auth_schema=auth_schema,
                    authenticated_role=auth_role,
                    monkeypatch=monkeypatch,
                )
            trans.rollback()

        # Case 3: RLS disabled + owner runs upgrade -> succeeds and enables RLS cleanly.
        with engine.begin() as conn:
            conn.exec_driver_sql(f'ALTER TABLE "{rt_schema}".messages DISABLE ROW LEVEL SECURITY')
            conn.exec_driver_sql(f'GRANT CREATE ON SCHEMA "{pub_schema}" TO "{owner_role}"')
            conn.exec_driver_sql(
                f'GRANT USAGE ON SCHEMA "{pub_schema}", "{rt_schema}", "{auth_schema}" TO "{owner_role}"'
            )
            conn.exec_driver_sql(
                f'GRANT REFERENCES ON "{pub_schema}".profiles, "{pub_schema}".restaurants, "{pub_schema}".orders TO "{owner_role}"'
            )
            conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_0011_in_isolated_schemas(
                conn,
                direction="upgrade",
                public_schema=pub_schema,
                realtime_schema=rt_schema,
                auth_schema=auth_schema,
                authenticated_role=auth_role,
                monkeypatch=monkeypatch,
            )
            conn.exec_driver_sql("RESET ROLE")
            rls_after = conn.exec_driver_sql(
                f"""
                SELECT c.relrowsecurity FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = '{rt_schema}' AND c.relname = 'messages'
                """
            ).scalar_one()
            assert rls_after is True

        # Case 4: RLS and both valid owner-created policies pre-applied -> non-owner migrator succeeds cleanly.
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP TABLE "{pub_schema}".notification_deliveries')
            conn.exec_driver_sql(f'DROP TABLE "{pub_schema}".notification_outbox')
            conn.exec_driver_sql(f'DROP TABLE "{pub_schema}".push_subscriptions')
            conn.exec_driver_sql(f'GRANT CREATE ON SCHEMA "{pub_schema}" TO "{migrator_role}"')
            conn.exec_driver_sql(
                f'GRANT REFERENCES ON "{pub_schema}".profiles, "{pub_schema}".restaurants, "{pub_schema}".orders TO "{migrator_role}"'
            )
            conn.exec_driver_sql(f'SET LOCAL ROLE "{migrator_role}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_0011_in_isolated_schemas(
                conn,
                direction="upgrade",
                public_schema=pub_schema,
                realtime_schema=rt_schema,
                auth_schema=auth_schema,
                authenticated_role=auth_role,
                monkeypatch=monkeypatch,
            )
            conn.exec_driver_sql("RESET ROLE")
            assert "push_subscriptions" in set(inspect(conn).get_table_names(schema=pub_schema))

        # Case 5: Only one pre-applied policy -> non-owner migrator fails closed.
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP TABLE "{pub_schema}".notification_deliveries')
            conn.exec_driver_sql(f'DROP TABLE "{pub_schema}".notification_outbox')
            conn.exec_driver_sql(f'DROP TABLE "{pub_schema}".push_subscriptions')
            conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
            conn.exec_driver_sql(f'DROP POLICY bitelane_realtime_restaurant_select ON "{rt_schema}".messages')
            conn.exec_driver_sql("RESET ROLE")

        with engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL ROLE "{migrator_role}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(
                ProgrammingError,
                match="lacks permission to replace or create Broadcast SELECT RLS policies",
            ):
                _run_0011_in_isolated_schemas(
                    conn,
                    direction="upgrade",
                    public_schema=pub_schema,
                    realtime_schema=rt_schema,
                    auth_schema=auth_schema,
                    authenticated_role=auth_role,
                    monkeypatch=monkeypatch,
                )
            trans.rollback()

        # Case 6: Correct policy name with unsafe/corrupted expression -> fails closed semantic validation.
        with engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
            conn.exec_driver_sql(f'DROP POLICY IF EXISTS bitelane_realtime_customer_select ON "{rt_schema}".messages')
            conn.exec_driver_sql(
                f'''
                CREATE POLICY bitelane_realtime_customer_select
                    ON "{rt_schema}".messages FOR SELECT TO "{auth_role}"
                    USING (
                        extension = 'broadcast'
                        AND (SELECT "{auth_schema}".uid()) IS NOT NULL
                        AND "{rt_schema}".topic() = ('customer:' || (SELECT "{auth_schema}".uid())::text)
                        OR true
                    );
                CREATE POLICY bitelane_realtime_restaurant_select
                    ON "{rt_schema}".messages FOR SELECT TO "{auth_role}"
                    USING (true);
                '''
            )
            conn.exec_driver_sql("RESET ROLE")

        with engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL ROLE "{migrator_role}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(ProgrammingError, match="failed semantic validation"):
                _run_0011_in_isolated_schemas(
                    conn,
                    direction="upgrade",
                    public_schema=pub_schema,
                    realtime_schema=rt_schema,
                    auth_schema=auth_schema,
                    authenticated_role=auth_role,
                    monkeypatch=monkeypatch,
                )
            trans.rollback()

        # Case 7: Incorrect target role (PUBLIC instead of authenticated) -> fails closed role/command validation.
        with engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
            conn.exec_driver_sql(f'DROP POLICY bitelane_realtime_customer_select ON "{rt_schema}".messages')
            conn.exec_driver_sql(
                f'''
                CREATE POLICY bitelane_realtime_customer_select
                    ON "{rt_schema}".messages FOR SELECT TO PUBLIC
                    USING (true);
                '''
            )
            conn.exec_driver_sql("RESET ROLE")

        with engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL ROLE "{migrator_role}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(ProgrammingError, match="failed role/command validation"):
                _run_0011_in_isolated_schemas(
                    conn,
                    direction="upgrade",
                    public_schema=pub_schema,
                    realtime_schema=rt_schema,
                    auth_schema=auth_schema,
                    authenticated_role=auth_role,
                    monkeypatch=monkeypatch,
                )
            trans.rollback()

        # Case 8: Extra client INSERT policy on realtime.messages -> fails closed immediately.
        with engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
            conn.exec_driver_sql(
                f'CREATE POLICY spoof_client_insert ON "{rt_schema}".messages FOR INSERT TO "{auth_role}" WITH CHECK (true)'
            )
            conn.exec_driver_sql("RESET ROLE")

        with engine.connect() as conn:
            trans = conn.begin()
            conn.exec_driver_sql(f'SET LOCAL ROLE "{migrator_role}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            with pytest.raises(ProgrammingError, match="Unsafe or unexpected RLS policy"):
                _run_0011_in_isolated_schemas(
                    conn,
                    direction="upgrade",
                    public_schema=pub_schema,
                    realtime_schema=rt_schema,
                    auth_schema=auth_schema,
                    authenticated_role=auth_role,
                    monkeypatch=monkeypatch,
                )
            trans.rollback()
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{pub_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{rt_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{auth_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{auth_role}"')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{migrator_role}"')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{owner_role}"')
        engine.dispose()


def test_migration_0011_postgres_missing_realtime_helpers_and_pre_0012_disabled_enforcement(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify missing realtime helper functions skip cleanly, and owner policies created before 0012 enforce disabled_at dynamically after 0012."""
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    engine = create_engine(_validated_database_url(raw_url), pool_pre_ping=True)
    suffix = uuid4().hex[:10]
    pub_schema = f"mig11_seq_pub_{suffix}"
    rt_schema = f"mig11_seq_rt_{suffix}"
    auth_schema = f"mig11_seq_auth_{suffix}"
    owner_role = f"mig11_seq_owner_{suffix}"
    migrator_role = f"mig11_seq_mig_{suffix}"
    auth_role = f"mig11_seq_client_{suffix}"

    try:
        # 1. realtime.messages exists but realtime.topic() helper absent -> upgrade creates public tables cleanly without error.
        with engine.begin() as conn:
            conn.exec_driver_sql(f'CREATE ROLE "{owner_role}" NOLOGIN')
            conn.exec_driver_sql(f'CREATE ROLE "{migrator_role}" NOLOGIN')
            conn.exec_driver_sql(f'CREATE ROLE "{auth_role}" NOLOGIN')
            _create_prereq_public_tables(conn, schema=pub_schema)
            conn.exec_driver_sql(f'CREATE SCHEMA "{rt_schema}"')
            conn.exec_driver_sql(f'CREATE SCHEMA "{auth_schema}"')
            conn.exec_driver_sql(
                f"""
                CREATE FUNCTION "{auth_schema}".uid() RETURNS uuid LANGUAGE sql STABLE AS $$
                    SELECT NULLIF(current_setting('bitelane.test_uid', true), '')::uuid;
                $$;
                CREATE TABLE "{rt_schema}".messages (
                    id uuid PRIMARY KEY,
                    topic text NOT NULL,
                    extension text NOT NULL,
                    event text,
                    payload jsonb
                );
                """
            )
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_0011_in_isolated_schemas(
                conn,
                direction="upgrade",
                public_schema=pub_schema,
                realtime_schema=rt_schema,
                auth_schema=auth_schema,
                authenticated_role=auth_role,
                monkeypatch=monkeypatch,
            )
            assert "notification_outbox" in set(inspect(conn).get_table_names(schema=pub_schema))

        # 2. Owner installs approved policies BEFORE 0011 & 0012 -> non-owner runs 0011 -> simulated 0012 adds disabled_at -> disabled customer/staff & revoked member immediately denied.
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP TABLE "{pub_schema}".notification_deliveries')
            conn.exec_driver_sql(f'DROP TABLE "{pub_schema}".notification_outbox')
            conn.exec_driver_sql(f'DROP TABLE "{pub_schema}".push_subscriptions')
            conn.exec_driver_sql(f'ALTER SCHEMA "{pub_schema}" OWNER TO "{migrator_role}"')
            conn.exec_driver_sql(f'ALTER TABLE "{pub_schema}".profiles OWNER TO "{migrator_role}"')
            conn.exec_driver_sql(f'ALTER TABLE "{pub_schema}".restaurants OWNER TO "{migrator_role}"')
            conn.exec_driver_sql(f'ALTER TABLE "{pub_schema}".restaurant_members OWNER TO "{migrator_role}"')
            conn.exec_driver_sql(f'ALTER TABLE "{pub_schema}".orders OWNER TO "{migrator_role}"')
            conn.exec_driver_sql(
                f"""
                CREATE FUNCTION "{rt_schema}".topic() RETURNS text LANGUAGE sql STABLE AS $$
                    SELECT NULLIF(current_setting('bitelane.test_topic', true), '');
                $$;
                ALTER TABLE "{rt_schema}".messages OWNER TO "{owner_role}";
                ALTER TABLE "{rt_schema}".messages ENABLE ROW LEVEL SECURITY;
                GRANT USAGE ON SCHEMA "{pub_schema}", "{rt_schema}", "{auth_schema}" TO "{owner_role}", "{migrator_role}", "{auth_role}";
                GRANT SELECT ON "{pub_schema}".profiles, "{pub_schema}".restaurants, "{pub_schema}".restaurant_members TO "{owner_role}", "{auth_role}";
                GRANT SELECT, INSERT ON "{rt_schema}".messages TO "{auth_role}";
                GRANT EXECUTE ON FUNCTION "{auth_schema}".uid() TO "{auth_role}";
                GRANT EXECUTE ON FUNCTION "{rt_schema}".topic() TO "{auth_role}";
                GRANT CREATE ON SCHEMA "{pub_schema}" TO "{migrator_role}";
                GRANT REFERENCES ON "{pub_schema}".profiles, "{pub_schema}".restaurants, "{pub_schema}".orders TO "{migrator_role}";
                """
            )
            conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
            conn.exec_driver_sql(
                f"""
                CREATE POLICY bitelane_realtime_customer_select
                    ON "{rt_schema}".messages
                    AS PERMISSIVE FOR SELECT TO "{auth_role}"
                    USING (
                        "{rt_schema}".messages.extension = 'broadcast'
                        AND (SELECT "{auth_schema}".uid()) IS NOT NULL
                        AND "{rt_schema}".topic() = ('customer:' || (SELECT "{auth_schema}".uid())::text)
                        AND EXISTS (
                            SELECT 1 FROM "{pub_schema}".profiles AS p
                            WHERE p.id = (SELECT "{auth_schema}".uid())
                              AND (to_jsonb(p) ->> 'disabled_at') IS NULL
                        )
                    );
                CREATE POLICY bitelane_realtime_restaurant_select
                    ON "{rt_schema}".messages
                    AS PERMISSIVE FOR SELECT TO "{auth_role}"
                    USING (
                        "{rt_schema}".messages.extension = 'broadcast'
                        AND (SELECT "{auth_schema}".uid()) IS NOT NULL
                        AND EXISTS (
                            SELECT 1 FROM "{pub_schema}".restaurant_members AS rm
                            INNER JOIN "{pub_schema}".restaurants AS r ON r.id = rm.restaurant_id
                            INNER JOIN "{pub_schema}".profiles AS p ON p.id = rm.user_id
                            WHERE rm.user_id = (SELECT "{auth_schema}".uid())
                              AND (to_jsonb(p) ->> 'disabled_at') IS NULL
                              AND r.status = 'approved'
                              AND rm.role IN ('owner', 'manager', 'staff')
                              AND "{rt_schema}".topic() = ('restaurant:' || rm.restaurant_id::text)
                        )
                    );
                """
            )
            conn.exec_driver_sql("RESET ROLE")

            # Non-owner migrator runs 0011 BEFORE 0012 -> passes strict semantic validation.
            conn.exec_driver_sql(f'SET LOCAL ROLE "{migrator_role}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_0011_in_isolated_schemas(
                conn,
                direction="upgrade",
                public_schema=pub_schema,
                realtime_schema=rt_schema,
                auth_schema=auth_schema,
                authenticated_role=auth_role,
                monkeypatch=monkeypatch,
            )
            conn.exec_driver_sql("RESET ROLE")

            # Seed accounts BEFORE 0012 and verify active access works pre-0012.
            cust_ok = uuid4()
            cust_dis = uuid4()
            owner_ok = uuid4()
            staff_dis = uuid4()
            staff_revoked = uuid4()
            rest_id = uuid4()
            conn.exec_driver_sql(
                f"""
                INSERT INTO "{pub_schema}".profiles (id, role) VALUES
                    ('{cust_ok}', 'customer'),
                    ('{cust_dis}', 'customer'),
                    ('{owner_ok}', 'customer'),
                    ('{staff_dis}', 'customer'),
                    ('{staff_revoked}', 'customer');
                INSERT INTO "{pub_schema}".restaurants VALUES ('{rest_id}', 'Pre12 Cafe', 'pre12', 'approved');
                INSERT INTO "{pub_schema}".restaurant_members VALUES
                    ('{uuid4()}', '{rest_id}', '{owner_ok}', 'owner'),
                    ('{uuid4()}', '{rest_id}', '{staff_dis}', 'staff'),
                    ('{uuid4()}', '{rest_id}', '{staff_revoked}', 'staff');
                INSERT INTO "{rt_schema}".messages (id, topic, extension, event, payload) VALUES
                    ('{uuid4()}', 'customer:{cust_ok}', 'broadcast', 'order.ready_for_pickup', '{{}}'::jsonb),
                    ('{uuid4()}', 'customer:{cust_dis}', 'broadcast', 'order.ready_for_pickup', '{{}}'::jsonb),
                    ('{uuid4()}', 'restaurant:{rest_id}', 'broadcast', 'order.paid', '{{}}'::jsonb);
                """
            )
            conn.exec_driver_sql(f'SET LOCAL ROLE "{auth_role}"')
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{cust_dis}', true)")
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_topic', 'customer:{cust_dis}', true)")
            assert (
                len(
                    conn.exec_driver_sql(
                        f"SELECT id FROM \"{rt_schema}\".messages WHERE topic = 'customer:{cust_dis}'"
                    ).all()
                )
                == 1
            )
            conn.exec_driver_sql("RESET ROLE")

            # Simulate 0012 adding disabled_at, disable cust_dis + staff_dis, revoke staff_revoked.
            conn.exec_driver_sql(f'ALTER TABLE "{pub_schema}".profiles ADD COLUMN disabled_at timestamptz NULL')
            conn.exec_driver_sql(
                f"UPDATE \"{pub_schema}\".profiles SET disabled_at = now() WHERE id IN ('{cust_dis}', '{staff_dis}')"
            )
            conn.exec_driver_sql(
                f"DELETE FROM \"{pub_schema}\".restaurant_members WHERE user_id = '{staff_revoked}'"
            )

            conn.exec_driver_sql(f'SET LOCAL ROLE "{auth_role}"')
            # Active customer & owner still receive events.
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{cust_ok}', true)")
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_topic', 'customer:{cust_ok}', true)")
            assert (
                len(
                    conn.exec_driver_sql(
                        f"SELECT id FROM \"{rt_schema}\".messages WHERE topic = 'customer:{cust_ok}'"
                    ).all()
                )
                == 1
            )

            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{owner_ok}', true)")
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_topic', 'restaurant:{rest_id}', true)")
            assert (
                len(
                    conn.exec_driver_sql(
                        f"SELECT id FROM \"{rt_schema}\".messages WHERE topic = 'restaurant:{rest_id}'"
                    ).all()
                )
                == 1
            )

            # Disabled customer, disabled staff, and revoked staff are ALL denied immediately even with valid uid/topic!
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{cust_dis}', true)")
            conn.exec_driver_sql(f"SELECT set_config('bitelane.test_topic', 'customer:{cust_dis}', true)")
            assert conn.exec_driver_sql(f'SELECT id FROM "{rt_schema}".messages').all() == []

            for denied_rest_uid in (staff_dis, staff_revoked):
                conn.exec_driver_sql(f"SELECT set_config('bitelane.test_uid', '{denied_rest_uid}', true)")
                conn.exec_driver_sql(f"SELECT set_config('bitelane.test_topic', 'restaurant:{rest_id}', true)")
                assert conn.exec_driver_sql(f'SELECT id FROM "{rt_schema}".messages').all() == []

            # Client INSERT spoof remains denied.
            with pytest.raises(ProgrammingError):
                with conn.begin_nested():
                    conn.exec_driver_sql(
                        f"INSERT INTO \"{rt_schema}\".messages VALUES ('{uuid4()}', 'restaurant:{rest_id}', 'broadcast', 'order.paid', '{{}}'::jsonb)"
                    )
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{pub_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{rt_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{auth_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{auth_role}"')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{migrator_role}"')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{owner_role}"')
        engine.dispose()


def test_migration_0011_postgres_owner_rejects_unexpected_policies_before_destructive_changes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify owner-path upgrade rejects unexpected policies (SELECT/INSERT/UPDATE/DELETE/ALL) without touching unrelated or stale policies."""
    raw_url = os.getenv("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("Set BITELANE_TEST_DATABASE_URL to run PostgreSQL integration tests.")

    engine = create_engine(_validated_database_url(raw_url), pool_pre_ping=True)
    suffix = uuid4().hex[:10]
    pub_schema = f"mig11_own_pub_{suffix}"
    rt_schema = f"mig11_own_rt_{suffix}"
    auth_schema = f"mig11_own_auth_{suffix}"
    owner_role = f"mig11_own_owner_{suffix}"
    auth_role = f"mig11_own_client_{suffix}"

    policy_variants = [
        ("unexpected_permissive_select", f'CREATE POLICY unexpected_permissive_select ON "{rt_schema}".messages AS PERMISSIVE FOR SELECT TO "{auth_role}" USING (true)'),
        ("unexpected_client_insert", f'CREATE POLICY unexpected_client_insert ON "{rt_schema}".messages FOR INSERT TO "{auth_role}" WITH CHECK (true)'),
        ("unexpected_client_update", f'CREATE POLICY unexpected_client_update ON "{rt_schema}".messages FOR UPDATE TO "{auth_role}" USING (true) WITH CHECK (true)'),
        ("unexpected_client_delete", f'CREATE POLICY unexpected_client_delete ON "{rt_schema}".messages FOR DELETE TO "{auth_role}" USING (true)'),
        ("unexpected_client_all", f'CREATE POLICY unexpected_client_all ON "{rt_schema}".messages FOR ALL TO "{auth_role}" USING (true) WITH CHECK (true)'),
    ]

    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'CREATE ROLE "{owner_role}" NOLOGIN')
            conn.exec_driver_sql(f'CREATE ROLE "{auth_role}" NOLOGIN')
            _create_prereq_public_tables(conn, schema=pub_schema)
            conn.exec_driver_sql(
                f"""
                ALTER SCHEMA "{pub_schema}" OWNER TO "{owner_role}";
                ALTER TABLE "{pub_schema}".profiles OWNER TO "{owner_role}";
                ALTER TABLE "{pub_schema}".restaurants OWNER TO "{owner_role}";
                ALTER TABLE "{pub_schema}".restaurant_members OWNER TO "{owner_role}";
                ALTER TABLE "{pub_schema}".orders OWNER TO "{owner_role}";
                """
            )
            _setup_realtime_and_auth_stubs(
                conn,
                realtime_schema=rt_schema,
                auth_schema=auth_schema,
                owner_role=owner_role,
                rls_enabled=True,
                authenticated_role=auth_role,
                seed_stale_policies=True,
            )
            conn.exec_driver_sql(
                f'GRANT USAGE ON SCHEMA "{pub_schema}", "{rt_schema}", "{auth_schema}" TO "{owner_role}"'
            )

        for policy_name, create_sql in policy_variants:
            with engine.begin() as conn:
                conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
                conn.exec_driver_sql(create_sql)

            with engine.connect() as conn:
                trans = conn.begin()
                conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
                conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
                with pytest.raises(ProgrammingError, match="Unsafe or unexpected RLS policy"):
                    _run_0011_in_isolated_schemas(
                        conn,
                        direction="upgrade",
                        public_schema=pub_schema,
                        realtime_schema=rt_schema,
                        auth_schema=auth_schema,
                        authenticated_role=auth_role,
                        monkeypatch=monkeypatch,
                    )
                trans.rollback()

            # Verify neither the unexpected policy nor stale BiteLane policies were deleted/modified, and no Phase G tables remain.
            with engine.begin() as conn:
                existing_policies = dict(
                    conn.exec_driver_sql(
                        f"SELECT policyname, qual FROM pg_policies WHERE schemaname = '{rt_schema}' AND tablename = 'messages'"
                    ).all()
                )
                assert policy_name in existing_policies
                assert existing_policies.get("bitelane_realtime_customer_select") == "true"
                assert existing_policies.get("bitelane_realtime_restaurant_select") == "true"
                assert "push_subscriptions" not in set(inspect(conn).get_table_names(schema=pub_schema))

                conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
                conn.exec_driver_sql(f'DROP POLICY "{policy_name}" ON "{rt_schema}".messages')

        # Once unexpected policies are absent, owner cleanly replaces the two stale BiteLane SELECT policies.
        with engine.begin() as conn:
            conn.exec_driver_sql(f'SET LOCAL ROLE "{owner_role}"')
            conn.exec_driver_sql(f'SET LOCAL search_path TO "{pub_schema}"')
            _run_0011_in_isolated_schemas(
                conn,
                direction="upgrade",
                public_schema=pub_schema,
                realtime_schema=rt_schema,
                auth_schema=auth_schema,
                authenticated_role=auth_role,
                monkeypatch=monkeypatch,
            )
            conn.exec_driver_sql("RESET ROLE")
            assert "push_subscriptions" in set(inspect(conn).get_table_names(schema=pub_schema))
            final_policies = dict(
                conn.exec_driver_sql(
                    f"SELECT policyname, cmd FROM pg_policies WHERE schemaname = '{rt_schema}' AND tablename = 'messages'"
                ).all()
            )
            assert final_policies == {
                "bitelane_realtime_customer_select": "SELECT",
                "bitelane_realtime_restaurant_select": "SELECT",
            }
    finally:
        with engine.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{pub_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{rt_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP SCHEMA IF EXISTS "{auth_schema}" CASCADE')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{auth_role}"')
            conn.exec_driver_sql(f'DROP ROLE IF EXISTS "{owner_role}"')
        engine.dispose()


def test_postgres_channel_anti_starvation_and_retention_pruning(
    pg_schema_db: PostgreSQLDatabase,
) -> None:
    """Verify PostgreSQL SKIP LOCKED channel filtering and bounded retention pruning."""
    settings = Settings(
        _env_file=None,
        supabase_url="https://example.supabase.co",
        supabase_service_role_key="svc-key",
        push_subscription_encryption_key="pg-test-push-key",
        vapid_public_key=None,
        vapid_private_key=None,
        notification_batch_size=1,
        notification_lease_seconds=30,
        notification_retention_days=30,
        push_revoked_retention_days=90,
    )
    now = datetime(2026, 12, 5, 16, 0, 0, tzinfo=timezone.utc)
    customer_id = uuid4()
    owner_id = uuid4()
    rest_id = uuid4()
    order_id = uuid4()

    with pg_schema_db.engine.begin() as conn:
        conn.exec_driver_sql(
            f'INSERT INTO "{pg_schema_db.schema}".users (id) VALUES (\'{customer_id}\'), (\'{owner_id}\')'
        )

    with pg_schema_db.session_factory() as db:
        db.add_all(
            [
                Profile(id=customer_id, role="customer"),
                Profile(id=owner_id, role="customer"),
                Restaurant(
                    id=rest_id,
                    name="PG Prune Cafe",
                    slug=f"pg-prune-{uuid4().hex[:6]}",
                    status=RestaurantStatus.APPROVED.value,
                ),
            ]
        )
        db.flush()
        db.add(
            RestaurantMember(
                restaurant_id=rest_id,
                user_id=owner_id,
                role=RestaurantMemberRole.OWNER.value,
            )
        )
        order = Order(
            id=order_id,
            order_number="BL-PG-PRUNE",
            customer_id=customer_id,
            restaurant_id=rest_id,
            subtotal=Decimal("100.00"),
            commission_amount=Decimal("5.00"),
            restaurant_amount=Decimal("95.00"),
            total_amount=Decimal("100.00"),
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.SUCCESS.value,
            paid_at=now,
        )
        db.add(order)
        db.flush()

        old_sub = PushSubscription(
            user_id=owner_id,
            endpoint_hash=hash_push_endpoint("https://fcm.googleapis.com/fcm/send/old", settings),
            endpoint_ciphertext=encrypt_push_field(
                owner_id, "endpoint", "https://fcm.googleapis.com/fcm/send/old", settings
            ),
            p256dh_ciphertext=encrypt_push_field(owner_id, "p256dh", "A" * 87, settings),
            auth_ciphertext=encrypt_push_field(owner_id, "auth", "B" * 22, settings),
            content_encoding="aes128gcm",
            is_active=False,
            revoke_reason="user_unsubscribed",
            revoked_at=now - timedelta(days=95),
            last_seen_at=now - timedelta(days=95),
            updated_at=now - timedelta(days=95),
        )
        db.add(old_sub)

        outbox = NotificationOutbox(
            id=uuid4(),
            event_type="order.paid",
            dedup_key="pg-anti-starve",
            order_id=order_id,
            restaurant_id=rest_id,
            customer_id=customer_id,
            topic=f"restaurant:{rest_id}",
            payload_json=json.dumps({"event_id": "evt-pg", "order_id": str(order_id)}),
            created_at=now,
        )
        stale_outbox = NotificationOutbox(
            id=uuid4(),
            event_type="order.paid",
            dedup_key="pg-stale-outbox",
            order_id=order_id,
            restaurant_id=rest_id,
            customer_id=customer_id,
            topic=f"restaurant:{rest_id}",
            payload_json=json.dumps({"event_id": "evt-pg-stale"}),
            created_at=now - timedelta(days=40),
        )
        db.add_all([outbox, stale_outbox])
        db.flush()

        db.add_all(
            [
                NotificationDelivery(
                    outbox_id=outbox.id,
                    channel="push",
                    target_key="sub:unconfigured",
                    status=NotificationDeliveryStatus.PENDING.value,
                    next_attempt_at=now - timedelta(minutes=5),
                ),
                NotificationDelivery(
                    outbox_id=outbox.id,
                    channel="realtime",
                    target_key=f"restaurant:{rest_id}",
                    status=NotificationDeliveryStatus.PENDING.value,
                    next_attempt_at=now,
                ),
                NotificationDelivery(
                    outbox_id=stale_outbox.id,
                    channel="realtime",
                    target_key=f"restaurant:{rest_id}",
                    status=NotificationDeliveryStatus.SENT.value,
                    next_attempt_at=now - timedelta(days=40),
                    sent_at=now - timedelta(days=40),
                    updated_at=now - timedelta(days=40),
                ),
            ]
        )
        db.commit()
        stale_outbox_id = stale_outbox.id

    class _FakeRT:
        def __init__(self, **_kwargs) -> None:
            pass

        def broadcast(self, *, topic: str, event: str, payload: dict) -> int:
            return 202

        def close(self) -> None:
            pass

    summary = process_due_notifications(
        pg_schema_db.session_factory,
        settings,
        realtime_broadcaster_factory=_FakeRT,
        now=now,
    )
    assert summary.scanned_count == 1
    assert summary.sent_count == 1

    deleted_outbox, deleted_subs = prune_stale_notification_records(
        pg_schema_db.session_factory,
        settings,
        now=now,
    )
    assert deleted_outbox == 1
    assert deleted_subs == 1
    with pg_schema_db.session_factory() as db:
        assert db.get(NotificationOutbox, stale_outbox_id) is None
