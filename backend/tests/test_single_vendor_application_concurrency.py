"""Unit and API regression tests for single-vendor application enforcement."""

from datetime import datetime, timedelta, timezone
from typing import Callable
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.admin_vendor_invites import hash_invite_token
from app.api.restaurant_applications import RestaurantApplicationCreate, create_restaurant_application
from app.core.config import get_settings
from app.models import (
    Profile,
    ProfileRole,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
    VendorInvite,
)
from tests.test_auth import add_profile, bearer, client, db_session, token_factory


def test_first_and_second_application_from_same_user(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id, role=ProfileRole.CUSTOMER.value)
    db_session.add_all(
        [
            VendorInvite(
                token_hash=hash_invite_token("conc-tok-1"),
                created_by=user_id,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
            ),
            VendorInvite(
                token_hash=hash_invite_token("conc-tok-2"),
                created_by=user_id,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
            ),
        ]
    )
    db_session.commit()
    headers = bearer(token_factory(user_id))

    first = client.post(
        "/restaurant-applications",
        headers=headers,
        json={"invite_token": "conc-tok-1", "name": "First Campus Kitchen", "vendor_type": "restaurant"},
    )
    assert first.status_code == 201

    second = client.post(
        "/restaurant-applications",
        headers=headers,
        json={"invite_token": "conc-tok-2", "name": "Second Campus Kitchen", "vendor_type": "shop"},
    )
    assert second.status_code == 409
    assert "only one vendor" in second.json()["detail"].lower()

    rest_count = db_session.scalar(select(func.count()).select_from(Restaurant))
    assert rest_count == 1


def test_rejected_application_allows_new_application_and_different_users_succeed(
    client: TestClient,
    db_session: Session,
    token_factory: Callable[..., str],
) -> None:
    user_a = uuid4()
    user_b = uuid4()
    add_profile(db_session, user_a, role=ProfileRole.CUSTOMER.value)
    add_profile(db_session, user_b, role=ProfileRole.CUSTOMER.value)

    rejected = Restaurant(
        name="Rejected Stall",
        slug="rejected-stall",
        vendor_type="street_food",
        status=RestaurantStatus.REJECTED.value,
    )
    db_session.add(rejected)
    db_session.flush()
    db_session.add(
        RestaurantMember(
            restaurant_id=rejected.id,
            user_id=user_a,
            role=RestaurantMemberRole.OWNER.value,
            is_active_owner=False,
        )
    )
    db_session.add_all(
        [
            VendorInvite(
                token_hash=hash_invite_token("conc-tok-a"),
                created_by=user_a,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
            ),
            VendorInvite(
                token_hash=hash_invite_token("conc-tok-b"),
                created_by=user_b,
                expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
            ),
        ]
    )
    db_session.commit()

    res_a = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(user_a)),
        json={"invite_token": "conc-tok-a", "name": "New Approved Stall", "vendor_type": "street_food"},
    )
    res_b = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(user_b)),
        json={"invite_token": "conc-tok-b", "name": "User B Cafe", "vendor_type": "restaurant"},
    )
    assert res_a.status_code == 201
    assert res_b.status_code == 201


def test_existing_multi_member_owner_plus_manager_and_staff_remain_supported(
    db_session: Session,
) -> None:
    user_id = uuid4()
    add_profile(db_session, user_id, role=ProfileRole.CUSTOMER.value)

    owned = Restaurant(
        name="Owned Store",
        slug="owned-store",
        vendor_type="shop",
        status=RestaurantStatus.APPROVED.value,
    )
    managed = Restaurant(
        name="Managed Store",
        slug="managed-store",
        vendor_type="restaurant",
        status=RestaurantStatus.APPROVED.value,
    )
    staffed = Restaurant(
        name="Staffed Store",
        slug="staffed-store",
        vendor_type="street_food",
        status=RestaurantStatus.APPROVED.value,
    )
    db_session.add_all([owned, managed, staffed])
    db_session.flush()

    db_session.add_all(
        [
            RestaurantMember(
                restaurant_id=owned.id,
                user_id=user_id,
                role=RestaurantMemberRole.OWNER.value,
                is_active_owner=True,
            ),
            RestaurantMember(
                restaurant_id=managed.id,
                user_id=user_id,
                role=RestaurantMemberRole.MANAGER.value,
                is_active_owner=False,
            ),
            RestaurantMember(
                restaurant_id=staffed.id,
                user_id=user_id,
                role=RestaurantMemberRole.STAFF.value,
                is_active_owner=False,
            ),
        ]
    )
    db_session.commit()

    roles = db_session.scalars(
        select(RestaurantMember.role).where(RestaurantMember.user_id == user_id)
    ).all()
    assert sorted(roles) == ["manager", "owner", "staff"]


def test_unrelated_integrity_error_is_not_masked_as_duplicate_application_409(
    db_session: Session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_id = uuid4()
    profile = Profile(id=user_id, role=ProfileRole.CUSTOMER.value, email="u@campus.edu")
    db_session.add(profile)
    db_session.flush()
    db_session.add(
        VendorInvite(
            token_hash=hash_invite_token("conc-tok-err"),
            created_by=user_id,
            expires_at=datetime.now(timezone.utc) + timedelta(hours=24),
        )
    )
    db_session.commit()

    original_flush = db_session.flush
    call_count = 0

    def _fail_second_flush(*args, **kwargs):
        nonlocal call_count
        call_count += 1
        if call_count == 2:
            raise IntegrityError(
                "INSERT INTO restaurant_members ...",
                {},
                Exception("NOT NULL constraint failed: restaurant_members.id"),
            )
        return original_flush(*args, **kwargs)

    monkeypatch.setattr(db_session, "flush", _fail_second_flush)

    with pytest.raises(IntegrityError):
        create_restaurant_application(
            RestaurantApplicationCreate(
                invite_token="conc-tok-err",
                name="Transient Failure Shop",
                vendor_type="shop",
            ),
            profile=profile,
            settings=get_settings(),
            db=db_session,
        )

    assert db_session.scalar(select(func.count()).select_from(Restaurant)) == 0
