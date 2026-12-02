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
from sqlalchemy import create_engine, event, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.admin_restaurant_applications import (
    router as admin_restaurant_applications_router,
)
from app.api.auth import router as auth_router
from app.api.restaurant_applications import router as restaurant_applications_router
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
from app.models import (
    Profile,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
)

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
    app.include_router(restaurant_applications_router)
    app.include_router(admin_restaurant_applications_router)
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


def test_unauthenticated_user_cannot_submit_restaurant_application(
    client: TestClient,
) -> None:
    response = client.post(
        "/restaurant-applications",
        json={"name": "BiteLane Cafe"},
    )

    assert response.status_code == 401


def test_customer_application_creates_pending_restaurant_and_owner_membership(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)

    response = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(user_id)),
        json={
            "name": "BiteLane Cafe",
            "description": "Fresh food",
            "address": "Campus road",
            "phone": "+91 9876543210",
        },
    )

    assert response.status_code == 201
    application = response.json()
    assert application["name"] == "BiteLane Cafe"
    assert application["slug"] == "bitelane-cafe"
    assert application["status"] == RestaurantStatus.PENDING.value
    membership = db_session.scalar(
        select(RestaurantMember).where(
            RestaurantMember.restaurant_id == UUID(application["id"]),
            RestaurantMember.user_id == user_id,
        )
    )
    assert membership is not None
    assert membership.role == RestaurantMemberRole.OWNER.value


def test_owner_application_list_requires_authentication(client: TestClient) -> None:
    response = client.get("/restaurant-applications/mine")

    assert response.status_code == 401


def test_application_rejects_client_supplied_owner_status_or_role(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    other_user_id = uuid4()
    add_profile(db_session, user_id)
    add_profile(db_session, other_user_id)

    response = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(user_id)),
        json={
            "name": "Privileged Cafe",
            "owner_id": str(other_user_id),
            "user_id": str(other_user_id),
            "role": "admin",
            "status": "approved",
        },
    )

    assert response.status_code == 422
    assert db_session.scalar(select(Restaurant.id)) is None


def test_failed_owner_membership_insert_rolls_back_restaurant(
    client: TestClient,
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    original_flush = db_session.flush
    flush_count = 0

    def fail_membership_flush(*args, **kwargs) -> None:
        nonlocal flush_count
        flush_count += 1
        if flush_count == 2:
            raise IntegrityError(
                "INSERT restaurant_members",
                {},
                RuntimeError("simulated membership constraint failure"),
            )
        original_flush(*args, **kwargs)

    monkeypatch.setattr(db_session, "flush", fail_membership_flush)
    response = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(user_id)),
        json={"name": "Atomic Cafe"},
    )

    assert response.status_code == 409
    assert db_session.scalar(select(Restaurant.id)) is None
    assert db_session.scalar(select(RestaurantMember.id)) is None


def test_application_slug_conflict_returns_safe_409(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    headers = bearer(token_factory(user_id))
    payload = {"name": "Same Slug Cafe"}

    first_response = client.post(
        "/restaurant-applications",
        headers=headers,
        json=payload,
    )
    assert first_response.status_code == 201
    assert len(db_session.scalars(select(Restaurant)).all()) == 1
    second_response = client.post(
        "/restaurant-applications",
        headers=headers,
        json=payload,
    )

    assert second_response.status_code == 409
    assert "conflicts" in second_response.json()["detail"]


def test_owner_sees_only_their_own_restaurant_applications(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    owner_id = uuid4()
    another_owner_id = uuid4()
    add_profile(db_session, owner_id)
    add_profile(db_session, another_owner_id)
    own_response = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(owner_id)),
        json={"name": "Owner One Cafe"},
    )
    client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(another_owner_id)),
        json={"name": "Owner Two Cafe"},
    )
    own_id = own_response.json()["id"]

    response = client.get(
        "/restaurant-applications/mine",
        headers=bearer(token_factory(owner_id)),
    )

    assert response.status_code == 200
    assert [application["id"] for application in response.json()] == [own_id]


