from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from app.api import admin_restaurant_applications as admin_apps_api
from app.api import orders as orders_api
from app.api import public_restaurants as public_restaurants_api
from app.api import restaurant_applications as restaurant_apps_api
from app.api import restaurant_menu as restaurant_menu_api
from app.api import restaurants as restaurants_api
from app.auth.dependencies import (
    get_admin_profile,
    get_approved_restaurant_member,
    get_current_profile,
    get_customer_profile,
)
from app.core.config import Settings, get_settings
from app.db.base import Base
from app.db.session import get_db
from app.models import (
    MenuCategory,
    MenuItem,
    Order,
    OrderItem,
    OrderLocationType,
    OrderStatus,
    PaymentStatus,
    Profile,
    ProfileRole,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
)


@pytest.fixture
def phase_h_env(tmp_path: Path):
    db_path = tmp_path / "phase_h.db"
    engine = create_engine(
        f"sqlite:///{db_path}",
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    scoped_engine = engine.execution_options(schema_translate_map={"auth": None})
    Base.metadata.create_all(scoped_engine)
    session_factory = sessionmaker(
        bind=scoped_engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
        future=True,
    )

    state: dict[str, object] = {}
    recorded_sql: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def track_sql(_conn, _cursor, statement: str, _params, _context, _executemany) -> None:
        if statement.lstrip().upper().startswith("SELECT"):
            recorded_sql.append(statement)

    app = FastAPI()
    app.include_router(public_restaurants_api.router)
    app.include_router(orders_api.router)
    app.include_router(restaurants_api.router)
    app.include_router(restaurant_apps_api.router)
    app.include_router(restaurant_menu_api.router)
    app.include_router(admin_apps_api.router)

    def override_get_db():
        with session_factory() as session:
            yield session

    def override_get_settings() -> Settings:
        return Settings(app_env="test")

    def override_current_profile() -> Profile:
        return state["current_profile"]  # type: ignore[return-value]

    def override_customer_profile() -> Profile:
        return state["customer_profile"]  # type: ignore[return-value]

    def override_admin_profile() -> Profile:
        return state["admin_profile"]  # type: ignore[return-value]

    def override_restaurant_member() -> RestaurantMember:
        return state["member"]  # type: ignore[return-value]

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = override_get_settings
    app.dependency_overrides[get_current_profile] = override_current_profile
    app.dependency_overrides[get_customer_profile] = override_customer_profile
    app.dependency_overrides[get_admin_profile] = override_admin_profile
    app.dependency_overrides[get_approved_restaurant_member] = override_restaurant_member

    try:
        with TestClient(app) as client:
            yield {
                "client": client,
                "session_factory": session_factory,
                "state": state,
                "recorded_sql": recorded_sql,
            }
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def _seed_user(session: Session, user_id: UUID, role: str, name: str) -> Profile:
    profile = Profile(
        id=user_id,
        full_name=name,
        email=f"{name.lower().replace(' ', '.')}@example.com",
        role=role,
        profile_completed_at=datetime.now(timezone.utc),
    )
    session.add(profile)
    return profile


def test_order_reads_join_restaurant_without_extra_selectinload_query(phase_h_env) -> None:
    session_factory = phase_h_env["session_factory"]
    client: TestClient = phase_h_env["client"]
    state: dict[str, object] = phase_h_env["state"]
    recorded_sql: list[str] = phase_h_env["recorded_sql"]

    customer_id = uuid4()
    with session_factory() as session:
        customer = _seed_user(session, customer_id, ProfileRole.CUSTOMER.value, "Asha Rao")
        r1 = Restaurant(
            id=uuid4(),
            name="Alpha Bowl",
            slug="alpha-bowl",
            status=RestaurantStatus.APPROVED.value,
        )
        r2 = Restaurant(
            id=uuid4(),
            name="Beta Cafe",
            slug="beta-cafe",
            status=RestaurantStatus.APPROVED.value,
        )
        session.add_all([r1, r2])
        session.flush()

        for index, restaurant in enumerate([r1, r2, r1], start=1):
            order = Order(
                id=uuid4(),
                order_number=f"BL-90{index}",
                customer_id=customer.id,
                restaurant_id=restaurant.id,
                subtotal=Decimal("100.00"),
                commission_amount=Decimal("0.00"),
                restaurant_amount=Decimal("100.00"),
                total_amount=Decimal("100.00"),
                order_status=OrderStatus.PREPARING.value,
                payment_status=PaymentStatus.SUCCESS.value,
                order_location_type=OrderLocationType.CAMPUS.value,
                customer_location="Main Gate",
                idempotency_key=f"idem-{index}",
                idempotency_payload_hash=f"{index}" * 64,
            )
            session.add(order)
            session.flush()
            session.add(
                OrderItem(
                    order_id=order.id,
                    item_name="Paneer Bowl",
                    unit_price=Decimal("100.00"),
                    quantity=1,
                    line_total=Decimal("100.00"),
                )
            )
        session.commit()
        state["customer_profile"] = customer

    recorded_sql.clear()
    response = client.get("/orders/mine?limit=25")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store, private"
    payload = response.json()
    assert len(payload) == 3
    assert {item["restaurant"]["slug"] for item in payload} == {"alpha-bowl", "beta-cafe"}

    # Order.restaurant uses joinedload in the main query instead of an extra SELECT on restaurants.
    assert any("JOIN RESTAURANTS" in stmt.upper() for stmt in recorded_sql)
    assert not any("FROM RESTAURANTS" in stmt.upper() and "JOIN RESTAURANTS" not in stmt.upper() for stmt in recorded_sql)
    assert len(recorded_sql) <= 5


def test_public_discovery_and_admin_applications_pagination_and_cache_headers(phase_h_env) -> None:
    session_factory = phase_h_env["session_factory"]
    client: TestClient = phase_h_env["client"]
    state: dict[str, object] = phase_h_env["state"]

    owner_id = uuid4()
    admin_id = uuid4()
    with session_factory() as session:
        owner = _seed_user(session, owner_id, ProfileRole.CUSTOMER.value, "Owner One")
        admin = _seed_user(session, admin_id, ProfileRole.ADMIN.value, "Admin One")
        approved_a = Restaurant(
            id=uuid4(),
            name="Alpha Kitchen",
            slug="alpha-kitchen",
            status=RestaurantStatus.APPROVED.value,
        )
        approved_b = Restaurant(
            id=uuid4(),
            name="Bistro Campus",
            slug="bistro-campus",
            status=RestaurantStatus.APPROVED.value,
        )
        approved_c = Restaurant(
            id=uuid4(),
            name="Chai Stop",
            slug="chai-stop",
            status=RestaurantStatus.APPROVED.value,
        )
        pending_1 = Restaurant(
            id=uuid4(),
            name="Pending One",
            slug="pending-one",
            status=RestaurantStatus.PENDING.value,
            created_at=datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc),
        )
        pending_2 = Restaurant(
            id=uuid4(),
            name="Pending Two",
            slug="pending-two",
            status=RestaurantStatus.PENDING.value,
            created_at=datetime(2026, 12, 1, 11, 0, tzinfo=timezone.utc),
        )
        pending_3 = Restaurant(
            id=uuid4(),
            name="Pending Three",
            slug="pending-three",
            status=RestaurantStatus.PENDING.value,
            created_at=datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc),
        )
        session.add_all([approved_a, approved_b, approved_c, pending_1, pending_2, pending_3])
        session.flush()

        member = RestaurantMember(
            restaurant_id=approved_a.id,
            user_id=owner.id,
            role=RestaurantMemberRole.OWNER.value,
        )
        category = MenuCategory(restaurant_id=approved_a.id, name="Bowls", display_order=0)
        session.add_all([member, category])
        session.flush()
        session.add(
            MenuItem(
                restaurant_id=approved_a.id,
                category_id=category.id,
                name="Tofu Bowl",
                price=Decimal("120.00"),
                is_available=True,
            )
        )
        session.commit()
        session.refresh(member)

        state["current_profile"] = owner
        state["admin_profile"] = admin
        state["member"] = member
        approved_a_id = approved_a.id

    public_list = client.get("/public/restaurants?limit=2&offset=1")
    assert public_list.status_code == 200
    assert public_list.headers["cache-control"] == "public, max-age=30, stale-while-revalidate=180"
    assert [row["slug"] for row in public_list.json()] == ["bistro-campus", "chai-stop"]

    assert client.get("/public/restaurants?limit=201").status_code == 422
    assert client.get("/public/restaurants?offset=-1").status_code == 422

    public_detail = client.get("/public/restaurants/alpha-kitchen")
    assert public_detail.status_code == 200
    assert public_detail.headers["cache-control"] == "public, max-age=30, stale-while-revalidate=180"

    admin_apps = client.get("/admin/restaurant-applications?status=pending&limit=2&offset=1")
    assert admin_apps.status_code == 200
    assert admin_apps.headers["cache-control"] == "no-store, private"
    assert [row["slug"] for row in admin_apps.json()] == ["pending-two", "pending-three"]
    assert client.get("/admin/restaurant-applications?limit=101").status_code == 422

    for private_path in [
        "/restaurants/mine",
        f"/restaurants/{approved_a_id}",
        f"/restaurants/{approved_a_id}/menu/categories",
        f"/restaurants/{approved_a_id}/menu/items",
        "/restaurant-applications/mine",
    ]:
        res = client.get(private_path)
        assert res.status_code == 200
        assert res.headers["cache-control"] == "no-store, private"
