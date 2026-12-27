from datetime import datetime, timezone
from decimal import Decimal
import re
import unicodedata
from typing import Literal, Optional
from uuid import UUID

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    Response,
    status,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.admin_vendor_invites import hash_invite_token
from app.api.headers import set_no_store_headers
from app.auth.dependencies import get_current_profile, get_customer_profile
from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.models import (
    MenuCategory,
    MenuItem,
    Profile,
    Restaurant,
    RestaurantMember,
    RestaurantMemberRole,
    RestaurantStatus,
    VendorInvite,
    VendorType,
)
from app.services.commission import get_commission_bps_for_vendor_type
from app.services.fssai import FssaiMode, FssaiStatus, validate_fssai_transition
from app.services.pan_security import PanCryptoError, encrypt_pan
from app.services.vendor_documents import (
    VendorDocumentStorageClient,
    build_vendor_document_object_path,
    build_vendor_document_storage_client,
    validate_uploaded_vendor_document,
)

router = APIRouter(tags=["restaurant-applications"])

_PAN_PATTERN = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
_FSSAI_PATTERN = re.compile(r"^[0-9]{14}$")
_GST_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
_CURRENT_AGREEMENT_VERSION = "2026-12-v1"


def _get_document_storage_client(
    settings: Settings = Depends(get_settings),
) -> VendorDocumentStorageClient:
    return build_vendor_document_storage_client(settings)


class RestaurantApplicationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    invite_token: str = Field(min_length=8, max_length=256)
    name: str = Field(min_length=1, max_length=200)
    vendor_type: VendorType = VendorType.RESTAURANT
    description: Optional[str] = None
    address: Optional[str] = None
    phone: Optional[str] = Field(default=None, max_length=32)
    owner_full_name: Optional[str] = Field(default=None, max_length=120)
    fssai_mode: Optional[FssaiMode] = None
    fssai_number: Optional[str] = Field(default=None, max_length=32)
    fssai_holder_name: Optional[str] = Field(default=None, max_length=200)
    pan_number: Optional[str] = Field(default=None, max_length=20)
    gst_number: Optional[str] = Field(default=None, max_length=32)
    preferred_language: Literal["en", "hi"] = "en"

    @field_validator("pan_number")
    @classmethod
    def _validate_pan(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value:
            return None
        normalized = value.replace(" ", "").upper()
        if not _PAN_PATTERN.match(normalized):
            raise ValueError("Enter a valid 10-character PAN (e.g. ABCDE1234F).")
        return normalized

    @field_validator("fssai_number")
    @classmethod
    def _validate_fssai(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value:
            return None
        normalized = value.replace(" ", "")
        if not _FSSAI_PATTERN.match(normalized):
            raise ValueError("Enter a valid 14-digit FSSAI license number.")
        return normalized

    @field_validator("gst_number")
    @classmethod
    def _validate_gst(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value:
            return None
        normalized = value.replace(" ", "").upper()
        if not _GST_PATTERN.match(normalized):
            raise ValueError("Enter a valid 15-character GSTIN.")
        return normalized


class OnboardingStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    invite_token: str = Field(min_length=8, max_length=256)
    preferred_language: Literal["en", "hi"] = "en"


class OnboardingPatchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    onboarding_step: Optional[str] = Field(default=None, max_length=32)
    preferred_language: Optional[Literal["en", "hi"]] = None
    owner_full_name: Optional[str] = Field(default=None, max_length=120)
    phone: Optional[str] = Field(default=None, max_length=32)
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    vendor_type: Optional[VendorType] = None
    description: Optional[str] = None
    address: Optional[str] = None
    fssai_mode: Optional[FssaiMode] = None
    fssai_number: Optional[str] = Field(default=None, max_length=32)
    fssai_holder_name: Optional[str] = Field(default=None, max_length=200)
    pan_number: Optional[str] = Field(default=None, max_length=20)
    gst_number: Optional[str] = Field(default=None, max_length=32)
    initial_item_name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    initial_item_price: Optional[Decimal] = Field(default=None, gt=0, le=Decimal("100000.00"))
    accept_agreement: Optional[bool] = None
    agreement_version: Optional[str] = Field(default=None, max_length=32)
    submit: bool = False

    @field_validator("pan_number")
    @classmethod
    def _validate_pan(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value:
            return None
        normalized = value.replace(" ", "").upper()
        if not _PAN_PATTERN.match(normalized):
            raise ValueError("Enter a valid 10-character PAN (e.g. ABCDE1234F).")
        return normalized

    @field_validator("fssai_number")
    @classmethod
    def _validate_fssai(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value:
            return None
        normalized = value.replace(" ", "")
        if not _FSSAI_PATTERN.match(normalized):
            raise ValueError("Enter a valid 14-digit FSSAI license number.")
        return normalized

    @field_validator("gst_number")
    @classmethod
    def _validate_gst(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value:
            return None
        normalized = value.replace(" ", "").upper()
        if not _GST_PATTERN.match(normalized):
            raise ValueError("Enter a valid 15-character GSTIN.")
        return normalized


class RestaurantApplicationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    name: str
    slug: str
    vendor_type: str
    description: Optional[str]
    address: Optional[str]
    phone: Optional[str]
    owner_full_name: Optional[str] = None
    fssai_mode: Optional[str] = None
    fssai_status: str = FssaiStatus.NOT_STARTED.value
    fssai_number: Optional[str] = None
    fssai_holder_name: Optional[str] = None
    fssai_doc_path: Optional[str] = None
    fssai_verified_at: Optional[datetime] = None
    pan_masked: Optional[str] = None
    gst_number: Optional[str] = None
    vendor_type_verified_at: Optional[datetime] = None
    onboarding_step: Optional[str] = None
    onboarding_submitted_at: Optional[datetime] = None
    preferred_language: str = "en"
    agreement_version: Optional[str] = None
    agreement_accepted_at: Optional[datetime] = None
    agreement_commission_bps: Optional[int] = None
    current_commission_bps: int = 500
    menu_item_count: int = 0
    status: str
    created_at: datetime
    updated_at: datetime


class SignedDocumentResponse(BaseModel):
    signed_url: str
    expires_in_seconds: int


def _make_slug(name: str) -> str:
    normalized = unicodedata.normalize("NFKC", name).casefold()
    slug_parts: list[str] = []
    separator = False

    for character in normalized:
        if character.isalnum():
            if separator and slug_parts:
                slug_parts.append("-")
            slug_parts.append(character)
            separator = False
        else:
            separator = True

    slug = "".join(slug_parts)[:200].strip("-")
    if not slug:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Restaurant name must contain a letter or number.",
        )
    return slug


def _build_application_response(
    db: Session,
    restaurant: Restaurant,
) -> RestaurantApplicationResponse:
    item_count = int(
        db.scalar(
            select(func.count(MenuItem.id)).where(MenuItem.restaurant_id == restaurant.id)
        )
        or 0
    )
    return RestaurantApplicationResponse(
        id=restaurant.id,
        name=restaurant.name,
        slug=restaurant.slug,
        vendor_type=restaurant.vendor_type,
        description=restaurant.description,
        address=restaurant.address,
        phone=restaurant.phone,
        owner_full_name=restaurant.owner_full_name,
        fssai_mode=restaurant.fssai_mode,
        fssai_status=restaurant.fssai_status,
        fssai_number=restaurant.fssai_number,
        fssai_holder_name=restaurant.fssai_holder_name,
        fssai_doc_path=restaurant.fssai_doc_path,
        fssai_verified_at=restaurant.fssai_verified_at,
        pan_masked=restaurant.pan_masked,
        gst_number=restaurant.gst_number,
        vendor_type_verified_at=restaurant.vendor_type_verified_at,
        onboarding_step=restaurant.onboarding_step,
        onboarding_submitted_at=restaurant.onboarding_submitted_at,
        preferred_language=restaurant.preferred_language,
        agreement_version=restaurant.agreement_version,
        agreement_accepted_at=restaurant.agreement_accepted_at,
        agreement_commission_bps=restaurant.agreement_commission_bps,
        current_commission_bps=get_commission_bps_for_vendor_type(restaurant.vendor_type),
        menu_item_count=item_count,
        status=restaurant.status,
        created_at=restaurant.created_at,
        updated_at=restaurant.updated_at,
    )


def _encrypt_pan_fields(
    pan_number: str,
    settings: Settings,
) -> tuple[str, str, str]:
    try:
        return encrypt_pan(
            pan_number,
            encryption_key=settings.pan_encryption_key,
            hmac_key=settings.pan_hmac_key,
        )
    except PanCryptoError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="PAN encryption is not configured on the server.",
        ) from error


def _lock_and_validate_invite(
    db: Session,
    raw_token: str,
    user_id: UUID,
) -> VendorInvite:
    token_hash = hash_invite_token(raw_token)
    invite = db.scalar(
        select(VendorInvite)
        .where(VendorInvite.token_hash == token_hash)
        .with_for_update()
    )
    if invite is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Invalid invite link.",
        )
    now = datetime.now(timezone.utc)
    expires_at = (
        invite.expires_at.replace(tzinfo=timezone.utc)
        if invite.expires_at.tzinfo is None
        else invite.expires_at
    )
    if expires_at <= now:
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="This invite link has expired.",
        )
    if invite.used_by is not None and invite.used_by != user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This invite link is already bound to another account.",
        )
    return invite


def _ensure_no_conflicting_vendor(db: Session, user_id: UUID) -> None:
    with db.no_autoflush:
        existing_vendor_id = db.scalar(
            select(RestaurantMember.id)
            .join(Restaurant, Restaurant.id == RestaurantMember.restaurant_id)
            .where(
                RestaurantMember.user_id == user_id,
                Restaurant.status != RestaurantStatus.REJECTED.value,
            )
            .limit(1)
        )
    if existing_vendor_id is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="An existing shop or restaurant membership conflicts with registering another business. Only one vendor per account is allowed.",
        )


