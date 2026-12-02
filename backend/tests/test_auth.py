from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from uuid import UUID, uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from app.api.auth import router as auth_router
from app.auth import dependencies
from app.auth.dependencies import (
    get_admin_profile,
    get_customer_profile,
    get_db,
    get_restaurant_member,
    get_restaurant_owner_or_manager,
)
from app.core.config import Settings
from app.db.base import Base
from app.models import Profile, Restaurant, RestaurantMember

SUPABASE_URL = "https://example-project.supabase.co"
SUPABASE_ISSUER = f"{SUPABASE_URL}/auth/v1"


@pytest.fixture
def db_session() -> Iterator[Session]:
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False})

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    connection = engine.connect().execution_options(schema_translate_map={"auth": None})
    Base.metadata.create_all(connection)
    session = Session(bind=connection)
    try:
        yield session
    finally:
        session.close()
        connection.close()
        engine.dispose()


@pytest.fixture
def token_factory(monkeypatch: pytest.MonkeyPatch) -> Callable[..., str]:
    signing_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    verification_key = signing_key.public_key()

    class SigningKey:
        key = verification_key
        algorithm_name = "RS256"

    class TestJWKSClient:
        def get_signing_key_from_jwt(self, _token: str) -> SigningKey:
            return SigningKey()

    monkeypatch.setattr(
        dependencies,
        "get_settings",
        lambda: Settings(supabase_url=SUPABASE_URL),
    )
    monkeypatch.setattr(
        dependencies,
        "get_jwks_client",
        lambda _url: TestJWKSClient(),
    )

    def create_token(
        user_id: UUID,
        *,
        expires_at: datetime | None = None,
        additional_claims: dict[str, object] | None = None,
        private_key=None,
    ) -> str:
        now = datetime.now(timezone.utc)
        claims: dict[str, object] = {
            "sub": str(user_id),
            "iss": SUPABASE_ISSUER,
            "aud": "authenticated",
            "role": "authenticated",
            "iat": now,
            "exp": expires_at or now + timedelta(minutes=5),
        }
        if additional_claims:
            claims.update(additional_claims)
        return jwt.encode(
            claims,
            private_key or signing_key,
            algorithm="RS256",
            headers={"kid": "test-key"},
        )

    return create_token


def create_test_app() -> FastAPI:
    test_router = APIRouter()

    @test_router.get("/test/customer")
    def customer_route(
        profile: Profile = Depends(get_customer_profile),
    ) -> dict[str, str]:
        return {"role": profile.role}

    @test_router.get("/test/admin")
    def admin_route(
        profile: Profile = Depends(get_admin_profile),
    ) -> dict[str, str]:
        return {"role": profile.role}

    @test_router.get("/test/restaurants/{restaurant_id}")
    def restaurant_route(
        membership: RestaurantMember = Depends(get_restaurant_member),
    ) -> dict[str, str]:
        return {"restaurant_id": str(membership.restaurant_id), "role": membership.role}

    @test_router.get("/test/restaurants/{restaurant_id}/manage")
    def restaurant_manager_route(
        membership: RestaurantMember = Depends(get_restaurant_owner_or_manager),
    ) -> dict[str, str]:
        return {"restaurant_id": str(membership.restaurant_id), "role": membership.role}

    app = FastAPI()
    app.include_router(auth_router)
    app.include_router(test_router)
    return app


@pytest.fixture
def client(db_session: Session) -> Iterator[TestClient]:
    app = create_test_app()

    def override_get_db() -> Iterator[Session]:
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def add_profile(db_session: Session, user_id: UUID, role: str = "customer") -> Profile:
    db_session.execute(
        Base.metadata.tables["auth.users"].insert().values(id=user_id)
    )
    profile = Profile(id=user_id, role=role)
    db_session.add(profile)
    db_session.commit()
    return profile


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_missing_authorization_token_returns_401(client: TestClient) -> None:
    response = client.get("/auth/me")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"


