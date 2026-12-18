"""Isolated PostgreSQL concurrency tests for payment and webhook endpoints.

Set BITELANE_TEST_DATABASE_URL to a loopback PostgreSQL URL whose database is
exactly `bitelane_test`. Each test creates one uniquely named schema, creates
the current SQLAlchemy metadata there (mapping `auth.users` into that schema),
and drops only that schema with CASCADE during teardown. The suite never runs
Alembic or uses DATABASE_URL; Razorpay requests use an HTTPX mock transport.
"""

import hashlib
import hmac
import json
import os
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from threading import Barrier, Event, Lock
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import URL, make_url
from sqlalchemy.exc import ArgumentError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.api import payments as payments_api
from app.api import refunds as refunds_api
from app.api import restaurant_orders as restaurant_orders_api
from app.api import webhooks as webhooks_api
from app.auth.dependencies import get_customer_profile
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.models import (
    CommissionLedger,
    NotificationEventType,
    NotificationOutbox,
    Order,
    OrderStatus,
    Payment,
    PaymentStatus,
    PickupBypassAuditLog,
    PickupVerification,
    PickupVerificationEvent,
    Profile,
    Refund,
    RefundSource,
    RefundStatus,
    RazorpayWebhookEvent,
    RazorpayWebhookOutcome,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
    OrderStatusHistory,
)
from app.services.auto_cancel import (
    cancel_overdue_order_by_id,
    process_due_order_cancellations,
)
from app.services.pickup_verification import create_pickup_verification, decrypt_pickup_code
from app.services.rate_limit import (
    pickup_reissue_rate_limiter,
    pickup_verify_rate_limiter,
)
from app.services.razorpay_client import RazorpayClient
from app.services.refunds import claim_due_refund, process_due_refunds

_DATABASE_NAME = "bitelane_test"
_LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "::1"}
_TEST_KEY_ID = "rzp_test_postgres_integration"
_TEST_KEY_SECRET = "integration-only-secret"
_TEST_WEBHOOK_SECRET = "integration-only-webhook-secret"


@dataclass(frozen=True)
class PostgreSQLDatabase:
    engine: Engine
    session_factory: sessionmaker[Session]
    schema: str


@dataclass(frozen=True)
class SeededOrder:
    order_id: UUID
    payment_id: UUID
    customer_id: UUID
    provider_order_id: str


@dataclass(frozen=True)
class SeededRefundOrder:
    order_id: UUID
    payment_id: UUID
    admin_id: UUID
    provider_payment_id: str
    restaurant_id: UUID
    member_id: UUID


def _validated_database_url(raw_url: str) -> URL:
    try:
        database_url = make_url(raw_url)
    except (ArgumentError, ValueError):
        raise ValueError(
            "BITELANE_TEST_DATABASE_URL must be a valid PostgreSQL URL; value redacted."
        )

    if database_url.drivername not in {"postgresql", "postgresql+psycopg"}:
        raise ValueError(
            "BITELANE_TEST_DATABASE_URL must use PostgreSQL with the psycopg driver.",
        )
    host = (database_url.host or "").lower().rstrip(".")
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(
            "Refusing PostgreSQL integration tests: host must be loopback."
        )
    if database_url.port not in {None, 5432}:
        raise ValueError(
            "Refusing PostgreSQL integration tests: only port 5432 is permitted."
        )
    if database_url.database != _DATABASE_NAME:
        raise ValueError(
            "Refusing PostgreSQL integration tests: database must be bitelane_test."
        )
    unsafe_options = {
        "database",
        "dbname",
        "host",
        "hostaddr",
        "options",
        "port",
        "service",
        "servicefile",
    }
    if unsafe_options.intersection(key.lower() for key in database_url.query):
        raise ValueError(
            "Refusing PostgreSQL integration tests: URL routing overrides are not allowed."
        )

    return database_url.set(drivername="postgresql+psycopg")


def test_database_url_accepts_exact_loopback_test_database() -> None:
    database_url = _validated_database_url(
        "postgresql://localhost/bitelane_test"
    )

    assert database_url.drivername == "postgresql+psycopg"
    assert database_url.host == "localhost"
    assert database_url.port is None
    assert database_url.database == _DATABASE_NAME


@pytest.mark.parametrize(
    "raw_url",
    [
        "postgresql://203.0.113.10/bitelane_test",
        "postgresql://localhost:5433/bitelane_test",
        "postgresql://localhost/other_database",
        "postgresql://localhost/bitelane_test?hostaddr=203.0.113.10",
    ],
    ids=[
        "non-loopback-host",
        "non-default-port",
        "wrong-database",
        "host-routing-override",
    ],
)
def test_database_url_rejects_unsafe_targets(raw_url: str) -> None:
    with pytest.raises(ValueError):
        _validated_database_url(raw_url)


def test_database_url_accepts_default_port() -> None:
    database_url = _validated_database_url(
        "postgresql://localhost:5432/bitelane_test"
    )

    assert database_url.port == 5432


@pytest.fixture
def postgres_database() -> Iterator[PostgreSQLDatabase]:
    raw_url = os.environ.get("BITELANE_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip(
            "BITELANE_TEST_DATABASE_URL is unset; PostgreSQL integration tests skipped."
        )
    try:
        database_url = _validated_database_url(raw_url)
    except ValueError as error:
        pytest.fail(str(error), pytrace=False)

    schema = f"bl_test_{uuid4().hex}"
    try:
        engine = create_engine(
            database_url,
            pool_pre_ping=True,
            pool_size=4,
            max_overflow=4,
        )
    except (ArgumentError, ImportError):
        pytest.skip(
            "Local PostgreSQL integration environment is unavailable; details redacted."
        )

    schema_created = False
    try:
        try:
            with engine.connect() as connection:
                connected_database = connection.execute(
                    text("SELECT current_database()")
                ).scalar_one()
        except SQLAlchemyError:
            pytest.skip(
                "Could not connect to the isolated local PostgreSQL test database; "
                "details redacted."
            )
        if connected_database != _DATABASE_NAME:
            pytest.fail(
                "Refusing PostgreSQL integration tests: connected database is not "
                "bitelane_test.",
                pytrace=False,
            )
        try:
            with engine.begin() as connection:
                connection.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
            schema_created = True
        except SQLAlchemyError:
            pytest.skip(
                "Could not create an isolated schema in bitelane_test; details redacted."
            )

        scoped_engine = engine.execution_options(
            schema_translate_map={None: schema, "auth": schema}
        )
        try:
            Base.metadata.create_all(scoped_engine)
        except SQLAlchemyError:
            pytest.fail(
                "Could not create the current BiteLane model schema in the isolated "
                "test schema; details redacted.",
                pytrace=False,
            )

        yield PostgreSQLDatabase(
            engine=engine,
            session_factory=sessionmaker(
                bind=scoped_engine,
                autoflush=False,
                expire_on_commit=False,
            ),
            schema=schema,
        )
    finally:
        try:
            if schema_created:
                try:
                    with engine.begin() as connection:
                        connection.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
                except SQLAlchemyError:
                    pytest.fail(
                        "Could not remove the isolated PostgreSQL test schema; "
                        "manual cleanup may be required.",
                        pytrace=False,
                    )
        finally:
            engine.dispose()


