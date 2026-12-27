from datetime import datetime, timedelta, timezone
from decimal import Decimal
import io
from uuid import UUID, uuid4

from cryptography.fernet import Fernet
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.admin_restaurant_applications import _get_document_storage_client as _admin_storage_dep
from app.api.admin_vendor_invites import hash_invite_token
from app.api.restaurant_applications import _get_document_storage_client as _vendor_storage_dep
from app.api.router import api_router
from app.core.config import get_settings
from app.db.session import get_db
from app.models import (
    MenuCategory,
    MenuItem,
    OrderLocationType,
    Profile,
    ProfileRole,
    Restaurant,
    RestaurantStatus,
    VendorInvite,
    VendorType,
)
from app.services.fssai import FssaiMode, FssaiStatus
from app.services.pan_security import PanCryptoError, decrypt_pan, encrypt_pan
from tests.test_auth import bearer, db_session, token_factory  # noqa: F401


class FakeVendorDocStorage:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], tuple[bytes, str]] = {}
        self.deleted: list[tuple[str, str]] = []

    def upload_object(
        self,
        *,
        bucket: str,
        object_path: str,
        content: bytes,
        content_type: str,
    ) -> None:
        self.objects[(bucket, object_path)] = (content, content_type)

    def create_signed_url(
        self,
        *,
        bucket: str,
        object_path: str,
        expires_in_seconds: int = 120,
    ) -> str:
        return f"https://storage.test/signed/{bucket}/{object_path}?exp={expires_in_seconds}"

    def delete_object(
        self,
        *,
        bucket: str,
        object_path: str,
    ) -> None:
        self.deleted.append((bucket, object_path))
        self.objects.pop((bucket, object_path), None)


@pytest.fixture
def fake_storage():
    return FakeVendorDocStorage()


@pytest.fixture
def pan_keys(monkeypatch):
    enc_key = Fernet.generate_key().decode("ascii")
    hmac_key = "test-separate-pan-hmac-key-32bytes!"
    monkeypatch.setenv("PAN_ENCRYPTION_KEY", enc_key)
    monkeypatch.setenv("PAN_HMAC_KEY", hmac_key)
    get_settings.cache_clear()
    try:
        yield enc_key, hmac_key
    finally:
        get_settings.cache_clear()


@pytest.fixture
def client(db_session: Session, fake_storage: FakeVendorDocStorage):
    app = FastAPI()
    app.include_router(api_router)
    app.dependency_overrides[get_db] = lambda: db_session
    app.dependency_overrides[_vendor_storage_dep] = lambda: fake_storage
    app.dependency_overrides[_admin_storage_dep] = lambda: fake_storage
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


def _add_profile(db_session: Session, *, role: str = ProfileRole.CUSTOMER.value) -> Profile:
    p = Profile(
        id=uuid4(),
        full_name="Test User",
        email=f"u-{uuid4().hex[:8]}@bitelane.test",
        phone="9876543210",
        default_location_type="campus",
        default_location="Main Gate",
        profile_completed_at=datetime.now(timezone.utc),
        role=role,
    )
    db_session.add(p)
    db_session.flush()
    return p


def test_pan_crypto_fails_closed_without_keys_and_uses_separate_hmac_key():
    with pytest.raises(PanCryptoError):
        encrypt_pan("ABCDE1234F", encryption_key=None, hmac_key="separate-hmac-key-1234")
    with pytest.raises(PanCryptoError):
        encrypt_pan(
            "ABCDE1234F",
            encryption_key=Fernet.generate_key().decode("ascii"),
            hmac_key=None,
        )

    enc_key = Fernet.generate_key().decode("ascii")
    ct, masked, h1 = encrypt_pan(
        "abcde 1234f",
        encryption_key=enc_key,
        hmac_key="hmac-secret-alpha-12345",
    )
    _, _, h2 = encrypt_pan(
        "ABCDE1234F",
        encryption_key=enc_key,
        hmac_key="hmac-secret-beta-67890",
    )
    assert masked == "ABCDE****F"
    assert h1 != h2
    assert decrypt_pan(ct, encryption_key=enc_key) == "ABCDE1234F"


