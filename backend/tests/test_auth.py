import base64
import hashlib
import hmac
import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from threading import Barrier
from typing import Callable
from uuid import UUID, uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import APIRouter, Depends, FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import _build_connect_args
from app.main import create_app

from app.api.admin_restaurant_applications import (
    router as admin_restaurant_applications_router,
)
from app.api import orders as orders_api
from app.api import payments as payments_api
from app.api import webhooks as webhooks_api
from app.api.auth import router as auth_router
from app.api.orders import router as orders_router
from app.api.payments import router as payments_router
from app.api.webhooks import router as webhooks_router
from app.api.public_restaurants import router as public_restaurants_router
from app.api.restaurant_applications import router as restaurant_applications_router
from app.api.admin_vendor_invites import hash_invite_token
from app.api.restaurant_menu import router as restaurant_menu_router
from app.api.restaurant_orders import router as restaurant_orders_router
from app.api.restaurants import router as restaurants_router
from app.api.refunds import router as refunds_router
from app.auth import dependencies
from app.auth.dependencies import (
    get_admin_profile,
    get_customer_profile,
    get_db,
    get_restaurant_member,
    get_restaurant_owner_or_manager,
)
from app.core.config import Settings, get_settings, validate_auth_and_database_settings
from app.db.base import Base
from app.models import (
    CommissionLedger,
    MenuCategory,
    MenuItem,
    Order,
    OrderItem,
    OrderLocationType,
    OrderStatus,
    OrderStatusHistory,
    Payment,
    PaymentStatus,
    PickupVerification,
    PickupVerificationEvent,
    Profile,
    Refund,
    RefundStatus,
    RazorpayWebhookEvent,
    RazorpayWebhookOutcome,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
    VendorInvite,
)
from app.services.pickup_verification import PickupCodeCryptoError, decrypt_pickup_code, encrypt_pickup_code
from app.services.rate_limit import (
    pickup_code_read_rate_limiter,
    pickup_bypass_rate_limiter,
    pickup_reissue_rate_limiter,
    pickup_verify_rate_limiter,
    profile_update_rate_limiter,
)
from app.services.razorpay_client import RazorpayClient


@pytest.fixture(autouse=True)
def reset_rate_limiters() -> None:
    pickup_code_read_rate_limiter.reset()
    pickup_verify_rate_limiter.reset()
    pickup_bypass_rate_limiter.reset()
    pickup_reissue_rate_limiter.reset()
    profile_update_rate_limiter.reset()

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
    app.include_router(public_restaurants_router)
    app.include_router(orders_router)
    app.include_router(payments_router)
    app.include_router(restaurants_router)
    app.include_router(restaurant_menu_router)
    app.include_router(restaurant_orders_router)
    app.include_router(restaurant_applications_router)
    app.include_router(admin_restaurant_applications_router)
    app.include_router(refunds_router)
    app.include_router(webhooks_router)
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


def add_restaurant_member(
    db_session: Session,
    user_id: UUID,
    *,
    role: str = RestaurantMemberRole.OWNER.value,
    restaurant_status: str = RestaurantStatus.APPROVED.value,
) -> Restaurant:
    restaurant = Restaurant(
        name="Operations Cafe",
        slug=f"operations-{uuid4().hex}",
        status=restaurant_status,
    )
    membership = RestaurantMember(
        restaurant=restaurant,
        user_id=user_id,
        role=role,
    )
    db_session.add_all([restaurant, membership])
    db_session.commit()
    return restaurant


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
        "email": None,
        "phone": None,
        "phone_verified": False,
        "verified_phone": None,
        "phone_verified_at": None,
        "default_location_type": None,
        "default_location": None,
        "profile_completed": False,
        "profile_completed_at": None,
        "has_restaurant_access": False,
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


def _issue_invite(db_session: Session, creator_id: UUID, token: str | None = None) -> str:
    raw = token or f"auth-inv-{uuid4().hex}"
    db_session.add(
        VendorInvite(
            token_hash=hash_invite_token(raw),
            created_by=creator_id,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        )
    )
    db_session.commit()
    return raw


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
    tok = _issue_invite(db_session, user_id)

    response = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(user_id)),
        json={
            "invite_token": tok,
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
    tok1 = _issue_invite(db_session, user_id)
    tok2 = _issue_invite(db_session, user_id)
    original_flush = db_session.flush
    def fail_membership_flush(*args, **kwargs) -> None:
        if any(isinstance(obj, RestaurantMember) for obj in db_session.new):
            raise IntegrityError(
                "INSERT restaurant_members",
                {},
                RuntimeError("simulated membership constraint failure"),
            )
        original_flush(*args, **kwargs)

    monkeypatch.setattr(db_session, "flush", fail_membership_flush)
    with pytest.raises(IntegrityError):
        client.post(
            "/restaurant-applications",
            headers=bearer(token_factory(user_id)),
            json={"invite_token": tok1, "name": "Atomic Cafe"},
        )

    assert db_session.scalar(select(Restaurant.id)) is None
    assert db_session.scalar(select(RestaurantMember.id)) is None

    # Session remains usable after rollback and recognized active-owner constraint returns 409.
    if db_session.get(Profile, user_id) is None:
        add_profile(db_session, user_id)
    tok2 = _issue_invite(db_session, user_id)

    def fail_active_owner_constraint(*args, **kwargs) -> None:
        if any(isinstance(obj, RestaurantMember) for obj in db_session.new):
            raise IntegrityError(
                "INSERT restaurant_members",
                {},
                RuntimeError("UNIQUE constraint failed: uq_restaurant_members_active_owner_user"),
            )
        original_flush(*args, **kwargs)

    monkeypatch.setattr(db_session, "flush", fail_active_owner_constraint)
    conflict_response = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(user_id)),
        json={"invite_token": tok2, "name": "Atomic Cafe Conflict"},
    )
    assert conflict_response.status_code == 409
    assert db_session.scalar(select(Restaurant.id)) is None
    assert db_session.scalar(select(RestaurantMember.id)) is None


def test_application_slug_conflict_returns_safe_409(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    tok1 = _issue_invite(db_session, user_id)
    tok2 = _issue_invite(db_session, user_id)
    headers = bearer(token_factory(user_id))

    first_response = client.post(
        "/restaurant-applications",
        headers=headers,
        json={"invite_token": tok1, "name": "Same Slug Cafe"},
    )
    assert first_response.status_code == 201
    assert len(db_session.scalars(select(Restaurant)).all()) == 1
    second_response = client.post(
        "/restaurant-applications",
        headers=headers,
        json={"invite_token": tok2, "name": "Same Slug Cafe"},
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
    tok1 = _issue_invite(db_session, owner_id)
    tok2 = _issue_invite(db_session, another_owner_id)
    own_response = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(owner_id)),
        json={"invite_token": tok1, "name": "Owner One Cafe"},
    )
    client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(another_owner_id)),
        json={"invite_token": tok2, "name": "Owner Two Cafe"},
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
    tok = _issue_invite(db_session, admin_id)
    application_response = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(customer_id)),
        json={"invite_token": tok, "name": "Customer Cafe"},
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
        json={"verified_vendor_type": "restaurant"},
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
    tok = _issue_invite(db_session, admin_id)
    pending_response = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(customer_id)),
        json={"invite_token": tok, "name": "Pending Cafe"},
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
    tok = _issue_invite(db_session, admin_id)
    application = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(customer_id)),
        json={"invite_token": tok, "name": "Approve Cafe"},
    ).json()
    db_session.get(Restaurant, UUID(application["id"])).fssai_status = "verified"
    db_session.commit()

    response = client.post(
        f"/admin/restaurant-applications/{application['id']}/approve",
        headers=bearer(token_factory(admin_id)),
        json={"verified_vendor_type": "restaurant"},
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
    tok = _issue_invite(db_session, admin_id)
    application = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(customer_id)),
        json={"invite_token": tok, "name": "Reject Cafe"},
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
    tok = _issue_invite(db_session, admin_id)
    application = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(customer_id)),
        json={"invite_token": tok, "name": "Stale Decision Cafe"},
    ).json()
    db_session.get(Restaurant, UUID(application["id"])).fssai_status = "verified"
    db_session.commit()
    decision_url = (
        f"/admin/restaurant-applications/{application['id']}/approve"
    )
    headers = bearer(token_factory(admin_id))

    first_response = client.post(
        decision_url,
        headers=headers,
        json={"verified_vendor_type": "restaurant"},
    )
    repeated_response = client.post(
        decision_url,
        headers=headers,
        json={"verified_vendor_type": "restaurant"},
    )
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
        json={"verified_vendor_type": "restaurant"},
    )

    assert response.status_code == 404