def _seed_order(
    database: PostgreSQLDatabase,
    *,
    created_at: datetime | None = None,
) -> SeededOrder:
    suffix = uuid4().hex
    customer_id = uuid4()
    provider_order_id = f"order_{suffix}"
    with database.session_factory() as session:
        session.execute(
            Base.metadata.tables["auth.users"].insert().values(id=customer_id)
        )
        profile = Profile(id=customer_id, role="customer")
        restaurant = Restaurant(
            name=f"PostgreSQL test cafe {suffix}",
            slug=f"pg-test-{suffix}",
            status=RestaurantStatus.APPROVED.value,
        )
        session.add_all([profile, restaurant])
        session.flush()

        order = Order(
            customer_id=customer_id,
            restaurant_id=restaurant.id,
            order_number=f"BLPG-{suffix}",
            subtotal=Decimal("10.00"),
            commission_amount=Decimal("0.50"),
            restaurant_amount=Decimal("9.50"),
            total_amount=Decimal("10.00"),
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.PENDING.value,
            created_at=created_at or datetime.now(timezone.utc),
        )
        session.add(order)
        session.flush()
        payment = Payment(
            order_id=order.id,
            provider="razorpay",
            provider_order_id=provider_order_id,
            provider_receipt=f"bl-{suffix}",
            amount=Decimal("10.00"),
            currency="INR",
            status=PaymentStatus.PENDING.value,
            idempotency_key=f"pg-test-{suffix}",
        )
        session.add(payment)
        session.commit()
        return SeededOrder(
            order_id=order.id,
            payment_id=payment.id,
            customer_id=customer_id,
            provider_order_id=provider_order_id,
        )


def _seed_refund_order(
    database: PostgreSQLDatabase,
    *,
    total_amount: Decimal = Decimal("10.00"),
) -> SeededRefundOrder:
    suffix = uuid4().hex
    customer_id = uuid4()
    admin_id = uuid4()
    member_id = uuid4()
    provider_payment_id = f"pay_{suffix}"
    commission_amount = (total_amount * Decimal("0.05")).quantize(Decimal("0.01"))
    restaurant_amount = total_amount - commission_amount
    with database.session_factory() as session:
        session.execute(
            Base.metadata.tables["auth.users"].insert(),
            [{"id": customer_id}, {"id": admin_id}, {"id": member_id}],
        )
        customer = Profile(id=customer_id, role="customer")
        admin = Profile(id=admin_id, role="admin")
        member = Profile(id=member_id, role="customer")
        restaurant = Restaurant(
            name=f"PostgreSQL refund cafe {suffix}",
            slug=f"pg-refund-{suffix}",
            status=RestaurantStatus.APPROVED.value,
        )
        session.add_all([customer, admin, member, restaurant])
        session.flush()
        session.add(
            RestaurantMember(
                restaurant_id=restaurant.id,
                user_id=member_id,
                role=RestaurantMemberRole.STAFF.value,
            )
        )

        order = Order(
            customer_id=customer_id,
            restaurant_id=restaurant.id,
            order_number=f"BLPG-REFUND-{suffix}",
            subtotal=total_amount,
            commission_amount=commission_amount,
            restaurant_amount=restaurant_amount,
            total_amount=total_amount,
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.SUCCESS.value,
        )
        session.add(order)
        session.flush()
        payment = Payment(
            order_id=order.id,
            provider="razorpay",
            provider_order_id=f"order_{suffix}",
            provider_payment_id=provider_payment_id,
            provider_receipt=f"bl-{suffix}",
            amount=total_amount,
            currency="INR",
            status=PaymentStatus.SUCCESS.value,
            provider_amount=total_amount,
            provider_currency="INR",
            idempotency_key=f"pg-refund-{suffix}",
        )
        session.add(payment)
        session.flush()
        commission = CommissionLedger(
            order_id=order.id,
            restaurant_id=restaurant.id,
            payment_id=payment.id,
            entry_type="commission",
            amount=order.commission_amount,
            description="Fixed 5% commission after verified captured payment",
        )
        session.add(commission)
        session.flush()
        assert payment.id is not None
        assert commission.payment_id == payment.id
        assert commission.order_id == order.id
        session.commit()
        return SeededRefundOrder(
            order_id=order.id,
            payment_id=payment.id,
            admin_id=admin_id,
            provider_payment_id=provider_payment_id,
            restaurant_id=restaurant.id,
            member_id=member_id,
        )


def _create_refund_app(
    database: PostgreSQLDatabase,
    seeded: SeededRefundOrder,
    provider_handler: Callable[[httpx.Request], httpx.Response],
    *,
    settings: Settings | None = None,
) -> FastAPI:
    app = FastAPI()
    app.include_router(refunds_api.router)
    app.include_router(restaurant_orders_api.router)
    app.include_router(webhooks_api.router)
    app.state.connection_pids = []
    app.state.session_ids = []
    app.state.connection_pids_lock = Lock()
    app.state.request_barrier = None

    resolved_settings = settings or Settings(
        _env_file=None,
        razorpay_key_id=_TEST_KEY_ID,
        razorpay_key_secret=_TEST_KEY_SECRET,
        razorpay_webhook_secret=_TEST_WEBHOOK_SECRET,
    )

    def override_get_db() -> Iterator[Session]:
        with database.session_factory() as session:
            backend_pid = session.execute(
                text("SELECT pg_backend_pid()")
            ).scalar_one()
            with app.state.connection_pids_lock:
                app.state.connection_pids.append(backend_pid)
                app.state.session_ids.append(id(session))
            barrier = app.state.request_barrier
            if barrier is not None:
                barrier.wait(timeout=20)
            yield session

    def override_razorpay_client() -> Iterator[RazorpayClient]:
        client = RazorpayClient(
            _TEST_KEY_ID,
            _TEST_KEY_SECRET,
            transport=httpx.MockTransport(provider_handler),
        )
        try:
            yield client
        finally:
            client.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[refunds_api.get_admin_profile] = lambda: Profile(
        id=seeded.admin_id,
        role="admin",
    )
    app.dependency_overrides[
        refunds_api.get_razorpay_client
    ] = override_razorpay_client
    app.dependency_overrides[
        restaurant_orders_api.get_approved_restaurant_member
    ] = lambda: RestaurantMember(
        restaurant_id=seeded.restaurant_id,
        user_id=seeded.member_id,
        role=RestaurantMemberRole.STAFF.value,
    )
    app.dependency_overrides[
        restaurant_orders_api.get_razorpay_client
    ] = override_razorpay_client
    app.dependency_overrides[get_settings] = lambda: resolved_settings
    app.dependency_overrides[webhooks_api.get_settings] = lambda: resolved_settings
    app.dependency_overrides[
        restaurant_orders_api.get_settings
    ] = lambda: resolved_settings
    return app


def _refund_webhook_body(
    payment_id: str,
    refund_id: str,
) -> bytes:
    return json.dumps(
        {
            "entity": "event",
            "event": "refund.processed",
            "contains": ["refund"],
            "payload": {
                "refund": {
                    "entity": {
                        "id": refund_id,
                        "payment_id": payment_id,
                        "amount": 1000,
                        "currency": "INR",
                        "status": "processed",
                    }
                }
            },
        },
        separators=(",", ":"),
    ).encode("utf-8")