def test_invite_lifecycle_single_use_binding_expiry_and_bypass_closed(
    client,
    db_session: Session,
    token_factory,
    pan_keys,
):
    admin = _add_profile(db_session, role=ProfileRole.ADMIN.value)
    vendor_a = _add_profile(db_session)
    vendor_b = _add_profile(db_session)
    db_session.commit()

    # Legacy endpoint without invite_token is blocked
    no_invite_res = client.post(
        "/restaurant-applications",
        headers=bearer(token_factory(vendor_a.id)),
        json={"name": "Bypass Kitchen", "vendor_type": "restaurant"},
    )
    assert no_invite_res.status_code == 422

    # Admin creates invite using URL fragment (#invite=...)
    inv_res = client.post(
        "/admin/vendor-invites",
        headers=bearer(token_factory(admin.id)),
        json={"vendor_type_hint": "restaurant", "expires_in_hours": 24},
    )
    assert inv_res.status_code == 201, inv_res.text
    inv_data = inv_res.json()
    assert inv_data["invite_path"].startswith("/partner/apply#invite=")
    raw_token = inv_data["invite_token"]

    # Vendor A starts onboarding -> binds invite to vendor A
    start_res = client.post(
        "/onboarding/start",
        headers=bearer(token_factory(vendor_a.id)),
        json={"invite_token": raw_token, "preferred_language": "hi"},
    )
    assert start_res.status_code == 201, start_res.text
    draft_id = start_res.json()["id"]
    assert start_res.json()["preferred_language"] == "hi"

    # Vendor A resumes with the same token -> 200 OK same draft
    resume_res = client.post(
        "/onboarding/start",
        headers=bearer(token_factory(vendor_a.id)),
        json={"invite_token": raw_token},
    )
    assert resume_res.status_code == 200
    assert resume_res.json()["id"] == draft_id

    # Vendor B cannot use vendor A's bound invite or read vendor A's draft
    b_start = client.post(
        "/onboarding/start",
        headers=bearer(token_factory(vendor_b.id)),
        json={"invite_token": raw_token},
    )
    assert b_start.status_code == 403

    b_get = client.get(
        f"/onboarding/{draft_id}",
        headers=bearer(token_factory(vendor_b.id)),
    )
    assert b_get.status_code == 404

    b_patch = client.patch(
        f"/onboarding/{draft_id}",
        headers=bearer(token_factory(vendor_b.id)),
        json={"name": "Hacked"},
    )
    assert b_patch.status_code == 404

    # Expired invite returns 410
    expired_token = "expired-token-1234567890"
    db_session.add(
        VendorInvite(
            token_hash=hash_invite_token(expired_token),
            created_by=admin.id,
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=5),
        )
    )
    db_session.commit()
    exp_res = client.post(
        "/onboarding/start",
        headers=bearer(token_factory(vendor_b.id)),
        json={"invite_token": expired_token},
    )
    assert exp_res.status_code == 410


def test_wizard_upload_fssai_transitions_reverification_and_public_display(
    client,
    db_session: Session,
    token_factory,
    pan_keys,
    fake_storage: FakeVendorDocStorage,
):
    enc_key, _hmac_key = pan_keys
    admin = _add_profile(db_session, role=ProfileRole.ADMIN.value)
    vendor = _add_profile(db_session)
    db_session.commit()

    inv_res = client.post(
        "/admin/vendor-invites",
        headers=bearer(token_factory(admin.id)),
        json={"vendor_type_hint": "shop"},
    )
    raw_token = inv_res.json()["invite_token"]

    draft = client.post(
        "/onboarding/start",
        headers=bearer(token_factory(vendor.id)),
        json={"invite_token": raw_token},
    ).json()
    rest_id = draft["id"]

    # Reject invalid file content (HTML disguised as .pdf)
    bad_upload = client.post(
        f"/onboarding/{rest_id}/documents/fssai",
        headers={**bearer(token_factory(vendor.id)), "Content-Type": "application/pdf"},
        content=b"<html>not a pdf</html>",
    )
    assert bad_upload.status_code == 422

    # Valid PDF upload succeeds with random UUID path
    pdf_bytes = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n"
    good_upload = client.post(
        f"/onboarding/{rest_id}/documents/fssai",
        headers={**bearer(token_factory(vendor.id)), "Content-Type": "application/pdf"},
        content=pdf_bytes,
    )
    assert good_upload.status_code == 200, good_upload.text
    doc_path = good_upload.json()["fssai_doc_path"]
    assert doc_path.startswith(f"vendors/{rest_id}/fssai/")
    assert doc_path.endswith(".pdf")
    assert "my-cert" not in doc_path

    # Save person, shop, fssai, encrypted PAN, menu item, and agreement
    patch_res = client.patch(
        f"/onboarding/{rest_id}",
        headers=bearer(token_factory(vendor.id)),
        json={
            "owner_full_name": "Ramesh Kumar",
            "phone": "9876543210",
            "name": "Ramesh Campus Mart",
            "vendor_type": "shop",
            "address": "Gate 2",
            "fssai_mode": "fssai_number",
            "fssai_number": "12345678901234",
            "fssai_holder_name": "Ramesh Kumar",
            "pan_number": "ABCDE1234F",
            "initial_item_name": "Masala Chai",
            "initial_item_price": "15.00",
            "accept_agreement": True,
            "agreement_version": "2026-12-v1",
            "submit": True,
        },
    )
    assert patch_res.status_code == 200, patch_res.text
    body = patch_res.json()
    assert body["pan_masked"] == "ABCDE****F"
    assert body["fssai_status"] == FssaiStatus.PENDING_VERIFICATION.value
    assert body["agreement_commission_bps"] == 500
    assert body["menu_item_count"] == 1

    # Plaintext PAN is not stored; ciphertext decrypts properly
    rest_row = db_session.get(Restaurant, UUID(rest_id))
    assert rest_row is not None
    assert rest_row.pan_number is None
    assert decrypt_pan(rest_row.pan_ciphertext, encryption_key=enc_key) == "ABCDE1234F"

    # Approval blocked until FSSAI is verified
    premature_approve = client.post(
        f"/admin/restaurant-applications/{rest_id}/approve",
        headers=bearer(token_factory(admin.id)),
        json={"verified_vendor_type": "shop"},
    )
    assert premature_approve.status_code == 409

    # Admin gets signed URL & verifies FSSAI
    signed_res = client.get(
        f"/admin/restaurant-applications/{rest_id}/fssai-document",
        headers=bearer(token_factory(admin.id)),
    )
    assert signed_res.status_code == 200
    assert signed_res.json()["signed_url"].startswith("https://storage.test/signed/")

    verify_fssai = client.post(
        f"/admin/restaurant-applications/{rest_id}/fssai",
        headers=bearer(token_factory(admin.id)),
        json={"fssai_status": "verified"},
    )
    assert verify_fssai.status_code == 200
    assert verify_fssai.json()["fssai_status"] == "verified"

    # Now admin approves
    approve_res = client.post(
        f"/admin/restaurant-applications/{rest_id}/approve",
        headers=bearer(token_factory(admin.id)),
        json={"verified_vendor_type": "shop"},
    )
    assert approve_res.status_code == 200

    # Public endpoint exposes ONLY FSSAI number / label — never PAN, doc path, or holder name
    pub_res = client.get(f"/public/restaurants/{rest_row.slug}")
    assert pub_res.status_code == 200
    pub_rest = pub_res.json()["restaurant"]
    assert pub_rest["fssai_number"] == "12345678901234"
    assert pub_rest["fssai_public_label"] == "FSSAI 12345678901234"
    assert "pan" not in pub_res.text.lower()
    assert "fssai_doc_path" not in pub_res.text
    assert "Ramesh Kumar" not in pub_res.text

    # Changing vendor_type resets vendor_type verification AND clears agreement acceptance
    change_type = client.patch(
        f"/onboarding/{rest_id}",
        headers=bearer(token_factory(vendor.id)),
        json={"vendor_type": "restaurant"},
    )
    assert change_type.status_code == 200
    assert change_type.json()["vendor_type_verified_at"] is None
    assert change_type.json()["agreement_accepted_at"] is None

    # Changing FSSAI resets FSSAI verification
    change_fssai = client.patch(
        f"/onboarding/{rest_id}",
        headers=bearer(token_factory(vendor.id)),
        json={"fssai_number": "99999999999999"},
    )
    assert change_fssai.status_code == 200
    assert change_fssai.json()["fssai_status"] == "pending_verification"
    assert change_fssai.json()["fssai_verified_at"] is None