def test_restaurant_membership_listing_is_private_and_supports_multiple(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    another_user_id = uuid4()
    add_profile(db_session, user_id)
    add_profile(db_session, another_user_id)
    first = add_restaurant_member(db_session, user_id)
    second = add_restaurant_member(
        db_session,
        user_id,
        role=RestaurantMemberRole.MANAGER.value,
        restaurant_status=RestaurantStatus.PENDING.value,
    )
    add_restaurant_member(db_session, another_user_id)

    response = client.get(
        "/restaurants/mine",
        headers=bearer(token_factory(user_id)),
    )

    assert response.status_code == 200
    results = response.json()
    assert {item["id"] for item in results} == {str(first.id), str(second.id)}
    assert {item["role"] for item in results} == {"owner", "manager"}
    assert {item["status"] for item in results} == {"approved", "pending"}


def test_restaurant_management_requires_authentication(
    client: TestClient,
) -> None:
    response = client.get("/restaurants/mine")

    assert response.status_code == 401


def test_customer_and_admin_without_membership_cannot_read_restaurant(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    customer_id = uuid4()
    admin_id = uuid4()
    add_profile(db_session, customer_id)
    add_profile(db_session, admin_id, role="admin")
    restaurant = add_restaurant_member(db_session, customer_id)
    db_session.delete(
        db_session.scalar(
            select(RestaurantMember).where(
                RestaurantMember.restaurant_id == restaurant.id,
            )
        )
    )
    db_session.commit()

    for user_id in (customer_id, admin_id):
        response = client.get(
            f"/restaurants/{restaurant.id}",
            headers=bearer(token_factory(user_id)),
        )
        assert response.status_code == 404


def test_member_can_read_own_approved_restaurant_profile(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant = add_restaurant_member(db_session, user_id)

    response = client.get(
        f"/restaurants/{restaurant.id}",
        headers=bearer(token_factory(user_id)),
    )

    assert response.status_code == 200
    assert response.json()["id"] == str(restaurant.id)
    assert response.json()["status"] == RestaurantStatus.APPROVED.value


def test_member_cannot_access_another_restaurants_resources(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    owner_id = uuid4()
    another_owner_id = uuid4()
    add_profile(db_session, owner_id)
    add_profile(db_session, another_owner_id)
    own_restaurant = add_restaurant_member(db_session, owner_id)
    other_restaurant = add_restaurant_member(db_session, another_owner_id)
    category = MenuCategory(restaurant_id=other_restaurant.id, name="Private")
    item = MenuItem(
        restaurant_id=other_restaurant.id,
        name="Private item",
        price=Decimal("5.00"),
    )
    db_session.add_all([category, item])
    db_session.commit()

    headers = bearer(token_factory(owner_id))
    profile_response = client.get(
        f"/restaurants/{other_restaurant.id}",
        headers=headers,
    )
    category_response = client.patch(
        f"/restaurants/{own_restaurant.id}/menu/categories/{category.id}",
        headers=headers,
        json={"name": "Changed"},
    )
    item_response = client.delete(
        f"/restaurants/{own_restaurant.id}/menu/items/{item.id}",
        headers=headers,
    )

    assert profile_response.status_code == 404
    assert category_response.status_code == 404
    assert item_response.status_code == 404


@pytest.mark.parametrize(
    "restaurant_status",
    [
        RestaurantStatus.PENDING.value,
        RestaurantStatus.REJECTED.value,
        RestaurantStatus.SUSPENDED.value,
    ],
)
def test_non_approved_restaurants_are_blocked_but_owner_status_remains_visible(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    restaurant_status: str,
) -> None:
    owner_id = uuid4()
    add_profile(db_session, owner_id)
    restaurant = add_restaurant_member(
        db_session,
        owner_id,
        restaurant_status=restaurant_status,
    )
    headers = bearer(token_factory(owner_id))

    profile_response = client.get(
        f"/restaurants/{restaurant.id}",
        headers=headers,
    )
    menu_response = client.get(
        f"/restaurants/{restaurant.id}/menu/items",
        headers=headers,
    )
    application_response = client.get(
        "/restaurant-applications/mine",
        headers=headers,
    )

    assert profile_response.status_code == 403
    assert menu_response.status_code == 403
    assert application_response.status_code == 200
    assert application_response.json()[0]["status"] == restaurant_status


def test_owner_can_update_name_without_changing_slug(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    owner_id = uuid4()
    add_profile(db_session, owner_id)
    restaurant = add_restaurant_member(db_session, owner_id)
    original_slug = restaurant.slug

    response = client.patch(
        f"/restaurants/{restaurant.id}",
        headers=bearer(token_factory(owner_id)),
        json={"name": "Renamed Cafe", "description": "Updated description"},
    )

    assert response.status_code == 200
    assert response.json()["name"] == "Renamed Cafe"
    assert response.json()["slug"] == original_slug


def test_profile_and_category_inputs_reject_protected_or_invalid_fields(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    owner_id = uuid4()
    add_profile(db_session, owner_id)
    restaurant = add_restaurant_member(db_session, owner_id)
    headers = bearer(token_factory(owner_id))

    protected_profile = client.patch(
        f"/restaurants/{restaurant.id}",
        headers=headers,
        json={"status": "suspended"},
    )
    empty_category = client.post(
        f"/restaurants/{restaurant.id}/menu/categories",
        headers=headers,
        json={"name": " "},
    )
    negative_order = client.post(
        f"/restaurants/{restaurant.id}/menu/categories",
        headers=headers,
        json={"name": "Invalid order", "display_order": -1},
    )
    assigned_restaurant = client.post(
        f"/restaurants/{restaurant.id}/menu/categories",
        headers=headers,
        json={"name": "Mass assignment", "restaurant_id": str(uuid4())},
    )

    assert protected_profile.status_code == 422
    assert empty_category.status_code == 422
    assert negative_order.status_code == 422
    assert assigned_restaurant.status_code == 422


def test_manager_can_edit_permitted_profile_fields_but_not_name_or_slug(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    manager_id = uuid4()
    add_profile(db_session, manager_id)
    restaurant = add_restaurant_member(
        db_session,
        manager_id,
        role=RestaurantMemberRole.MANAGER.value,
    )
    headers = bearer(token_factory(manager_id))

    permitted_response = client.patch(
        f"/restaurants/{restaurant.id}",
        headers=headers,
        json={"description": "Updated", "address": "New address", "phone": "123"},
    )
    name_response = client.patch(
        f"/restaurants/{restaurant.id}",
        headers=headers,
        json={"name": "Not allowed"},
    )
    slug_response = client.patch(
        f"/restaurants/{restaurant.id}",
        headers=headers,
        json={"slug": "not-allowed"},
    )

    assert permitted_response.status_code == 200
    assert name_response.status_code == 403
    assert slug_response.status_code == 422
    assert restaurant.name == "Operations Cafe"


def test_staff_cannot_edit_restaurant_profile(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    staff_id = uuid4()
    add_profile(db_session, staff_id)
    restaurant = add_restaurant_member(
        db_session,
        staff_id,
        role=RestaurantMemberRole.STAFF.value,
    )

    response = client.patch(
        f"/restaurants/{restaurant.id}",
        headers=bearer(token_factory(staff_id)),
        json={"description": "Not allowed"},
    )

    assert response.status_code == 403


@pytest.mark.parametrize(
    "role",
    [RestaurantMemberRole.OWNER.value, RestaurantMemberRole.MANAGER.value],
)
def test_owner_and_manager_can_manage_categories_and_items(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    role: str,
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant = add_restaurant_member(db_session, user_id, role=role)
    headers = bearer(token_factory(user_id))

    category_response = client.post(
        f"/restaurants/{restaurant.id}/menu/categories",
        headers=headers,
        json={"name": "Lunch", "display_order": 1},
    )
    assert category_response.status_code == 201
    category_id = category_response.json()["id"]
    category_update = client.patch(
        f"/restaurants/{restaurant.id}/menu/categories/{category_id}",
        headers=headers,
        json={"name": "Lunch menu"},
    )
    item_response = client.post(
        f"/restaurants/{restaurant.id}/menu/items",
        headers=headers,
        json={
            "name": "Rice bowl",
            "price": "12.50",
            "category_id": category_id,
        },
    )
    item_id = item_response.json()["id"]
    item_update = client.patch(
        f"/restaurants/{restaurant.id}/menu/items/{item_id}",
        headers=headers,
        json={"name": "Updated bowl"},
    )
    item_delete = client.delete(
        f"/restaurants/{restaurant.id}/menu/items/{item_id}",
        headers=headers,
    )
    category_delete = client.delete(
        f"/restaurants/{restaurant.id}/menu/categories/{category_id}",
        headers=headers,
    )

    assert item_response.status_code == 201
    assert category_update.status_code == 200
    assert item_update.status_code == 200
    assert item_delete.status_code == 204
    assert category_delete.status_code == 204


def test_category_crud_deactivation_and_delete_conflict(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    owner_id = uuid4()
    add_profile(db_session, owner_id)
    restaurant = add_restaurant_member(db_session, owner_id)
    headers = bearer(token_factory(owner_id))
    base = f"/restaurants/{restaurant.id}/menu/categories"

    create_response = client.post(
        base,
        headers=headers,
        json={"name": "Breakfast"},
    )
    category_id = create_response.json()["id"]
    update_response = client.patch(
        f"{base}/{category_id}",
        headers=headers,
        json={"name": "Morning", "display_order": 2},
    )
    item_response = client.post(
        f"/restaurants/{restaurant.id}/menu/items",
        headers=headers,
        json={"name": "Toast", "price": "3.00", "category_id": category_id},
    )
    inactive_response = client.patch(
        f"{base}/{category_id}",
        headers=headers,
        json={"is_active": False},
    )
    listed_response = client.get(base, headers=headers)
    delete_referenced_response = client.delete(
        f"{base}/{category_id}",
        headers=headers,
    )
    reactivated_response = client.patch(
        f"{base}/{category_id}",
        headers=headers,
        json={"is_active": True},
    )

    assert create_response.status_code == 201
    assert update_response.status_code == 200
    assert update_response.json()["name"] == "Morning"
    assert item_response.status_code == 201
    assert inactive_response.status_code == 200
    assert any(not item["is_active"] for item in listed_response.json())
    assert delete_referenced_response.status_code == 409
    assert reactivated_response.status_code == 200, reactivated_response.text
    category_after_conflict = db_session.get(MenuCategory, UUID(category_id))
    menu_item_after_conflict = db_session.get(
        MenuItem,
        UUID(item_response.json()["id"]),
    )
    assert category_after_conflict is not None
    assert menu_item_after_conflict is not None
    assert menu_item_after_conflict.category_id == UUID(category_id)

    empty_category = client.post(
        base,
        headers=headers,
        json={"name": "Empty"},
    ).json()
    empty_delete_response = client.delete(
        f"{base}/{empty_category['id']}",
        headers=headers,
    )
    assert empty_delete_response.status_code == 204


def test_staff_can_list_categories_but_cannot_manage_them(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    staff_id = uuid4()
    add_profile(db_session, staff_id)
    restaurant = add_restaurant_member(
        db_session,
        staff_id,
        role=RestaurantMemberRole.STAFF.value,
    )
    category = MenuCategory(restaurant_id=restaurant.id, name="Meals")
    db_session.add(category)
    db_session.commit()
    headers = bearer(token_factory(staff_id))
    base = f"/restaurants/{restaurant.id}/menu/categories"

    listing = client.get(base, headers=headers)
    creating = client.post(base, headers=headers, json={"name": "No"})
    updating = client.patch(
        f"{base}/{category.id}",
        headers=headers,
        json={"name": "No"},
    )
    deleting = client.delete(f"{base}/{category.id}", headers=headers)

    assert listing.status_code == 200
    assert creating.status_code == 403
    assert updating.status_code == 403
    assert deleting.status_code == 403


def test_menu_item_crud_nullable_category_and_order_snapshot(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    owner_id = uuid4()
    add_profile(db_session, owner_id)
    restaurant = add_restaurant_member(db_session, owner_id)
    headers = bearer(token_factory(owner_id))
    base = f"/restaurants/{restaurant.id}/menu/items"

    create_response = client.post(
        base,
        headers=headers,
        json={"name": "Soup", "price": "12.35", "category_id": None},
    )
    assert create_response.status_code == 201
    item_id = create_response.json()["id"]
    assert create_response.json()["price"] == "12.35"
    assert create_response.json()["category_id"] is None

    category = MenuCategory(restaurant_id=restaurant.id, name="Lunch")
    db_session.add(category)
    db_session.commit()
    update_response = client.patch(
        f"{base}/{item_id}",
        headers=headers,
        json={"name": "Soup of the day", "category_id": str(category.id)},
    )
    assert update_response.status_code == 200

    order = Order(
        customer_id=owner_id,
        restaurant_id=restaurant.id,
        order_number=f"SNAP-{uuid4().hex[:12]}",
        subtotal=Decimal("12.35"),
        commission_amount=Decimal("0.62"),
        restaurant_amount=Decimal("11.73"),
        total_amount=Decimal("12.35"),
    )
    db_session.add(order)
    db_session.flush()
    db_session.add(
        OrderItem(
            order_id=order.id,
            menu_item_id=UUID(item_id),
            item_name="Soup of the day",
            unit_price=Decimal("12.35"),
            quantity=1,
            line_total=Decimal("12.35"),
        )
    )
    db_session.commit()

    delete_response = client.delete(f"{base}/{item_id}", headers=headers)
    historical_item = db_session.scalar(
        select(OrderItem).where(OrderItem.order_id == order.id)
    )

    assert delete_response.status_code == 204
    assert historical_item is not None
    assert historical_item.menu_item_id is None
    assert historical_item.item_name == "Soup of the day"
    assert historical_item.unit_price == Decimal("12.35")


def test_item_category_must_belong_to_the_requested_restaurant(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    owner_id = uuid4()
    other_owner_id = uuid4()
    add_profile(db_session, owner_id)
    add_profile(db_session, other_owner_id)
    restaurant = add_restaurant_member(db_session, owner_id)
    other_restaurant = add_restaurant_member(db_session, other_owner_id)
    category = MenuCategory(restaurant_id=other_restaurant.id, name="Private")
    db_session.add(category)
    db_session.commit()

    response = client.post(
        f"/restaurants/{restaurant.id}/menu/items",
        headers=bearer(token_factory(owner_id)),
        json={
            "name": "Invalid assignment",
            "price": "5.00",
            "category_id": str(category.id),
        },
    )

    assert response.status_code == 404
    assert db_session.scalar(select(MenuItem).where(MenuItem.restaurant_id == restaurant.id)) is None


def test_menu_item_validation_rejects_bad_names_prices_and_protected_fields(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    owner_id = uuid4()
    add_profile(db_session, owner_id)
    restaurant = add_restaurant_member(db_session, owner_id)
    headers = bearer(token_factory(owner_id))
    url = f"/restaurants/{restaurant.id}/menu/items"

    empty_name = client.post(url, headers=headers, json={"name": " ", "price": "1.00"})
    negative_price = client.post(
        url,
        headers=headers,
        json={"name": "Negative", "price": "-0.01"},
    )
    excess_precision = client.post(
        url,
        headers=headers,
        json={"name": "Fraction", "price": "1.001"},
    )
    attempted_owner = client.post(
        url,
        headers=headers,
        json={
            "name": "Mass assignment",
            "price": "1.00",
            "restaurant_id": str(uuid4()),
            "is_available": False,
        },
    )

    assert empty_name.status_code == 422
    assert negative_price.status_code == 422
    assert excess_precision.status_code == 422
    assert attempted_owner.status_code == 422


def test_staff_can_list_items_and_change_availability_only(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    staff_id = uuid4()
    add_profile(db_session, staff_id)
    restaurant = add_restaurant_member(
        db_session,
        staff_id,
        role=RestaurantMemberRole.STAFF.value,
    )
    item = MenuItem(
        restaurant_id=restaurant.id,
        name="Unavailable",
        price=Decimal("2.50"),
        is_available=False,
    )
    db_session.add(item)
    db_session.commit()
    headers = bearer(token_factory(staff_id))
    base = f"/restaurants/{restaurant.id}/menu/items"

    listing = client.get(base, headers=headers)
    availability = client.patch(
        f"{base}/{item.id}/availability",
        headers=headers,
        json={"is_available": True},
    )
    invalid_availability = client.patch(
        f"{base}/{item.id}/availability",
        headers=headers,
        json={"is_available": False, "price": "99.00"},
    )
    creating = client.post(
        base,
        headers=headers,
        json={"name": "No", "price": "1.00"},
    )
    editing = client.patch(
        f"{base}/{item.id}",
        headers=headers,
        json={"name": "No"},
    )
    deleting = client.delete(f"{base}/{item.id}", headers=headers)

    assert listing.status_code == 200
    assert listing.json()[0]["is_available"] is False
    assert availability.status_code == 200
    assert availability.json()["is_available"] is True
    assert invalid_availability.status_code == 422
    assert creating.status_code == 403
    assert editing.status_code == 403
    assert deleting.status_code == 403


def test_manager_cannot_assign_item_to_another_restaurants_category(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    manager_id = uuid4()
    other_owner_id = uuid4()
    add_profile(db_session, manager_id)
    add_profile(db_session, other_owner_id)
    restaurant = add_restaurant_member(
        db_session,
        manager_id,
        role=RestaurantMemberRole.MANAGER.value,
    )
    other_restaurant = add_restaurant_member(db_session, other_owner_id)
    item = MenuItem(
        restaurant_id=restaurant.id,
        name="Own item",
        price=Decimal("4.00"),
    )
    category = MenuCategory(restaurant_id=other_restaurant.id, name="Other")
    db_session.add_all([item, category])
    db_session.commit()

    response = client.patch(
        f"/restaurants/{restaurant.id}/menu/items/{item.id}",
        headers=bearer(token_factory(manager_id)),
        json={"category_id": str(category.id)},
    )

    assert response.status_code == 404
    assert item.category_id is None


def test_public_restaurant_listing_is_anonymous_approved_only_and_allowlisted(
    client: TestClient,
    db_session: Session,
) -> None:
    approved_later = Restaurant(
        name="zeta Cafe",
        slug="zeta-cafe",
        description="Zeta",
        address="South campus",
        phone="555-1111",
        logo_url="https://images.example/zeta.png",
        status=RestaurantStatus.APPROVED.value,
    )
    approved_first = Restaurant(
        name="Alpha Cafe",
        slug="alpha-cafe",
        description="Alpha",
        address="North campus",
        phone="555-2222",
        status=RestaurantStatus.APPROVED.value,
    )
    db_session.add_all(
        [
            approved_later,
            approved_first,
            Restaurant(
                name="Pending Cafe",
                slug="pending-cafe",
                status=RestaurantStatus.PENDING.value,
            ),
            Restaurant(
                name="Rejected Cafe",
                slug="rejected-cafe",
                status=RestaurantStatus.REJECTED.value,
            ),
            Restaurant(
                name="Suspended Cafe",
                slug="suspended-cafe",
                status=RestaurantStatus.SUSPENDED.value,
            ),
        ]
    )
    db_session.commit()

    response = client.get("/public/restaurants")

    assert response.status_code == 200
    results = response.json()
    assert [restaurant["slug"] for restaurant in results] == [
        "alpha-cafe",
        "zeta-cafe",
    ]
    assert set(results[0]) == {
        "name",
        "slug",
        "vendor_type",
        "description",
        "address",
        "logo_url",
        "is_closed",
        "opening_time",
        "closing_time",
        "closed_days",
        "timezone",
        "is_open_now",
        "next_open_at",
        "fssai_number",
        "fssai_public_label",
    }
    assert results[1]["logo_url"] == "https://images.example/zeta.png"
    assert "phone" not in results[0]
    assert "status" not in results[0]
    assert "id" not in results[0]


def test_public_restaurant_listing_returns_empty_array(
    client: TestClient,
) -> None:
    response = client.get("/public/restaurants")

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize(
    "restaurant_status",
    [
        RestaurantStatus.PENDING.value,
        RestaurantStatus.REJECTED.value,
        RestaurantStatus.SUSPENDED.value,
    ],
)
def test_public_detail_hides_non_approved_restaurants(
    client: TestClient,
    db_session: Session,
    restaurant_status: str,
) -> None:
    restaurant = Restaurant(
        name="Hidden Cafe",
        slug=f"hidden-{restaurant_status}",
        status=restaurant_status,
    )
    db_session.add(restaurant)
    db_session.commit()

    response = client.get(f"/public/restaurants/{restaurant.slug}")

    assert response.status_code == 404
    assert response.json()["detail"] == "Restaurant not found."


def test_public_detail_returns_visible_menu_without_private_fields(
    client: TestClient,
    db_session: Session,
) -> None:
    restaurant = Restaurant(
        name="Campus Cafe",
        slug="campus-cafe",
        description="Fresh food and drinks",
        address="University Campus",
        phone="555-3333",
        logo_url="https://images.example/cafe.png",
        status=RestaurantStatus.APPROVED.value,
    )
    other_restaurant = Restaurant(
        name="Other Cafe",
        slug="other-cafe",
        status=RestaurantStatus.APPROVED.value,
    )
    db_session.add_all([restaurant, other_restaurant])
    db_session.flush()
    beverages = MenuCategory(
        restaurant_id=restaurant.id,
        name="Beverages",
        display_order=1,
        is_active=True,
    )
    inactive_category = MenuCategory(
        restaurant_id=restaurant.id,
        name="Hidden",
        display_order=2,
        is_active=False,
    )
    other_category = MenuCategory(
        restaurant_id=other_restaurant.id,
        name="Other menu",
        is_active=True,
    )
    db_session.add_all([beverages, inactive_category, other_category])
    db_session.flush()
    db_session.add_all(
        [
            MenuItem(
                restaurant_id=restaurant.id,
                category_id=beverages.id,
                name="Cold Coffee",
                description="Chilled coffee",
                price=Decimal("80.00"),
                is_available=True,
            ),
            MenuItem(
                restaurant_id=restaurant.id,
                category_id=beverages.id,
                name="Hidden unavailable",
                price=Decimal("1.00"),
                is_available=False,
            ),
            MenuItem(
                restaurant_id=restaurant.id,
                category_id=inactive_category.id,
                name="Inactive category item",
                price=Decimal("2.00"),
                is_available=True,
            ),
            MenuItem(
                restaurant_id=restaurant.id,
                name="Uncategorized special",
                price=Decimal("9.50"),
                is_available=True,
            ),
            MenuItem(
                restaurant_id=restaurant.id,
                name="Unavailable uncategorized",
                price=Decimal("9.50"),
                is_available=False,
            ),
            MenuItem(
                restaurant_id=other_restaurant.id,
                category_id=other_category.id,
                name="Other restaurant item",
                price=Decimal("99.00"),
                is_available=True,
            ),
        ]
    )
    db_session.commit()

    response = client.get("/public/restaurants/campus-cafe")

    assert response.status_code == 200
    result = response.json()
    assert set(result) == {"restaurant", "categories", "uncategorized_items"}
    assert set(result["restaurant"]) == {
        "name",
        "slug",
        "vendor_type",
        "description",
        "address",
        "logo_url",
        "is_closed",
        "opening_time",
        "closing_time",
        "closed_days",
        "timezone",
        "is_open_now",
        "next_open_at",
        "fssai_number",
        "fssai_public_label",
    }
    assert result["restaurant"]["name"] == "Campus Cafe"
    assert result["categories"] == [
        {
            "name": "Beverages",
            "display_order": 1,
            "items": [
                {
                    "id": str(
                        db_session.scalar(
                            select(MenuItem.id).where(MenuItem.name == "Cold Coffee")
                        )
                    ),
                    "name": "Cold Coffee",
                    "description": "Chilled coffee",
                    "price": "80.00",
                    "image_url": None,
                    "is_available": True,
                }
            ],
        }
    ]
    assert result["uncategorized_items"][0]["name"] == "Uncategorized special"
    assert result["uncategorized_items"][0]["price"] == "9.50"
    all_names = [
        item["name"]
        for category in result["categories"]
        for item in category["items"]
    ] + [item["name"] for item in result["uncategorized_items"]]
    assert all_names == ["Cold Coffee", "Uncategorized special"]
    assert not any(
        key in result["restaurant"]
        for key in ("phone", "status", "id", "owner_id")
    )


def test_public_detail_supports_restaurants_without_categories(
    client: TestClient,
    db_session: Session,
) -> None:
    restaurant = Restaurant(
        name="Simple Cafe",
        slug="simple-cafe",
        status=RestaurantStatus.APPROVED.value,
    )
    db_session.add(restaurant)
    db_session.flush()
    db_session.add(
        MenuItem(
            restaurant_id=restaurant.id,
            name="Daily special",
            price=Decimal("7.00"),
            is_available=True,
        )
    )
    db_session.commit()

    response = client.get("/public/restaurants/simple-cafe")

    assert response.status_code == 200
    assert response.json()["categories"] == []
    assert [item["name"] for item in response.json()["uncategorized_items"]] == [
        "Daily special"
    ]


def test_public_detail_empty_menu_returns_empty_collections(
    client: TestClient,
    db_session: Session,
) -> None:
    restaurant = Restaurant(
        name="Empty Menu Cafe",
        slug="empty-menu-cafe",
        status=RestaurantStatus.APPROVED.value,
    )
    db_session.add(restaurant)
    db_session.commit()

    response = client.get("/public/restaurants/empty-menu-cafe")

    assert response.status_code == 200
    assert response.json()["categories"] == []
    assert response.json()["uncategorized_items"] == []


def test_public_detail_unknown_slug_returns_not_found(
    client: TestClient,
) -> None:
    response = client.get("/public/restaurants/not-a-real-place")

    assert response.status_code == 404


def test_public_routes_need_no_auth_but_management_routes_remain_protected(
    client: TestClient,
    db_session: Session,
) -> None:
    restaurant = Restaurant(
        name="Anonymous Cafe",
        slug="anonymous-cafe",
        status=RestaurantStatus.APPROVED.value,
    )
    db_session.add(restaurant)
    db_session.commit()

    listing = client.get("/public/restaurants")
    detail = client.get("/public/restaurants/anonymous-cafe")
    membership_list = client.get("/restaurants/mine")
    management_profile = client.get(f"/restaurants/{restaurant.id}")
    management_categories = client.get(
        f"/restaurants/{restaurant.id}/menu/categories"
    )

    assert listing.status_code == 200
    assert detail.status_code == 200
    assert membership_list.status_code == 401
    assert management_profile.status_code == 401
    assert management_categories.status_code == 401


def add_order_restaurant_and_item(
    db_session: Session,
    *,
    slug: str = "order-cafe",
    restaurant_status: str = RestaurantStatus.APPROVED.value,
    item_name: str = "Original bowl",
    price: Decimal = Decimal("10.00"),
    is_available: bool = True,
    category_active: bool | None = None,
) -> tuple[Restaurant, MenuItem]:
    restaurant = Restaurant(
        name="Order Cafe",
        slug=slug,
        status=restaurant_status,
    )
    db_session.add(restaurant)
    db_session.flush()
    category = None
    if category_active is not None:
        category = MenuCategory(
            restaurant_id=restaurant.id,
            name="Order category",
            is_active=category_active,
        )
        db_session.add(category)
        db_session.flush()
    item = MenuItem(
        restaurant_id=restaurant.id,
        category_id=category.id if category is not None else None,
        name=item_name,
        price=price,
        is_available=is_available,
    )
    db_session.add(item)
    db_session.commit()
    return restaurant, item


def post_order(
    client: TestClient,
    token: str,
    *,
    idempotency_key: str,
    restaurant_slug: str,
    items: list[tuple[UUID, int]],
    order_location_type: str = OrderLocationType.CAMPUS.value,
    customer_location: str = "Main Academic Block entrance",
    special_instructions: str | None = None,
):
    return client.post(
        "/orders",
        headers={
            **bearer(token),
            "Idempotency-Key": idempotency_key,
        },
        json={
            "restaurant_slug": restaurant_slug,
            "items": [
                {"menu_item_id": str(menu_item_id), "quantity": quantity}
                for menu_item_id, quantity in items
            ],
            "order_location_type": order_location_type,
            "customer_location": customer_location,
            "special_instructions": special_instructions,
        },
    )


def test_unauthenticated_order_creation_returns_401(client: TestClient) -> None:
    response = client.post(
        "/orders",
        headers={"Idempotency-Key": "guest-order"},
        json={
            "restaurant_slug": "order-cafe",
            "items": [{"menu_item_id": str(uuid4()), "quantity": 1}],
            "order_location_type": "campus",
            "customer_location": "Hostel 2",
        },
    )

    assert response.status_code == 401


def test_non_customer_cannot_create_orders(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    admin_id = uuid4()
    add_profile(db_session, admin_id, role="admin")

    response = post_order(
        client,
        token_factory(admin_id),
        idempotency_key="admin-order",
        restaurant_slug="order-cafe",
        items=[(uuid4(), 1)],
    )

    assert response.status_code == 403


@pytest.mark.parametrize(
    "restaurant_status",
    [
        RestaurantStatus.PENDING.value,
        RestaurantStatus.REJECTED.value,
        RestaurantStatus.SUSPENDED.value,
    ],
)
def test_order_creation_rejects_unapproved_restaurant(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    restaurant_status: str,
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    _, menu_item = add_order_restaurant_and_item(
        db_session,
        restaurant_status=restaurant_status,
    )

    response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="pending-restaurant",
        restaurant_slug="order-cafe",
        items=[(menu_item.id, 1)],
    )

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("is_available", "category_active", "slug", "expected_status"),
    [
        (False, None, "unavailable-cafe", 409),
        (True, False, "inactive-category-cafe", 409),
    ],
)
def test_order_creation_rejects_unavailable_menu_items(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    is_available: bool,
    category_active: bool | None,
    slug: str,
    expected_status: int,
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    _, menu_item = add_order_restaurant_and_item(
        db_session,
        slug=slug,
        is_available=is_available,
        category_active=category_active,
    )

    response = post_order(
        client,
        token_factory(user_id),
        idempotency_key=f"unavailable-{slug}",
        restaurant_slug=slug,
        items=[(menu_item.id, 1)],
    )

    assert response.status_code == expected_status


def test_order_creation_rejects_item_from_another_restaurant(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    add_order_restaurant_and_item(db_session)
    _, other_item = add_order_restaurant_and_item(
        db_session,
        slug="other-order-cafe",
    )

    response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="cross-restaurant-item",
        restaurant_slug="order-cafe",
        items=[(other_item.id, 1)],
    )

    assert response.status_code == 409
    assert response.json()["detail"] == (
        "One or more items are unavailable for this restaurant. Review your cart."
    )


def test_order_creation_rejects_invalid_quantities_and_duplicate_items(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    _, menu_item = add_order_restaurant_and_item(db_session)
    token = token_factory(user_id)

    invalid_quantity = post_order(
        client,
        token,
        idempotency_key="invalid-quantity",
        restaurant_slug="order-cafe",
        items=[(menu_item.id, 0)],
    )
    excessive_quantity = post_order(
        client,
        token,
        idempotency_key="excessive-quantity",
        restaurant_slug="order-cafe",
        items=[(menu_item.id, 100)],
    )
    duplicate_item = post_order(
        client,
        token,
        idempotency_key="duplicate-item",
        restaurant_slug="order-cafe",
        items=[(menu_item.id, 1), (menu_item.id, 2)],
    )

    assert invalid_quantity.status_code == 422
    assert excessive_quantity.status_code == 422
    assert duplicate_item.status_code == 422


def test_order_rounds_fixed_five_percent_commission_half_up_and_preserves_snapshots(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        price=Decimal("0.50"),
    )

    response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="rounded-order",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )

    assert response.status_code == 201
    order_data = response.json()
    assert order_data["subtotal"] == "0.50"
    assert order_data["commission_bps"] == 500
    assert order_data["commission_amount"] == "0.03"
    assert order_data["restaurant_amount"] == "0.47"
    assert order_data["total_amount"] == "0.50"
    assert order_data["order_status"] == OrderStatus.PENDING_ACCEPTANCE.value
    assert order_data["payment_status"] == PaymentStatus.PENDING.value
    assert order_data["restaurant"] == {
        "name": "Order Cafe",
        "slug": restaurant.slug,
        "vendor_type": "restaurant",
        "logo_url": None,
    }
    assert order_data["items"] == [
        {
            "menu_item_id": str(menu_item.id),
            "item_name": "Original bowl",
            "image_url": None,
            "unit_price": "0.50",
            "quantity": 1,
            "line_total": "0.50",
        }
    ]

    order = db_session.get(Order, UUID(order_data["id"]))
    assert order is not None
    history = db_session.scalar(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)
    )
    assert history is not None
    assert history.old_status is None
    assert history.new_status == OrderStatus.PENDING_ACCEPTANCE.value
    assert history.changed_by == user_id

    menu_item.name = "Changed name"
    menu_item.price = Decimal("9.99")
    db_session.commit()
    db_session.delete(menu_item)
    db_session.commit()

    detail = client.get(
        f"/orders/{order.id}",
        headers=bearer(token_factory(user_id)),
    )
    assert detail.status_code == 200
    assert detail.json()["items"][0]["menu_item_id"] is None
    assert detail.json()["items"][0]["item_name"] == "Original bowl"
    assert detail.json()["items"][0]["unit_price"] == "0.50"


def test_order_write_failure_rolls_back_order_items_and_history(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(db_session)

    def invalid_order_item(**values) -> OrderItem:
        values["line_total"] += Decimal("0.01")
        return OrderItem(**values)

    monkeypatch.setattr(orders_api, "OrderItem", invalid_order_item)
    response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="atomic-order-failure",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )

    assert response.status_code == 409
    assert db_session.scalars(select(Order)).all() == []
    assert db_session.scalars(select(OrderItem)).all() == []
    assert db_session.scalars(select(OrderStatusHistory)).all() == []


def test_order_uses_fixed_five_percent_commission_without_environment_override(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COMMISSION_RATE", "0.10")
    assert not hasattr(Settings(_env_file=None), "commission_rate")
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug="fixed-commission-cafe",
        price=Decimal("10.00"),
    )

    response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="fixed-commission",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )

    assert response.status_code == 201
    assert response.json()["commission_bps"] == 500
    assert response.json()["commission_amount"] == "0.50"
    assert response.json()["restaurant_amount"] == "9.50"
    assert response.json()["total_amount"] == "10.00"


def test_client_cannot_supply_order_prices_or_statuses(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(db_session)

    response = client.post(
        "/orders",
        headers={
            **bearer(token_factory(user_id)),
            "Idempotency-Key": "client-pricing",
        },
        json={
            "restaurant_slug": restaurant.slug,
            "items": [{"menu_item_id": str(menu_item.id), "quantity": 1}],
            "order_location_type": "campus",
            "customer_location": "Hostel 1",
            "subtotal": "0.01",
            "commission_amount": "0.00",
            "total_amount": "0.01",
            "order_status": "accepted",
            "payment_status": "success",
            "customer_id": str(user_id),
        },
    )

    assert response.status_code == 422


def test_order_idempotency_replays_same_effective_request(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant = Restaurant(name="Replay Cafe", slug="replay-cafe", status="approved")
    db_session.add(restaurant)
    db_session.flush()
    first_item = MenuItem(
        restaurant_id=restaurant.id,
        name="First item",
        price=Decimal("2.00"),
    )
    second_item = MenuItem(
        restaurant_id=restaurant.id,
        name="Second item",
        price=Decimal("3.00"),
    )
    db_session.add_all([first_item, second_item])
    db_session.commit()
    token = token_factory(user_id)

    first = post_order(
        client,
        token,
        idempotency_key="same-order-request",
        restaurant_slug=restaurant.slug,
        items=[(first_item.id, 1), (second_item.id, 2)],
    )
    replay = post_order(
        client,
        token,
        idempotency_key="same-order-request",
        restaurant_slug=restaurant.slug,
        items=[(second_item.id, 2), (first_item.id, 1)],
        special_instructions=" ",
    )

    assert first.status_code == 201
    assert replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"]
    assert len(db_session.scalars(select(Order)).all()) == 1


def test_order_idempotency_conflicts_on_different_payload(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(db_session)
    token = token_factory(user_id)

    first = post_order(
        client,
        token,
        idempotency_key="reused-order-key",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    conflicting = post_order(
        client,
        token,
        idempotency_key="reused-order-key",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 2)],
    )

    assert first.status_code == 201
    assert conflicting.status_code == 409
    assert conflicting.json()["detail"] == (
        "Idempotency-Key was already used with a different order request."
    )
    assert len(db_session.scalars(select(Order)).all()) == 1


def test_order_idempotency_is_scoped_to_customer(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    first_user_id = uuid4()
    second_user_id = uuid4()
    add_profile(db_session, first_user_id)
    add_profile(db_session, second_user_id)
    restaurant, menu_item = add_order_restaurant_and_item(db_session)

    first = post_order(
        client,
        token_factory(first_user_id),
        idempotency_key="customer-scoped-key",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    second = post_order(
        client,
        token_factory(second_user_id),
        idempotency_key="customer-scoped-key",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["id"] != second.json()["id"]


def test_order_history_and_details_are_customer_scoped(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    first_user_id = uuid4()
    second_user_id = uuid4()
    add_profile(db_session, first_user_id)
    add_profile(db_session, second_user_id)
    restaurant, menu_item = add_order_restaurant_and_item(db_session)
    first_order = post_order(
        client,
        token_factory(first_user_id),
        idempotency_key="history-first",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    second_order = post_order(
        client,
        token_factory(second_user_id),
        idempotency_key="history-second",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )

    own_history = client.get(
        "/orders/mine",
        headers=bearer(token_factory(first_user_id)),
    )
    anonymous_history = client.get("/orders/mine")
    other_order = client.get(
        f"/orders/{second_order.json()['id']}",
        headers=bearer(token_factory(first_user_id)),
    )
    own_order = client.get(
        f"/orders/{first_order.json()['id']}",
        headers=bearer(token_factory(first_user_id)),
    )

    assert own_history.status_code == 200
    assert anonymous_history.status_code == 401
    assert [order["id"] for order in own_history.json()] == [
        first_order.json()["id"]
    ]
    assert other_order.status_code == 404
    assert own_order.status_code == 200
    assert "pickup_verification" not in own_order.json()
    assert "idempotency_payload_hash" not in own_order.json()


@pytest.mark.parametrize(
    ("location_type", "raw_location", "expected_location"),
    [
        ("campus", "  Hostel 4 Main Gate  ", "Main Gate"),
        ("campus", "Library Courtyard", "Main Gate"),
        ("outside", "  College Road near East Gate  ", "College Road near East Gate"),
    ],
)
def test_order_creation_persists_and_returns_pickup_location_without_phone_exposure(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    location_type: str,
    raw_location: str,
    expected_location: str,
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    profile = db_session.get(Profile, user_id)
    assert profile is not None
    profile.phone = "+919876543210"
    profile.verified_phone = "+919876543210"
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug=f"pickup-{location_type}-{uuid4().hex[:6]}",
    )

    response = post_order(
        client,
        token_factory(user_id),
        idempotency_key=f"location-{location_type}",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
        order_location_type=location_type,
        customer_location=raw_location,
    )

    assert response.status_code == 201
    payload = response.json()
    assert payload["order_location_type"] == location_type
    assert payload["customer_location"] == expected_location
    assert "+919876543210" not in response.text
    assert "verified_phone" not in payload
    assert "phone" not in payload

    stored = db_session.get(Order, UUID(payload["id"]))
    assert stored is not None
    assert stored.order_location_type == location_type
    assert stored.customer_location == expected_location

    detail = client.get(
        f"/orders/{stored.id}",
        headers=bearer(token_factory(user_id)),
    )
    assert detail.status_code == 200
    assert detail.json()["order_location_type"] == location_type
    assert detail.json()["customer_location"] == expected_location
    assert "+919876543210" not in detail.text


@pytest.mark.parametrize(
    "overrides",
    [
        {},
        {"order_location_type": "campus"},
        {"customer_location": "Hostel 3"},
        {"order_location_type": "campus", "customer_location": ""},
        {"order_location_type": "campus", "customer_location": "   \t\n  "},
        {"order_location_type": "delivery", "customer_location": "Main Gate"},
        {"order_location_type": "outside", "customer_location": "x" * 501},
    ],
)
def test_order_creation_rejects_missing_blank_invalid_or_overlong_location(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    overrides: dict[str, str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug=f"invalid-loc-{uuid4().hex[:8]}",
    )

    body: dict[str, object] = {
        "restaurant_slug": restaurant.slug,
        "items": [{"menu_item_id": str(menu_item.id), "quantity": 1}],
        **overrides,
    }
    response = client.post(
        "/orders",
        headers={
            **bearer(token_factory(user_id)),
            "Idempotency-Key": f"invalid-loc-{uuid4().hex[:8]}",
        },
        json=body,
    )

    assert response.status_code == 422


@pytest.mark.parametrize(
    ("second_type", "second_location"),
    [
        ("outside", "Main Gate"),
        ("outside", "Hostel 4 Gate"),
    ],
)
def test_order_idempotency_conflicts_when_location_type_or_location_changes(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    second_type: str,
    second_location: str,
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug=f"loc-idemp-{uuid4().hex[:8]}",
    )
    token = token_factory(user_id)

    first = post_order(
        client,
        token,
        idempotency_key="same-location-key",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
        order_location_type="campus",
        customer_location="Main Gate",
    )
    replay = post_order(
        client,
        token,
        idempotency_key="same-location-key",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
        order_location_type="campus",
        customer_location="  Hostel 4 Gate  ",
    )
    conflict = post_order(
        client,
        token,
        idempotency_key="same-location-key",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
        order_location_type=second_type,
        customer_location=second_location,
    )

    assert first.status_code == 201
    assert replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"]
    assert replay.json()["customer_location"] == "Main Gate"
    assert conflict.status_code == 409
    assert len(db_session.scalars(select(Order)).all()) == 1


def test_historical_campus_orders_retain_saved_pickup_location(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, _ = add_order_restaurant_and_item(
        db_session,
        slug=f"legacy-campus-loc-{uuid4().hex[:6]}",
    )
    historical_order = Order(
        customer_id=user_id,
        restaurant_id=restaurant.id,
        order_number="BL-HIST-CAMPUS",
        subtotal=Decimal("50.00"),
        commission_amount=Decimal("2.50"),
        restaurant_amount=Decimal("47.50"),
        total_amount=Decimal("50.00"),
        order_location_type="campus",
        customer_location="Library Courtyard",
    )
    db_session.add(historical_order)
    db_session.commit()

    mine = client.get("/orders/mine", headers=bearer(token_factory(user_id)))
    detail = client.get(
        f"/orders/{historical_order.id}",
        headers=bearer(token_factory(user_id)),
    )

    assert mine.status_code == 200
    assert mine.json()[0]["order_location_type"] == "campus"
    assert mine.json()[0]["customer_location"] == "Library Courtyard"
    assert detail.status_code == 200
    assert detail.json()["order_location_type"] == "campus"
    assert detail.json()["customer_location"] == "Library Courtyard"


def test_historical_orders_with_null_location_remain_readable(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, _ = add_order_restaurant_and_item(
        db_session,
        slug="legacy-null-location-cafe",
    )
    legacy_order = Order(
        customer_id=user_id,
        restaurant_id=restaurant.id,
        order_number="BL-LEGACY-NULL-LOC",
        subtotal=Decimal("20.00"),
        commission_amount=Decimal("1.00"),
        restaurant_amount=Decimal("19.00"),
        total_amount=Decimal("20.00"),
        order_location_type=None,
        customer_location=None,
    )
    db_session.add(legacy_order)
    db_session.commit()

    mine = client.get("/orders/mine", headers=bearer(token_factory(user_id)))
    detail = client.get(
        f"/orders/{legacy_order.id}",
        headers=bearer(token_factory(user_id)),
    )

    assert mine.status_code == 200
    assert len(mine.json()) == 1
    assert mine.json()[0]["order_location_type"] is None
    assert mine.json()[0]["customer_location"] is None
    assert detail.status_code == 200
    assert detail.json()["order_location_type"] is None
    assert detail.json()["customer_location"] is None


def configure_razorpay_mock(
    client: TestClient,
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[list[httpx.Request], Settings]:
    requests: list[httpx.Request] = []
    settings = Settings(
        _env_file=None,
        razorpay_key_id="rzp_test_fake_key",
        razorpay_key_secret="fake_test_secret",
    )

    def handle_request(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    def override_razorpay_client() -> Iterator[RazorpayClient]:
        razorpay = RazorpayClient(
            settings.razorpay_key_id or "",
            settings.razorpay_key_secret or "",
            transport=httpx.MockTransport(handle_request),
        )
        try:
            yield razorpay
        finally:
            razorpay.close()

    client.app.dependency_overrides[payments_api.get_settings] = lambda: settings
    client.app.dependency_overrides[
        payments_api.get_razorpay_client
    ] = override_razorpay_client
    return requests, settings


def start_payment(
    client: TestClient,
    token: str,
    order_id: str,
    idempotency_key: str,
):
    return client.post(
        f"/orders/{order_id}/payments",
        headers={
            **bearer(token),
            "Idempotency-Key": idempotency_key,
        },
    )


def create_payment_attempt(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    *,
    slug_prefix: str,
) -> tuple[str, str, str]:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug=f"{slug_prefix}-{uuid4().hex}",
        price=Decimal("10.00"),
    )
    token = token_factory(user_id)
    order_response = post_order(
        client,
        token,
        idempotency_key=f"{slug_prefix}-order-{uuid4().hex}",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    order_id = order_response.json()["id"]
    attempt = start_payment(
        client,
        token,
        order_id,
        f"{slug_prefix}-attempt-{uuid4().hex}",
    )
    assert attempt.status_code == 201
    return token, order_id, attempt.json()["id"]


def verify_payment(
    client: TestClient,
    token: str,
    order_id: str,
    payment_id: str,
    *,
    provider_order_id: str,
    provider_payment_id: str,
    signature: str | None = None,
):
    data: dict[str, str] = {
        "razorpay_order_id": provider_order_id,
        "razorpay_payment_id": provider_payment_id,
    }
    if signature is not None:
        data["razorpay_signature"] = signature
    return client.post(
        f"/orders/{order_id}/payments/{payment_id}/verify",
        headers=bearer(token),
        json=data,
    )


def provider_order_response(request: httpx.Request) -> httpx.Response:
    request_data = json.loads(request.content)
    return httpx.Response(
        200,
        json={
            "id": "order_test_provider_1",
            "amount": request_data["amount"],
            "currency": "INR",
            "receipt": request_data["receipt"],
        },
    )


def checkout_signature(
    secret: str,
    provider_order_id: str,
    provider_payment_id: str,
) -> str:
    message = f"{provider_order_id}|{provider_payment_id}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def configure_webhook_secret(
    client: TestClient,
    secret: str | None = "test_webhook_secret",
) -> Settings:
    settings = Settings(
        _env_file=None,
        razorpay_webhook_secret=secret,
    )
    client.app.dependency_overrides[webhooks_api.get_settings] = lambda: settings
    return settings


def create_webhook_order_and_payment(
    db_session: Session,
    *,
    payment_status: str = PaymentStatus.PENDING.value,
    provider_payment_id: str | None = None,
    total_amount: Decimal = Decimal("10.00"),
) -> tuple[Order, Payment]:
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, _ = add_order_restaurant_and_item(
        db_session,
        slug=f"webhook-cafe-{uuid4().hex}",
    )
    commission_amount = (total_amount * Decimal("0.05")).quantize(Decimal("0.01"))
    restaurant_amount = total_amount - commission_amount
    order = Order(
        customer_id=user_id,
        restaurant_id=restaurant.id,
        order_number=f"BL-WEBHOOK-{uuid4().hex}",
        subtotal=total_amount,
        commission_amount=commission_amount,
        restaurant_amount=restaurant_amount,
        total_amount=total_amount,
        order_status=OrderStatus.PENDING_ACCEPTANCE.value,
        payment_status=PaymentStatus.PENDING.value,
    )
    db_session.add(order)
    db_session.flush()
    payment = Payment(
        order_id=order.id,
        provider_order_id=f"order_test_webhook_{uuid4().hex}",
        provider_payment_id=provider_payment_id,
        provider_receipt=f"bl-{uuid4().hex}",
        amount=total_amount,
        currency="INR",
        status=payment_status,
        idempotency_key=f"webhook-attempt-{uuid4().hex}",
    )
    db_session.add(payment)
    db_session.commit()
    db_session.refresh(order)
    db_session.refresh(payment)
    return order, payment


def mark_webhook_payment_success(
    db_session: Session,
    order: Order,
    payment: Payment,
    provider_payment_id: str,
) -> None:
    payment.status = PaymentStatus.SUCCESS.value
    payment.provider_payment_id = provider_payment_id
    payment.provider_amount = order.total_amount
    payment.provider_currency = "INR"
    order.payment_status = PaymentStatus.SUCCESS.value
    db_session.add(
        CommissionLedger(
            order_id=order.id,
            restaurant_id=order.restaurant_id,
            payment_id=payment.id,
            entry_type="commission",
            amount=order.commission_amount,
            description="Fixed 5% commission after verified captured payment",
        )
    )
    db_session.commit()
    db_session.refresh(order)
    db_session.refresh(payment)


def create_file_backed_webhook_app(
    database_path: Path,
    *,
    fail_commit: bool = False,
) -> tuple[FastAPI, Engine, sessionmaker[Session]]:
    engine = create_engine(
        f"sqlite:///{database_path}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    translated_engine = engine.execution_options(schema_translate_map={"auth": None})
    Base.metadata.create_all(translated_engine)
    session_factory = sessionmaker(
        bind=translated_engine,
        autoflush=False,
        expire_on_commit=False,
    )
    app = create_test_app()
    settings = Settings(
        _env_file=None,
        razorpay_webhook_secret="test_webhook_secret",
    )
    app.dependency_overrides[webhooks_api.get_settings] = lambda: settings

    def override_get_db() -> Iterator[Session]:
        with session_factory() as db:
            if fail_commit:

                def fail_before_commit(_session: Session) -> None:
                    raise SQLAlchemyError("simulated database failure")

                event.listen(db, "before_commit", fail_before_commit, once=True)
            yield db

    app.dependency_overrides[get_db] = override_get_db
    return app, engine, session_factory


def webhook_body(
    event_type: str,
    *,
    payment_id: str = "pay_test_webhook",
    order_id: str = "order_test_webhook",
    amount: int = 1000,
    currency: str | None = "INR",
    payment_status: str | None = None,
) -> bytes:
    if payment_status is None:
        payment_status = {
            "payment.authorized": "authorized",
            "payment.captured": "captured",
            "payment.failed": "failed",
        }.get(event_type, "unknown")
    entity: dict[str, object] = {
        "id": payment_id,
        "order_id": order_id,
        "amount": amount,
        "status": payment_status,
    }
    if currency is not None:
        entity["currency"] = currency
    return json.dumps(
        {
            "entity": "event",
            "event": event_type,
            "contains": ["payment"],
            "payload": {"payment": {"entity": entity}},
        },
        separators=(",", ":"),
    ).encode("utf-8")


def post_signed_webhook(
    client: TestClient,
    body: bytes,
    *,
    event_id: str,
    secret: str = "test_webhook_secret",
    signature: str | None = None,
):
    if signature is None:
        signature = hmac.new(
            secret.encode("utf-8"),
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


def test_payment_attempt_uses_server_amount_and_replays_idempotently(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    def provider_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert request.url.path == "/v1/orders"
        assert request.headers["Authorization"] == (
            "Basic "
            + base64.b64encode(b"rzp_test_fake_key:fake_test_secret").decode()
        )
        return provider_order_response(request)

    requests, settings = configure_razorpay_mock(client, provider_handler)
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug="payment-amount-cafe",
        price=Decimal("10.01"),
    )
    order_response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="payment-order-amount",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 2)],
    )
    order_id = order_response.json()["id"]

    first = start_payment(
        client,
        token_factory(user_id),
        order_id,
        "payment-attempt-amount",
    )
    replay = start_payment(
        client,
        token_factory(user_id),
        order_id,
        "payment-attempt-amount",
    )

    assert first.status_code == 201
    assert first.json()["checkout"] == {
        "key": "rzp_test_fake_key",
        "order_id": "order_test_provider_1",
        "amount": 2002,
        "currency": "INR",
    }
    assert first.json()["amount"] == "20.02"
    assert first.json()["attempt_status"] == PaymentStatus.PENDING.value
    assert "fake_test_secret" not in first.text
    assert replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"]
    assert len(requests) == 1
    assert json.loads(requests[0].content) == {
        "amount": 2002,
        "currency": "INR",
        "receipt": db_session.scalar(select(Payment)).provider_receipt,
    }
    payments = db_session.scalars(select(Payment)).all()
    assert len(payments) == 1
    assert payments[0].amount == Decimal("20.02")


def test_payment_creation_requires_customer_ownership(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _ = configure_razorpay_mock(client, provider_order_response)
    owner_id = uuid4()
    other_id = uuid4()
    admin_id = uuid4()
    add_profile(db_session, owner_id)
    add_profile(db_session, other_id)
    add_profile(db_session, admin_id, role="admin")
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug="payment-owner-cafe",
    )
    order = post_order(
        client,
        token_factory(owner_id),
        idempotency_key="payment-owner-order",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    order_id = order.json()["id"]

    unauthenticated = client.post(
        f"/orders/{order_id}/payments",
        headers={"Idempotency-Key": "guest-payment"},
    )
    other_customer = start_payment(
        client,
        token_factory(other_id),
        order_id,
        "other-customer-payment",
    )
    admin = start_payment(
        client,
        token_factory(admin_id),
        order_id,
        "admin-payment",
    )

    assert unauthenticated.status_code == 401
    assert other_customer.status_code == 404
    assert admin.status_code == 403
    assert requests == []
    assert db_session.scalars(select(Payment)).all() == []


def test_payment_idempotency_key_cannot_be_reused_for_another_order(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _ = configure_razorpay_mock(client, provider_order_response)
    first_user_id = uuid4()
    second_user_id = uuid4()
    add_profile(db_session, first_user_id)
    add_profile(db_session, second_user_id)
    first_restaurant, first_item = add_order_restaurant_and_item(
        db_session,
        slug="payment-first-idempotency-cafe",
    )
    second_restaurant, second_item = add_order_restaurant_and_item(
        db_session,
        slug="payment-second-idempotency-cafe",
    )
    first_order = post_order(
        client,
        token_factory(first_user_id),
        idempotency_key="payment-first-order-key",
        restaurant_slug=first_restaurant.slug,
        items=[(first_item.id, 1)],
    )
    second_order = post_order(
        client,
        token_factory(second_user_id),
        idempotency_key="payment-second-order-key",
        restaurant_slug=second_restaurant.slug,
        items=[(second_item.id, 1)],
    )

    first_attempt = start_payment(
        client,
        token_factory(first_user_id),
        first_order.json()["id"],
        "payment-global-idempotency-key",
    )
    cross_customer_read = client.get(
        f"/orders/{first_order.json()['id']}/payments/{first_attempt.json()['id']}",
        headers=bearer(token_factory(second_user_id)),
    )
    conflicting_attempt = start_payment(
        client,
        token_factory(second_user_id),
        second_order.json()["id"],
        "payment-global-idempotency-key",
    )

    assert first_attempt.status_code == 201
    assert cross_customer_read.status_code == 404
    assert conflicting_attempt.status_code == 409
    assert len(requests) == 1
    assert len(db_session.scalars(select(Payment)).all()) == 1


def test_provider_rejection_allows_a_new_payment_attempt(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    provider_requests = 0

    def provider_handler(request: httpx.Request) -> httpx.Response:
        nonlocal provider_requests
        provider_requests += 1
        if provider_requests == 1:
            return httpx.Response(400, json={"error": {"description": "private"}})
        return provider_order_response(request)

    configure_razorpay_mock(client, provider_handler)
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug="payment-retry-cafe",
    )
    order_response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="payment-retry-order",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    order_id = order_response.json()["id"]

    rejected = start_payment(
        client,
        token_factory(user_id),
        order_id,
        "payment-retry-first",
    )
    rejected_replay = start_payment(
        client,
        token_factory(user_id),
        order_id,
        "payment-retry-first",
    )
    retried = start_payment(
        client,
        token_factory(user_id),
        order_id,
        "payment-retry-second",
    )

    assert rejected.status_code == 201
    assert rejected.json()["attempt_status"] == PaymentStatus.FAILED.value
    assert rejected_replay.status_code == 200
    assert rejected_replay.json()["id"] == rejected.json()["id"]
    assert rejected_replay.json()["attempt_status"] == PaymentStatus.FAILED.value
    assert "private" not in rejected.text
    assert retried.status_code == 201
    assert retried.json()["attempt_status"] == PaymentStatus.PENDING.value
    assert retried.json()["checkout"]["order_id"] == "order_test_provider_1"
    assert provider_requests == 2
    assert len(db_session.scalars(select(Payment)).all()) == 2


def test_ambiguous_provider_timeout_is_not_retried_or_duplicated(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _ = configure_razorpay_mock(
        client,
        lambda _request: (_ for _ in ()).throw(httpx.ReadTimeout("timeout")),
    )
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug="payment-timeout-cafe",
    )
    order_response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="payment-timeout-order",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    order_id = order_response.json()["id"]
    token = token_factory(user_id)

    first = start_payment(
        client,
        token,
        order_id,
        "payment-timeout-key",
    )
    replay = start_payment(
        client,
        token,
        order_id,
        "payment-timeout-key",
    )
    second_key = start_payment(
        client,
        token,
        order_id,
        "payment-timeout-new-key",
    )

    assert first.status_code == 202
    assert first.json()["attempt_status"] == PaymentStatus.PENDING.value
    assert first.json()["requires_reconciliation"] is True
    assert replay.status_code == 200
    assert replay.json()["id"] == first.json()["id"]
    assert second_key.status_code == 409
    assert len(requests) == 1
    assert len(db_session.scalars(select(Payment)).all()) == 1


def test_captured_payment_verification_posts_commission_once(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return provider_order_response(request)
        if request.url.path.endswith("pay_test_late_failed"):
            return httpx.Response(
                200,
                json={
                    "id": "pay_test_late_failed",
                    "order_id": "order_test_provider_1",
                    "amount": 50,
                    "currency": "INR",
                    "status": "failed",
                },
            )
        assert request.url.path == "/v1/payments/pay_test_captured"
        return httpx.Response(
            200,
            json={
                "id": "pay_test_captured",
                "order_id": "order_test_provider_1",
                "amount": 50,
                "currency": "INR",
                "status": "captured",
            },
        )

    requests, settings = configure_razorpay_mock(client, provider_handler)
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug="payment-captured-cafe",
        price=Decimal("0.50"),
    )
    order_response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="payment-captured-order",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    order_id = order_response.json()["id"]
    token = token_factory(user_id)
    attempt = start_payment(
        client,
        token,
        order_id,
        "payment-captured-attempt",
    )
    payment_id = attempt.json()["id"]
    signature = checkout_signature(
        settings.razorpay_key_secret or "",
        "order_test_provider_1",
        "pay_test_captured",
    )

    verified = verify_payment(
        client,
        token,
        order_id,
        payment_id,
        provider_order_id="order_test_provider_1",
        provider_payment_id="pay_test_captured",
        signature=signature,
    )
    replay = verify_payment(
        client,
        token,
        order_id,
        payment_id,
        provider_order_id="order_test_provider_1",
        provider_payment_id="pay_test_captured",
        signature=signature,
    )
    stale_failure = verify_payment(
        client,
        token,
        order_id,
        payment_id,
        provider_order_id="order_test_provider_1",
        provider_payment_id="pay_test_late_failed",
    )
    second_payment = start_payment(
        client,
        token,
        order_id,
        "payment-after-success",
    )
    successful_attempt_replay = start_payment(
        client,
        token,
        order_id,
        "payment-captured-attempt",
    )

    order = db_session.get(Order, UUID(order_id))
    payment = db_session.get(Payment, UUID(payment_id))
    entries = db_session.scalars(select(CommissionLedger)).all()
    assert verified.status_code == 200
    assert verified.json()["attempt_status"] == PaymentStatus.SUCCESS.value
    assert verified.json()["order_payment_status"] == PaymentStatus.SUCCESS.value
    assert verified.json()["order_status"] == OrderStatus.PENDING_ACCEPTANCE.value
    assert replay.status_code == 200
    assert stale_failure.status_code == 409
    assert second_payment.status_code == 409
    assert successful_attempt_replay.status_code == 200
    assert successful_attempt_replay.json()["attempt_status"] == PaymentStatus.SUCCESS.value
    assert len([request for request in requests if request.method == "GET"]) == 2
    assert order is not None and order.total_amount == Decimal("0.50")
    assert payment is not None and payment.status == PaymentStatus.SUCCESS.value
    assert len(entries) == 1
    assert entries[0].amount == Decimal("0.03")
    assert entries[0].payment_id == payment.id


def test_invalid_signature_capture_is_reconciled_idempotently(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return provider_order_response(request)
        return httpx.Response(
            200,
            json={
                "id": "pay_test_unsigned",
                "order_id": "order_test_provider_1",
                "amount": 1000,
                "currency": "INR",
                "status": "captured",
            },
        )

    requests, _ = configure_razorpay_mock(client, provider_handler)
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug="payment-unsigned-cafe",
        price=Decimal("10.00"),
    )
    order_response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="payment-unsigned-order",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    order_id = order_response.json()["id"]
    token = token_factory(user_id)
    attempt = start_payment(
        client,
        token,
        order_id,
        "payment-unsigned-attempt",
    )

    result = verify_payment(
        client,
        token,
        order_id,
        attempt.json()["id"],
        provider_order_id="order_test_provider_1",
        provider_payment_id="pay_test_unsigned",
        signature="not-a-valid-checkout-signature",
    )
    replay = verify_payment(
        client,
        token,
        order_id,
        attempt.json()["id"],
        provider_order_id="order_test_provider_1",
        provider_payment_id="pay_test_unsigned",
        signature="not-a-valid-checkout-signature",
    )

    order = db_session.get(Order, UUID(order_id))
    payment = db_session.get(Payment, UUID(attempt.json()["id"]))
    assert result.status_code == 400
    assert result.json() == {"detail": "Payment verification failed."}
    assert replay.status_code == 400
    assert replay.json() == {"detail": "Payment verification failed."}
    assert len([request for request in requests if request.method == "GET"]) == 1
    assert order is not None
    assert order.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value
    assert payment is not None
    assert payment.status == PaymentStatus.LATE_CAPTURED.value
    assert payment.provider_payment_id == "pay_test_unsigned"
    assert payment.provider_amount == Decimal("10.00")
    assert payment.provider_currency == "INR"
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_mismatched_provider_order_id_does_not_query_or_change_payment(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _ = configure_razorpay_mock(client, provider_order_response)
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug="payment-bad-signature-cafe",
    )
    order_response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="payment-bad-signature-order",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    order_id = order_response.json()["id"]
    token = token_factory(user_id)
    attempt = start_payment(
        client,
        token,
        order_id,
        "payment-bad-signature-attempt",
    )

    result = verify_payment(
        client,
        token,
        order_id,
        attempt.json()["id"],
        provider_order_id="order_not_for_this_attempt",
        provider_payment_id="pay_test_order_mismatch",
        signature="0" * 64,
    )

    payment = db_session.get(Payment, UUID(attempt.json()["id"]))
    assert result.status_code == 400
    assert result.json() == {"detail": "Payment verification failed."}
    assert len(requests) == 1
    assert payment is not None and payment.status == PaymentStatus.PENDING.value
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_another_customer_cannot_reconcile_a_payment_attempt(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return provider_order_response(request)
        return httpx.Response(
            200,
            json={
                "id": "pay_test_other_customer",
                "order_id": "order_test_provider_1",
                "amount": 1000,
                "currency": "INR",
                "status": "captured",
            },
        )

    requests, _ = configure_razorpay_mock(client, provider_handler)
    _, order_id, payment_id = create_payment_attempt(
        client,
        db_session,
        token_factory,
        slug_prefix="other-customer-reconcile",
    )
    other_user_id = uuid4()
    add_profile(db_session, other_user_id)

    result = verify_payment(
        client,
        token_factory(other_user_id),
        order_id,
        payment_id,
        provider_order_id="order_test_provider_1",
        provider_payment_id="pay_test_other_customer",
        signature="0" * 64,
    )

    payment = db_session.get(Payment, UUID(payment_id))
    assert result.status_code == 404
    assert len([request for request in requests if request.method == "GET"]) == 0
    assert payment is not None and payment.status == PaymentStatus.PENDING.value
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_malformed_provider_payment_id_is_rejected_before_lookup(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _ = configure_razorpay_mock(client, provider_order_response)
    token, order_id, payment_id = create_payment_attempt(
        client,
        db_session,
        token_factory,
        slug_prefix="malformed-payment-id",
    )

    result = verify_payment(
        client,
        token,
        order_id,
        payment_id,
        provider_order_id="order_test_provider_1",
        provider_payment_id="not-a-payment-id",
        signature="0" * 64,
    )

    payment = db_session.get(Payment, UUID(payment_id))
    assert result.status_code == 422
    assert len([request for request in requests if request.method == "GET"]) == 0
    assert payment is not None and payment.status == PaymentStatus.PENDING.value
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_invalid_signature_authorized_payment_remains_pending(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return provider_order_response(request)
        return httpx.Response(
            200,
            json={
                "id": "pay_test_authorized_invalid",
                "order_id": "order_test_provider_1",
                "amount": 1000,
                "currency": "INR",
                "status": "authorized",
            },
        )

    configure_razorpay_mock(client, provider_handler)
    token, order_id, payment_id = create_payment_attempt(
        client,
        db_session,
        token_factory,
        slug_prefix="invalid-signature-authorized",
    )

    result = verify_payment(
        client,
        token,
        order_id,
        payment_id,
        provider_order_id="order_test_provider_1",
        provider_payment_id="pay_test_authorized_invalid",
        signature="0" * 64,
    )

    order = db_session.get(Order, UUID(order_id))
    payment = db_session.get(Payment, UUID(payment_id))
    assert result.status_code == 400
    assert result.json() == {"detail": "Payment verification failed."}
    assert order is not None
    assert order.payment_status == PaymentStatus.PENDING.value
    assert order.order_status == OrderStatus.PENDING_ACCEPTANCE.value
    assert payment is not None and payment.status == PaymentStatus.PENDING.value
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_invalid_signature_captured_amount_mismatch_is_not_reconciled(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return provider_order_response(request)
        return httpx.Response(
            200,
            json={
                "id": "pay_test_invalid_amount",
                "order_id": "order_test_provider_1",
                "amount": 999,
                "currency": "INR",
                "status": "captured",
            },
        )

    configure_razorpay_mock(client, provider_handler)
    token, order_id, payment_id = create_payment_attempt(
        client,
        db_session,
        token_factory,
        slug_prefix="invalid-signature-amount-mismatch",
    )

    result = verify_payment(
        client,
        token,
        order_id,
        payment_id,
        provider_order_id="order_test_provider_1",
        provider_payment_id="pay_test_invalid_amount",
        signature="0" * 64,
    )

    order = db_session.get(Order, UUID(order_id))
    payment = db_session.get(Payment, UUID(payment_id))
    assert result.status_code == 400
    assert result.json() == {"detail": "Payment verification failed."}
    assert order is not None
    assert order.payment_status == PaymentStatus.PENDING.value
    assert payment is not None and payment.status == PaymentStatus.PENDING.value
    assert payment.provider_payment_id is None
    assert payment.provider_amount is None
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_invalid_signature_provider_timeout_returns_generic_failure(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return provider_order_response(request)
        raise httpx.ReadTimeout("simulated provider timeout")

    requests, _ = configure_razorpay_mock(client, provider_handler)
    token, order_id, payment_id = create_payment_attempt(
        client,
        db_session,
        token_factory,
        slug_prefix="invalid-signature-timeout",
    )

    result = verify_payment(
        client,
        token,
        order_id,
        payment_id,
        provider_order_id="order_test_provider_1",
        provider_payment_id="pay_test_timeout_lookup",
        signature="0" * 64,
    )

    order = db_session.get(Order, UUID(order_id))
    payment = db_session.get(Payment, UUID(payment_id))
    assert result.status_code == 400
    assert result.json() == {"detail": "Payment verification failed."}
    assert len([request for request in requests if request.method == "GET"]) == 1
    assert order is not None and order.payment_status == PaymentStatus.PENDING.value
    assert payment is not None and payment.status == PaymentStatus.PENDING.value
    assert payment.provider_payment_id is None
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_valid_signature_authorized_payment_remains_pending(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return provider_order_response(request)
        return httpx.Response(
            200,
            json={
                "id": "pay_test_authorized_valid",
                "order_id": "order_test_provider_1",
                "amount": 1000,
                "currency": "INR",
                "status": "authorized",
            },
        )

    _, settings = configure_razorpay_mock(client, provider_handler)
    token, order_id, payment_id = create_payment_attempt(
        client,
        db_session,
        token_factory,
        slug_prefix="valid-signature-authorized",
    )
    signature = checkout_signature(
        settings.razorpay_key_secret or "",
        "order_test_provider_1",
        "pay_test_authorized_valid",
    )

    result = verify_payment(
        client,
        token,
        order_id,
        payment_id,
        provider_order_id="order_test_provider_1",
        provider_payment_id="pay_test_authorized_valid",
        signature=signature,
    )

    order = db_session.get(Order, UUID(order_id))
    payment = db_session.get(Payment, UUID(payment_id))
    assert result.status_code == 202
    assert result.json()["attempt_status"] == PaymentStatus.PENDING.value
    assert result.json()["order_payment_status"] == PaymentStatus.PENDING.value
    assert order is not None and order.order_status == OrderStatus.PENDING_ACCEPTANCE.value
    assert payment is not None and payment.status == PaymentStatus.PENDING.value
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_expired_order_cannot_start_payment(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests, _ = configure_razorpay_mock(client, provider_order_response)
    fixed_now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(payments_api, "utc_now", lambda: fixed_now)
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug="payment-expired-cafe",
    )
    order_response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="payment-expired-order",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    order_id = order_response.json()["id"]
    order = db_session.get(Order, UUID(order_id))
    assert order is not None
    order.created_at = fixed_now - timedelta(minutes=11)
    db_session.commit()

    result = start_payment(
        client,
        token_factory(user_id),
        order_id,
        "payment-expired-attempt",
    )

    assert result.status_code == 409
    assert result.json()["detail"] == "This order has expired and cannot be paid."
    assert order.order_status == OrderStatus.EXPIRED.value
    assert order.payment_status == PaymentStatus.FAILED.value
    assert requests == []
    history = db_session.scalar(
        select(OrderStatusHistory).where(
            OrderStatusHistory.order_id == order.id,
            OrderStatusHistory.new_status == OrderStatus.EXPIRED.value,
        )
    )
    assert history is not None
    assert history.new_status == OrderStatus.EXPIRED.value
    assert db_session.scalars(select(Payment)).all() == []


def test_failed_provider_payment_can_be_retried_with_a_new_attempt(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    created_provider_orders = 0

    def provider_handler(request: httpx.Request) -> httpx.Response:
        nonlocal created_provider_orders
        if request.method == "POST":
            created_provider_orders += 1
            request_data = json.loads(request.content)
            return httpx.Response(
                200,
                json={
                    "id": f"order_test_retry_{created_provider_orders}",
                    "amount": request_data["amount"],
                    "currency": "INR",
                    "receipt": request_data["receipt"],
                },
            )
        return httpx.Response(
            200,
            json={
                "id": "pay_test_failed",
                "order_id": "order_test_retry_1",
                "amount": 1000,
                "currency": "INR",
                "status": "failed",
            },
        )

    configure_razorpay_mock(client, provider_handler)
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug="payment-failed-cafe",
    )
    order_response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="payment-failed-order",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    order_id = order_response.json()["id"]
    token = token_factory(user_id)
    first_attempt = start_payment(
        client,
        token,
        order_id,
        "payment-failed-first",
    )
    failed = verify_payment(
        client,
        token,
        order_id,
        first_attempt.json()["id"],
        provider_order_id="order_test_retry_1",
        provider_payment_id="pay_test_failed",
    )
    second_attempt = start_payment(
        client,
        token,
        order_id,
        "payment-failed-second",
    )

    order = db_session.get(Order, UUID(order_id))
    failed_payment = db_session.get(Payment, UUID(first_attempt.json()["id"]))
    assert failed.status_code == 400
    assert failed.json() == {"detail": "Payment verification failed."}
    assert failed_payment is not None
    assert failed_payment.status == PaymentStatus.FAILED.value
    assert second_attempt.status_code == 201
    assert second_attempt.json()["attempt_status"] == PaymentStatus.PENDING.value
    assert second_attempt.json()["checkout"]["order_id"] == "order_test_retry_2"
    assert order is not None and order.payment_status == PaymentStatus.PENDING.value
    assert len(db_session.scalars(select(Payment)).all()) == 2
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_capture_after_order_expiry_is_reconciled_without_commission(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed_now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return provider_order_response(request)
        return httpx.Response(
            200,
            json={
                "id": "pay_test_late_capture",
                "order_id": "order_test_provider_1",
                "amount": 1000,
                "currency": "INR",
                "status": "captured",
            },
        )

    _, settings = configure_razorpay_mock(client, provider_handler)
    monkeypatch.setattr(payments_api, "utc_now", lambda: fixed_now)
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug="payment-late-capture-cafe",
        price=Decimal("10.00"),
    )
    order_response = post_order(
        client,
        token_factory(user_id),
        idempotency_key="payment-late-capture-order",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    order_id = order_response.json()["id"]
    order = db_session.get(Order, UUID(order_id))
    assert order is not None
    order.created_at = fixed_now - timedelta(minutes=9)
    db_session.commit()
    token = token_factory(user_id)
    attempt = start_payment(
        client,
        token,
        order_id,
        "payment-late-capture-attempt",
    )
    monkeypatch.setattr(
        payments_api,
        "utc_now",
        lambda: fixed_now + timedelta(minutes=2),
    )
    signature = checkout_signature(
        settings.razorpay_key_secret or "",
        "order_test_provider_1",
        "pay_test_late_capture",
    )

    verified = verify_payment(
        client,
        token,
        order_id,
        attempt.json()["id"],
        provider_order_id="order_test_provider_1",
        provider_payment_id="pay_test_late_capture",
        signature=signature,
    )

    db_session.refresh(order)
    payment = db_session.get(Payment, UUID(attempt.json()["id"]))
    assert verified.status_code == 200
    assert verified.json()["attempt_status"] == PaymentStatus.LATE_CAPTURED.value
    assert verified.json()["requires_reconciliation"] is True
    assert order.order_status == OrderStatus.EXPIRED.value
    assert order.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value
    assert payment is not None
    assert payment.provider_payment_id == "pay_test_late_capture"
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_failed_capture_after_expiry_clears_reconciliation_state(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed_now = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)

    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return provider_order_response(request)
        return httpx.Response(
            200,
            json={
                "id": "pay_test_expired_failure",
                "order_id": "order_test_provider_1",
                "amount": 1000,
                "currency": "INR",
                "status": "failed",
            },
        )

    configure_razorpay_mock(client, provider_handler)
    monkeypatch.setattr(payments_api, "utc_now", lambda: fixed_now)
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug=f"payment-expired-failure-{uuid4().hex}",
        price=Decimal("10.00"),
    )
    order_response = post_order(
        client,
        token_factory(user_id),
        idempotency_key=f"payment-expired-failure-order-{uuid4().hex}",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    order_id = order_response.json()["id"]
    order = db_session.get(Order, UUID(order_id))
    assert order is not None
    order.created_at = fixed_now - timedelta(minutes=9)
    db_session.commit()
    token = token_factory(user_id)
    attempt = start_payment(
        client,
        token,
        order_id,
        f"payment-expired-failure-attempt-{uuid4().hex}",
    )
    monkeypatch.setattr(
        payments_api,
        "utc_now",
        lambda: fixed_now + timedelta(minutes=2),
    )

    verified = verify_payment(
        client,
        token,
        order_id,
        attempt.json()["id"],
        provider_order_id="order_test_provider_1",
        provider_payment_id="pay_test_expired_failure",
    )

    db_session.refresh(order)
    payment = db_session.get(Payment, UUID(attempt.json()["id"]))
    assert verified.status_code == 400
    assert verified.json() == {"detail": "Payment verification failed."}
    assert order.payment_status == PaymentStatus.FAILED.value
    assert order.order_status == OrderStatus.EXPIRED.value
    assert payment is not None and payment.status == PaymentStatus.FAILED.value
    assert db_session.scalars(select(CommissionLedger)).all() == []


@pytest.mark.parametrize(
    ("provider_amount", "provider_currency"),
    [(999, "INR"), (1000, "USD")],
)
def test_captured_payment_with_mismatched_amount_or_currency_requires_reconciliation(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    provider_amount: int,
    provider_currency: str,
) -> None:
    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return provider_order_response(request)
        return httpx.Response(
            200,
            json={
                "id": "pay_test_mismatch",
                "order_id": "order_test_provider_1",
                "amount": provider_amount,
                "currency": provider_currency,
                "status": "captured",
            },
        )

    _, settings = configure_razorpay_mock(client, provider_handler)
    user_id = uuid4()
    add_profile(db_session, user_id)
    restaurant, menu_item = add_order_restaurant_and_item(
        db_session,
        slug=f"payment-mismatch-{uuid4().hex}",
        price=Decimal("10.00"),
    )
    order_response = post_order(
        client,
        token_factory(user_id),
        idempotency_key=f"payment-mismatch-order-{uuid4().hex}",
        restaurant_slug=restaurant.slug,
        items=[(menu_item.id, 1)],
    )
    order_id = order_response.json()["id"]
    token = token_factory(user_id)
    attempt = start_payment(
        client,
        token,
        order_id,
        f"payment-mismatch-attempt-{uuid4().hex}",
    )
    payment_id = "pay_test_mismatch"
    signature = checkout_signature(
        settings.razorpay_key_secret or "",
        "order_test_provider_1",
        payment_id,
    )

    result = verify_payment(
        client,
        token,
        order_id,
        attempt.json()["id"],
        provider_order_id="order_test_provider_1",
        provider_payment_id=payment_id,
        signature=signature,
    )

    order = db_session.get(Order, UUID(order_id))
    assert result.status_code == 200
    assert result.json()["attempt_status"] == PaymentStatus.LATE_CAPTURED.value
    assert result.json()["requires_reconciliation"] is True
    assert order is not None
    assert order.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_signed_capture_webhook_marks_payment_paid_and_posts_commission(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    body = webhook_body(
        "payment.captured",
        payment_id="pay_test_webhook_capture",
        order_id=payment.provider_order_id or "",
    )

    response = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    event_row = db_session.scalar(select(RazorpayWebhookEvent))
    ledger_entries = db_session.scalars(select(CommissionLedger)).all()
    assert response.status_code == 200
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert order.order_status == OrderStatus.PENDING_ACCEPTANCE.value
    assert payment.status == PaymentStatus.SUCCESS.value
    assert payment.provider_payment_id == "pay_test_webhook_capture"
    assert payment.provider_amount == Decimal("10.00")
    assert payment.provider_currency == "INR"
    assert event_row is not None
    assert event_row.outcome == RazorpayWebhookOutcome.PROCESSED.value
    assert event_row.payload_sha256 == hashlib.sha256(body).hexdigest()
    assert event_row.processed_at is not None
    assert len(ledger_entries) == 1
    assert ledger_entries[0].payment_id == payment.id
    assert ledger_entries[0].amount == Decimal("0.50")


@pytest.mark.parametrize(
    ("amount", "currency", "reason"),
    [
        (999, "INR", "provider_amount_mismatch"),
        (1000, "USD", "provider_currency_mismatch"),
    ],
)
def test_successful_payment_is_preserved_when_capture_details_mismatch(
    client: TestClient,
    db_session: Session,
    amount: int,
    currency: str,
    reason: str,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    provider_payment_id = "pay_test_already_successful_mismatch"
    mark_webhook_payment_success(
        db_session,
        order,
        payment,
        provider_payment_id,
    )
    event_id = f"evt_{uuid4().hex}"
    body = webhook_body(
        "payment.captured",
        payment_id=provider_payment_id,
        order_id=payment.provider_order_id or "",
        amount=amount,
        currency=currency,
    )

    response = post_signed_webhook(client, body, event_id=event_id)

    db_session.refresh(order)
    db_session.refresh(payment)
    event_row = db_session.scalar(
        select(RazorpayWebhookEvent).where(
            RazorpayWebhookEvent.event_id == event_id,
        )
    )
    ledger_entries = db_session.scalars(select(CommissionLedger)).all()
    assert response.status_code == 200
    assert event_row is not None
    assert event_row.outcome == RazorpayWebhookOutcome.RECONCILIATION_REQUIRED.value
    assert event_row.error_reason == reason
    assert payment.status == PaymentStatus.SUCCESS.value
    assert payment.provider_payment_id == provider_payment_id
    assert payment.provider_amount == Decimal("10.00")
    assert payment.provider_currency == "INR"
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert order.order_status == OrderStatus.PENDING_ACCEPTANCE.value
    assert len(ledger_entries) == 1
    assert ledger_entries[0].payment_id == payment.id


def test_successful_payment_is_preserved_when_capture_has_different_payment_id(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    existing_payment_id = "pay_test_already_successful_original"
    mark_webhook_payment_success(
        db_session,
        order,
        payment,
        existing_payment_id,
    )
    event_id = f"evt_{uuid4().hex}"
    body = webhook_body(
        "payment.captured",
        payment_id="pay_test_already_successful_conflict",
        order_id=payment.provider_order_id or "",
    )

    response = post_signed_webhook(client, body, event_id=event_id)

    db_session.refresh(order)
    db_session.refresh(payment)
    event_row = db_session.scalar(
        select(RazorpayWebhookEvent).where(
            RazorpayWebhookEvent.event_id == event_id,
        )
    )
    ledger_entries = db_session.scalars(select(CommissionLedger)).all()
    assert response.status_code == 200
    assert event_row is not None
    assert event_row.outcome == RazorpayWebhookOutcome.RECONCILIATION_REQUIRED.value
    assert event_row.error_reason == "provider_payment_id_mismatch"
    assert payment.status == PaymentStatus.SUCCESS.value
    assert payment.provider_payment_id == existing_payment_id
    assert payment.provider_amount == Decimal("10.00")
    assert payment.provider_currency == "INR"
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert len(ledger_entries) == 1
    assert ledger_entries[0].payment_id == payment.id


def test_repeated_valid_capture_preserves_success_and_single_commission(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    provider_payment_id = "pay_test_already_successful_replay"
    mark_webhook_payment_success(
        db_session,
        order,
        payment,
        provider_payment_id,
    )
    body = webhook_body(
        "payment.captured",
        payment_id=provider_payment_id,
        order_id=payment.provider_order_id or "",
    )

    first = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )
    replay = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    event_rows = db_session.scalars(select(RazorpayWebhookEvent)).all()
    ledger_entries = db_session.scalars(select(CommissionLedger)).all()
    assert first.status_code == 200
    assert replay.status_code == 200
    assert len(event_rows) == 2
    assert all(
        event_row.outcome == RazorpayWebhookOutcome.PROCESSED.value
        for event_row in event_rows
    )
    assert payment.status == PaymentStatus.SUCCESS.value
    assert payment.provider_payment_id == provider_payment_id
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert len(ledger_entries) == 1
    assert ledger_entries[0].payment_id == payment.id


def test_invalid_webhook_signature_has_no_database_effect(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    body = webhook_body(
        "payment.captured",
        order_id=payment.provider_order_id or "",
    )

    response = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
        signature="0" * 64,
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    assert response.status_code == 400
    assert response.json() == {"detail": "Webhook verification failed."}
    assert payment.status == PaymentStatus.PENDING.value
    assert order.payment_status == PaymentStatus.PENDING.value
    assert db_session.scalars(select(RazorpayWebhookEvent)).all() == []
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_missing_webhook_secret_is_unavailable_without_side_effects(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client, None)
    order, payment = create_webhook_order_and_payment(db_session)
    body = webhook_body(
        "payment.captured",
        order_id=payment.provider_order_id or "",
    )

    response = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    assert response.status_code == 503
    assert payment.status == PaymentStatus.PENDING.value
    assert order.payment_status == PaymentStatus.PENDING.value
    assert db_session.scalars(select(RazorpayWebhookEvent)).all() == []


def test_missing_webhook_event_id_is_rejected(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, _ = create_webhook_order_and_payment(db_session)
    body = webhook_body("payment.captured", order_id="order_test_missing_id")
    signature = hmac.new(
        b"test_webhook_secret",
        body,
        hashlib.sha256,
    ).hexdigest()

    response = client.post(
        "/webhooks/razorpay",
        content=body,
        headers={"X-Razorpay-Signature": signature},
    )

    assert response.status_code == 400
    assert db_session.scalars(select(RazorpayWebhookEvent)).all() == []
    assert order.payment_status == PaymentStatus.PENDING.value


def test_malformed_json_with_valid_signature_is_rejected(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    body = b'{"event":'

    response = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )

    assert response.status_code == 400
    assert db_session.scalars(select(RazorpayWebhookEvent)).all() == []


def test_duplicate_webhook_event_is_acknowledged_without_reprocessing(
    tmp_path: Path,
) -> None:
    app, engine, session_factory = create_file_backed_webhook_app(
        tmp_path / "duplicate-event.sqlite",
    )
    try:
        with session_factory() as setup_session:
            order, payment = create_webhook_order_and_payment(setup_session)
            order_id = order.id
            payment_id = payment.id
            provider_order_id = payment.provider_order_id or ""
        body = webhook_body(
            "payment.captured",
            payment_id="pay_test_duplicate_event",
            order_id=provider_order_id,
        )
        event_id = f"evt_{uuid4().hex}"

        with TestClient(app) as test_client:
            first = post_signed_webhook(test_client, body, event_id=event_id)
            replay = post_signed_webhook(test_client, body, event_id=event_id)

        with session_factory() as verify_session:
            order = verify_session.get(Order, order_id)
            payment = verify_session.get(Payment, payment_id)
            assert order is not None
            assert payment is not None
            assert first.status_code == 200
            assert replay.status_code == 200
            assert len(
                verify_session.scalars(select(RazorpayWebhookEvent)).all()
            ) == 1
            assert payment.status == PaymentStatus.SUCCESS.value
            assert order.payment_status == PaymentStatus.SUCCESS.value
            assert len(
                verify_session.scalars(select(CommissionLedger)).all()
            ) == 1
    finally:
        engine.dispose()


def test_conflicting_payload_for_same_event_id_is_not_processed(
    tmp_path: Path,
) -> None:
    app, engine, session_factory = create_file_backed_webhook_app(
        tmp_path / "conflicting-event.sqlite",
    )
    try:
        with session_factory() as setup_session:
            order, payment = create_webhook_order_and_payment(setup_session)
            order_id = order.id
            payment_id = payment.id
            provider_order_id = payment.provider_order_id or ""
        event_id = f"evt_{uuid4().hex}"
        original_body = webhook_body("refund.created")
        conflicting_body = webhook_body(
            "payment.captured",
            payment_id="pay_test_conflicting_event",
            order_id=provider_order_id,
        )

        with TestClient(app) as test_client:
            first = post_signed_webhook(test_client, original_body, event_id=event_id)
            conflict = post_signed_webhook(
                test_client,
                conflicting_body,
                event_id=event_id,
            )

        with session_factory() as verify_session:
            order = verify_session.get(Order, order_id)
            payment = verify_session.get(Payment, payment_id)
            event_row = verify_session.scalar(select(RazorpayWebhookEvent))
            assert order is not None
            assert payment is not None
            assert first.status_code == 200
            assert conflict.status_code == 200
            assert event_row is not None
            assert event_row.payload_sha256 == hashlib.sha256(original_body).hexdigest()
            assert event_row.outcome == RazorpayWebhookOutcome.RECONCILIATION_REQUIRED.value
            assert event_row.error_reason == "event_id_payload_conflict"
            assert payment.status == PaymentStatus.PENDING.value
            assert order.payment_status == PaymentStatus.PENDING.value
            assert verify_session.scalars(select(CommissionLedger)).all() == []
    finally:
        engine.dispose()


def test_concurrent_duplicate_webhooks_process_once(
    tmp_path: Path,
) -> None:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'webhook-concurrency.sqlite'}",
        connect_args={"check_same_thread": False, "timeout": 15},
    )

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record) -> None:
        cursor = connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    translated_engine = engine.execution_options(schema_translate_map={"auth": None})
    Base.metadata.create_all(translated_engine)
    session_factory = sessionmaker(
        bind=translated_engine,
        autoflush=False,
        expire_on_commit=False,
    )
    with session_factory() as setup_session:
        order, payment = create_webhook_order_and_payment(setup_session)
        order_id = order.id
        provider_order_id = payment.provider_order_id or ""

    app = create_test_app()
    settings = Settings(
        _env_file=None,
        razorpay_webhook_secret="test_webhook_secret",
    )
    app.dependency_overrides[webhooks_api.get_settings] = lambda: settings

    def override_get_db() -> Iterator[Session]:
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = override_get_db
    body = webhook_body(
        "payment.captured",
        payment_id="pay_test_concurrent_event",
        order_id=provider_order_id,
    )
    event_id = f"evt_{uuid4().hex}"
    barrier = Barrier(2)

    def deliver():
        with TestClient(app) as test_client:
            barrier.wait(timeout=10)
            return post_signed_webhook(
                test_client,
                body,
                event_id=event_id,
            )

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            responses = list(executor.map(lambda _index: deliver(), range(2)))
        assert all(response.status_code in {200, 503} for response in responses)
        assert any(response.status_code == 200 for response in responses)
        with session_factory() as verify_session:
            stored_order = verify_session.get(Order, order_id)
            assert stored_order is not None
            assert stored_order.payment_status == PaymentStatus.SUCCESS.value
            assert len(
                verify_session.scalars(select(RazorpayWebhookEvent)).all()
            ) == 1
            assert len(
                verify_session.scalars(select(CommissionLedger)).all()
            ) == 1
    finally:
        engine.dispose()


def test_failed_webhook_then_captured_webhook_completes_payment(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    payment_id = "pay_test_failed_then_captured"
    failed_body = webhook_body(
        "payment.failed",
        payment_id=payment_id,
        order_id=payment.provider_order_id or "",
        currency=None,
    )
    captured_body = webhook_body(
        "payment.captured",
        payment_id=payment_id,
        order_id=payment.provider_order_id or "",
    )

    failed = post_signed_webhook(
        client,
        failed_body,
        event_id=f"evt_{uuid4().hex}",
    )
    db_session.refresh(payment)
    assert payment.status == PaymentStatus.FAILED.value
    assert payment.provider_payment_id == payment_id
    captured = post_signed_webhook(
        client,
        captured_body,
        event_id=f"evt_{uuid4().hex}",
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    assert failed.status_code == 200
    assert payment.status == PaymentStatus.SUCCESS.value
    assert payment.provider_payment_id == payment_id
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert captured.status_code == 200
    assert len(db_session.scalars(select(CommissionLedger)).all()) == 1


def test_authorized_webhook_never_marks_order_paid(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    body = webhook_body(
        "payment.authorized",
        payment_id="pay_test_authorized_webhook",
        order_id=payment.provider_order_id or "",
    )

    response = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    assert response.status_code == 200
    assert payment.status == PaymentStatus.PENDING.value
    assert payment.provider_payment_id == "pay_test_authorized_webhook"
    assert order.payment_status == PaymentStatus.PENDING.value
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_unsupported_webhook_event_is_durably_ignored(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    body = webhook_body("refund.updated")

    response = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )

    event_row = db_session.scalar(select(RazorpayWebhookEvent))
    assert response.status_code == 200
    assert event_row is not None
    assert event_row.outcome == RazorpayWebhookOutcome.IGNORED.value
    assert event_row.processed_at is not None
    assert payment.status == PaymentStatus.PENDING.value
    assert order.payment_status == PaymentStatus.PENDING.value


def test_capture_for_expired_order_requires_reconciliation(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    order.created_at = datetime.now(timezone.utc) - timedelta(minutes=11)
    db_session.commit()
    body = webhook_body(
        "payment.captured",
        payment_id="pay_test_expired_webhook",
        order_id=payment.provider_order_id or "",
    )

    response = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    event_row = db_session.scalar(select(RazorpayWebhookEvent))
    assert response.status_code == 200
    assert order.order_status == OrderStatus.EXPIRED.value
    assert order.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value
    assert payment.status == PaymentStatus.LATE_CAPTURED.value
    assert event_row is not None
    assert event_row.outcome == RazorpayWebhookOutcome.RECONCILIATION_REQUIRED.value
    assert db_session.scalars(select(CommissionLedger)).all() == []


@pytest.mark.parametrize(
    ("amount", "currency"),
    [(999, "INR"), (1000, "USD")],
)
def test_mismatched_capture_is_reconciled_without_commission(
    client: TestClient,
    db_session: Session,
    amount: int,
    currency: str,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    body = webhook_body(
        "payment.captured",
        payment_id="pay_test_mismatched_capture",
        order_id=payment.provider_order_id or "",
        amount=amount,
        currency=currency,
    )

    response = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    event_row = db_session.scalar(select(RazorpayWebhookEvent))
    assert response.status_code == 200
    assert order.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value
    assert payment.status == PaymentStatus.LATE_CAPTURED.value
    assert payment.provider_payment_id == "pay_test_mismatched_capture"
    assert event_row is not None
    assert event_row.outcome == RazorpayWebhookOutcome.RECONCILIATION_REQUIRED.value
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_capture_with_unknown_provider_order_is_recorded_for_reconciliation(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    body = webhook_body(
        "payment.captured",
        payment_id="pay_test_unknown_order",
        order_id="order_test_unknown_provider",
    )

    response = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    event_row = db_session.scalar(select(RazorpayWebhookEvent))
    assert response.status_code == 200
    assert order.payment_status == PaymentStatus.PENDING.value
    assert payment.status == PaymentStatus.PENDING.value
    assert event_row is not None
    assert event_row.provider_order_id == "order_test_unknown_provider"
    assert event_row.outcome == RazorpayWebhookOutcome.RECONCILIATION_REQUIRED.value
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_capture_with_another_pending_attempt_requires_reconciliation(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, failed_payment = create_webhook_order_and_payment(
        db_session,
        payment_status=PaymentStatus.FAILED.value,
        provider_payment_id="pay_test_prior_failure",
    )
    pending_payment = Payment(
        order_id=order.id,
        provider_order_id=f"order_test_pending_{uuid4().hex}",
        provider_receipt=f"bl-{uuid4().hex}",
        amount=Decimal("10.00"),
        currency="INR",
        status=PaymentStatus.PENDING.value,
        idempotency_key=f"webhook-pending-{uuid4().hex}",
    )
    db_session.add(pending_payment)
    db_session.commit()
    body = webhook_body(
        "payment.captured",
        payment_id="pay_test_prior_failure",
        order_id=failed_payment.provider_order_id or "",
    )

    response = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )

    db_session.refresh(order)
    db_session.refresh(failed_payment)
    db_session.refresh(pending_payment)
    assert response.status_code == 200
    assert order.payment_status == PaymentStatus.RECONCILIATION_REQUIRED.value
    assert failed_payment.status == PaymentStatus.LATE_CAPTURED.value
    assert pending_payment.status == PaymentStatus.PENDING.value
    assert db_session.scalars(select(CommissionLedger)).all() == []


def test_webhook_after_browser_success_does_not_duplicate_commission(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    provider_payment_id = "pay_test_browser_before_webhook"

    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return provider_order_response(request)
        return httpx.Response(
            200,
            json={
                "id": provider_payment_id,
                "order_id": "order_test_webhook_browser",
                "amount": 1000,
                "currency": "INR",
                "status": "captured",
            },
        )

    _, settings = configure_razorpay_mock(client, provider_handler)
    settings.razorpay_webhook_secret = "test_webhook_secret"
    client.app.dependency_overrides[webhooks_api.get_settings] = lambda: settings
    order, payment = create_webhook_order_and_payment(db_session)
    payment.provider_order_id = "order_test_webhook_browser"
    db_session.commit()
    user_id = db_session.get(Profile, order.customer_id)
    assert user_id is not None
    signature = checkout_signature(
        settings.razorpay_key_secret or "",
        "order_test_webhook_browser",
        provider_payment_id,
    )
    browser_result = verify_payment(
        client,
        token_factory(order.customer_id),
        str(order.id),
        str(payment.id),
        provider_order_id="order_test_webhook_browser",
        provider_payment_id=provider_payment_id,
        signature=signature,
    )
    body = webhook_body(
        "payment.captured",
        payment_id=provider_payment_id,
        order_id="order_test_webhook_browser",
    )

    webhook_result = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )

    db_session.refresh(payment)
    assert browser_result.status_code == 200
    assert webhook_result.status_code == 200
    assert payment.status == PaymentStatus.SUCCESS.value
    assert len(db_session.scalars(select(CommissionLedger)).all()) == 1


def test_browser_verification_after_webhook_success_returns_paid_state(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    provider_payment_id = "pay_test_webhook_before_browser"

    def provider_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return provider_order_response(request)
        pytest.fail("A webhook-confirmed browser replay must not fetch the provider.")

    _, settings = configure_razorpay_mock(client, provider_handler)
    settings.razorpay_webhook_secret = "test_webhook_secret"
    client.app.dependency_overrides[webhooks_api.get_settings] = lambda: settings
    order, payment = create_webhook_order_and_payment(db_session)
    payment.provider_order_id = "order_test_webhook_before_browser"
    db_session.commit()
    body = webhook_body(
        "payment.captured",
        payment_id=provider_payment_id,
        order_id="order_test_webhook_before_browser",
    )
    webhook_result = post_signed_webhook(
        client,
        body,
        event_id=f"evt_{uuid4().hex}",
    )
    signature = checkout_signature(
        settings.razorpay_key_secret or "",
        "order_test_webhook_before_browser",
        provider_payment_id,
    )

    browser_result = verify_payment(
        client,
        token_factory(order.customer_id),
        str(order.id),
        str(payment.id),
        provider_order_id="order_test_webhook_before_browser",
        provider_payment_id=provider_payment_id,
        signature=signature,
    )

    assert webhook_result.status_code == 200
    assert browser_result.status_code == 200
    assert browser_result.json()["attempt_status"] == PaymentStatus.SUCCESS.value
    assert browser_result.json()["order_payment_status"] == PaymentStatus.SUCCESS.value
    assert len(db_session.scalars(select(CommissionLedger)).all()) == 1


def test_concurrent_browser_verification_and_webhook_post_commission_once(
    tmp_path: Path,
    token_factory: Callable[..., str],
) -> None:
    app, engine, session_factory = create_file_backed_webhook_app(
        tmp_path / "browser-webhook-race.sqlite",
    )
    provider_payment_id = "pay_test_browser_webhook_race"
    provider_order_id = "order_test_browser_webhook_race"
    settings = Settings(
        _env_file=None,
        razorpay_key_id="rzp_test_fake_key",
        razorpay_key_secret="fake_test_secret",
        razorpay_webhook_secret="test_webhook_secret",
    )
    app.dependency_overrides[payments_api.get_settings] = lambda: settings

    def provider_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": provider_payment_id,
                "order_id": provider_order_id,
                "amount": 1000,
                "currency": "INR",
                "status": "captured",
            },
        )

    def override_razorpay_client() -> Iterator[RazorpayClient]:
        razorpay = RazorpayClient(
            settings.razorpay_key_id or "",
            settings.razorpay_key_secret or "",
            transport=httpx.MockTransport(provider_handler),
        )
        try:
            yield razorpay
        finally:
            razorpay.close()

    app.dependency_overrides[
        payments_api.get_razorpay_client
    ] = override_razorpay_client

    try:
        with session_factory() as setup_session:
            order, payment = create_webhook_order_and_payment(setup_session)
            payment.provider_order_id = provider_order_id
            setup_session.commit()
            order_id = order.id
            attempt_id = payment.id
            customer_id = order.customer_id

        token = token_factory(customer_id)
        signature = checkout_signature(
            settings.razorpay_key_secret or "",
            provider_order_id,
            provider_payment_id,
        )
        body = webhook_body(
            "payment.captured",
            payment_id=provider_payment_id,
            order_id=provider_order_id,
        )
        barrier = Barrier(2)

        def verify_in_browser():
            with TestClient(app) as test_client:
                barrier.wait(timeout=10)
                return verify_payment(
                    test_client,
                    token,
                    str(order_id),
                    str(attempt_id),
                    provider_order_id=provider_order_id,
                    provider_payment_id=provider_payment_id,
                    signature=signature,
                )

        def deliver_webhook():
            with TestClient(app) as test_client:
                barrier.wait(timeout=10)
                return post_signed_webhook(
                    test_client,
                    body,
                    event_id=f"evt_{uuid4().hex}",
                )

        with ThreadPoolExecutor(max_workers=2) as executor:
            browser_future = executor.submit(verify_in_browser)
            webhook_future = executor.submit(deliver_webhook)
            browser_result = browser_future.result(timeout=30)
            webhook_result = webhook_future.result(timeout=30)

        with session_factory() as verify_session:
            order = verify_session.get(Order, order_id)
            payment = verify_session.get(Payment, attempt_id)
            assert order is not None
            assert payment is not None
            assert browser_result.status_code == 200
            assert webhook_result.status_code == 200
            assert order.payment_status == PaymentStatus.SUCCESS.value
            assert payment.status == PaymentStatus.SUCCESS.value
            assert payment.provider_payment_id == provider_payment_id
            assert len(verify_session.scalars(select(CommissionLedger)).all()) == 1
            assert len(
                verify_session.scalars(select(RazorpayWebhookEvent)).all()
            ) == 1
    finally:
        engine.dispose()


def test_distinct_capture_events_cannot_post_commission_twice(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    order, payment = create_webhook_order_and_payment(db_session)
    body = webhook_body(
        "payment.captured",
        payment_id="pay_test_distinct_events",
        order_id=payment.provider_order_id or "",
    )

    first = post_signed_webhook(client, body, event_id=f"evt_{uuid4().hex}")
    second = post_signed_webhook(client, body, event_id=f"evt_{uuid4().hex}")

    db_session.refresh(order)
    db_session.refresh(payment)
    assert first.status_code == 200
    assert second.status_code == 200
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert payment.status == PaymentStatus.SUCCESS.value
    assert len(db_session.scalars(select(CommissionLedger)).all()) == 1
    assert len(db_session.scalars(select(RazorpayWebhookEvent)).all()) == 2


def test_database_failure_does_not_acknowledge_webhook(
    tmp_path: Path,
) -> None:
    app, engine, session_factory = create_file_backed_webhook_app(
        tmp_path / "database-failure.sqlite",
        fail_commit=True,
    )
    try:
        with session_factory() as setup_session:
            order, payment = create_webhook_order_and_payment(setup_session)
            order_id = order.id
            payment_id = payment.id
            provider_order_id = payment.provider_order_id or ""
        body = webhook_body(
            "payment.captured",
            payment_id="pay_test_database_failure",
            order_id=provider_order_id,
        )

        with TestClient(app) as test_client:
            response = post_signed_webhook(
                test_client,
                body,
                event_id=f"evt_{uuid4().hex}",
            )

        with session_factory() as verify_session:
            order = verify_session.get(Order, order_id)
            payment = verify_session.get(Payment, payment_id)
            assert order is not None
            assert payment is not None
            assert response.status_code == 503
            assert payment.status == PaymentStatus.PENDING.value
            assert order.payment_status == PaymentStatus.PENDING.value
            assert verify_session.scalars(select(RazorpayWebhookEvent)).all() == []
            assert verify_session.scalars(select(CommissionLedger)).all() == []
    finally:
        engine.dispose()


def create_refund_eligible_order(
    db_session: Session,
    *,
    order_status: str = OrderStatus.PENDING_ACCEPTANCE.value,
    total_amount: Decimal = Decimal("10.00"),
) -> tuple[Order, Payment, UUID]:
    provider_payment_id = f"pay_refund_{uuid4().hex}"
    order, payment = create_webhook_order_and_payment(
        db_session,
        total_amount=total_amount,
    )
    mark_webhook_payment_success(
        db_session,
        order,
        payment,
        provider_payment_id,
    )
    order.order_status = order_status
    admin_id = uuid4()
    add_profile(db_session, admin_id, role="admin")
    db_session.commit()
    db_session.refresh(order)
    db_session.refresh(payment)
    return order, payment, admin_id


def refund_webhook_body(
    event_type: str,
    *,
    payment_id: str,
    refund_id: str,
    amount: int = 1000,
    currency: str = "INR",
    refund_status: str | None = None,
) -> bytes:
    if refund_status is None:
        refund_status = {
            "refund.created": "pending",
            "refund.processed": "processed",
            "refund.failed": "failed",
            "refund.speed_changed": "pending",
        }[event_type]
    return json.dumps(
        {
            "entity": "event",
            "event": event_type,
            "contains": ["refund"],
            "payload": {
                "refund": {
                    "entity": {
                        "id": refund_id,
                        "payment_id": payment_id,
                        "amount": amount,
                        "currency": currency,
                        "status": refund_status,
                    }
                }
            },
        },
        separators=(",", ":"),
    ).encode("utf-8")


def provider_refund_handler(
    *,
    status_value: str = "pending",
    amount: int | None = None,
    payment_id: str | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    def handle(request: httpx.Request) -> httpx.Response:
        request_data = json.loads(request.content)
        provider_payment_id = request.url.path.split("/")[3]
        response_amount = (
            request_data["amount"] if amount is None else amount
        )
        return httpx.Response(
            200,
            json={
                "id": f"rfnd_{uuid4().hex}",
                "payment_id": payment_id or provider_payment_id,
                "amount": response_amount,
                "currency": "INR",
                "status": status_value,
            },
        )

    return handle


def test_admin_refund_is_full_amount_persisted_and_customer_safe(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _ = configure_razorpay_mock(
        client,
        provider_refund_handler(status_value="pending"),
    )
    order, payment, admin_id = create_refund_eligible_order(db_session)

    response = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Restaurant rejected the order"},
    )

    assert response.status_code == 202
    assert response.json()["status"] == RefundStatus.PENDING.value
    assert response.json()["amount"] == "10.00"
    assert response.json()["currency"] == "INR"
    assert len(requests) == 1
    request = requests[0]
    assert request.method == "POST"
    assert request.url.path == f"/v1/payments/{payment.provider_payment_id}/refund"
    assert json.loads(request.content) == {"amount": 1000}
    idempotency_key = request.headers["X-Refund-Idempotency"]
    assert idempotency_key.startswith("blref_")

    refund = db_session.scalar(select(Refund))
    assert refund is not None
    assert refund.reason == "Restaurant rejected the order"
    assert refund.provider_idempotency_key == idempotency_key
    assert refund.provider_refund_id is not None
    assert "provider_refund_id" not in response.json()
    assert payment.status == PaymentStatus.SUCCESS.value
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert order.order_status == OrderStatus.REJECTED.value
    history = db_session.scalars(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)
    ).all()
    assert len(history) == 1
    assert history[0].old_status == OrderStatus.PENDING_ACCEPTANCE.value
    assert history[0].new_status == OrderStatus.REJECTED.value
    assert history[0].changed_by == admin_id

    duplicate = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Repeated request"},
    )
    assert duplicate.status_code == 409
    assert len(requests) == 1

    customer_order = client.get(
        f"/orders/{order.id}",
        headers=bearer(token_factory(order.customer_id)),
    )
    assert customer_order.status_code == 200
    assert customer_order.json()["refund"] == {
        "status": "pending",
        "source": "admin_manual",
        "amount": "10.00",
        "currency": "INR",
        "reason": "Restaurant rejected the order",
        "created_at": refund.created_at.isoformat(),
        "processed_at": None,
    }
    assert "provider_refund_id" not in customer_order.text
    assert "provider_idempotency_key" not in customer_order.text
    assert "provider_error_code" not in customer_order.text


def test_admin_refund_requires_admin_and_rejected_paid_order(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _ = configure_razorpay_mock(
        client,
        provider_refund_handler(),
    )
    order, _payment, admin_id = create_refund_eligible_order(db_session)

    customer_response = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(order.customer_id)),
        json={"reason": "Rejected by restaurant"},
    )
    assert customer_response.status_code == 403

    order.order_status = OrderStatus.ACCEPTED.value
    db_session.commit()
    ineligible_response = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Rejected by restaurant"},
    )
    assert ineligible_response.status_code == 409
    assert requests == []
    assert db_session.scalars(select(Refund)).all() == []


@pytest.mark.parametrize(
    ("amount", "expected_status", "expected_request_count"),
    [
        ("0.99", 409, 0),
        ("1.00", 202, 1),
    ],
)
def test_admin_refund_enforces_one_rupee_minimum(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    amount: str,
    expected_status: int,
    expected_request_count: int,
) -> None:
    requests, _ = configure_razorpay_mock(
        client,
        provider_refund_handler(),
    )
    order, payment, admin_id = create_refund_eligible_order(db_session)
    payment.amount = Decimal(amount)
    db_session.commit()

    response = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Restaurant rejected the order"},
    )

    assert response.status_code == expected_status
    assert len(requests) == expected_request_count
    assert len(db_session.scalars(select(Refund)).all()) == expected_request_count
    assert order.order_status == (
        OrderStatus.REJECTED.value
        if expected_request_count
        else OrderStatus.PENDING_ACCEPTANCE.value
    )
    if requests:
        assert json.loads(requests[0].content) == {"amount": 100}


def test_processed_provider_refund_reverses_commission_once(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    configure_razorpay_mock(
        client,
        provider_refund_handler(status_value="processed"),
    )
    order, payment, admin_id = create_refund_eligible_order(
        db_session,
        order_status=OrderStatus.REJECTED.value,
    )
    order_id = order.id

    response = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Restaurant rejected the order"},
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    refund = db_session.scalar(select(Refund))
    entries = db_session.scalars(
        select(CommissionLedger).where(CommissionLedger.order_id == order.id)
    ).all()
    assert response.status_code == 201
    assert response.json()["status"] == RefundStatus.PROCESSED.value
    assert refund is not None
    assert refund.status == RefundStatus.PROCESSED.value
    assert refund.processed_at is not None
    assert payment.status == PaymentStatus.REFUNDED.value
    assert order.payment_status == PaymentStatus.REFUNDED.value
    assert len(entries) == 2
    original = next(entry for entry in entries if entry.entry_type == "commission")
    reversal = next(
        entry for entry in entries if entry.entry_type == "commission_reversal"
    )
    assert reversal.payment_id is None
    assert reversal.refund_id == refund.id
    assert reversal.amount == original.amount == order.commission_amount


def test_pending_refund_retry_reuses_stable_idempotency_and_body(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    first_requests: list[httpx.Request] = []

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        first_requests.append(request)
        raise httpx.ReadTimeout("simulated provider timeout")

    configure_razorpay_mock(client, timeout_handler)
    order, _payment, admin_id = create_refund_eligible_order(db_session)
    first = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Restaurant rejected the order"},
    )
    assert first.status_code == 202
    assert first.json()["status"] == RefundStatus.PENDING.value

    refund = db_session.scalar(select(Refund))
    assert refund is not None
    stable_key = refund.provider_idempotency_key

    retry_requests, _ = configure_razorpay_mock(
        client,
        provider_refund_handler(status_value="created"),
    )
    retry = client.post(
        f"/admin/refunds/{refund.id}/retry",
        headers=bearer(token_factory(admin_id)),
    )

    assert retry.status_code == 202
    assert retry.json()["status"] == RefundStatus.PENDING.value
    assert len(first_requests) == len(retry_requests) == 1
    assert first_requests[0].content == retry_requests[0].content
    assert first_requests[0].headers["X-Refund-Idempotency"] == stable_key
    assert retry_requests[0].headers["X-Refund-Idempotency"] == stable_key
    assert retry_requests[0].url == first_requests[0].url
    assert db_session.scalars(select(Refund)).all() == [refund]


def test_processed_admin_refund_retry_preserves_success_status_code(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    def timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("simulated provider timeout")

    configure_razorpay_mock(client, timeout_handler)
    order, _payment, admin_id = create_refund_eligible_order(db_session)
    initial = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Restaurant rejected the order"},
    )
    refund = db_session.scalar(select(Refund))
    assert initial.status_code == 202
    assert refund is not None

    configure_razorpay_mock(
        client,
        provider_refund_handler(status_value="processed"),
    )
    retried = client.post(
        f"/admin/refunds/{refund.id}/retry",
        headers=bearer(token_factory(admin_id)),
    )

    assert retried.status_code == 200
    assert retried.json()["status"] == RefundStatus.PROCESSED.value


def test_provider_conflict_keeps_refund_pending_for_idempotent_retry(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _ = configure_razorpay_mock(
        client,
        lambda _request: httpx.Response(409, json={"error": "conflict"}),
    )
    order, payment, admin_id = create_refund_eligible_order(db_session)

    response = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Restaurant rejected the order"},
    )

    refund = db_session.scalar(
        select(Refund).where(Refund.payment_id == payment.id)
    )
    assert response.status_code == 202
    assert refund is not None
    assert refund.status == RefundStatus.PENDING.value
    assert refund.provider_refund_id is None
    assert len(requests) == 1
    assert "conflict" not in response.text


def test_provider_refund_rejection_and_mismatch_never_mark_paid_as_refunded(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, payment, admin_id = create_refund_eligible_order(db_session)

    def rejected(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"error": "sensitive provider details"})

    configure_razorpay_mock(client, rejected)
    rejected_response = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Restaurant rejected the order"},
    )
    refund = db_session.scalar(select(Refund))
    assert rejected_response.status_code == 502
    assert "sensitive provider details" not in rejected_response.text
    assert refund is not None
    assert refund.status == RefundStatus.FAILED.value
    assert payment.status == PaymentStatus.SUCCESS.value
    assert order.payment_status == PaymentStatus.SUCCESS.value
    admin_detail = client.get(
        f"/admin/refunds/{refund.id}",
        headers=bearer(token_factory(admin_id)),
    )
    customer_detail = client.get(
        f"/admin/refunds/{refund.id}",
        headers=bearer(token_factory(order.customer_id)),
    )
    assert admin_detail.status_code == 200
    assert admin_detail.json()["status"] == RefundStatus.FAILED.value
    assert "provider_error_code" not in admin_detail.json()
    assert customer_detail.status_code == 403

    second_order, second_payment, second_admin = create_refund_eligible_order(
        db_session
    )
    configure_razorpay_mock(
        client,
        provider_refund_handler(
            status_value="processed",
            amount=999,
        ),
    )
    mismatch = client.post(
        f"/admin/orders/{second_order.id}/refund",
        headers=bearer(token_factory(second_admin)),
        json={"reason": "Restaurant rejected the order"},
    )
    second_refund = db_session.scalar(
        select(Refund).where(Refund.payment_id == second_payment.id)
    )
    assert mismatch.status_code == 202
    assert second_refund is not None
    assert second_refund.status == RefundStatus.PENDING.value
    assert second_payment.status == PaymentStatus.SUCCESS.value
    assert second_order.payment_status == PaymentStatus.SUCCESS.value
    assert len(
        db_session.scalars(
            select(CommissionLedger).where(
                CommissionLedger.order_id == second_order.id,
                CommissionLedger.entry_type == "commission_reversal",
            )
        ).all()
    ) == 0


def test_refund_webhooks_finalize_once_and_ignore_late_failure(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    configure_razorpay_mock(
        client,
        provider_refund_handler(status_value="pending"),
    )
    order, payment, admin_id = create_refund_eligible_order(db_session)
    order_id = order.id
    payment_id = payment.id
    pending = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Restaurant rejected the order"},
    )
    assert pending.status_code == 202
    refund = db_session.scalar(select(Refund))
    assert refund is not None
    assert refund.provider_refund_id is not None
    refund_id = refund.id
    configure_webhook_secret(client)
    processed_body = refund_webhook_body(
        "refund.processed",
        payment_id=payment.provider_payment_id or "",
        refund_id=refund.provider_refund_id,
    )
    processed_event_id = f"evt_{uuid4().hex}"
    processed = post_signed_webhook(
        client,
        processed_body,
        event_id=processed_event_id,
    )
    replay = post_signed_webhook(
        client,
        processed_body,
        event_id=f"evt_{uuid4().hex}",
    )
    assert db_session.scalar(
        select(Payment.id).where(Payment.id == payment_id)
    ) == payment_id
    db_session.expire_all()
    order = db_session.get(Order, order_id)
    payment = db_session.get(Payment, payment_id)
    refund = db_session.get(Refund, refund_id)
    assert order is not None
    assert payment is not None
    assert refund is not None
    assert processed.status_code == 200
    assert replay.status_code == 200
    assert refund.status == RefundStatus.PROCESSED.value
    assert payment.status == PaymentStatus.REFUNDED.value
    assert order.payment_status == PaymentStatus.REFUNDED.value
    assert db_session.scalar(
        select(CommissionLedger.id).where(
            CommissionLedger.refund_id == refund.id,
            CommissionLedger.entry_type == "commission_reversal",
        )
    ) is not None

    failed_body = refund_webhook_body(
        "refund.failed",
        payment_id=payment.provider_payment_id or "",
        refund_id=refund.provider_refund_id,
    )
    late_failure = post_signed_webhook(
        client,
        failed_body,
        event_id=f"evt_{uuid4().hex}",
    )
    db_session.refresh(refund)
    db_session.refresh(payment)
    db_session.refresh(order)
    assert late_failure.status_code == 200
    assert refund.status == RefundStatus.PROCESSED.value
    assert payment.status == PaymentStatus.REFUNDED.value
    assert order.payment_status == PaymentStatus.REFUNDED.value
    assert len(
        db_session.scalars(
            select(CommissionLedger).where(
                CommissionLedger.order_id == order.id,
                CommissionLedger.entry_type == "commission_reversal",
            )
        ).all()
    ) == 1


def test_failed_refund_event_can_be_followed_by_processed_event(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    configure_razorpay_mock(
        client,
        provider_refund_handler(status_value="pending"),
    )
    order, payment, admin_id = create_refund_eligible_order(db_session)
    response = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Restaurant rejected the order"},
    )
    refund = db_session.scalar(select(Refund))
    assert response.status_code == 202
    assert refund is not None
    assert refund.provider_refund_id is not None
    configure_webhook_secret(client)

    for event_type in ("refund.failed", "refund.processed"):
        body = refund_webhook_body(
            event_type,
            payment_id=payment.provider_payment_id or "",
            refund_id=refund.provider_refund_id,
        )
        event_response = post_signed_webhook(
            client,
            body,
            event_id=f"evt_{uuid4().hex}",
        )
        assert event_response.status_code == 200

    db_session.refresh(order)
    db_session.refresh(payment)
    db_session.refresh(refund)
    assert refund.status == RefundStatus.PROCESSED.value
    assert payment.status == PaymentStatus.REFUNDED.value
    assert order.payment_status == PaymentStatus.REFUNDED.value
    assert len(
        db_session.scalars(
            select(CommissionLedger).where(
                CommissionLedger.order_id == order.id,
                CommissionLedger.entry_type == "commission_reversal",
            )
        ).all()
    ) == 1


def test_refund_webhook_mismatch_is_reconciliation_only(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    configure_razorpay_mock(
        client,
        provider_refund_handler(status_value="pending"),
    )
    order, payment, admin_id = create_refund_eligible_order(db_session)
    response = client.post(
        f"/admin/orders/{order.id}/refund",
        headers=bearer(token_factory(admin_id)),
        json={"reason": "Restaurant rejected the order"},
    )
    refund = db_session.scalar(select(Refund))
    assert response.status_code == 202
    assert refund is not None
    assert refund.provider_refund_id is not None
    configure_webhook_secret(client)
    mismatch = post_signed_webhook(
        client,
        refund_webhook_body(
            "refund.processed",
            payment_id=payment.provider_payment_id or "",
            refund_id=refund.provider_refund_id,
            amount=999,
        ),
        event_id=f"evt_{uuid4().hex}",
    )
    db_session.refresh(order)
    db_session.refresh(payment)
    db_session.refresh(refund)
    event_record = db_session.scalar(
        select(RazorpayWebhookEvent).order_by(
            RazorpayWebhookEvent.received_at.desc()
        )
    )
    assert mismatch.status_code == 200
    assert event_record is not None
    assert event_record.outcome == RazorpayWebhookOutcome.RECONCILIATION_REQUIRED.value
    assert refund.status == RefundStatus.PENDING.value
    assert payment.status == PaymentStatus.SUCCESS.value
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert db_session.scalars(
        select(CommissionLedger).where(
            CommissionLedger.order_id == order.id,
            CommissionLedger.entry_type == "commission_reversal",
        )
    ).all() == []


def test_duplicate_refund_webhook_event_is_durable_and_idempotent(
    tmp_path: Path,
    token_factory: Callable[..., str],
) -> None:
    app, engine, session_factory = create_file_backed_webhook_app(
        tmp_path / "refund-webhook-replay.sqlite",
    )
    try:
        with session_factory() as setup_session:
            order, payment, admin_id = create_refund_eligible_order(setup_session)
            order_id = order.id
            payment_id = payment.id
            provider_payment_id = payment.provider_payment_id or ""

        with TestClient(app) as test_client:
            configure_razorpay_mock(
                test_client,
                provider_refund_handler(status_value="pending"),
            )
            pending = test_client.post(
                f"/admin/orders/{order_id}/refund",
                headers=bearer(token_factory(admin_id)),
                json={"reason": "Restaurant rejected the order"},
            )
            assert pending.status_code == 202
            refund_id = UUID(pending.json()["id"])
            with session_factory() as read_session:
                refund = read_session.get(Refund, refund_id)
                assert refund is not None
                refund_provider_id = refund.provider_refund_id
            assert refund_provider_id is not None

            configure_webhook_secret(test_client)
            event_body = refund_webhook_body(
                "refund.processed",
                payment_id=provider_payment_id,
                refund_id=refund_provider_id,
            )
            event_id = f"evt_{uuid4().hex}"
            first = post_signed_webhook(
                test_client,
                event_body,
                event_id=event_id,
            )
            replay = post_signed_webhook(
                test_client,
                event_body,
                event_id=event_id,
            )

        with session_factory() as verify_session:
            refund = verify_session.get(Refund, refund_id)
            payment = verify_session.get(Payment, payment_id)
            order = verify_session.get(Order, order_id)
            events = verify_session.scalars(
                select(RazorpayWebhookEvent).where(
                    RazorpayWebhookEvent.event_id == event_id
                )
            ).all()
            reversals = verify_session.scalars(
                select(CommissionLedger).where(
                    CommissionLedger.order_id == order_id,
                    CommissionLedger.entry_type == "commission_reversal",
                )
            ).all()
            assert first.status_code == replay.status_code == 200
            assert refund is not None
            assert payment is not None
            assert order is not None
            assert refund.status == RefundStatus.PROCESSED.value
            assert payment.status == PaymentStatus.REFUNDED.value
            assert order.payment_status == PaymentStatus.REFUNDED.value
            assert len(events) == 1
            assert len(reversals) == 1
    finally:
        engine.dispose()


def test_refund_speed_change_event_is_persisted_and_ignored(
    client: TestClient,
    db_session: Session,
) -> None:
    configure_webhook_secret(client)
    refund_id = f"rfnd_{uuid4().hex}"
    response = post_signed_webhook(
        client,
        refund_webhook_body(
            "refund.speed_changed",
            payment_id=f"pay_refund_{uuid4().hex}",
            refund_id=refund_id,
        ),
        event_id=f"evt_{uuid4().hex}",
    )

    event_record = db_session.scalar(select(RazorpayWebhookEvent))
    assert response.status_code == 200
    assert event_record is not None
    assert event_record.outcome == RazorpayWebhookOutcome.IGNORED.value
    assert event_record.provider_refund_id == refund_id
    assert db_session.scalars(select(Refund)).all() == []


def add_member_to_order(
    db_session: Session,
    order: Order,
    *,
    role: str,
) -> UUID:
    user_id = uuid4()
    add_profile(db_session, user_id)
    db_session.add(
        RestaurantMember(
            restaurant_id=order.restaurant_id,
            user_id=user_id,
            role=role,
        )
    )
    db_session.commit()
    return user_id


@pytest.mark.parametrize(
    "role",
    [
        RestaurantMemberRole.OWNER.value,
        RestaurantMemberRole.MANAGER.value,
        RestaurantMemberRole.STAFF.value,
    ],
)
def test_restaurant_members_can_view_paid_order_safely(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    role: str,
) -> None:
    order, _payment, _admin_id = create_refund_eligible_order(db_session)
    customer = db_session.get(Profile, order.customer_id)
    assert customer is not None
    customer.phone = "+919876543210"
    customer.verified_phone = "+919876543210"
    order.order_location_type = "outside"
    order.customer_location = "Opposite East Gate, College Road"
    db_session.commit()
    member_id = add_member_to_order(db_session, order, role=role)

    response = client.get(
        f"/restaurants/{order.restaurant_id}/orders",
        headers=bearer(token_factory(member_id)),
    )

    assert response.status_code == 200
    assert [entry["id"] for entry in response.json()] == [str(order.id)]
    order_json = response.json()[0]
    assert order_json["payment_status"] == PaymentStatus.SUCCESS.value
    assert order_json["order_location_type"] == "outside"
    assert order_json["customer_location"] == "Opposite East Gate, College Road"
    assert set(order_json) == {
        "id",
        "order_number",
        "restaurant_id",
        "subtotal",
        "commission_bps",
        "commission_amount",
        "restaurant_amount",
        "total_amount",
        "order_status",
        "payment_status",
        "order_location_type",
        "customer_location",
        "special_instructions",
        "created_at",
        "updated_at",
        "paid_at",
        "acceptance_deadline_at",
        "cancellation_reason",
        "pickup_expires_at",
        "pickup_redeemed_at",
        "pickup_locked_until",
        "pickup_disabled_at",
        "pickup_failed_attempts",
        "pickup_reissued_at",
        "pickup_reissue_count",
        "pickup_bypassed_at",
        "pickup_otp_required",
        "items",
    }
    assert "+919876543210" not in response.text
    assert "provider_payment_id" not in response.text
    assert "refund_id" not in response.text
    assert "code_hash" not in response.text
    detail = client.get(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}",
        headers=bearer(token_factory(member_id)),
    )
    assert detail.status_code == 200
    assert detail.json() == order_json


def test_nonmember_cannot_view_restaurant_orders(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, _payment, _admin_id = create_refund_eligible_order(db_session)
    nonmember_id = uuid4()
    add_profile(db_session, nonmember_id)

    response = client.get(
        f"/restaurants/{order.restaurant_id}/orders",
        headers=bearer(token_factory(nonmember_id)),
    )

    assert response.status_code == 404


def test_unapproved_restaurant_cannot_access_orders(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, _payment, _admin_id = create_refund_eligible_order(db_session)
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.OWNER.value,
    )
    restaurant = db_session.get(Restaurant, order.restaurant_id)
    assert restaurant is not None
    restaurant.status = RestaurantStatus.SUSPENDED.value
    db_session.commit()

    response = client.get(
        f"/restaurants/{order.restaurant_id}/orders",
        headers=bearer(token_factory(member_id)),
    )

    assert response.status_code == 403


def test_restaurant_member_cannot_view_another_restaurants_order(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    own_order, _own_payment, _admin_id = create_refund_eligible_order(db_session)
    other_order, _other_payment, _other_admin_id = create_refund_eligible_order(
        db_session
    )
    member_id = add_member_to_order(
        db_session,
        own_order,
        role=RestaurantMemberRole.MANAGER.value,
    )

    response = client.get(
        f"/restaurants/{own_order.restaurant_id}/orders/{other_order.id}",
        headers=bearer(token_factory(member_id)),
    )

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("attempt_status", "order_payment_status", "order_status"),
    [
        (
            PaymentStatus.PENDING.value,
            PaymentStatus.PENDING.value,
            OrderStatus.PENDING_ACCEPTANCE.value,
        ),
        (
            PaymentStatus.FAILED.value,
            PaymentStatus.FAILED.value,
            OrderStatus.PENDING_ACCEPTANCE.value,
        ),
        (
            PaymentStatus.EXPIRED.value,
            PaymentStatus.FAILED.value,
            OrderStatus.EXPIRED.value,
        ),
        (
            PaymentStatus.LATE_CAPTURED.value,
            PaymentStatus.RECONCILIATION_REQUIRED.value,
            OrderStatus.EXPIRED.value,
        ),
        (
            PaymentStatus.SUCCESS.value,
            PaymentStatus.RECONCILIATION_REQUIRED.value,
            OrderStatus.PENDING_ACCEPTANCE.value,
        ),
        (
            PaymentStatus.REFUNDED.value,
            PaymentStatus.REFUNDED.value,
            OrderStatus.REJECTED.value,
        ),
    ],
)
def test_restaurant_order_inbox_excludes_ineligible_payment_states(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    attempt_status: str,
    order_payment_status: str,
    order_status: str,
) -> None:
    order, payment, _admin_id = create_refund_eligible_order(db_session)
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )
    order.payment_status = order_payment_status
    order.order_status = order_status
    payment.status = attempt_status
    db_session.commit()

    response = client.get(
        f"/restaurants/{order.restaurant_id}/orders",
        headers=bearer(token_factory(member_id)),
    )

    assert response.status_code == 200
    assert response.json() == []


def test_restaurant_order_inbox_requires_matching_captured_payment(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, payment, _admin_id = create_refund_eligible_order(db_session)
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )
    payment.provider_amount = Decimal("9.99")
    db_session.commit()

    response = client.get(
        f"/restaurants/{order.restaurant_id}/orders",
        headers=bearer(token_factory(member_id)),
    )

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize(
    "role",
    [
        RestaurantMemberRole.OWNER.value,
        RestaurantMemberRole.MANAGER.value,
        RestaurantMemberRole.STAFF.value,
    ],
)
def test_restaurant_members_can_accept_and_start_preparation(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    role: str,
) -> None:
    order, _payment, _admin_id = create_refund_eligible_order(db_session)
    member_id = add_member_to_order(db_session, order, role=role)
    headers = bearer(token_factory(member_id))

    accepted = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/accept",
        headers=headers,
    )
    preparing = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/preparing",
        headers=headers,
    )

    assert accepted.status_code == 200
    assert accepted.json()["order_status"] == OrderStatus.ACCEPTED.value
    assert preparing.status_code == 200
    assert preparing.json()["order_status"] == OrderStatus.PREPARING.value
    history = db_session.scalars(
        select(OrderStatusHistory)
        .where(OrderStatusHistory.order_id == order.id)
        .order_by(OrderStatusHistory.created_at, OrderStatusHistory.id)
    ).all()
    assert {
        entry.new_status: (entry.old_status, entry.changed_by)
        for entry in history
    } == {
        OrderStatus.ACCEPTED.value: (
            OrderStatus.PENDING_ACCEPTANCE.value,
            member_id,
        ),
        OrderStatus.PREPARING.value: (
            OrderStatus.ACCEPTED.value,
            member_id,
        ),
    }


@pytest.mark.parametrize(
    ("current_status", "expected_previous_status"),
    [
        (OrderStatus.ACCEPTED.value, OrderStatus.ACCEPTED.value),
        (OrderStatus.PREPARING.value, OrderStatus.PREPARING.value),
    ],
)
@pytest.mark.parametrize(
    "role",
    [
        RestaurantMemberRole.OWNER.value,
        RestaurantMemberRole.MANAGER.value,
        RestaurantMemberRole.STAFF.value,
    ],
)
def test_restaurant_members_can_mark_eligible_orders_ready(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    current_status: str,
    expected_previous_status: str,
    role: str,
) -> None:
    order, _payment, _admin_id = create_refund_eligible_order(db_session)
    member_id = add_member_to_order(db_session, order, role=role)
    order.order_status = current_status
    db_session.commit()

    response = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
        headers=bearer(token_factory(member_id)),
    )

    db_session.refresh(order)
    history = db_session.scalars(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)
    ).all()
    assert response.status_code == 200
    assert response.json()["order_status"] == OrderStatus.READY_FOR_PICKUP.value
    assert response.json()["payment_status"] == PaymentStatus.SUCCESS.value
    assert set(response.json()) == {
        "id",
        "order_number",
        "restaurant_id",
        "subtotal",
        "commission_bps",
        "commission_amount",
        "restaurant_amount",
        "total_amount",
        "order_status",
        "payment_status",
        "order_location_type",
        "customer_location",
        "special_instructions",
        "created_at",
        "updated_at",
        "paid_at",
        "acceptance_deadline_at",
        "cancellation_reason",
        "pickup_expires_at",
        "pickup_redeemed_at",
        "pickup_locked_until",
        "pickup_disabled_at",
        "pickup_failed_attempts",
        "pickup_reissued_at",
        "pickup_reissue_count",
        "pickup_bypassed_at",
        "pickup_otp_required",
        "items",
    }
    assert order.order_status == OrderStatus.READY_FOR_PICKUP.value
    assert len(history) == 1
    assert history[0].old_status == expected_previous_status
    assert history[0].new_status == OrderStatus.READY_FOR_PICKUP.value
    assert history[0].changed_by == member_id


@pytest.mark.parametrize(
    ("attempt_status", "order_payment_status", "provider_amount"),
    [
        (
            PaymentStatus.PENDING.value,
            PaymentStatus.PENDING.value,
            Decimal("10.00"),
        ),
        (
            PaymentStatus.FAILED.value,
            PaymentStatus.FAILED.value,
            Decimal("10.00"),
        ),
        (
            PaymentStatus.EXPIRED.value,
            PaymentStatus.FAILED.value,
            Decimal("10.00"),
        ),
        (
            PaymentStatus.LATE_CAPTURED.value,
            PaymentStatus.RECONCILIATION_REQUIRED.value,
            Decimal("10.00"),
        ),
        (
            PaymentStatus.SUCCESS.value,
            PaymentStatus.RECONCILIATION_REQUIRED.value,
            Decimal("10.00"),
        ),
        (
            PaymentStatus.REFUNDED.value,
            PaymentStatus.REFUNDED.value,
            Decimal("10.00"),
        ),
        (
            PaymentStatus.SUCCESS.value,
            PaymentStatus.SUCCESS.value,
            Decimal("9.99"),
        ),
    ],
)
def test_ready_transition_rejects_ineligible_payment_states(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    attempt_status: str,
    order_payment_status: str,
    provider_amount: Decimal,
) -> None:
    order, payment, _admin_id = create_refund_eligible_order(db_session)
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )
    order.order_status = OrderStatus.ACCEPTED.value
    order.payment_status = order_payment_status
    payment.status = attempt_status
    payment.provider_amount = provider_amount
    db_session.commit()

    response = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
        headers=bearer(token_factory(member_id)),
    )

    db_session.refresh(order)
    assert response.status_code == 409
    assert order.order_status == OrderStatus.ACCEPTED.value
    assert db_session.scalars(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)
    ).all() == []


def test_ready_transition_rejects_cross_restaurant_and_repeated_actions(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, _payment, _admin_id = create_refund_eligible_order(db_session)
    other_order, _other_payment, _other_admin = create_refund_eligible_order(
        db_session
    )
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.MANAGER.value,
    )
    headers = bearer(token_factory(member_id))

    invalid_ready = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
        headers=headers,
    )
    assert invalid_ready.status_code == 409
    order.order_status = OrderStatus.ACCEPTED.value
    db_session.commit()

    cross_restaurant = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{other_order.id}/ready",
        headers=headers,
    )
    first_ready = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
        headers=headers,
    )
    repeated_ready = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
        headers=headers,
    )

    assert cross_restaurant.status_code == 404
    assert first_ready.status_code == 200
    assert repeated_ready.status_code == 409
    history = db_session.scalars(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)
    ).all()
    assert len(history) == 1
    assert history[0].old_status == OrderStatus.ACCEPTED.value
    assert history[0].new_status == OrderStatus.READY_FOR_PICKUP.value
    assert history[0].changed_by == member_id


def test_invalid_order_transitions_are_rejected(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _settings = configure_razorpay_mock(
        client,
        provider_refund_handler(),
    )
    order, _payment, _admin_id = create_refund_eligible_order(db_session)
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )
    response = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/preparing",
        headers=bearer(token_factory(member_id)),
    )

    assert response.status_code == 409
    assert requests == []
    assert db_session.scalars(select(Refund)).all() == []
    arbitrary_status = client.patch(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}",
        headers=bearer(token_factory(member_id)),
        json={"order_status": "completed"},
    )
    assert arbitrary_status.status_code == 405


@pytest.mark.parametrize("current_status", [
    OrderStatus.ACCEPTED.value,
    OrderStatus.PREPARING.value,
])
def test_restaurant_cannot_reject_after_acceptance(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    current_status: str,
) -> None:
    requests, _settings = configure_razorpay_mock(
        client,
        provider_refund_handler(),
    )
    order, _payment, _admin_id = create_refund_eligible_order(db_session)
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )
    order.order_status = current_status
    db_session.commit()

    response = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reject",
        headers=bearer(token_factory(member_id)),
        json={"reason": "Not available"},
    )

    assert response.status_code == 409
    assert requests == []
    assert db_session.scalars(select(Refund)).all() == []


def test_staff_rejection_uses_shared_full_refund_service_safely(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _settings = configure_razorpay_mock(
        client,
        provider_refund_handler(status_value="pending"),
    )
    order, payment, _admin_id = create_refund_eligible_order(db_session)
    staff_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )

    response = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reject",
        headers=bearer(token_factory(staff_id)),
        json={"reason": "The shop cannot fulfil this order"},
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    refund = db_session.scalar(select(Refund).where(Refund.order_id == order.id))
    assert response.status_code == 202
    assert response.json()["order_status"] == OrderStatus.REJECTED.value
    assert response.json()["payment_status"] == PaymentStatus.SUCCESS.value
    assert "provider_refund_id" not in response.text
    assert "provider_idempotency_key" not in response.text
    assert "provider_error_code" not in response.text
    assert refund is not None
    assert refund.reason == "The shop cannot fulfil this order"
    assert refund.initiated_by == staff_id
    assert refund.status == RefundStatus.PENDING.value
    assert payment.status == PaymentStatus.SUCCESS.value
    history = db_session.scalars(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)
    ).all()
    assert len(history) == 1
    assert history[0].old_status == OrderStatus.PENDING_ACCEPTANCE.value
    assert history[0].new_status == OrderStatus.REJECTED.value
    assert history[0].changed_by == staff_id
    assert len(requests) == 1
    assert json.loads(requests[0].content) == {"amount": 1000}

    duplicate = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reject",
        headers=bearer(token_factory(staff_id)),
        json={"reason": "Repeated"},
    )
    assert duplicate.status_code == 409
    assert len(requests) == 1
    assert len(db_session.scalars(select(Refund)).all()) == 1


def test_staff_rejection_rejects_client_controlled_refund_fields(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _settings = configure_razorpay_mock(
        client,
        provider_refund_handler(),
    )
    order, _payment, _admin_id = create_refund_eligible_order(db_session)
    staff_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )

    response = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reject",
        headers=bearer(token_factory(staff_id)),
        json={"reason": "Not available", "amount": "0.01"},
    )

    assert response.status_code == 422
    assert requests == []
    assert db_session.scalars(select(Refund)).all() == []
    assert order.order_status == OrderStatus.PENDING_ACCEPTANCE.value


def test_staff_rejection_requires_verified_captured_payment(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _settings = configure_razorpay_mock(
        client,
        provider_refund_handler(),
    )
    order, payment, _admin_id = create_refund_eligible_order(db_session)
    staff_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )
    payment.provider_amount = Decimal("9.99")
    db_session.commit()

    response = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reject",
        headers=bearer(token_factory(staff_id)),
        json={"reason": "Not available"},
    )

    assert response.status_code == 409
    assert requests == []
    assert db_session.scalars(select(Refund)).all() == []
    assert order.order_status == OrderStatus.PENDING_ACCEPTANCE.value


def test_staff_rejection_does_not_claim_failed_refund_was_processed(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    requests, _settings = configure_razorpay_mock(
        client,
        lambda _request: httpx.Response(400, json={"error": "provider details"}),
    )
    order, payment, _admin_id = create_refund_eligible_order(db_session)
    staff_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )

    response = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reject",
        headers=bearer(token_factory(staff_id)),
        json={"reason": "Not available"},
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    refund = db_session.scalar(select(Refund).where(Refund.order_id == order.id))
    assert response.status_code == 502
    assert response.json()["order_status"] == OrderStatus.REJECTED.value
    assert response.json()["payment_status"] == PaymentStatus.SUCCESS.value
    assert "provider details" not in response.text
    assert refund is not None
    assert refund.status == RefundStatus.FAILED.value
    assert payment.status == PaymentStatus.SUCCESS.value
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert len(requests) == 1


def test_staff_rejection_preserves_pending_state_after_ambiguous_provider_result(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    def timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("simulated provider timeout")

    requests, _settings = configure_razorpay_mock(client, timeout_handler)
    order, payment, _admin_id = create_refund_eligible_order(db_session)
    staff_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )

    response = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reject",
        headers=bearer(token_factory(staff_id)),
        json={"reason": "Not available"},
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    refund = db_session.scalar(select(Refund).where(Refund.order_id == order.id))
    assert response.status_code == 202
    assert refund is not None
    assert refund.status == RefundStatus.PENDING.value
    assert order.order_status == OrderStatus.REJECTED.value
    assert order.payment_status == PaymentStatus.SUCCESS.value
    assert payment.status == PaymentStatus.SUCCESS.value
    assert len(requests) == 1


def test_staff_rejection_processed_webhook_posts_one_commission_reversal(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    configure_razorpay_mock(
        client,
        provider_refund_handler(status_value="pending"),
    )
    order, payment, _admin_id = create_refund_eligible_order(db_session)
    staff_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )
    pending = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reject",
        headers=bearer(token_factory(staff_id)),
        json={"reason": "Not available"},
    )
    refund = db_session.scalar(select(Refund).where(Refund.order_id == order.id))
    assert pending.status_code == 202
    assert refund is not None
    assert refund.provider_refund_id is not None

    configure_webhook_secret(client)
    processed = post_signed_webhook(
        client,
        refund_webhook_body(
            "refund.processed",
            payment_id=payment.provider_payment_id or "",
            refund_id=refund.provider_refund_id,
        ),
        event_id=f"evt_{uuid4().hex}",
    )

    db_session.refresh(order)
    db_session.refresh(payment)
    db_session.refresh(refund)
    reversals = db_session.scalars(
        select(CommissionLedger).where(
            CommissionLedger.refund_id == refund.id,
            CommissionLedger.entry_type == "commission_reversal",
        )
    ).all()
    assert processed.status_code == 200
    assert refund.status == RefundStatus.PROCESSED.value
    assert payment.status == PaymentStatus.REFUNDED.value
    assert order.payment_status == PaymentStatus.REFUNDED.value
    assert len(reversals) == 1


def test_restaurant_staff_cannot_use_admin_refund_management(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    configure_razorpay_mock(client, provider_refund_handler())
    order, _payment, _admin_id = create_refund_eligible_order(db_session)
    staff_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )
    rejected = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reject",
        headers=bearer(token_factory(staff_id)),
        json={"reason": "Not available"},
    )
    refund = db_session.scalar(select(Refund).where(Refund.order_id == order.id))
    assert rejected.status_code == 202
    assert refund is not None

    retry = client.post(
        f"/admin/refunds/{refund.id}/retry",
        headers=bearer(token_factory(staff_id)),
    )
    detail = client.get(
        f"/admin/refunds/{refund.id}",
        headers=bearer(token_factory(staff_id)),
    )

    assert retry.status_code == 403
    assert detail.status_code == 403


def test_pickup_code_lifecycle_customer_retrieval_and_isolation(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, _payment, _admin_id = create_refund_eligible_order(
        db_session,
        total_amount=Decimal("100.00"),
    )
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )
    other_customer_id = uuid4()
    add_profile(db_session, other_customer_id, role="customer")
    outsider_id = uuid4()
    add_profile(db_session, outsider_id, role="customer")

    customer = db_session.get(Profile, order.customer_id)
    assert customer is not None
    customer.phone = "+919876543210"
    customer.verified_phone = "+919876543210"
    order.order_location_type = "campus"
    order.customer_location = "Hostel H1, Room 204"
    db_session.commit()

    before_ready = client.get(
        f"/orders/{order.id}/pickup-code",
        headers=bearer(token_factory(order.customer_id)),
    )
    assert before_ready.status_code == 200
    assert before_ready.json()["pickup_code"] is None
    assert db_session.scalar(
        select(PickupVerification).where(PickupVerification.order_id == order.id)
    ) is None

    accepted = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/accept",
        headers=bearer(token_factory(member_id)),
    )
    assert accepted.status_code == 200
    assert accepted.json()["order_status"] == OrderStatus.ACCEPTED.value

    preparing = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/preparing",
        headers=bearer(token_factory(member_id)),
    )
    assert preparing.status_code == 200
    assert preparing.json()["order_status"] == OrderStatus.PREPARING.value

    ready = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
        headers=bearer(token_factory(member_id)),
    )
    assert ready.status_code == 200
    ready_payload = ready.json()
    assert ready_payload["order_status"] == OrderStatus.READY_FOR_PICKUP.value
    assert ready_payload["pickup_expires_at"] is not None
    assert ready_payload["pickup_redeemed_at"] is None
    assert ready_payload["pickup_locked_until"] is None
    assert "pickup_code" not in ready_payload
    assert "code_hash" not in ready.text
    assert "code_ciphertext" not in ready.text
    assert "+919876543210" not in ready.text

    verification = db_session.scalar(
        select(PickupVerification).where(PickupVerification.order_id == order.id)
    )
    assert verification is not None
    decrypted_code = decrypt_pickup_code(
        order.id, verification.code_ciphertext, get_settings()
    )
    assert len(decrypted_code) == 4
    assert decrypted_code.isdigit()
    assert verification.code_hash != decrypted_code
    assert verification.code_ciphertext != decrypted_code
    assert verification.failed_attempts == 0
    assert verification.redeemed_at is None
    assert verification.verified_by is None

    # Restaurant detail and list endpoints also never leak pickup_code or customer phone.
    rest_list = client.get(
        f"/restaurants/{order.restaurant_id}/orders",
        headers=bearer(token_factory(member_id)),
    )
    assert rest_list.status_code == 200
    assert decrypted_code not in rest_list.text
    assert "pickup_code" not in rest_list.text
    assert "+919876543210" not in rest_list.text

    rest_detail = client.get(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}",
        headers=bearer(token_factory(member_id)),
    )
    assert rest_detail.status_code == 200
    assert decrypted_code not in rest_detail.text
    assert "pickup_code" not in rest_detail.text

    # Customer sees the active 4-digit code across mine, detail, and /pickup-code.
    my_orders = client.get(
        "/orders/mine",
        headers=bearer(token_factory(order.customer_id)),
    )
    assert my_orders.status_code == 200
    assert my_orders.json()[0]["pickup_code"] == decrypted_code

    my_detail = client.get(
        f"/orders/{order.id}",
        headers=bearer(token_factory(order.customer_id)),
    )
    assert my_detail.status_code == 200
    assert my_detail.json()["pickup_code"] == decrypted_code
    assert my_detail.json()["pickup_code_expires_at"] is not None

    my_code = client.get(
        f"/orders/{order.id}/pickup-code",
        headers=bearer(token_factory(order.customer_id)),
    )
    assert my_code.status_code == 200
    assert my_code.json() == {
        "order_id": str(order.id),
        "order_number": order.order_number,
        "order_status": OrderStatus.READY_FOR_PICKUP.value,
        "pickup_otp_required": True,
        "pickup_code": decrypted_code,
        "expires_at": my_code.json()["expires_at"],
        "redeemed_at": None,
        "disabled": False,
        "reissued_at": None,
    }

    # Unrelated customers cannot inspect order or pickup code.
    assert (
        client.get(
            f"/orders/{order.id}",
            headers=bearer(token_factory(other_customer_id)),
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/orders/{order.id}/pickup-code",
            headers=bearer(token_factory(other_customer_id)),
        ).status_code
        == 404
    )
    assert (
        client.get(
            "/orders/mine",
            headers=bearer(token_factory(other_customer_id)),
        ).json()
        == []
    )

    # Non-member cannot verify pickup; malformed input is rejected.
    assert (
        client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
            headers=bearer(token_factory(outsider_id)),
            json={"pickup_code": decrypted_code},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
            headers=bearer(token_factory(member_id)),
            json={"pickup_code": "12ab"},
        ).status_code
        == 422
    )


@pytest.mark.parametrize(
    "role",
    [
        RestaurantMemberRole.OWNER.value,
        RestaurantMemberRole.MANAGER.value,
        RestaurantMemberRole.STAFF.value,
    ],
)
def test_pickup_verification_completes_order_for_restaurant_members(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    role: str,
) -> None:
    order, _payment, _admin_id = create_refund_eligible_order(
        db_session,
        total_amount=Decimal("100.00"),
    )
    member_id = add_member_to_order(db_session, order, role=role)
    order.order_status = OrderStatus.ACCEPTED.value
    db_session.commit()
    ready = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
        headers=bearer(token_factory(member_id)),
    )
    assert ready.status_code == 200

    verification = db_session.scalar(
        select(PickupVerification).where(PickupVerification.order_id == order.id)
    )
    assert verification is not None
    code = decrypt_pickup_code(order.id, verification.code_ciphertext, get_settings())

    verified = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(member_id)),
        json={"pickup_code": code},
    )
    assert verified.status_code == 200
    assert verified.json()["order_status"] == OrderStatus.COMPLETED.value
    assert verified.json()["pickup_redeemed_at"] is not None

    db_session.refresh(order)
    db_session.refresh(verification)
    assert order.order_status == OrderStatus.COMPLETED.value
    assert verification.redeemed_at is not None
    assert verification.verified_by == member_id

    history = db_session.scalars(
        select(OrderStatusHistory)
        .where(OrderStatusHistory.order_id == order.id)
        .order_by(OrderStatusHistory.created_at)
    ).all()
    assert history[-1].old_status == OrderStatus.READY_FOR_PICKUP.value
    assert history[-1].new_status == OrderStatus.COMPLETED.value
    assert history[-1].changed_by == member_id

    # Redeemed pickup code is hidden from customer active-code retrieval and cannot be reused.
    customer_code = client.get(
        f"/orders/{order.id}/pickup-code",
        headers=bearer(token_factory(order.customer_id)),
    )
    assert customer_code.status_code == 200
    assert customer_code.json()["pickup_code"] is None
    assert customer_code.json()["redeemed_at"] is not None

    repeated = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(member_id)),
        json={"pickup_code": code},
    )
    assert repeated.status_code == 409


def test_pickup_verification_rejects_expired_and_unapproved_requests(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, _payment, _admin_id = create_refund_eligible_order(
        db_session,
        total_amount=Decimal("100.00"),
    )
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.MANAGER.value,
    )
    order.order_status = OrderStatus.PREPARING.value
    db_session.commit()
    db_session.get_bind().commit()
    assert (
        client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
            headers=bearer(token_factory(member_id)),
        ).status_code
        == 200
    )
    verification = db_session.scalar(
        select(PickupVerification).where(PickupVerification.order_id == order.id)
    )
    assert verification is not None
    code = decrypt_pickup_code(order.id, verification.code_ciphertext, get_settings())

    verification.expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.commit()

    expired_attempt = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(member_id)),
        json={"pickup_code": code},
    )
    assert expired_attempt.status_code == 409
    assert expired_attempt.json()["detail"] == "Pickup code has expired."
    db_session.refresh(order)
    assert order.order_status == OrderStatus.READY_FOR_PICKUP.value

    customer_code = client.get(
        f"/orders/{order.id}/pickup-code",
        headers=bearer(token_factory(order.customer_id)),
    )
    assert customer_code.status_code == 200
    assert customer_code.json()["pickup_code"] is None

    restaurant = db_session.get(Restaurant, order.restaurant_id)
    assert restaurant is not None
    restaurant.status = RestaurantStatus.SUSPENDED.value
    db_session.commit()
    unapproved = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(member_id)),
        json={"pickup_code": code},
    )
    assert unapproved.status_code == 403


def test_pickup_verification_cumulatively_disables_and_reissue_restores_fresh_budget(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    order, _payment, _admin_id = create_refund_eligible_order(
        db_session,
        total_amount=Decimal("100.00"),
    )
    owner_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.OWNER.value,
    )
    order.order_status = OrderStatus.ACCEPTED.value
    db_session.commit()
    assert (
        client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
            headers=bearer(token_factory(owner_id)),
        ).status_code
        == 200
    )
    verification = db_session.scalar(
        select(PickupVerification).where(PickupVerification.order_id == order.id)
    )
    assert verification is not None
    original_code = decrypt_pickup_code(
        order.id, verification.code_ciphertext, get_settings()
    )
    wrong_code = "0001" if original_code != "0001" else "0002"

    for _attempt in range(get_settings().pickup_code_max_attempts - 1):
        wrong = client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
            headers=bearer(token_factory(owner_id)),
            json={"pickup_code": wrong_code},
        )
        assert wrong.status_code == 400
        assert wrong.json()["detail"] == "Invalid pickup code."

    fifth = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(owner_id)),
        json={"pickup_code": wrong_code},
    )
    assert fifth.status_code == 429

    # Waiting more than 15 minutes does NOT reset failed_attempts or re-enable the disabled code.
    db_session.refresh(verification)
    assert verification.failed_attempts == get_settings().pickup_code_max_attempts
    assert verification.disabled_at is not None
    verification.locked_until = datetime.now(timezone.utc) - timedelta(hours=2)
    db_session.commit()

    still_blocked_valid = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(owner_id)),
        json={"pickup_code": original_code},
    )
    assert still_blocked_valid.status_code == 429
    db_session.refresh(verification)
    assert verification.failed_attempts == get_settings().pickup_code_max_attempts

    # Customer endpoint hides disabled code and signals disabled=True.
    disabled_customer_code = client.get(
        f"/orders/{order.id}/pickup-code",
        headers=bearer(token_factory(order.customer_id)),
    )
    assert disabled_customer_code.status_code == 200
    assert disabled_customer_code.json()["pickup_code"] is None
    assert disabled_customer_code.json()["disabled"] is True

    # Owner reissues a replacement code; old code remains permanently invalid, new code gets a fresh budget.
    reissued = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reissue-pickup-code",
        headers=bearer(token_factory(owner_id)),
    )
    assert reissued.status_code == 200
    reissued_payload = reissued.json()
    assert reissued_payload["order_status"] == OrderStatus.READY_FOR_PICKUP.value
    assert reissued_payload["payment_status"] == PaymentStatus.SUCCESS.value
    assert reissued_payload["pickup_disabled_at"] is None
    assert reissued_payload["pickup_failed_attempts"] == 0
    assert reissued_payload["pickup_reissued_at"] is not None
    assert reissued_payload["pickup_reissue_count"] == 1
    assert "pickup_code" not in reissued_payload
    assert "code_hash" not in reissued.text
    assert "code_ciphertext" not in reissued.text

    db_session.refresh(verification)
    replacement_code = decrypt_pickup_code(
        order.id, verification.code_ciphertext, get_settings()
    )
    assert replacement_code != original_code
    assert not any(
        key for key in reissued_payload if "code" in key and "pickup_reissue" not in key and "pickup_failed" not in key and "pickup_disabled" not in key and "pickup_locked" not in key and "pickup_expires" not in key and "pickup_redeemed" not in key
    )
    assert all(
        str(value) != replacement_code for value in reissued_payload.values()
    )

    customer_replacement = client.get(
        f"/orders/{order.id}/pickup-code",
        headers=bearer(token_factory(order.customer_id)),
    )
    assert customer_replacement.status_code == 200
    assert customer_replacement.json()["pickup_code"] == replacement_code
    assert customer_replacement.json()["disabled"] is False
    assert customer_replacement.json()["reissued_at"] is not None

    # Old code must NEVER work again, and consumes one attempt from the fresh budget.
    old_rejected = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(owner_id)),
        json={"pickup_code": original_code},
    )
    assert old_rejected.status_code == 400
    db_session.refresh(verification)
    assert verification.failed_attempts == 1

    # Valid replacement code completes the order cleanly.
    completed = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
        headers=bearer(token_factory(owner_id)),
        json={"pickup_code": replacement_code},
    )
    assert completed.status_code == 200
    assert completed.json()["order_status"] == OrderStatus.COMPLETED.value

    # Completed / redeemed orders cannot reissue pickup codes.
    post_completion_reissue = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reissue-pickup-code",
        headers=bearer(token_factory(owner_id)),
    )
    assert post_completion_reissue.status_code == 409

    events = db_session.scalars(
        select(PickupVerificationEvent)
        .where(PickupVerificationEvent.order_id == order.id)
        .order_by(PickupVerificationEvent.created_at)
    ).all()
    assert [entry.event_type for entry in events] == [
        "issued",
        "disabled",
        "reissued",
        "redeemed",
    ]
    assert events[2].actor_id == owner_id