def _create_app(
    database: PostgreSQLDatabase,
    seeded: SeededOrder,
    provider_payment_id: str,
) -> FastAPI:
    app = FastAPI()
    app.include_router(payments_api.router)
    app.include_router(webhooks_api.router)
    app.state.connection_pids = []
    app.state.connection_pids_lock = Lock()
    app.state.request_barrier = None

    settings = Settings(
        _env_file=None,
        razorpay_key_id=_TEST_KEY_ID,
        razorpay_key_secret=_TEST_KEY_SECRET,
        razorpay_webhook_secret=_TEST_WEBHOOK_SECRET,
    )

    def override_get_db() -> Iterator[Session]:
        with database.session_factory() as session:
            backend_pid = session.execute(
                text("SELECT pg_backend_pid()")
            ).scalar_one()
            with app.state.connection_pids_lock:
                app.state.connection_pids.append(backend_pid)
            barrier = app.state.request_barrier
            if barrier is not None:
                barrier.wait(timeout=20)
            yield session

    def provider_handler(request: httpx.Request) -> httpx.Response:
        expected_path = f"/v1/payments/{provider_payment_id}"
        if request.method != "GET" or request.url.path != expected_path:
            return httpx.Response(502, json={"error": "Unexpected mocked request"})
        return httpx.Response(
            200,
            json={
                "id": provider_payment_id,
                "order_id": seeded.provider_order_id,
                "amount": 1000,
                "currency": "INR",
                "status": "captured",
            },
        )

    def override_razorpay_client() -> Iterator[RazorpayClient]:
        client = RazorpayClient(
            _TEST_KEY_ID,
            _TEST_KEY_SECRET,
            transport=httpx.MockTransport(provider_handler),
        )
        try:
            yield client
        finally:
            client.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[payments_api.get_customer_profile] = lambda: Profile(
        id=seeded.customer_id,
        role="customer",
    )
    app.dependency_overrides[payments_api.get_settings] = lambda: settings
    app.dependency_overrides[webhooks_api.get_settings] = lambda: settings
    app.dependency_overrides[
        payments_api.get_razorpay_client
    ] = override_razorpay_client
    return app


def _webhook_body(
    event_type: str,
    seeded: SeededOrder,
    payment_id: str,
) -> bytes:
    payment_status = {
        "payment.authorized": "authorized",
        "payment.captured": "captured",
        "payment.failed": "failed",
    }[event_type]
    return json.dumps(
        {
            "entity": "event",
            "event": event_type,
            "contains": ["payment"],
            "payload": {
                "payment": {
                    "entity": {
                        "id": payment_id,
                        "order_id": seeded.provider_order_id,
                        "amount": 1000,
                        "currency": "INR",
                        "status": payment_status,
                    }
                }
            },
        },
        separators=(",", ":"),
    ).encode("utf-8")


def _post_webhook(
    client: TestClient,
    body: bytes,
    event_id: str,
) -> httpx.Response:
    signature = hmac.new(
        _TEST_WEBHOOK_SECRET.encode("utf-8"),
        body,
        hashlib.sha256,
    ).hexdigest()
    return client.post(
        "/webhooks/razorpay",
        content=body,
        headers={
            "X-Razorpay-Signature": signature,
            "x-razorpay-event-id": event_id,
        },
    )


def _post_browser_verification(
    client: TestClient,
    seeded: SeededOrder,
    provider_payment_id: str,
) -> httpx.Response:
    signature = hmac.new(
        _TEST_KEY_SECRET.encode("utf-8"),
        f"{seeded.provider_order_id}|{provider_payment_id}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return client.post(
        f"/orders/{seeded.order_id}/payments/{seeded.payment_id}/verify",
        json={
            "razorpay_order_id": seeded.provider_order_id,
            "razorpay_payment_id": provider_payment_id,
            "razorpay_signature": signature,
        },
    )


def _run_concurrently(
    app: FastAPI,
    requests: list[Callable[[TestClient], httpx.Response]],
) -> list[httpx.Response]:
    start_barrier = Barrier(len(requests))
    app.state.request_barrier = Barrier(len(requests))
    pid_start = len(app.state.connection_pids)

    def run_request(
        request: Callable[[TestClient], httpx.Response],
    ) -> httpx.Response:
        with TestClient(app) as client:
            start_barrier.wait(timeout=20)
            return request(client)

    try:
        with ThreadPoolExecutor(max_workers=len(requests)) as executor:
            futures = [executor.submit(run_request, request) for request in requests]
            responses = [future.result(timeout=40) for future in futures]
    finally:
        app.state.request_barrier = None

    backend_pids = app.state.connection_pids[pid_start:]
    assert len(backend_pids) == len(requests)
    assert len(set(backend_pids)) == len(requests)
    return responses


def _read_payment_state(
    database: PostgreSQLDatabase,
    seeded: SeededOrder,
) -> tuple[Order, Payment, list[CommissionLedger], list[RazorpayWebhookEvent]]:
    with database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        payment = session.get(Payment, seeded.payment_id)
        assert order is not None
        assert payment is not None
        ledger_entries = session.scalars(
            select(CommissionLedger).where(
                CommissionLedger.order_id == seeded.order_id
            )
        ).all()
        webhook_events = session.scalars(
            select(RazorpayWebhookEvent).where(
                RazorpayWebhookEvent.provider_order_id
                == seeded.provider_order_id
            )
        ).all()
        return order, payment, list(ledger_entries), list(webhook_events)


def test_concurrent_admin_refunds_create_one_refund_and_provider_request(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_refund_order(postgres_database)
    provider_requests: list[httpx.Request] = []
    provider_requests_lock = Lock()

    def provider_handler(request: httpx.Request) -> httpx.Response:
        with provider_requests_lock:
            provider_requests.append(request)
        request_data = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "id": f"rfnd_{uuid4().hex}",
                "payment_id": seeded.provider_payment_id,
                "amount": request_data["amount"],
                "currency": "INR",
                "status": "pending",
            },
        )

    app = _create_refund_app(
        postgres_database,
        seeded,
        provider_handler,
    )

    def initiate(client: TestClient) -> httpx.Response:
        return client.post(
            f"/admin/orders/{seeded.order_id}/refund",
            json={"reason": "Restaurant rejected the order"},
        )

    responses = _run_concurrently(app, [initiate, initiate])

    assert sorted(response.status_code for response in responses) == [202, 409]
    assert len(provider_requests) == 1
    assert json.loads(provider_requests[0].content) == {"amount": 1000}
    assert "X-Refund-Idempotency" in provider_requests[0].headers
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        refunds = session.scalars(
            select(Refund).where(Refund.order_id == seeded.order_id)
        ).all()
        history = session.scalars(
            select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == seeded.order_id
            )
        ).all()
        assert order is not None
        assert order.order_status == OrderStatus.REJECTED.value
        assert len(refunds) == 1
        assert refunds[0].status == RefundStatus.PENDING.value
        assert len(history) == 1
        assert history[0].old_status == OrderStatus.PENDING_ACCEPTANCE.value
        assert history[0].new_status == OrderStatus.REJECTED.value
        assert history[0].changed_by == seeded.admin_id


def test_concurrent_restaurant_rejections_create_one_refund_and_provider_request(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_refund_order(postgres_database)
    provider_requests: list[httpx.Request] = []
    provider_requests_lock = Lock()

    def provider_handler(request: httpx.Request) -> httpx.Response:
        with provider_requests_lock:
            provider_requests.append(request)
        request_data = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "id": f"rfnd_{uuid4().hex}",
                "payment_id": seeded.provider_payment_id,
                "amount": request_data["amount"],
                "currency": "INR",
                "status": "pending",
            },
        )

    app = _create_refund_app(postgres_database, seeded, provider_handler)

    def reject(client: TestClient) -> httpx.Response:
        return client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/reject",
            json={"reason": "Restaurant rejected the order"},
        )

    responses = _run_concurrently(app, [reject, reject])

    assert sorted(response.status_code for response in responses) == [202, 409]
    assert len(provider_requests) == 1
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        refunds = session.scalars(
            select(Refund).where(Refund.order_id == seeded.order_id)
        ).all()
        history = session.scalars(
            select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == seeded.order_id
            )
        ).all()
        assert order is not None
        assert order.order_status == OrderStatus.REJECTED.value
        assert order.payment_status == PaymentStatus.SUCCESS.value
        assert len(refunds) == 1
        assert refunds[0].status == RefundStatus.PENDING.value
        assert refunds[0].initiated_by == seeded.member_id
        assert len(history) == 1
        assert history[0].changed_by == seeded.member_id