def _load_owned_onboarding_restaurant(
    db: Session,
    restaurant_id: UUID,
    user_id: UUID,
    *,
    lock: bool = False,
) -> Restaurant:
    stmt = (
        select(Restaurant)
        .join(RestaurantMember, RestaurantMember.restaurant_id == Restaurant.id)
        .where(
            Restaurant.id == restaurant_id,
            RestaurantMember.user_id == user_id,
            RestaurantMember.role == RestaurantMemberRole.OWNER.value,
        )
    )
    if lock:
        stmt = stmt.with_for_update()
    restaurant = db.scalar(stmt)
    if restaurant is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Onboarding application not found.",
        )
    return restaurant


@router.post(
    "/onboarding/start",
    response_model=RestaurantApplicationResponse,
    status_code=status.HTTP_201_CREATED,
)
def start_or_resume_onboarding(
    payload: OnboardingStartRequest,
    response: Response,
    profile: Profile = Depends(get_customer_profile),
    db: Session = Depends(get_db),
) -> RestaurantApplicationResponse:
    set_no_store_headers(response)
    invite = _lock_and_validate_invite(db, payload.invite_token, profile.id)

    if invite.used_by == profile.id and invite.restaurant_id is not None:
        existing = _load_owned_onboarding_restaurant(db, invite.restaurant_id, profile.id)
        response.status_code = status.HTTP_200_OK
        return _build_application_response(db, existing)

    _ensure_no_conflicting_vendor(db, profile.id)
    now = datetime.now(timezone.utc)
    default_name = f"Draft Vendor {str(invite.id)[:8]}"
    restaurant = Restaurant(
        name=default_name,
        slug=_make_slug(default_name),
        vendor_type=invite.vendor_type_hint or VendorType.RESTAURANT.value,
        owner_full_name=profile.full_name,
        phone=profile.phone,
        invite_id=invite.id,
        onboarding_step="person",
        preferred_language=payload.preferred_language,
        fssai_status=FssaiStatus.NOT_STARTED.value,
        status=RestaurantStatus.PENDING.value,
    )
    db.add(restaurant)
    try:
        db.flush()
        db.add(
            RestaurantMember(
                restaurant_id=restaurant.id,
                user_id=profile.id,
                role=RestaurantMemberRole.OWNER.value,
                is_active_owner=True,
            )
        )
        invite.used_by = profile.id
        invite.used_at = now
        invite.restaurant_id = restaurant.id
        db.commit()
        db.refresh(restaurant)
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Unable to start onboarding for this account.",
        ) from error
    except SQLAlchemyError:
        db.rollback()
        raise
    return _build_application_response(db, restaurant)