@pytest.mark.parametrize(
    ("role", "expected_status"),
    [
        (RestaurantMemberRole.OWNER.value, 200),
        (RestaurantMemberRole.MANAGER.value, 200),
        (RestaurantMemberRole.STAFF.value, 403),
    ],
)
def test_pickup_reissuance_role_permissions_and_cross_restaurant_isolation(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    role: str,
    expected_status: int,
) -> None:
    order, _payment, _admin_id = create_refund_eligible_order(
        db_session,
        total_amount=Decimal("100.00"),
    )
    member_id = add_member_to_order(db_session, order, role=role)
    order.order_status = OrderStatus.READY_FOR_PICKUP.value
    verification = PickupVerification(
        order_id=order.id,
        code_hash="hash-initial",
        code_ciphertext="cipher-initial",
        expires_at=datetime.now(timezone.utc) - timedelta(hours=1),
        failed_attempts=0,
    )
    db_session.add(verification)
    db_session.commit()

    # Cross-restaurant owner gets 404.
    other_owner_id = uuid4()
    add_profile(db_session, other_owner_id, role="customer")
    add_restaurant_member(
        db_session,
        other_owner_id,
        role=RestaurantMemberRole.OWNER.value,
    )
    cross_res = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reissue-pickup-code",
        headers=bearer(token_factory(other_owner_id)),
    )
    assert cross_res.status_code == 404

    response = client.post(
        f"/restaurants/{order.restaurant_id}/orders/{order.id}/reissue-pickup-code",
        headers=bearer(token_factory(member_id)),
    )
    assert response.status_code == expected_status
    if expected_status == 200:
        assert "pickup_code" not in response.json()
        db_session.refresh(order)
        assert order.order_status == OrderStatus.READY_FOR_PICKUP.value
        assert order.payment_status == PaymentStatus.SUCCESS.value