def test_concurrent_restaurant_accepts_record_one_transition(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_refund_order(postgres_database)
    app = _create_refund_app(
        postgres_database,
        seeded,
        lambda _request: httpx.Response(502),
    )

    def accept(client: TestClient) -> httpx.Response:
        return client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/accept"
        )

    responses = _run_concurrently(app, [accept, accept])

    assert sorted(response.status_code for response in responses) == [200, 409]
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        history = session.scalars(
            select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == seeded.order_id
            )
        ).all()
        assert order is not None
        assert order.order_status == OrderStatus.ACCEPTED.value
        assert len(history) == 1
        assert history[0].old_status == OrderStatus.PENDING_ACCEPTANCE.value
        assert history[0].new_status == OrderStatus.ACCEPTED.value
        assert history[0].changed_by == seeded.member_id


@pytest.mark.parametrize(
    "initial_status",
    [OrderStatus.ACCEPTED.value, OrderStatus.PREPARING.value],
)
def test_concurrent_ready_actions_record_one_transition(
    postgres_database: PostgreSQLDatabase,
    initial_status: str,
) -> None:
    seeded = _seed_refund_order(postgres_database)
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        assert order is not None
        order.order_status = initial_status
        session.commit()

    app = _create_refund_app(
        postgres_database,
        seeded,
        lambda _request: httpx.Response(502),
    )

    def mark_ready(client: TestClient) -> httpx.Response:
        return client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/ready"
        )

    responses = _run_concurrently(app, [mark_ready, mark_ready])

    assert sorted(response.status_code for response in responses) == [200, 409]
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        history = session.scalars(
            select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == seeded.order_id
            )
        ).all()
        assert order is not None
        assert order.order_status == OrderStatus.READY_FOR_PICKUP.value
        assert len(history) == 1
        assert history[0].old_status == initial_status
        assert history[0].new_status == OrderStatus.READY_FOR_PICKUP.value
        assert history[0].changed_by == seeded.member_id