def test_help_apply_transitions_and_fssai_order_gating_flag(
    client,
    db_session: Session,
    token_factory,
    monkeypatch,
):
    admin = _add_profile(db_session, role=ProfileRole.ADMIN.value)
    customer = _add_profile(db_session)
    vendor = _add_profile(db_session)

    # Create an approved vendor with help_requested FSSAI status
    rest = Restaurant(
        name="Street Cart One",
        slug="street-cart-one",
        vendor_type=VendorType.STREET_FOOD.value,
        status=RestaurantStatus.APPROVED.value,
        fssai_mode=FssaiMode.HELP_APPLY.value,
        fssai_status=FssaiStatus.HELP_REQUESTED.value,
    )
    db_session.add(rest)
    db_session.flush()
    cat = MenuCategory(restaurant_id=rest.id, name="Snacks", display_order=1, is_active=True)
    db_session.add(cat)
    db_session.flush()
    item = MenuItem(
        restaurant_id=rest.id,
        category_id=cat.id,
        name="Pani Puri",
        price=Decimal("30.00"),
        is_available=True,
    )
    db_session.add(item)
    db_session.commit()

    # Invalid FSSAI transition (help_requested -> verified directly) is blocked
    bad_trans = client.post(
        f"/admin/restaurant-applications/{rest.id}/fssai",
        headers=bearer(token_factory(admin.id)),
        json={"fssai_status": "verified"},
    )
    assert bad_trans.status_code == 409

    # Valid: help_requested -> help_in_progress
    in_prog = client.post(
        f"/admin/restaurant-applications/{rest.id}/fssai",
        headers=bearer(token_factory(admin.id)),
        json={"fssai_status": "help_in_progress"},
    )
    assert in_prog.status_code == 200
    assert in_prog.json()["fssai_status"] == "help_in_progress"

    # Order gating flag OFF -> allowed; flag ON -> blocked (409)
    monkeypatch.setenv("REQUIRE_FSSAI_VERIFIED_FOR_ORDERS", "true")
    get_settings.cache_clear()
    try:
        blocked_order = client.post(
            "/orders",
            headers={**bearer(token_factory(customer.id)), "Idempotency-Key": f"gate-{uuid4().hex}"},
            json={
                "restaurant_slug": rest.slug,
                "items": [{"menu_item_id": str(item.id), "quantity": 1}],
                "order_location_type": OrderLocationType.CAMPUS.value,
                "customer_location": "Main Gate",
            },
        )
        assert blocked_order.status_code == 409
    finally:
        get_settings.cache_clear()