def test_pickup_reissuance_is_rate_limited_per_order(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api import restaurant_orders as restaurant_orders_api

    order, _payment, _admin_id = create_refund_eligible_order(
        db_session,
        total_amount=Decimal("100.00"),
    )
    manager_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.MANAGER.value,
    )
    order.order_status = OrderStatus.ACCEPTED.value
    db_session.commit()
    assert (
        client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
            headers=bearer(token_factory(manager_id)),
        ).status_code
        == 200
    )

    tight_settings = Settings(
        supabase_url=SUPABASE_URL,
        pickup_code_reissue_rate_limit_max=2,
        pickup_code_reissue_rate_limit_window_seconds=3600,
    )
    client.app.dependency_overrides[get_settings] = lambda: tight_settings
    monkeypatch.setattr(restaurant_orders_api, "get_settings", lambda: tight_settings)
    try:
        for _ in range(2):
            ok = client.post(
                f"/restaurants/{order.restaurant_id}/orders/{order.id}/reissue-pickup-code",
                headers=bearer(token_factory(manager_id)),
            )
            assert ok.status_code == 200

        blocked = client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/reissue-pickup-code",
            headers=bearer(token_factory(manager_id)),
        )
        assert blocked.status_code == 429
        assert "retry-after" in blocked.headers
    finally:
        client.app.dependency_overrides.pop(get_settings, None)