def test_processed_refund_webhook_races_provider_response_without_regression(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_refund_order(postgres_database)
    provider_started = Event()
    allow_provider_response = Event()
    refund_id = f"rfnd_{uuid4().hex}"
    provider_requests: list[httpx.Request] = []

    def provider_handler(request: httpx.Request) -> httpx.Response:
        provider_requests.append(request)
        provider_started.set()
        if not allow_provider_response.wait(timeout=20):
            return httpx.Response(504)
        return httpx.Response(
            200,
            json={
                "id": refund_id,
                "payment_id": seeded.provider_payment_id,
                "amount": 1000,
                "currency": "INR",
                "status": "processed",
            },
        )

    app = _create_refund_app(
        postgres_database,
        seeded,
        provider_handler,
    )

    def initiate_refund() -> httpx.Response:
        with TestClient(app) as client:
            return client.post(
                f"/admin/orders/{seeded.order_id}/refund",
                json={"reason": "Restaurant rejected the order"},
            )

    try:
        with ThreadPoolExecutor(max_workers=1) as executor:
            api_future = executor.submit(initiate_refund)
            assert provider_started.wait(timeout=20)
            with TestClient(app) as webhook_client:
                webhook_response = _post_webhook(
                    webhook_client,
                    _refund_webhook_body(
                        seeded.provider_payment_id,
                        refund_id,
                    ),
                    f"evt_{uuid4().hex}",
                )
            allow_provider_response.set()
            api_response = api_future.result(timeout=30)
    finally:
        allow_provider_response.set()

    assert webhook_response.status_code == 200
    assert api_response.status_code == 201
    assert api_response.json()["status"] == RefundStatus.PROCESSED.value
    assert len(provider_requests) == 1
    assert len(app.state.connection_pids) == 2
    assert len(set(app.state.session_ids)) == 2
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        payment = session.get(Payment, seeded.payment_id)
        refunds = session.scalars(
            select(Refund).where(Refund.order_id == seeded.order_id)
        ).all()
        reversals = session.scalars(
            select(CommissionLedger).where(
                CommissionLedger.order_id == seeded.order_id,
                CommissionLedger.entry_type == "commission_reversal",
            )
        ).all()
        assert order is not None
        assert payment is not None
        assert order.order_status == OrderStatus.REJECTED.value
        assert order.payment_status == PaymentStatus.REFUNDED.value
        assert payment.status == PaymentStatus.REFUNDED.value
        assert len(refunds) == 1
        assert refunds[0].status == RefundStatus.PROCESSED.value
        assert refunds[0].provider_refund_id == refund_id
        assert len(reversals) == 1


def test_browser_verification_races_webhook_capture(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_order(postgres_database)
    provider_payment_id = f"pay_{uuid4().hex}"
    app = _create_app(postgres_database, seeded, provider_payment_id)
    body = _webhook_body("payment.captured", seeded, provider_payment_id)
    responses = _run_concurrently(
        app,
        [
            lambda client: _post_browser_verification(
                client,
                seeded,
                provider_payment_id,
            ),
            lambda client: _post_webhook(client, body, f"evt_{uuid4().hex}"),
        ],
    )

    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json()["attempt_status"] == PaymentStatus.SUCCESS.value
    assert responses[1].json() == {"status": "accepted"}
    order, payment, ledger_entries, webhook_events = _read_payment_state(
        postgres_database,
        seeded,
    )
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert payment.status == PaymentStatus.SUCCESS.value
    assert payment.provider_payment_id == provider_payment_id
    assert len(ledger_entries) == 1
    assert len(webhook_events) == 1


def test_concurrent_duplicate_webhook_delivery_is_idempotent(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_order(postgres_database)
    provider_payment_id = f"pay_{uuid4().hex}"
    app = _create_app(postgres_database, seeded, provider_payment_id)
    body = _webhook_body("payment.captured", seeded, provider_payment_id)
    event_id = f"evt_{uuid4().hex}"

    responses = _run_concurrently(
        app,
        [
            lambda client: _post_webhook(client, body, event_id),
            lambda client: _post_webhook(client, body, event_id),
        ],
    )

    assert all(
        response.status_code == 200
        and response.json() == {"status": "accepted"}
        for response in responses
    )
    order, payment, ledger_entries, webhook_events = _read_payment_state(
        postgres_database,
        seeded,
    )
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert payment.status == PaymentStatus.SUCCESS.value
    assert payment.provider_payment_id == provider_payment_id
    assert len(ledger_entries) == 1
    assert len(webhook_events) == 1


def test_competing_captured_payment_ids_require_reconciliation(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_order(postgres_database)
    first_payment_id = f"pay_{uuid4().hex}"
    second_payment_id = f"pay_{uuid4().hex}"
    app = _create_app(postgres_database, seeded, first_payment_id)
    first_body = _webhook_body("payment.captured", seeded, first_payment_id)
    second_body = _webhook_body("payment.captured", seeded, second_payment_id)

    responses = _run_concurrently(
        app,
        [
            lambda client: _post_webhook(
                client,
                first_body,
                f"evt_{uuid4().hex}",
            ),
            lambda client: _post_webhook(
                client,
                second_body,
                f"evt_{uuid4().hex}",
            ),
        ],
    )

    assert all(response.status_code == 200 for response in responses)
    order, payment, ledger_entries, webhook_events = _read_payment_state(
        postgres_database,
        seeded,
    )
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert payment.status == PaymentStatus.SUCCESS.value
    assert payment.provider_payment_id in {first_payment_id, second_payment_id}
    assert len(ledger_entries) == 1
    assert len(webhook_events) == 2
    reconciliation_events = [
        event
        for event in webhook_events
        if event.outcome == RazorpayWebhookOutcome.RECONCILIATION_REQUIRED.value
    ]
    processed_events = [
        event
        for event in webhook_events
        if event.outcome == RazorpayWebhookOutcome.PROCESSED.value
    ]
    assert len(reconciliation_events) == 1
    assert reconciliation_events[0].error_reason == "provider_payment_id_mismatch"
    assert reconciliation_events[0].provider_payment_id != payment.provider_payment_id
    assert len(processed_events) == 1
    assert processed_events[0].provider_payment_id == payment.provider_payment_id


def test_failed_payment_can_be_followed_by_capture(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_order(postgres_database)
    provider_payment_id = f"pay_{uuid4().hex}"
    app = _create_app(postgres_database, seeded, provider_payment_id)
    failed_body = _webhook_body("payment.failed", seeded, provider_payment_id)
    captured_body = _webhook_body("payment.captured", seeded, provider_payment_id)

    with TestClient(app) as client:
        failed_response = _post_webhook(
            client,
            failed_body,
            f"evt_{uuid4().hex}",
        )
        captured_response = _post_webhook(
            client,
            captured_body,
            f"evt_{uuid4().hex}",
        )

    assert failed_response.status_code == 200
    assert captured_response.status_code == 200
    order, payment, ledger_entries, webhook_events = _read_payment_state(
        postgres_database,
        seeded,
    )
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert payment.status == PaymentStatus.SUCCESS.value
    assert payment.provider_payment_id == provider_payment_id
    assert len(ledger_entries) == 1
    assert len(webhook_events) == 2
    assert {
        event.event_type: event.outcome for event in webhook_events
    } == {
        "payment.failed": RazorpayWebhookOutcome.PROCESSED.value,
        "payment.captured": RazorpayWebhookOutcome.PROCESSED.value,
    }


def test_capture_after_order_expiry_requires_reconciliation(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_order(
        postgres_database,
        created_at=datetime.now(timezone.utc) - timedelta(minutes=11),
    )
    provider_payment_id = f"pay_{uuid4().hex}"
    app = _create_app(postgres_database, seeded, provider_payment_id)
    body = _webhook_body("payment.captured", seeded, provider_payment_id)

    with TestClient(app) as client:
        response = _post_webhook(client, body, f"evt_{uuid4().hex}")

    assert response.status_code == 200
    order, payment, ledger_entries, webhook_events = _read_payment_state(
        postgres_database,
        seeded,
    )
    assert order.order_status == OrderStatus.EXPIRED.value
    assert order.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value
    assert payment.status == PaymentStatus.LATE_CAPTURED.value
    assert payment.provider_payment_id == provider_payment_id
    assert ledger_entries == []
    assert len(webhook_events) == 1
    assert (
        webhook_events[0].outcome
        == RazorpayWebhookOutcome.RECONCILIATION_REQUIRED.value
    )


def test_distinct_concurrent_capture_events_post_commission_once(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_order(postgres_database)
    provider_payment_id = f"pay_{uuid4().hex}"
    app = _create_app(postgres_database, seeded, provider_payment_id)
    body = _webhook_body("payment.captured", seeded, provider_payment_id)

    responses = _run_concurrently(
        app,
        [
            lambda client: _post_webhook(
                client,
                body,
                f"evt_{uuid4().hex}",
            ),
            lambda client: _post_webhook(
                client,
                body,
                f"evt_{uuid4().hex}",
            ),
        ],
    )

    assert all(response.status_code == 200 for response in responses)
    order, payment, ledger_entries, webhook_events = _read_payment_state(
        postgres_database,
        seeded,
    )
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert payment.status == PaymentStatus.SUCCESS.value
    assert payment.provider_payment_id == provider_payment_id
    assert len(ledger_entries) == 1
    assert len(webhook_events) == 2
    assert all(
        event.outcome == RazorpayWebhookOutcome.PROCESSED.value
        for event in webhook_events
    )


def test_concurrent_pickup_verifications_complete_order_once(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_refund_order(postgres_database, total_amount=Decimal("60.00"))
    settings = Settings(
        _env_file=None,
        razorpay_key_id=_TEST_KEY_ID,
        razorpay_key_secret=_TEST_KEY_SECRET,
        razorpay_webhook_secret=_TEST_WEBHOOK_SECRET,
        pickup_code_secret="integration-test-pickup-secret",
    )
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        assert order is not None
        order.order_status = OrderStatus.READY_FOR_PICKUP.value
        verification = create_pickup_verification(
            session,
            order_id=order.id,
            settings=settings,
            now=datetime.now(timezone.utc),
        )
        session.commit()
        plain_code = decrypt_pickup_code(
            order.id, verification.code_ciphertext, settings
        )

    app = _create_refund_app(
        postgres_database,
        seeded,
        lambda _request: httpx.Response(502),
        settings=settings,
    )

    def verify(client: TestClient) -> httpx.Response:
        return client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/verify-pickup",
            json={"pickup_code": plain_code},
        )

    responses = _run_concurrently(app, [verify, verify])

    assert sorted(response.status_code for response in responses) == [200, 409]
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        verification = session.scalar(
            select(PickupVerification).where(
                PickupVerification.order_id == seeded.order_id
            )
        )
        history = session.scalars(
            select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == seeded.order_id
            )
        ).all()
        assert order is not None
        assert order.order_status == OrderStatus.COMPLETED.value
        assert verification is not None
        assert verification.redeemed_at is not None
        assert verification.verified_by == seeded.member_id
        assert verification.failed_attempts == 0
        assert len(history) == 1
        assert history[0].old_status == OrderStatus.READY_FOR_PICKUP.value
        assert history[0].new_status == OrderStatus.COMPLETED.value
        assert history[0].changed_by == seeded.member_id


def test_concurrent_accept_and_reject_serialize_without_duplicate_history(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_refund_order(postgres_database)

    def provider_handler(request: httpx.Request) -> httpx.Response:
        request_data = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "id": f"rfnd_{uuid4().hex}",
                "payment_id": seeded.provider_payment_id,
                "amount": request_data["amount"],
                "currency": "INR",
                "status": "pending",
            },
        )

    app = _create_refund_app(postgres_database, seeded, provider_handler)

    def accept(client: TestClient) -> httpx.Response:
        return client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/accept"
        )

    def reject(client: TestClient) -> httpx.Response:
        return client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/reject",
            json={"reason": "Kitchen capacity full"},
        )

    responses = _run_concurrently(app, [accept, reject])
    statuses = sorted(response.status_code for response in responses)
    assert statuses in ([200, 409], [202, 409])

    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        history = session.scalars(
            select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == seeded.order_id
            )
        ).all()
        assert order is not None
        assert len(history) == 1
        assert order.order_status in {
            OrderStatus.ACCEPTED.value,
            OrderStatus.REJECTED.value,
        }


def test_order_queries_use_indexes_without_n_plus_one(
    postgres_database: PostgreSQLDatabase,
) -> None:
    from sqlalchemy import event

    seeded = _seed_refund_order(postgres_database)
    with postgres_database.session_factory() as session:
        first_order = session.get(Order, seeded.order_id)
        assert first_order is not None
        customer_id = first_order.customer_id
        for idx in range(4):
            extra = Order(
                customer_id=customer_id,
                restaurant_id=seeded.restaurant_id,
                order_number=f"BL-PERF-{idx}-{uuid4().hex[:6]}",
                subtotal=Decimal("20.00"),
                commission_amount=Decimal("1.00"),
                restaurant_amount=Decimal("19.00"),
                total_amount=Decimal("20.00"),
                order_status=OrderStatus.PENDING_ACCEPTANCE.value,
                payment_status=PaymentStatus.SUCCESS.value,
            )
            session.add(extra)
            session.flush()
            session.add(
                Payment(
                    order_id=extra.id,
                    provider="razorpay",
                    provider_order_id=f"order_perf_{uuid4().hex[:10]}",
                    provider_payment_id=f"pay_perf_{uuid4().hex[:10]}",
                    provider_amount=Decimal("20.00"),
                    provider_currency="INR",
                    amount=Decimal("20.00"),
                    currency="INR",
                    status=PaymentStatus.SUCCESS.value,
                    idempotency_key=f"idem-perf-{uuid4().hex[:10]}",
                )
            )
        session.commit()

        # Verify PostgreSQL planner can use the created composite index
        session.execute(text("SET LOCAL enable_seqscan = off"))
        plan_json = session.execute(
            text(
                f'EXPLAIN (FORMAT JSON) SELECT id FROM "{postgres_database.schema}".orders '
                "WHERE restaurant_id = :rid AND payment_status = 'success' "
                "ORDER BY created_at, id LIMIT 50"
            ),
            {"rid": str(seeded.restaurant_id)},
        ).scalar_one()
        assert "ix_orders_restaurant_payment_created_at" in json.dumps(plan_json)

    app = _create_refund_app(
        postgres_database,
        seeded,
        lambda _request: httpx.Response(502),
    )
    executed_statements: list[str] = []

    def before_cursor_execute(
        _conn, _cursor, statement, _parameters, _context, _executemany
    ) -> None:
        if "pg_" not in statement and "SET LOCAL" not in statement:
            executed_statements.append(statement)

    event.listen(
        postgres_database.engine, "before_cursor_execute", before_cursor_execute
    )
    try:
        with TestClient(app) as client:
            response = client.get(
                f"/restaurants/{seeded.restaurant_id}/orders?limit=50"
            )
    finally:
        event.remove(
            postgres_database.engine,
            "before_cursor_execute",
            before_cursor_execute,
        )

    assert response.status_code == 200
    assert len(response.json()) == 5
    # Selectinload batches items and pickup_verifications -> constant query count regardless of N orders
    assert len(executed_statements) <= 5


def test_concurrent_failed_pickup_attempts_cannot_exceed_limit(
    postgres_database: PostgreSQLDatabase,
) -> None:
    pickup_verify_rate_limiter.reset()
    pickup_reissue_rate_limiter.reset()
    seeded = _seed_refund_order(postgres_database, total_amount=Decimal("60.00"))
    settings = Settings(
        _env_file=None,
        razorpay_key_id=_TEST_KEY_ID,
        razorpay_key_secret=_TEST_KEY_SECRET,
        razorpay_webhook_secret=_TEST_WEBHOOK_SECRET,
        pickup_code_secret="integration-test-pickup-secret",
    )
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        assert order is not None
        order.order_status = OrderStatus.READY_FOR_PICKUP.value
        verification = create_pickup_verification(
            session,
            order_id=order.id,
            settings=settings,
            now=datetime.now(timezone.utc),
        )
        session.commit()
        valid_code = decrypt_pickup_code(
            order.id, verification.code_ciphertext, settings
        )

    wrong_code = "0001" if valid_code != "0001" else "0002"
    app = _create_refund_app(
        postgres_database,
        seeded,
        lambda _request: httpx.Response(502),
        settings=settings,
    )

    def wrong_attempt(client: TestClient) -> httpx.Response:
        return client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/verify-pickup",
            json={"pickup_code": wrong_code},
        )

    # 6 simultaneous attempts compete for a 5-attempt budget; pool ceiling is 8.
    responses = _run_concurrently(app, [wrong_attempt] * 6)
    statuses = sorted(response.status_code for response in responses)
    assert statuses == [400, 400, 400, 400, 429, 429]

    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        verification = session.scalar(
            select(PickupVerification).where(
                PickupVerification.order_id == seeded.order_id
            )
        )
        disabled_events = session.scalars(
            select(PickupVerificationEvent).where(
                PickupVerificationEvent.order_id == seeded.order_id,
                PickupVerificationEvent.event_type == "disabled",
            )
        ).all()
        assert order is not None
        assert order.order_status == OrderStatus.READY_FOR_PICKUP.value
        assert verification is not None
        assert verification.failed_attempts == settings.pickup_code_max_attempts
        assert verification.disabled_at is not None
        assert len(disabled_events) == 1

    # Valid original code remains rejected after disablement; staff cannot reissue (403); manager can.
    with TestClient(app) as client:
        still_disabled = client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/verify-pickup",
            json={"pickup_code": valid_code},
        )
        assert still_disabled.status_code == 429

        staff_reissue = client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/reissue-pickup-code",
        )
        assert staff_reissue.status_code == 403

        app.dependency_overrides[
            restaurant_orders_api.get_approved_restaurant_owner_or_manager
        ] = lambda: RestaurantMember(
            restaurant_id=seeded.restaurant_id,
            user_id=seeded.member_id,
            role=RestaurantMemberRole.MANAGER.value,
        )
        reissued = client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/reissue-pickup-code",
        )
        assert reissued.status_code == 200
        assert "pickup_code" not in reissued.json()

        with postgres_database.session_factory() as session:
            refreshed = session.scalar(
                select(PickupVerification).where(
                    PickupVerification.order_id == seeded.order_id
                )
            )
            assert refreshed is not None
            replacement_code = decrypt_pickup_code(
                seeded.order_id, refreshed.code_ciphertext, settings
            )
        assert replacement_code != valid_code

        old_rejected = client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/verify-pickup",
            json={"pickup_code": valid_code},
        )
        assert old_rejected.status_code == 400

        completed = client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/verify-pickup",
            json={"pickup_code": replacement_code},
        )
        assert completed.status_code == 200
        assert completed.json()["order_status"] == OrderStatus.COMPLETED.value