@router.get("/onboarding/mine", response_model=list[RestaurantApplicationResponse])
def list_my_onboarding_applications(
    response: Response,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
) -> list[RestaurantApplicationResponse]:
    set_no_store_headers(response)
    statement = (
        select(Restaurant)
        .join(RestaurantMember, RestaurantMember.restaurant_id == Restaurant.id)
        .where(
            RestaurantMember.user_id == profile.id,
            RestaurantMember.role == RestaurantMemberRole.OWNER.value,
        )
        .order_by(Restaurant.created_at.desc(), Restaurant.id)
    )
    return [
        _build_application_response(db, restaurant)
        for restaurant in db.scalars(statement).all()
    ]


@router.get("/onboarding/{restaurant_id}", response_model=RestaurantApplicationResponse)
def get_my_onboarding_application(
    restaurant_id: UUID,
    response: Response,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
) -> RestaurantApplicationResponse:
    set_no_store_headers(response)
    restaurant = _load_owned_onboarding_restaurant(db, restaurant_id, profile.id)
    return _build_application_response(db, restaurant)


@router.patch("/onboarding/{restaurant_id}", response_model=RestaurantApplicationResponse)
def patch_onboarding_application(
    restaurant_id: UUID,
    payload: OnboardingPatchRequest,
    response: Response,
    profile: Profile = Depends(get_customer_profile),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> RestaurantApplicationResponse:
    set_no_store_headers(response)
    restaurant = _load_owned_onboarding_restaurant(db, restaurant_id, profile.id, lock=True)
    if restaurant.status == RestaurantStatus.REJECTED.value:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Rejected applications cannot be edited.",
        )

    if payload.preferred_language is not None:
        restaurant.preferred_language = payload.preferred_language
    if payload.onboarding_step is not None:
        restaurant.onboarding_step = payload.onboarding_step
    if payload.owner_full_name is not None:
        restaurant.owner_full_name = payload.owner_full_name or None
    if payload.phone is not None:
        restaurant.phone = payload.phone or None
    if payload.description is not None:
        restaurant.description = payload.description or None
    if payload.address is not None:
        restaurant.address = payload.address or None
    if payload.gst_number is not None:
        restaurant.gst_number = payload.gst_number or None

    if payload.name is not None and payload.name != restaurant.name:
        restaurant.name = payload.name
        restaurant.slug = _make_slug(payload.name)

    if payload.vendor_type is not None and payload.vendor_type.value != restaurant.vendor_type:
        restaurant.vendor_type = payload.vendor_type.value
        restaurant.vendor_type_verified_at = None
        restaurant.vendor_type_verified_by = None
        restaurant.agreement_version = None
        restaurant.agreement_accepted_at = None
        restaurant.agreement_commission_bps = None

    if payload.pan_number is not None:
        ciphertext, masked, pan_hmac = _encrypt_pan_fields(payload.pan_number, settings)
        pan_changed = restaurant.pan_hmac is not None and restaurant.pan_hmac != pan_hmac
        restaurant.pan_ciphertext = ciphertext
        restaurant.pan_masked = masked
        restaurant.pan_hmac = pan_hmac
        restaurant.pan_number = None
        if pan_changed and restaurant.fssai_status == FssaiStatus.VERIFIED.value:
            validate_fssai_transition(restaurant.fssai_status, FssaiStatus.PENDING_VERIFICATION.value)
            restaurant.fssai_status = FssaiStatus.PENDING_VERIFICATION.value
            restaurant.fssai_verified_at = None
            restaurant.fssai_verified_by = None

    fssai_changed = (
        (payload.fssai_mode is not None and payload.fssai_mode.value != restaurant.fssai_mode)
        or (payload.fssai_number is not None and payload.fssai_number != restaurant.fssai_number)
        or (
            payload.fssai_holder_name is not None
            and payload.fssai_holder_name != restaurant.fssai_holder_name
        )
    )
    if payload.fssai_mode is not None:
        restaurant.fssai_mode = payload.fssai_mode.value
    if payload.fssai_number is not None:
        restaurant.fssai_number = payload.fssai_number
    if payload.fssai_holder_name is not None:
        restaurant.fssai_holder_name = payload.fssai_holder_name

    if restaurant.fssai_mode == FssaiMode.HELP_APPLY.value:
        if fssai_changed or restaurant.fssai_status in {
            FssaiStatus.NOT_STARTED.value,
            FssaiStatus.REJECTED.value,
        }:
            if restaurant.fssai_status == FssaiStatus.VERIFIED.value:
                validate_fssai_transition(
                    restaurant.fssai_status,
                    FssaiStatus.PENDING_VERIFICATION.value,
                )
            else:
                validate_fssai_transition(
                    restaurant.fssai_status,
                    FssaiStatus.HELP_REQUESTED.value,
                )
                restaurant.fssai_status = FssaiStatus.HELP_REQUESTED.value
            restaurant.fssai_verified_at = None
            restaurant.fssai_verified_by = None
    elif restaurant.fssai_mode in {
        FssaiMode.FSSAI_NUMBER.value,
        FssaiMode.STREET_VENDING_CERT.value,
    } and (fssai_changed or payload.fssai_mode is not None):
        if (
            restaurant.fssai_mode == FssaiMode.FSSAI_NUMBER.value
            and restaurant.fssai_number
            and restaurant.fssai_doc_path
        ) or (
            restaurant.fssai_mode == FssaiMode.STREET_VENDING_CERT.value
            and restaurant.fssai_doc_path
        ):
            validate_fssai_transition(
                restaurant.fssai_status,
                FssaiStatus.PENDING_VERIFICATION.value,
            )
            restaurant.fssai_status = FssaiStatus.PENDING_VERIFICATION.value
            restaurant.fssai_verified_at = None
            restaurant.fssai_verified_by = None

    if payload.initial_item_name is not None and payload.initial_item_price is not None:
        category = db.scalar(
            select(MenuCategory)
            .where(MenuCategory.restaurant_id == restaurant.id)
            .order_by(MenuCategory.display_order.asc())
            .limit(1)
        )
        if category is None:
            category = MenuCategory(
                restaurant_id=restaurant.id,
                name="Menu",
                display_order=1,
                is_active=True,
            )
            db.add(category)
            db.flush()
        db.add(
            MenuItem(
                restaurant_id=restaurant.id,
                category_id=category.id,
                name=payload.initial_item_name,
                price=payload.initial_item_price.quantize(Decimal("0.01")),
                is_available=True,
            )
        )
        db.flush()

    if payload.accept_agreement:
        restaurant.agreement_version = payload.agreement_version or _CURRENT_AGREEMENT_VERSION
        restaurant.agreement_accepted_at = datetime.now(timezone.utc)
        restaurant.agreement_commission_bps = get_commission_bps_for_vendor_type(
            restaurant.vendor_type
        )

    if payload.submit:
        item_count = int(
            db.scalar(
                select(func.count(MenuItem.id)).where(MenuItem.restaurant_id == restaurant.id)
            )
            or 0
        )
        if not restaurant.owner_full_name:
            raise HTTPException(status_code=422, detail="Owner full name is required.")
        if not restaurant.name or restaurant.name.startswith("Draft Vendor "):
            raise HTTPException(status_code=422, detail="Business name is required.")
        if not restaurant.fssai_mode:
            raise HTTPException(status_code=422, detail="FSSAI option is required.")
        if not restaurant.pan_ciphertext:
            raise HTTPException(status_code=422, detail="PAN is required.")
        if item_count < 1:
            raise HTTPException(
                status_code=422,
                detail="Add at least one menu item with name and price.",
            )
        if restaurant.agreement_accepted_at is None:
            raise HTTPException(
                status_code=422,
                detail="You must accept the vendor commission agreement before submitting.",
            )
        restaurant.onboarding_submitted_at = datetime.now(timezone.utc)
        restaurant.onboarding_step = "status"

    try:
        db.commit()
        db.refresh(restaurant)
    except IntegrityError as error:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A restaurant with this name or slug already exists.",
        ) from error
    except SQLAlchemyError:
        db.rollback()
        raise
    return _build_application_response(db, restaurant)