def test_no_force_complete_or_direct_completion_bypass_exists(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    from app.api import restaurant_orders as restaurant_orders_api

    order, _payment, _admin_id = create_refund_eligible_order(db_session)
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.OWNER.value,
    )
    membership = db_session.scalar(
        select(RestaurantMember).where(
            RestaurantMember.restaurant_id == order.restaurant_id,
            RestaurantMember.user_id == member_id,
        )
    )
    assert membership is not None
    order.order_status = OrderStatus.READY_FOR_PICKUP.value
    db_session.commit()

    assert (
        client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/complete",
            headers=bearer(token_factory(member_id)),
        ).status_code
        == 404
    )

    with pytest.raises(ValueError, match="pickup code verification"):
        restaurant_orders_api._transition_order(
            db_session,
            restaurant_id=order.restaurant_id,
            order_id=order.id,
            membership=membership,
            old_status=OrderStatus.READY_FOR_PICKUP,
            new_status=OrderStatus.COMPLETED,
        )


def test_pickup_code_crypto_fails_closed_without_secret_in_production(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api import restaurant_orders as restaurant_orders_api

    prod_settings = Settings(
        app_env="production",
        supabase_url=SUPABASE_URL,
        pickup_code_secret="",
    )
    with pytest.raises(PickupCodeCryptoError):
        encrypt_pickup_code(uuid4(), "1234", prod_settings)

    order, _payment, _admin_id = create_refund_eligible_order(
        db_session,
        total_amount=Decimal("100.00"),
    )
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.OWNER.value,
    )
    order.order_status = OrderStatus.PREPARING.value
    db_session.commit()
    db_session.get_bind().commit()

    client.app.dependency_overrides[get_settings] = lambda: prod_settings
    monkeypatch.setattr(restaurant_orders_api, "get_settings", lambda: prod_settings)
    try:
        response = client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
            headers=bearer(token_factory(member_id)),
        )
    finally:
        client.app.dependency_overrides.pop(get_settings, None)

    assert response.status_code == 503
    db_session.refresh(order)
    assert order.order_status == OrderStatus.PREPARING.value
    assert db_session.scalar(
        select(PickupVerification).where(PickupVerification.order_id == order.id)
    ) is None