@pytest.mark.parametrize(
    "offset_seconds",
    [299, 300, 305],
    ids=["before-deadline", "at-deadline", "after-deadline"],
)
def test_concurrent_acceptance_vs_auto_cancellation_across_deadline_boundary(
    postgres_database: PostgreSQLDatabase,
    offset_seconds: int,
) -> None:
    seeded = _seed_refund_order(postgres_database)
    now = datetime.now(timezone.utc)
    settings = Settings(_env_file=None, order_acceptance_timeout_seconds=300)
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        assert order is not None
        order.paid_at = now - timedelta(seconds=offset_seconds)
        session.commit()

    app = _create_refund_app(
        postgres_database,
        seeded,
        lambda _r: httpx.Response(502),
    )
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[restaurant_orders_api.get_settings] = lambda: settings

    barrier = Barrier(2)
    outcomes: list[object] = []

    def accept_worker() -> None:
        with TestClient(app) as client:
            barrier.wait(timeout=20)
            resp = client.post(
                f"/restaurants/{seeded.restaurant_id}/orders/{seeded.order_id}/accept"
            )
            outcomes.append(("accept", resp.status_code))

    def cancel_worker() -> None:
        with postgres_database.session_factory() as session:
            barrier.wait(timeout=20)
            result = cancel_overdue_order_by_id(
                session, seeded.order_id, settings, now=datetime.now(timezone.utc)
            )
            outcomes.append(("cancel", result))

    with ThreadPoolExecutor(max_workers=2) as executor:
        f1 = executor.submit(accept_worker)
        f2 = executor.submit(cancel_worker)
        f1.result(timeout=30)
        f2.result(timeout=30)

    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        history = session.scalars(
            select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == seeded.order_id
            )
        ).all()
        refunds = session.scalars(
            select(Refund).where(Refund.order_id == seeded.order_id)
        ).all()
        assert order is not None
        assert len(history) == 1
        assert order.order_status in {
            OrderStatus.ACCEPTED.value,
            OrderStatus.CANCELLED.value,
        }
        if order.order_status == OrderStatus.ACCEPTED.value:
            assert refunds == []
        else:
            assert len(refunds) == 1
            assert refunds[0].source == RefundSource.AUTO_CANCEL_TIMEOUT.value


