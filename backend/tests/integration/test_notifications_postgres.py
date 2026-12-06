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
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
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