def test_order_endpoints_enforce_pagination_and_no_store_headers(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    first_order, _p1, _admin = create_refund_eligible_order(db_session)
    member_id = add_member_to_order(
        db_session,
        first_order,
        role=RestaurantMemberRole.OWNER.value,
    )
    customer_id = first_order.customer_id
    restaurant_id = first_order.restaurant_id

    for suffix in ("2", "3"):
        extra = Order(
            customer_id=customer_id,
            restaurant_id=restaurant_id,
            order_number=f"BL-PAG-{suffix}-{uuid4().hex[:6]}",
            subtotal=Decimal("20.00"),
            commission_amount=Decimal("1.00"),
            restaurant_amount=Decimal("19.00"),
            total_amount=Decimal("20.00"),
            order_status=OrderStatus.PENDING_ACCEPTANCE.value,
            payment_status=PaymentStatus.SUCCESS.value,
        )
        db_session.add(extra)
        db_session.flush()
        db_session.add(
            Payment(
                order_id=extra.id,
                provider="razorpay",
                provider_order_id=f"order_rzp_{uuid4().hex[:12]}",
                provider_payment_id=f"pay_rzp_{uuid4().hex[:12]}",
                provider_amount=Decimal("20.00"),
                provider_currency="INR",
                amount=Decimal("20.00"),
                currency="INR",
                status=PaymentStatus.SUCCESS.value,
                idempotency_key=f"idem-{uuid4().hex[:12]}",
            )
        )
    db_session.commit()

    page_one = client.get(
        "/orders/mine?limit=2&offset=0",
        headers=bearer(token_factory(customer_id)),
    )
    page_two = client.get(
        "/orders/mine?limit=2&offset=2",
        headers=bearer(token_factory(customer_id)),
    )
    assert page_one.status_code == 200
    assert len(page_one.json()) == 2
    assert page_one.headers["cache-control"] == "no-store, private"
    assert page_one.headers["pragma"] == "no-cache"
    assert page_two.status_code == 200
    assert len(page_two.json()) == 1

    rest_page = client.get(
        f"/restaurants/{restaurant_id}/orders?limit=2&offset=1&order_status=pending_acceptance",
        headers=bearer(token_factory(member_id)),
    )
    assert rest_page.status_code == 200
    assert len(rest_page.json()) == 2
    assert rest_page.headers["cache-control"] == "no-store, private"

    me = client.get("/auth/me", headers=bearer(token_factory(customer_id)))
    assert me.status_code == 200
    assert me.headers["cache-control"] == "no-store, private"

    code_res = client.get(
        f"/orders/{first_order.id}/pickup-code",
        headers=bearer(token_factory(customer_id)),
    )
    assert code_res.status_code == 200
    assert code_res.headers["cache-control"] == "no-store, private"


def test_pickup_endpoints_enforce_rate_limits(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api import orders as orders_api
    from app.api import restaurant_orders as restaurant_orders_api

    order, _payment, _admin_id = create_refund_eligible_order(
        db_session,
        total_amount=Decimal("100.00"),
    )
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.STAFF.value,
    )
    order.order_status = OrderStatus.READY_FOR_PICKUP.value
    db_session.commit()

    tight_settings = Settings(
        supabase_url=SUPABASE_URL,
        pickup_code_read_rate_limit_max=2,
        pickup_verify_rate_limit_max=2,
    )
    client.app.dependency_overrides[get_settings] = lambda: tight_settings
    monkeypatch.setattr(orders_api, "get_settings", lambda: tight_settings)
    monkeypatch.setattr(restaurant_orders_api, "get_settings", lambda: tight_settings)
    try:
        for _ in range(2):
            ok = client.get(
                f"/orders/{order.id}/pickup-code",
                headers=bearer(token_factory(order.customer_id)),
            )
            assert ok.status_code == 200
        limited_read = client.get(
            f"/orders/{order.id}/pickup-code",
            headers=bearer(token_factory(order.customer_id)),
        )
        assert limited_read.status_code == 429
        assert "retry-after" in limited_read.headers

        for _ in range(2):
            verify_res = client.post(
                f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
                headers=bearer(token_factory(member_id)),
                json={"pickup_code": "1234"},
            )
            assert verify_res.status_code == 409
        limited_verify = client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/verify-pickup",
            headers=bearer(token_factory(member_id)),
            json={"pickup_code": "1234"},
        )
        assert limited_verify.status_code == 429
        assert "retry-after" in limited_verify.headers
    finally:
        client.app.dependency_overrides.pop(get_settings, None)