@router.post(
    "/onboarding/{restaurant_id}/documents/fssai",
    response_model=RestaurantApplicationResponse,
)
async def upload_onboarding_fssai_document(
    restaurant_id: UUID,
    request: Request,
    response: Response,
    profile: Profile = Depends(get_customer_profile),
    settings: Settings = Depends(get_settings),
    storage_client: VendorDocumentStorageClient = Depends(_get_document_storage_client),
    db: Session = Depends(get_db),
) -> RestaurantApplicationResponse:
    set_no_store_headers(response)
    restaurant = _load_owned_onboarding_restaurant(db, restaurant_id, profile.id, lock=True)
    raw_bytes = await request.body()
    validated = validate_uploaded_vendor_document(raw_bytes)
    object_path = build_vendor_document_object_path(restaurant.id, validated.extension)

    storage_client.upload_object(
        bucket=settings.vendor_documents_bucket,
        object_path=object_path,
        content=validated.content,
        content_type=validated.content_type,
    )
    old_path = restaurant.fssai_doc_path
    restaurant.fssai_doc_path = object_path
    if restaurant.fssai_mode in {
        FssaiMode.FSSAI_NUMBER.value,
        FssaiMode.STREET_VENDING_CERT.value,
    }:
        validate_fssai_transition(
            restaurant.fssai_status,
            FssaiStatus.PENDING_VERIFICATION.value,
        )
        restaurant.fssai_status = FssaiStatus.PENDING_VERIFICATION.value
        restaurant.fssai_verified_at = None
        restaurant.fssai_verified_by = None

    db.commit()
    db.refresh(restaurant)
    if old_path and old_path != object_path:
        storage_client.delete_object(
            bucket=settings.vendor_documents_bucket,
            object_path=old_path,
        )
    return _build_application_response(db, restaurant)