def test_two_workers_claim_overdue_orders_and_due_refunds_exactly_once(
    postgres_database: PostgreSQLDatabase,
) -> None:
    settings = Settings(
        _env_file=None,
        razorpay_key_id=_TEST_KEY_ID,
        razorpay_key_secret=_TEST_KEY_SECRET,
        order_acceptance_timeout_seconds=300,
        worker_batch_size=10,
    )
    seeded_orders = [_seed_refund_order(postgres_database) for _ in range(4)]
    overdue_time = datetime.now(timezone.utc) - timedelta(minutes=10)
    with postgres_database.session_factory() as session:
        for item in seeded_orders:
            order = session.get(Order, item.order_id)
            assert order is not None
            order.paid_at = overdue_time
        session.commit()

    cancel_barrier = Barrier(2)

    def run_cancel_worker():
        cancel_barrier.wait(timeout=20)
        return process_due_order_cancellations(
            postgres_database.session_factory,
            settings,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        f1 = executor.submit(run_cancel_worker)
        f2 = executor.submit(run_cancel_worker)
        s1 = f1.result(timeout=30)
        s2 = f2.result(timeout=30)

    assert s1.cancelled_count + s2.cancelled_count == 4
    with postgres_database.session_factory() as session:
        refunds = session.scalars(select(Refund)).all()
        assert len(refunds) == 4
        refund_ids = [r.id for r in refunds]

    # Now two refund workers race to claim the same pending refunds concurrently.
    seen_keys: list[str] = []
    seen_lock = Lock()

    def refund_handler(request: httpx.Request) -> httpx.Response:
        with seen_lock:
            seen_keys.append(request.headers["X-Refund-Idempotency"])
        return httpx.Response(
            200,
            json={
                "id": f"rfnd_{uuid4().hex[:14]}",
                "payment_id": request.url.path.split("/")[-2],
                "amount": 1000,
                "currency": "INR",
                "status": "processed",
            },
        )

    refund_barrier = Barrier(2)

    def run_refund_worker() -> int:
        refund_barrier.wait(timeout=20)
        return process_due_refunds(
            postgres_database.session_factory,
            settings,
            lambda: RazorpayClient(
                _TEST_KEY_ID,
                _TEST_KEY_SECRET,
                transport=httpx.MockTransport(refund_handler),
            ),
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        r1 = executor.submit(run_refund_worker)
        r2 = executor.submit(run_refund_worker)
        total_processed = r1.result(timeout=30) + r2.result(timeout=30)

    assert total_processed == 4
    assert len(seen_keys) == 4
    assert len(set(seen_keys)) == 4
    with postgres_database.session_factory() as session:
        all_refunds = session.scalars(select(Refund).where(Refund.id.in_(refund_ids))).all()
        assert all(r.status == RefundStatus.PROCESSED.value for r in all_refunds)
        reversals = session.scalars(
            select(CommissionLedger).where(
                CommissionLedger.entry_type == "commission_reversal"
            )
        ).all()
        assert len(reversals) == 4


def test_concurrent_refund_webhook_vs_worker_finalize_preserves_single_reversal(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_refund_order(postgres_database)
    settings = Settings(
        _env_file=None,
        razorpay_key_id=_TEST_KEY_ID,
        razorpay_key_secret=_TEST_KEY_SECRET,
        razorpay_webhook_secret=_TEST_WEBHOOK_SECRET,
        order_acceptance_timeout_seconds=300,
    )
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        assert order is not None
        order.paid_at = datetime.now(timezone.utc) - timedelta(minutes=10)
        session.commit()
    assert (
        process_due_order_cancellations(
            postgres_database.session_factory, settings
        ).cancelled_count
        == 1
    )

    refund_id_str = f"rfnd_{uuid4().hex[:14]}"
    provider_started = Event()
    allow_worker_finish = Event()

    def slow_provider(request: httpx.Request) -> httpx.Response:
        provider_started.set()
        assert allow_worker_finish.wait(timeout=20)
        return httpx.Response(
            200,
            json={
                "id": refund_id_str,
                "payment_id": seeded.provider_payment_id,
                "amount": 1000,
                "currency": "INR",
                "status": "processed",
            },
        )

    app = _create_refund_app(postgres_database, seeded, lambda _r: httpx.Response(500))
    app.dependency_overrides[webhooks_api.get_settings] = lambda: settings

    with ThreadPoolExecutor(max_workers=2) as executor:
        worker_future = executor.submit(
            lambda: process_due_refunds(
                postgres_database.session_factory,
                settings,
                lambda: RazorpayClient(
                    _TEST_KEY_ID,
                    _TEST_KEY_SECRET,
                    transport=httpx.MockTransport(slow_provider),
                ),
            )
        )
        assert provider_started.wait(timeout=20)
        with TestClient(app) as client:
            wh1 = _post_webhook(
                client,
                json.dumps(
                    {
                        "entity": "event",
                        "event": "refund.processed",
                        "payload": {
                            "refund": {
                                "entity": {
                                    "id": refund_id_str,
                                    "payment_id": seeded.provider_payment_id,
                                    "amount": 1000,
                                    "currency": "INR",
                                    "status": "processed",
                                }
                            }
                        },
                    },
                    separators=(",", ":"),
                ).encode("utf-8"),
                f"evt_{uuid4().hex}",
            )
            assert wh1.status_code == 200
            allow_worker_finish.set()
            worker_future.result(timeout=30)

            wh2 = _post_webhook(
                client,
                json.dumps(
                    {
                        "entity": "event",
                        "event": "refund.processed",
                        "payload": {
                            "refund": {
                                "entity": {
                                    "id": refund_id_str,
                                    "payment_id": seeded.provider_payment_id,
                                    "amount": 1000,
                                    "currency": "INR",
                                    "status": "processed",
                                }
                            }
                        },
                    },
                    separators=(",", ":"),
                ).encode("utf-8"),
                f"evt_{uuid4().hex}",
            )
            assert wh2.status_code == 200

    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        payment = session.get(Payment, seeded.payment_id)
        refund = session.scalar(select(Refund).where(Refund.order_id == seeded.order_id))
        reversals = session.scalars(
            select(CommissionLedger).where(
                CommissionLedger.order_id == seeded.order_id,
                CommissionLedger.entry_type == "commission_reversal",
            )
        ).all()
        assert order is not None and payment is not None and refund is not None
        assert order.order_status == OrderStatus.CANCELLED.value
        assert order.payment_status == PaymentStatus.REFUNDED.value
        assert payment.status == PaymentStatus.REFUNDED.value
        assert refund.status == RefundStatus.PROCESSED.value
        assert len(reversals) == 1


def test_postgres_explain_uses_auto_cancel_and_due_refund_indexes(
    postgres_database: PostgreSQLDatabase,
) -> None:
    with postgres_database.session_factory() as session:
        session.execute(text("SET LOCAL enable_seqscan = off"))
        orders_plan = session.execute(
            text(
                f'EXPLAIN (FORMAT JSON) SELECT id FROM "{postgres_database.schema}".orders '
                "WHERE order_status = 'pending_acceptance' "
                "AND payment_status = 'success' "
                "AND paid_at IS NOT NULL "
                "AND paid_at <= :cutoff "
                "ORDER BY paid_at ASC LIMIT 25"
            ),
            {"cutoff": datetime.now(timezone.utc)},
        ).scalar_one()
        assert "ix_orders_auto_cancel_due" in json.dumps(orders_plan)

        refunds_plan = session.execute(
            text(
                f'EXPLAIN (FORMAT JSON) SELECT id FROM "{postgres_database.schema}".refunds '
                "WHERE status = 'pending' "
                "ORDER BY next_attempt_at ASC LIMIT 25"
            )
        ).scalar_one()
        assert "ix_refunds_pending_due" in json.dumps(refunds_plan)


def test_concurrent_pickup_otp_and_bypass_complete_order_once(
    postgres_database: PostgreSQLDatabase,
) -> None:
    pickup_verify_rate_limiter.reset()
    seeded = _seed_refund_order(postgres_database, total_amount=Decimal("60.00"))
    settings = Settings(
        _env_file=None,
        razorpay_key_id=_TEST_KEY_ID,
        razorpay_key_secret=_TEST_KEY_SECRET,
        razorpay_webhook_secret=_TEST_WEBHOOK_SECRET,
        pickup_code_secret="integration-test-pickup-secret",
    )
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        assert order is not None
        order.order_status = OrderStatus.READY_FOR_PICKUP.value
        verification = create_pickup_verification(
            session,
            order_id=order.id,
            settings=settings,
            now=datetime.now(timezone.utc),
        )
        session.commit()
        plain_code = decrypt_pickup_code(
            order.id, verification.code_ciphertext, settings
        )

    app = _create_refund_app(
        postgres_database,
        seeded,
        lambda _request: httpx.Response(502),
        settings=settings,
    )

    def verify(client: TestClient) -> httpx.Response:
        return client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/verify-pickup",
            json={"pickup_code": plain_code},
        )

    def bypass(client: TestClient) -> httpx.Response:
        return client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/complete-without-otp",
            json={"reason": "Simultaneous counter completion"},
        )

    responses = _run_concurrently(app, [verify, bypass])
    assert sorted(response.status_code for response in responses) == [200, 409]

    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        verification = session.scalar(
            select(PickupVerification).where(
                PickupVerification.order_id == seeded.order_id
            )
        )
        audits = session.scalars(
            select(PickupBypassAuditLog).where(
                PickupBypassAuditLog.order_id == seeded.order_id
            )
        ).all()
        history = session.scalars(
            select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == seeded.order_id
            )
        ).all()
        outbox_rows = session.scalars(
            select(NotificationOutbox).where(
                NotificationOutbox.order_id == seeded.order_id,
                NotificationOutbox.event_type == NotificationEventType.ORDER_COMPLETED.value,
            )
        ).all()

        assert order is not None and verification is not None
        assert order.order_status == OrderStatus.COMPLETED.value
        assert len(history) == 1
        assert len(outbox_rows) == 1