def test_concurrency_retry_recovers_from_deadlock_without_duplicate_history(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sqlalchemy.exc import OperationalError

    order, _payment, _admin_id = create_refund_eligible_order(db_session)
    member_id = add_member_to_order(
        db_session,
        order,
        role=RestaurantMemberRole.OWNER.value,
    )
    order.order_status = OrderStatus.ACCEPTED.value
    db_session.commit()
    db_session.get_bind().commit()

    class _FakeDeadlockOrig(Exception):
        sqlstate = "40P01"

    original_commit = db_session.commit
    attempts = {"count": 0}

    def flaky_commit() -> None:
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise OperationalError("COMMIT", {}, _FakeDeadlockOrig("deadlock detected"))
        original_commit()

    with monkeypatch.context() as scoped_patch:
        scoped_patch.setattr(db_session, "commit", flaky_commit)
        ready = client.post(
            f"/restaurants/{order.restaurant_id}/orders/{order.id}/ready",
            headers=bearer(token_factory(member_id)),
        )

    assert ready.status_code == 200
    assert attempts["count"] == 2
    history = db_session.scalars(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order.id)
    ).all()
    assert len(history) == 1
    assert history[0].new_status == OrderStatus.READY_FOR_PICKUP.value

    # Exhausting all deadlock retries fails safely with 503 and leaves zero new history rows.
    order_two, _p2, _a2 = create_refund_eligible_order(db_session)
    member_two = add_member_to_order(
        db_session,
        order_two,
        role=RestaurantMemberRole.OWNER.value,
    )
    order_two.order_status = OrderStatus.ACCEPTED.value
    db_session.commit()
    db_session.get_bind().commit()

    exhausted_attempts = {"count": 0}

    def always_deadlock() -> None:
        exhausted_attempts["count"] += 1
        raise OperationalError("COMMIT", {}, _FakeDeadlockOrig("deadlock detected"))

    with monkeypatch.context() as scoped_patch:
        scoped_patch.setattr(db_session, "commit", always_deadlock)
        exhausted = client.post(
            f"/restaurants/{order_two.restaurant_id}/orders/{order_two.id}/preparing",
            headers=bearer(token_factory(member_two)),
        )

    assert exhausted.status_code == 503
    assert exhausted.json() == {"detail": "The order is temporarily busy. Please try again."}
    assert exhausted_attempts["count"] > 1
    assert db_session.scalars(
        select(OrderStatusHistory).where(OrderStatusHistory.order_id == order_two.id)
    ).all() == []