def test_customer_cannot_list_or_decide_admin_applications(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    customer_id = uuid4()
    admin_id = uuid4()
    add_profile(db_session, customer_id)
    add_profile(db_session, admin_id, role="admin")
    application_response = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(customer_id)),
        json={"name": "Customer Cafe"},
    )
    restaurant_id = application_response.json()["id"]
    headers = bearer(token_factory(customer_id))

    listing_response = client.get(
        "/admin/restaurant-applications?status=pending",
        headers=headers,
    )
    approve_response = client.post(
        f"/admin/restaurant-applications/{restaurant_id}/approve",
        headers=headers,
    )
    reject_response = client.post(
        f"/admin/restaurant-applications/{restaurant_id}/reject",
        headers=headers,
    )
    admin_submission_response = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(admin_id)),
        json={"name": "Admin Submission Cafe"},
    )

    assert listing_response.status_code == 403
    assert approve_response.status_code == 403
    assert reject_response.status_code == 403
    assert admin_submission_response.status_code == 403


def test_admin_lists_pending_applications_only_by_default(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    customer_id = uuid4()
    admin_id = uuid4()
    add_profile(db_session, customer_id)
    add_profile(db_session, admin_id, role="admin")
    pending_response = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(customer_id)),
        json={"name": "Pending Cafe"},
    )
    approved = Restaurant(
        name="Approved Cafe",
        slug="approved-cafe",
        status=RestaurantStatus.APPROVED.value,
    )
    db_session.add(approved)
    db_session.commit()

    response = client.get(
        "/admin/restaurant-applications?status=pending",
        headers=bearer(token_factory(admin_id)),
    )

    assert pending_response.status_code == 201
    assert response.status_code == 200
    assert [item["status"] for item in response.json()] == [
        RestaurantStatus.PENDING.value
    ]


def test_admin_can_approve_pending_application(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    customer_id = uuid4()
    admin_id = uuid4()
    add_profile(db_session, customer_id)
    add_profile(db_session, admin_id, role="admin")
    application = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(customer_id)),
        json={"name": "Approve Cafe"},
    ).json()

    response = client.post(
        f"/admin/restaurant-applications/{application['id']}/approve",
        headers=bearer(token_factory(admin_id)),
    )

    assert response.status_code == 200
    assert response.json()["status"] == RestaurantStatus.APPROVED.value
    assert db_session.get(Restaurant, UUID(application["id"])).status == (
        RestaurantStatus.APPROVED.value
    )


def test_admin_can_reject_pending_application(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    customer_id = uuid4()
    admin_id = uuid4()
    add_profile(db_session, customer_id)
    add_profile(db_session, admin_id, role="admin")
    application = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(customer_id)),
        json={"name": "Reject Cafe"},
    ).json()

    response = client.post(
        f"/admin/restaurant-applications/{application['id']}/reject",
        headers=bearer(token_factory(admin_id)),
    )

    assert response.status_code == 200
    assert response.json()["status"] == RestaurantStatus.REJECTED.value
    assert db_session.get(Restaurant, UUID(application["id"])).status == (
        RestaurantStatus.REJECTED.value
    )


def test_repeated_or_stale_admin_decision_returns_conflict(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    customer_id = uuid4()
    admin_id = uuid4()
    add_profile(db_session, customer_id)
    add_profile(db_session, admin_id, role="admin")
    application = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(customer_id)),
        json={"name": "Stale Decision Cafe"},
    ).json()
    decision_url = (
        f"/admin/restaurant-applications/{application['id']}/approve"
    )
    headers = bearer(token_factory(admin_id))

    first_response = client.post(decision_url, headers=headers)
    repeated_response = client.post(decision_url, headers=headers)
    conflicting_response = client.post(
        f"/admin/restaurant-applications/{application['id']}/reject",
        headers=headers,
    )

    assert first_response.status_code == 200
    assert repeated_response.status_code == 409
    assert conflicting_response.status_code == 409


def test_admin_decision_for_missing_application_returns_not_found(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    admin_id = uuid4()
    add_profile(db_session, admin_id, role="admin")

    response = client.post(
        f"/admin/restaurant-applications/{uuid4()}/approve",
        headers=bearer(token_factory(admin_id)),
    )

    assert response.status_code == 404