def test_invalid_access_token_returns_401(
    client: TestClient,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    other_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    token = token_factory(user_id, private_key=other_key)

    response = client.get("/auth/me", headers=bearer(token))

    assert response.status_code == 401


def test_expired_access_token_returns_401(
    client: TestClient,
    token_factory: Callable[..., str],
) -> None:
    token = token_factory(
        uuid4(),
        expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
    )

    response = client.get("/auth/me", headers=bearer(token))

    assert response.status_code == 401


def test_valid_access_token_returns_database_profile(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    token = token_factory(user_id)

    response = client.get("/auth/me", headers=bearer(token))

    assert response.status_code == 200
    assert response.json() == {
        "id": str(user_id),
        "full_name": None,
        "phone": None,
        "role": "customer",
    }


def test_customer_access_uses_profile_role(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)

    response = client.get("/test/customer", headers=bearer(token_factory(user_id)))

    assert response.status_code == 200
    assert response.json()["role"] == "customer"


def test_admin_access_is_database_backed(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    customer_id = uuid4()
    add_profile(db_session, customer_id)
    customer_response = client.get(
        "/test/admin",
        headers=bearer(token_factory(customer_id)),
    )
    assert customer_response.status_code == 403

    admin_id = uuid4()
    add_profile(db_session, admin_id, role="admin")
    admin_response = client.get(
        "/test/admin",
        headers=bearer(token_factory(admin_id)),
    )
    assert admin_response.status_code == 200
    assert admin_response.json()["role"] == "admin"


def test_restaurant_membership_and_manager_roles_are_enforced(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant = Restaurant(name="Member restaurant", slug="member-restaurant")
    db_session.add(restaurant)
    db_session.flush()
    membership = RestaurantMember(
        restaurant_id=restaurant.id,
        user_id=user_id,
        role="staff",
    )
    db_session.add(membership)
    db_session.commit()
    token = token_factory(user_id)
    restaurant_id = restaurant.id

    member_response = client.get(
        f"/test/restaurants/{restaurant_id}",
        headers=bearer(token),
    )
    manager_response = client.get(
        f"/test/restaurants/{restaurant_id}/manage",
        headers=bearer(token),
    )
    assert member_response.status_code == 200
    assert member_response.json()["role"] == "staff"
    assert manager_response.status_code == 403

    membership.role = "manager"
    db_session.commit()
    manager_response = client.get(
        f"/test/restaurants/{restaurant_id}/manage",
        headers=bearer(token),
    )
    assert manager_response.status_code == 200


def test_restaurant_member_cannot_access_another_restaurant(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    member_restaurant = Restaurant(name="Member restaurant", slug="member-restaurant-2")
    other_restaurant = Restaurant(name="Other restaurant", slug="other-restaurant")
    db_session.add_all([member_restaurant, other_restaurant])
    db_session.flush()
    db_session.add(
        RestaurantMember(
            restaurant_id=member_restaurant.id,
            user_id=user_id,
            role="owner",
        )
    )
    db_session.commit()

    response = client.get(
        f"/test/restaurants/{other_restaurant.id}",
        headers=bearer(token_factory(user_id)),
    )

    assert response.status_code == 404


def test_user_metadata_cannot_assign_admin_role(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    token = token_factory(
        user_id,
        additional_claims={"user_metadata": {"role": "admin"}},
    )

    response = client.get("/test/admin", headers=bearer(token))

    assert response.status_code == 403


def test_profile_trigger_forces_customer_and_ignores_duplicate_signup() -> None:
    migration_path = (
        Path(__file__).parents[1]
        / "alembic"
        / "versions"
        / "0002_auth_profile_provisioning.py"
    )
    migration_source = migration_path.read_text(encoding="utf-8")

    assert "'customer'" in migration_source
    assert "ON CONFLICT (id) DO NOTHING" in migration_source
    assert "raw_user_meta_data ->> 'role'" not in migration_source
    assert "SECURITY DEFINER" in migration_source
    assert "SET search_path = ''" in migration_source