def test_main_app_security_headers_and_request_size_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app import main as app_main

    monkeypatch.setattr(
        app_main,
        "get_settings",
        lambda: Settings(max_request_body_bytes=1024),
    )
    limited_app = app_main.create_app()
    with TestClient(limited_app) as limited_client:
        health = limited_client.get("/health")
        assert health.status_code == 200
        assert health.headers["x-content-type-options"] == "nosniff"
        assert health.headers["x-frame-options"] == "DENY"
        assert (
            health.headers["referrer-policy"]
            == "strict-origin-when-cross-origin"
        )

        oversized = limited_client.post(
            "/health",
            content=b"x" * 2048,
            headers={"Content-Type": "application/json"},
        )
        assert oversized.status_code == 413


def test_google_oauth_profile_completion_unverified_phone_and_idempotency(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    profile = add_profile(db_session, user_id)
    profile.full_name = "Asha Rao"
    profile.email = "asha@example.com"
    db_session.commit()

    # Client-supplied verified flags or roles must never grant completion before DB save.
    spoof_token = token_factory(
        user_id,
        additional_claims={"phone_verified": True, "user_metadata": {"role": "admin"}},
    )
    me_before = client.get("/auth/me", headers=bearer(spoof_token))
    assert me_before.status_code == 200
    assert me_before.json()["profile_completed"] is False
    assert me_before.json()["phone_verified"] is False
    assert me_before.json()["role"] == "customer"

    # Invalid Indian mobile numbers and blank fields are rejected.
    for bad_phone in ("1234567890", "98765", "+14155551234", "98765abcde"):
        bad_resp = client.put(
            "/auth/me/profile",
            headers=bearer(spoof_token),
            json={
                "full_name": "Asha Rao",
                "phone": bad_phone,
                "default_location_type": "campus",
                "default_location": "Main Gate",
            },
        )
        assert bad_resp.status_code == 422

    # Valid completion normalizes Indian mobile to +91 without marking it OTP-verified.
    complete_resp = client.put(
        "/auth/me/profile",
        headers=bearer(spoof_token),
        json={
            "full_name": "  Asha   Rao  ",
            "phone": "098765-43210",
            "default_location_type": "campus",
            "default_location": "Hostel 4 Gate",
        },
    )
    assert complete_resp.status_code == 200
    assert complete_resp.headers["cache-control"] == "no-store, private"
    assert complete_resp.headers["pragma"] == "no-cache"
    body = complete_resp.json()
    assert body["full_name"] == "Asha Rao"
    assert body["phone"] == "+919876543210"
    assert body["phone_verified"] is False
    assert body["verified_phone"] is None
    assert body["phone_verified_at"] is None
    assert body["default_location_type"] == "campus"
    assert body["default_location"] == "Hostel 4 Gate"
    assert body["profile_completed"] is True
    first_completed_at = body["profile_completed_at"]
    assert first_completed_at is not None
    assert body["role"] == "customer"

    # Repeated submission (e.g. callback retry or double submit) stays idempotent and keeps 1 profile.
    repeat_resp = client.put(
        "/auth/me/profile",
        headers=bearer(spoof_token),
        json={
            "full_name": "Asha Rao",
            "phone": "+91 98765 43210",
            "default_location_type": "campus",
            "default_location": "Hostel 4 Gate",
        },
    )
    assert repeat_resp.status_code == 200
    assert repeat_resp.json()["profile_completed_at"] == first_completed_at
    assert len(db_session.scalars(select(Profile)).all()) == 1

    # User can self-update phone/address via PATCH; phone remains unverified.
    patch_resp = client.patch(
        "/auth/me/profile",
        headers=bearer(spoof_token),
        json={
            "phone": "9123456789",
            "default_location_type": "outside",
            "default_location": "Opposite East Gate",
        },
    )
    assert patch_resp.status_code == 200
    patch_body = patch_resp.json()
    assert patch_body["phone"] == "+919123456789"
    assert patch_body["phone_verified"] is False
    assert patch_body["default_location_type"] == "outside"
    assert patch_body["default_location"] == "Opposite East Gate"


def test_profile_completion_rejects_privilege_escalation_idor_and_rate_limits(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.api import auth as auth_api

    user_a = uuid4()
    user_b = uuid4()
    add_profile(db_session, user_a, role="customer")
    profile_b = add_profile(db_session, user_b, role="customer")
    profile_b.full_name = "Other Customer"
    profile_b.phone = "+919988776655"
    db_session.commit()

    token_a = token_factory(user_a)

    # Extra/privileged fields (role, verified flags, disabled_at, id) are rejected strictly.
    for forbidden_payload in (
        {
            "full_name": "User A",
            "phone": "9876543210",
            "default_location_type": "campus",
            "default_location": "Main Gate",
            "role": "admin",
        },
        {
            "full_name": "User A",
            "phone": "9876543210",
            "default_location_type": "campus",
            "default_location": "Main Gate",
            "phone_verified": True,
        },
        {
            "full_name": "User A",
            "phone": "9876543210",
            "default_location_type": "campus",
            "default_location": "Main Gate",
            "verified_phone": "+919876543210",
        },
        {
            "full_name": "User A",
            "phone": "9876543210",
            "default_location_type": "campus",
            "default_location": "Main Gate",
            "id": str(user_b),
        },
        {
            "full_name": "User A",
            "phone": "9876543210",
            "default_location_type": "campus",
            "default_location": "Main Gate",
            "disabled_at": None,
        },
    ):
        resp = client.put("/auth/me/profile", headers=bearer(token_a), json=forbidden_payload)
        assert resp.status_code == 422

    # Paired location required on partial PATCH.
    unpaired_patch = client.patch(
        "/auth/me/profile",
        headers=bearer(token_a),
        json={"default_location_type": "outside"},
    )
    assert unpaired_patch.status_code == 422

    # Rate limit triggers 429 cleanly.
    tight_settings = Settings(supabase_url=SUPABASE_URL, profile_update_rate_limit_max=2)
    client.app.dependency_overrides[get_settings] = lambda: tight_settings
    monkeypatch.setattr(auth_api, "get_settings", lambda: tight_settings)
    try:
        for _ in range(2):
            ok = client.put(
                "/auth/me/profile",
                headers=bearer(token_a),
                json={
                    "full_name": "User A",
                    "phone": "9876543210",
                    "default_location_type": "campus",
                    "default_location": "Library",
                },
            )
            assert ok.status_code == 200

        throttled = client.put(
            "/auth/me/profile",
            headers=bearer(token_a),
            json={
                "full_name": "User A",
                "phone": "9876543210",
                "default_location_type": "campus",
                "default_location": "Library",
            },
        )
        assert throttled.status_code == 429
        assert "retry-after" in throttled.headers
    finally:
        client.app.dependency_overrides.pop(get_settings, None)

    # User B's record remains untouched (no cross-user overwrite / IDOR).
    db_session.expire_all()
    refreshed_b = db_session.get(Profile, user_b)
    assert refreshed_b is not None
    assert refreshed_b.phone == "+919988776655"
    assert refreshed_b.full_name == "Other Customer"


def test_matching_email_separation_disabled_account_block_and_role_preservation(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    existing_user = uuid4()
    other_same_email_user = uuid4()
    owner_id = uuid4()
    admin_id = uuid4()
    suspended_user = uuid4()

    existing_profile = add_profile(db_session, existing_user, role="customer")
    existing_profile.email = "shared@example.com"
    existing_profile.full_name = "Original Owner"
    existing_profile.verified_phone = "+919876543210"
    existing_profile.phone_verified_at = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)

    # Separate Supabase UUID even if email string matches -> must never merge or inherit data.
    separate_profile = add_profile(db_session, other_same_email_user, role="customer")
    separate_profile.email = "shared@example.com"

    owner_profile = add_profile(db_session, owner_id, role="customer")
    owner_profile.email = "owner@example.com"
    restaurant = add_restaurant_member(db_session, owner_id, role=RestaurantMemberRole.OWNER.value)

    admin_profile = add_profile(db_session, admin_id, role="admin")
    admin_profile.email = "admin@example.com"

    sus_profile = add_profile(db_session, suspended_user, role="customer")
    sus_profile.disabled_at = datetime(2026, 12, 5, 8, 0, tzinfo=timezone.utc)

    # Create a historical order for existing_user.
    historical_order = Order(
        id=uuid4(),
        order_number="BL-HIST-1",
        customer_id=existing_user,
        restaurant_id=restaurant.id,
        subtotal=Decimal("150.00"),
        commission_amount=Decimal("7.50"),
        restaurant_amount=Decimal("142.50"),
        total_amount=Decimal("150.00"),
        order_status=OrderStatus.COMPLETED.value,
        payment_status=PaymentStatus.SUCCESS.value,
        order_location_type=OrderLocationType.CAMPUS.value,
        customer_location="Hostel 2",
    )
    db_session.add(historical_order)
    db_session.commit()

    # 1. Existing user keeps order history and historical OTP-verified status until phone changed.
    assert client.get(f"/orders/{historical_order.id}", headers=bearer(token_factory(existing_user))).status_code == 200
    # Other UUID with matching email does NOT get existing_user's orders or profile data.
    assert client.get(f"/orders/{historical_order.id}", headers=bearer(token_factory(other_same_email_user))).status_code == 404

    # Updating to a DIFFERENT manual phone clears legacy OTP verified status cleanly.
    updated_existing = client.put(
        "/auth/me/profile",
        headers=bearer(token_factory(existing_user)),
        json={
            "full_name": "Original Owner",
            "phone": "9999988888",
            "default_location_type": "campus",
            "default_location": "Main Gate",
        },
    )
    assert updated_existing.status_code == 200
    assert updated_existing.json()["phone"] == "+919999988888"
    assert updated_existing.json()["phone_verified"] is False
    assert updated_existing.json()["verified_phone"] is None

    # 2. Restaurant owner, manager, staff report has_restaurant_access=True; admin keeps role='admin'.
    manager_id = uuid4()
    staff_id = uuid4()
    add_profile(db_session, manager_id, role="customer")
    add_profile(db_session, staff_id, role="customer")
    db_session.add_all(
        [
            RestaurantMember(
                restaurant_id=restaurant.id,
                user_id=manager_id,
                role=RestaurantMemberRole.MANAGER.value,
            ),
            RestaurantMember(
                restaurant_id=restaurant.id,
                user_id=staff_id,
                role=RestaurantMemberRole.STAFF.value,
            ),
        ]
    )
    db_session.commit()

    for member_uid in (owner_id, manager_id, staff_id):
        me_member = client.get("/auth/me", headers=bearer(token_factory(member_uid)))
        assert me_member.status_code == 200
        assert me_member.json()["has_restaurant_access"] is True
        assert me_member.json()["role"] == "customer"
        assert client.get(f"/test/restaurants/{restaurant.id}", headers=bearer(token_factory(member_uid))).status_code == 200

    me_admin = client.get("/auth/me", headers=bearer(token_factory(admin_id)))
    assert me_admin.status_code == 200
    assert me_admin.json()["role"] == "admin"
    assert me_admin.json()["profile_completed"] is True
    assert client.get("/test/admin", headers=bearer(token_factory(admin_id))).status_code == 200
    assert client.get("/test/admin", headers=bearer(token_factory(existing_user))).status_code == 403

    # 3. Suspended/disabled user is blocked from /auth/me, profile updates, and customer routes.
    sus_token = token_factory(suspended_user)
    assert client.get("/auth/me", headers=bearer(sus_token)).status_code == 403
    assert client.put(
        "/auth/me/profile",
        headers=bearer(sus_token),
        json={
            "full_name": "Blocked User",
            "phone": "9876543210",
            "default_location_type": "campus",
            "default_location": "Main Gate",
        },
    ).status_code == 403
    assert client.get("/test/customer", headers=bearer(sus_token)).status_code == 403


def test_restaurant_access_flag_and_backend_enforcement_across_statuses(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    non_member_id = uuid4()
    add_profile(db_session, non_member_id, role="customer")
    assert (
        client.get("/auth/me", headers=bearer(token_factory(non_member_id))).json()[
            "has_restaurant_access"
        ]
        is False
    )

    # Approved restaurant -> has_restaurant_access=True and operational endpoint returns 200.
    approved_owner = uuid4()
    add_profile(db_session, approved_owner, role="customer")
    approved_rest = add_restaurant_member(
        db_session,
        approved_owner,
        role=RestaurantMemberRole.OWNER.value,
        restaurant_status=RestaurantStatus.APPROVED.value,
    )
    assert (
        client.get("/auth/me", headers=bearer(token_factory(approved_owner))).json()[
            "has_restaurant_access"
        ]
        is True
    )
    assert (
        client.get(
            f"/restaurants/{approved_rest.id}",
            headers=bearer(token_factory(approved_owner)),
        ).status_code
        == 200
    )

    # Non-member cannot access approved restaurant even with forged client claims.
    assert (
        client.get(
            f"/restaurants/{approved_rest.id}",
            headers=bearer(
                token_factory(
                    non_member_id,
                    additional_claims={"user_metadata": {"has_restaurant_access": True}},
                )
            ),
        ).status_code
        == 404
    )

    # Pending, rejected, and suspended restaurants must NOT set has_restaurant_access=True or allow ops.
    for blocked_status in (
        RestaurantStatus.PENDING.value,
        RestaurantStatus.REJECTED.value,
        RestaurantStatus.SUSPENDED.value,
    ):
        uid = uuid4()
        add_profile(db_session, uid, role="customer")
        blocked_rest = add_restaurant_member(
            db_session,
            uid,
            role=RestaurantMemberRole.MANAGER.value,
            restaurant_status=blocked_status,
        )
        me_resp = client.get("/auth/me", headers=bearer(token_factory(uid)))
        assert me_resp.status_code == 200
        assert me_resp.json()["has_restaurant_access"] is False
        op_resp = client.get(
            f"/restaurants/{blocked_rest.id}",
            headers=bearer(token_factory(uid)),
        )
        assert op_resp.status_code == 403

    # Revoking (deleting) membership removes both has_restaurant_access and backend route access.
    membership = db_session.scalar(
        select(RestaurantMember).where(
            RestaurantMember.restaurant_id == approved_rest.id,
            RestaurantMember.user_id == approved_owner,
        )
    )
    assert membership is not None
    db_session.delete(membership)
    db_session.commit()

    assert (
        client.get("/auth/me", headers=bearer(token_factory(approved_owner))).json()[
            "has_restaurant_access"
        ]
        is False
    )
    assert (
        client.get(
            f"/restaurants/{approved_rest.id}",
            headers=bearer(token_factory(approved_owner)),
        ).status_code
        == 404
    )


def test_missing_profile_recovery_provisions_only_verified_auth_users_with_customer_role(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    # A valid JWT whose user does not exist in auth.users must remain rejected with 403.
    missing_auth_user_id = uuid4()
    unprovisioned_res = client.get(
        "/auth/me",
        headers=bearer(token_factory(missing_auth_user_id)),
    )
    assert unprovisioned_res.status_code == 403
    assert unprovisioned_res.json()["detail"] == "User profile is not provisioned"

    # An auth.users row missing a public.profiles row recovers idempotently as 'customer',
    # never trusting role claims from user_metadata.
    auth_only_user_id = uuid4()
    db_session.execute(
        Base.metadata.tables["auth.users"].insert().values(id=auth_only_user_id)
    )
    db_session.commit()

    spoofed_token = token_factory(
        auth_only_user_id,
        additional_claims={"user_metadata": {"role": "admin"}},
    )
    recovered_res = client.get("/auth/me", headers=bearer(spoofed_token))
    assert recovered_res.status_code == 200
    body = recovered_res.json()
    assert body["id"] == str(auth_only_user_id)
    assert body["role"] == "customer"
    assert body["profile_completed"] is False
    assert body["has_restaurant_access"] is False

    # Repeated /auth/me lookup reuses the recovered profile without creating duplicates.
    repeat_res = client.get("/auth/me", headers=bearer(spoofed_token))
    assert repeat_res.status_code == 200
    assert len(db_session.scalars(select(Profile)).all()) == 1


def test_disabled_profile_is_blocked_on_auth_me(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    profile = add_profile(db_session, user_id)
    profile.disabled_at = datetime.now(timezone.utc)
    db_session.commit()

    response = client.get("/auth/me", headers=bearer(token_factory(user_id)))
    assert response.status_code == 403
    assert "disabled" in response.json()["detail"].lower()


def test_jwks_connection_failure_returns_503(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    token_factory: Callable[..., str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    token = token_factory(uuid4())

    class FailingJWKSClient:
        def get_signing_key_from_jwt(self, _token: str):
            raise jwt.PyJWKClientConnectionError("Network unreachable")

    monkeypatch.setattr(
        dependencies,
        "get_settings",
        lambda: Settings(supabase_url="https://your-project.supabase.co"),
    )
    monkeypatch.setattr(
        dependencies,
        "get_jwks_client",
        lambda _url: FailingJWKSClient(),
    )

    with caplog.at_level("WARNING", logger="bitelane.auth"):
        response = client.get("/auth/me", headers=bearer(token))
    assert response.status_code == 503
    assert "signing keys" in response.json()["detail"].lower()
    assert any(
        getattr(rec, "operation", None) == "jwks_fetch"
        and getattr(rec, "jwks_host", None) == "your-project.supabase.co"
        and getattr(rec, "error_type", None) == "PyJWKClientConnectionError"
        for rec in caplog.records
    )
    assert token not in caplog.text


def test_validate_auth_and_database_settings_flags_placeholders_and_mismatches() -> None:
    placeholder_warnings = validate_auth_and_database_settings(
        Settings(
            app_env="development",
            supabase_url="https://your-project.supabase.co",
            database_url="postgresql+psycopg://postgres.abc:supersecretpw@aws-1-ap-south-1.pooler.supabase.com:5432/postgres",
        )
    )
    assert any("your-project.supabase.co" in msg for msg in placeholder_warnings)
    assert all("supersecretpw" not in msg for msg in placeholder_warnings)

    mismatch_warnings = validate_auth_and_database_settings(
        Settings(
            app_env="development",
            supabase_url="https://projone.supabase.co",
            database_url="postgresql+psycopg://postgres.projtwo:supersecretpw@aws-1-ap-south-1.pooler.supabase.com:5432/postgres",
        )
    )
    assert any("does not match" in msg for msg in mismatch_warnings)
    assert all("supersecretpw" not in msg for msg in mismatch_warnings)

    with pytest.raises(RuntimeError, match="your-project.supabase.co"):
        validate_auth_and_database_settings(
            Settings(
                app_env="production",
                supabase_url="https://your-project.supabase.co",
            )
        )

    assert (
        validate_auth_and_database_settings(
            Settings(
                app_env="production",
                supabase_url="https://projone.supabase.co",
                database_url="postgresql+psycopg://postgres.projone:supersecretpw@aws-1-ap-south-1.pooler.supabase.com:5432/postgres",
            )
        )
        == []
    )


def test_cors_headers_preserved_on_database_and_unhandled_errors(
    monkeypatch: pytest.MonkeyPatch,
    token_factory: Callable[..., str],
) -> None:
    monkeypatch.setattr(
        "app.main.get_settings",
        lambda: Settings(
            app_env="development",
            cors_origins="http://localhost:5173,http://127.0.0.1:5173",
            supabase_url=SUPABASE_URL,
        ),
    )
    app = create_app()
    user_id = uuid4()
    valid_token = token_factory(user_id)

    # 1. OperationalError in get_db -> clean 503 with CORS headers and zero DB secrets leaked.
    def broken_db():
        raise OperationalError("SELECT 1", {}, Exception("FATAL password auth failed"))
        yield  # pragma: no cover

    app.dependency_overrides[get_db] = broken_db
    with TestClient(app, raise_server_exceptions=False) as real_client:
        res_503 = real_client.get(
            "/auth/me",
            headers={
                **bearer(valid_token),
                "Origin": "http://localhost:5173",
            },
        )
        assert res_503.status_code == 503
        assert res_503.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert res_503.headers.get("access-control-allow-credentials") == "true"
        assert "password" not in res_503.text.lower()
        assert "database" in res_503.json()["detail"].lower()

        # Disallowed origin must never receive CORS allow-origin header.
        blocked_origin_res = real_client.get(
            "/auth/me",
            headers={
                **bearer(valid_token),
                "Origin": "https://evil.example",
            },
        )
        assert blocked_origin_res.status_code == 503
        assert "access-control-allow-origin" not in blocked_origin_res.headers

        # 2. Unhandled internal exception still receives CORS headers and hides internal details.
        @app.get("/_test_internal_crash")
        def _boom():
            raise RuntimeError("secret_db_string_never_leak")

        res_500 = real_client.get(
            "/_test_internal_crash",
            headers={"Origin": "http://localhost:5173"},
        )
        assert res_500.status_code == 500
        assert res_500.headers.get("access-control-allow-origin") == "http://localhost:5173"
        assert "secret_db_string_never_leak" not in res_500.text


def test_connect_args_disables_prepared_statements_for_pooler() -> None:
    pooler_args = _build_connect_args(
        "postgresql+psycopg://postgres.ref:secret@aws-1-ap-south-1.pooler.supabase.com:6543/postgres"
    )
    assert pooler_args["connect_timeout"] == 10
    assert pooler_args["prepare_threshold"] is None

    direct_args = _build_connect_args(
        "postgresql+psycopg://postgres:secret@localhost:5432/bitelane_test"
    )
    assert direct_args["connect_timeout"] == 10
    assert "prepare_threshold" not in direct_args