def test_concurrent_low_value_complete_pickup_completes_order_once(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_refund_order(postgres_database, total_amount=Decimal("49.00"))
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        assert order is not None
        order.order_status = OrderStatus.READY_FOR_PICKUP.value
        session.commit()

    app = _create_refund_app(
        postgres_database,
        seeded,
        lambda _request: httpx.Response(502),
    )

    def complete(client: TestClient) -> httpx.Response:
        return client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/complete-pickup",
        )

    responses = _run_concurrently(app, [complete, complete])
    assert sorted(response.status_code for response in responses) == [200, 409]

    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        audits = session.scalars(
            select(PickupBypassAuditLog).where(
                PickupBypassAuditLog.order_id == seeded.order_id
            )
        ).all()
        history = session.scalars(
            select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == seeded.order_id
            )
        ).all()
        outbox_rows = session.scalars(
            select(NotificationOutbox).where(
                NotificationOutbox.order_id == seeded.order_id,
                NotificationOutbox.event_type == NotificationEventType.ORDER_COMPLETED.value,
            )
        ).all()
        assert order is not None
        assert order.order_status == OrderStatus.COMPLETED.value
        assert len(audits) == 0
        assert len(history) == 1
        assert len(outbox_rows) == 1
        if len(audits) == 1:
            assert audits[0].action_type == "OTP_BYPASS"
            assert verification.redeemed_at is None
        else:
            assert len(audits) == 0
            assert verification.redeemed_at is not None


def test_concurrent_pickup_bypass_requests_complete_order_once(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_refund_order(postgres_database, total_amount=Decimal("60.00"))
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        assert order is not None
        order.order_status = OrderStatus.READY_FOR_PICKUP.value
        session.commit()

    app = _create_refund_app(
        postgres_database,
        seeded,
        lambda _request: httpx.Response(502),
    )

    def bypass(client: TestClient) -> httpx.Response:
        return client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/complete-without-otp",
            json={"reason": "Customer phone unavailable"},
        )

    responses = _run_concurrently(app, [bypass, bypass])
    assert sorted(response.status_code for response in responses) == [200, 409]

    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        audits = session.scalars(
            select(PickupBypassAuditLog).where(
                PickupBypassAuditLog.order_id == seeded.order_id
            )
        ).all()
        history = session.scalars(
            select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == seeded.order_id
            )
        ).all()
        outbox_rows = session.scalars(
            select(NotificationOutbox).where(
                NotificationOutbox.order_id == seeded.order_id,
                NotificationOutbox.event_type == NotificationEventType.ORDER_COMPLETED.value,
            )
        ).all()
        assert order is not None
        assert order.order_status == OrderStatus.COMPLETED.value
        assert len(audits) == 1
        assert audits[0].actor_id == seeded.member_id
        assert len(history) == 1
        assert len(outbox_rows) == 1


def test_concurrent_low_value_complete_pickup_completes_order_once(
    postgres_database: PostgreSQLDatabase,
) -> None:
    seeded = _seed_refund_order(postgres_database, total_amount=Decimal("49.00"))
    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        assert order is not None
        order.order_status = OrderStatus.READY_FOR_PICKUP.value
        session.commit()

    app = _create_refund_app(
        postgres_database,
        seeded,
        lambda _request: httpx.Response(502),
    )

    def complete(client: TestClient) -> httpx.Response:
        return client.post(
            f"/restaurants/{seeded.restaurant_id}/orders/"
            f"{seeded.order_id}/complete-pickup",
        )

    responses = _run_concurrently(app, [complete, complete])
    assert sorted(response.status_code for response in responses) == [200, 409]

    with postgres_database.session_factory() as session:
        order = session.get(Order, seeded.order_id)
        audits = session.scalars(
            select(PickupBypassAuditLog).where(
                PickupBypassAuditLog.order_id == seeded.order_id
            )
        ).all()
        history = session.scalars(
            select(OrderStatusHistory).where(
                OrderStatusHistory.order_id == seeded.order_id
            )
        ).all()
        outbox_rows = session.scalars(
            select(NotificationOutbox).where(
                NotificationOutbox.order_id == seeded.order_id,
                NotificationOutbox.event_type == NotificationEventType.ORDER_COMPLETED.value,
            )
        ).all()
        assert order is not None
        assert order.order_status == OrderStatus.COMPLETED.value
        assert len(audits) == 0
        assert len(history) == 1
        assert len(outbox_rows) == 1