@router.get(
    "/onboarding/{restaurant_id}/documents/fssai",
    response_model=SignedDocumentResponse,
)
def get_my_fssai_document_signed_url(
    restaurant_id: UUID,
    response: Response,
    profile: Profile = Depends(get_current_profile),
    settings: Settings = Depends(get_settings),
    storage_client: VendorDocumentStorageClient = Depends(_get_document_storage_client),
    db: Session = Depends(get_db),
) -> SignedDocumentResponse:
    set_no_store_headers(response)
    restaurant = _load_owned_onboarding_restaurant(db, restaurant_id, profile.id)
    if not restaurant.fssai_doc_path:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No FSSAI document uploaded.",
        )
    expires_in = 120
    signed_url = storage_client.create_signed_url(
        bucket=settings.vendor_documents_bucket,
        object_path=restaurant.fssai_doc_path,
        expires_in_seconds=expires_in,
    )
    return SignedDocumentResponse(
        signed_url=signed_url,
        expires_in_seconds=expires_in,
    )


@router.post(
    "/restaurant-applications",
    response_model=RestaurantApplicationResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_restaurant_application(
    application: RestaurantApplicationCreate,
    profile: Profile = Depends(get_customer_profile),
    settings: Settings = Depends(get_settings),
    db: Session = Depends(get_db),
) -> RestaurantApplicationResponse:
    invite = _lock_and_validate_invite(db, application.invite_token, profile.id)
    if invite.used_by is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="This invite link has already been used.",
        )
    _ensure_no_conflicting_vendor(db, profile.id)

    pan_ciphertext = None
    pan_masked = None
    pan_hmac = None
    if application.pan_number:
        pan_ciphertext, pan_masked, pan_hmac = _encrypt_pan_fields(
            application.pan_number,
            settings,
        )

    fssai_status = FssaiStatus.NOT_STARTED.value
    if application.fssai_mode == FssaiMode.HELP_APPLY:
        fssai_status = FssaiStatus.HELP_REQUESTED.value
    elif application.fssai_mode in {
        FssaiMode.FSSAI_NUMBER,
        FssaiMode.STREET_VENDING_CERT,
    }:
        fssai_status = FssaiStatus.PENDING_VERIFICATION.value

    restaurant = Restaurant(
        name=application.name,
        slug=_make_slug(application.name),
        vendor_type=application.vendor_type.value,
        description=application.description,
        address=application.address,
        phone=application.phone,
        owner_full_name=application.owner_full_name or None,
        fssai_mode=application.fssai_mode.value if application.fssai_mode else None,
        fssai_status=fssai_status,
        fssai_number=application.fssai_number or None,
        fssai_holder_name=application.fssai_holder_name or None,
        pan_ciphertext=pan_ciphertext,
        pan_masked=pan_masked,
        pan_hmac=pan_hmac,
        pan_number=None,
        gst_number=application.gst_number or None,
        invite_id=invite.id,
        preferred_language=application.preferred_language,
        status=RestaurantStatus.PENDING.value,
    )
    db.add(restaurant)

    try:
        db.flush()
        db.add(
            RestaurantMember(
                restaurant_id=restaurant.id,
                user_id=profile.id,
                role=RestaurantMemberRole.OWNER.value,
                is_active_owner=True,
            )
        )
        invite.used_by = profile.id
        invite.used_at = datetime.now(timezone.utc)
        invite.restaurant_id = restaurant.id
        db.flush()
        db.refresh(restaurant)
        result = _build_application_response(db, restaurant)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        constraint_name = getattr(getattr(error.orig, "diag", None), "constraint_name", None)
        orig_text = str(error.orig)
        if (
            constraint_name == "uq_restaurant_members_active_owner_user"
            or "uq_restaurant_members_active_owner_user" in orig_text
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="An existing shop or restaurant membership conflicts with registering another business. Only one vendor per account is allowed.",
            ) from error
        if (
            constraint_name in {"uq_restaurants_slug", "restaurants_slug_key"}
            or "uq_restaurants_slug" in orig_text
            or "restaurants.slug" in orig_text
        ):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A restaurant with this name or slug already exists.",
            ) from error
        raise
    except SQLAlchemyError:
        db.rollback()
        raise

    return result


@router.get(
    "/restaurant-applications/mine",
    response_model=list[RestaurantApplicationResponse],
)
def list_my_restaurant_applications(
    response: Response,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
) -> list[RestaurantApplicationResponse]:
    set_no_store_headers(response)
    statement = (
        select(Restaurant)
        .join(RestaurantMember, RestaurantMember.restaurant_id == Restaurant.id)
        .where(
            RestaurantMember.user_id == profile.id,
            RestaurantMember.role == RestaurantMemberRole.OWNER.value,
        )
        .order_by(Restaurant.created_at.desc(), Restaurant.id)
    )
    return [
        _build_application_response(db, restaurant)
        for restaurant in db.scalars(statement).all()
    ]
