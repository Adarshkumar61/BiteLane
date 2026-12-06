from datetime import datetime, timezone
from typing import Literal, Optional
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.dependencies import get_current_profile
from app.core.config import Settings, get_settings, validate_vapid_key_pair
from app.db.session import get_db
from app.models import Profile, PushSubscription
from app.services.db_concurrency import run_with_concurrency_retry
from app.services.push_security import (
    PushCryptoError,
    PushEndpointValidationError,
    encrypt_push_field,
    hash_push_endpoint,
    require_push_crypto_ready,
    sanitize_user_agent,
    validate_push_endpoint_url,
    validate_push_keys,
)
from app.services.rate_limit import (
    client_ip_from_request,
    push_subscribe_rate_limiter,
    push_unsubscribe_rate_limiter,
)

router = APIRouter(prefix="/push", tags=["push"])


def _set_no_store_headers(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"


class PushSubscriptionKeysIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    p256dh: str = Field(min_length=1, max_length=512)
    auth: str = Field(min_length=1, max_length=256)


class PushSubscriptionCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    endpoint: str = Field(min_length=1, max_length=2048)
    keys: PushSubscriptionKeysIn
    content_encoding: Literal["aes128gcm", "aesgcm"] = "aes128gcm"
    user_agent: Optional[str] = Field(default=None, max_length=256)

    @field_validator("user_agent")
    @classmethod
    def normalize_user_agent(cls, value: Optional[str]) -> Optional[str]:
        return sanitize_user_agent(value)


class PushSubscriptionSummaryResponse(BaseModel):
    id: UUID
    is_active: bool
    content_encoding: str
    created_at: datetime
    last_seen_at: datetime


class PushStatusResponse(BaseModel):
    push_configured: bool
    vapid_public_key: Optional[str]
    active_subscription_count: int


class PushUnsubscribeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    endpoint: Optional[str] = Field(default=None, min_length=1, max_length=2048)
    all: bool = False


class PushUnsubscribeResponse(BaseModel):
    revoked_count: int


@router.get("/status", response_model=PushStatusResponse)
def get_push_status(
    response: Response,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PushStatusResponse:
    _set_no_store_headers(response)
    active_count = db.scalar(
        select(func.count(PushSubscription.id)).where(
            PushSubscription.user_id == profile.id,
            PushSubscription.is_active.is_(True),
        )
    )
    crypto_ready = True
    try:
        require_push_crypto_ready(settings)
    except PushCryptoError:
        crypto_ready = False

    push_configured = bool(
        crypto_ready
        and settings.vapid_public_key
        and settings.vapid_private_key
        and settings.vapid_subject
    )
    if push_configured and settings.is_production:
        try:
            validate_vapid_key_pair(
                settings.vapid_public_key or "",
                settings.vapid_private_key or "",
            )
        except ValueError:
            push_configured = False
    return PushStatusResponse(
        push_configured=push_configured,
        vapid_public_key=settings.vapid_public_key.strip() if push_configured and settings.vapid_public_key else None,
        active_subscription_count=int(active_count or 0),
    )


@router.post(
    "/subscriptions",
    response_model=PushSubscriptionSummaryResponse,
    status_code=status.HTTP_201_CREATED,
)
def upsert_push_subscription(
    payload: PushSubscriptionCreate,
    request: Request,
    response: Response,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PushSubscriptionSummaryResponse:
    _set_no_store_headers(response)
    client_ip = client_ip_from_request(request)
    push_subscribe_rate_limiter.check(
        f"{profile.id}:{client_ip}",
        max_requests=settings.push_subscribe_rate_limit_max,
        window_seconds=60,
        detail="Too many push subscription updates. Please wait before trying again.",
    )

    try:
        allowed_host_patterns = settings.push_allowed_host_pattern_list
    except ValueError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Push endpoint allowlist configuration is invalid.",
        ) from error

    try:
        validated_endpoint = validate_push_endpoint_url(
            payload.endpoint,
            resolve_dns=False,
            allowed_host_patterns=allowed_host_patterns,
        )
        p256dh, auth = validate_push_keys(
            p256dh=payload.keys.p256dh,
            auth=payload.keys.auth,
        )
    except PushEndpointValidationError as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(error),
        ) from error

    try:
        require_push_crypto_ready(settings)
        endpoint_hash = hash_push_endpoint(validated_endpoint.normalized_url, settings)
        endpoint_ciphertext = encrypt_push_field(
            profile.id,
            "endpoint",
            validated_endpoint.normalized_url,
            settings,
        )
        p256dh_ciphertext = encrypt_push_field(profile.id, "p256dh", p256dh, settings)
        auth_ciphertext = encrypt_push_field(profile.id, "auth", auth, settings)
    except PushCryptoError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Push subscription encryption is temporarily unavailable.",
        ) from error

    now = datetime.now(timezone.utc)

    def _attempt() -> PushSubscription:
        # Consistent row-lock order by subscription id prevents deadlocks when reassigning
        # an endpoint from a previous user on a shared browser device.
        locked_rows = db.scalars(
            select(PushSubscription)
            .execution_options(populate_existing=True)
            .where(
                (PushSubscription.user_id == profile.id)
                | (PushSubscription.endpoint_hash == endpoint_hash)
            )
            .order_by(PushSubscription.id)
            .with_for_update()
        ).all()

        own_existing: PushSubscription | None = None
        own_active_count = 0
        for row in locked_rows:
            if row.user_id != profile.id:
                if row.is_active:
                    row.is_active = False
                    row.revoked_at = now
                    row.revoke_reason = "reassigned_to_user"
                continue

            if row.endpoint_hash == endpoint_hash:
                own_existing = row
            elif row.is_active:
                own_active_count += 1

        effective_ua = payload.user_agent or sanitize_user_agent(
            request.headers.get("user-agent")
        )
        if own_existing is not None:
            own_existing.endpoint_ciphertext = endpoint_ciphertext
            own_existing.p256dh_ciphertext = p256dh_ciphertext
            own_existing.auth_ciphertext = auth_ciphertext
            own_existing.content_encoding = payload.content_encoding
            own_existing.user_agent = effective_ua
            own_existing.is_active = True
            own_existing.revoked_at = None
            own_existing.revoke_reason = None
            own_existing.last_seen_at = now
            own_existing.last_error_code = None
            record = own_existing
        else:
            if own_active_count >= settings.push_subscriptions_per_user_limit:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Maximum active push subscriptions reached for this account.",
                )
            record = PushSubscription(
                user_id=profile.id,
                endpoint_hash=endpoint_hash,
                endpoint_ciphertext=endpoint_ciphertext,
                p256dh_ciphertext=p256dh_ciphertext,
                auth_ciphertext=auth_ciphertext,
                content_encoding=payload.content_encoding,
                user_agent=effective_ua,
                is_active=True,
                revoked_at=None,
                revoke_reason=None,
                last_seen_at=now,
            )
            db.add(record)

        try:
            db.commit()
        except IntegrityError as error:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Push subscription update conflicted with a concurrent request.",
            ) from error
        db.refresh(record)
        return record

    saved = run_with_concurrency_retry(db, _attempt)
    return PushSubscriptionSummaryResponse(
        id=saved.id,
        is_active=saved.is_active,
        content_encoding=saved.content_encoding,
        created_at=saved.created_at,
        last_seen_at=saved.last_seen_at,
    )


@router.delete("/subscriptions", response_model=PushUnsubscribeResponse)
def revoke_push_subscriptions(
    request: Request,
    response: Response,
    payload: Optional[PushUnsubscribeRequest] = Body(default=None),
    all_subscriptions: bool = Query(default=False, alias="all"),
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> PushUnsubscribeResponse:
    _set_no_store_headers(response)
    client_ip = client_ip_from_request(request)
    push_unsubscribe_rate_limiter.check(
        f"{profile.id}:{client_ip}",
        max_requests=settings.push_unsubscribe_rate_limit_max,
        window_seconds=60,
        detail="Too many push unsubscribe requests. Please wait before trying again.",
    )

    revoke_all = bool(all_subscriptions or (payload is not None and payload.all))
    raw_endpoint = payload.endpoint if payload is not None else None
    if not revoke_all and raw_endpoint is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Provide a push endpoint or set all=true to revoke subscriptions.",
        )

    endpoint_hash: str | None = None
    if raw_endpoint is not None and not revoke_all:
        try:
            allowed_host_patterns = settings.push_allowed_host_pattern_list
        except ValueError as error:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Push endpoint allowlist configuration is invalid.",
            ) from error

        try:
            validated = validate_push_endpoint_url(
                raw_endpoint,
                resolve_dns=False,
                allowed_host_patterns=allowed_host_patterns,
            )
            require_push_crypto_ready(settings)
            endpoint_hash = hash_push_endpoint(validated.normalized_url, settings)
        except PushEndpointValidationError as error:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=str(error),
            ) from error
        except PushCryptoError as error:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Push subscription encryption is temporarily unavailable.",
            ) from error

    now = datetime.now(timezone.utc)

    def _attempt() -> int:
        query = (
            select(PushSubscription)
            .execution_options(populate_existing=True)
            .where(
                PushSubscription.user_id == profile.id,
                PushSubscription.is_active.is_(True),
            )
            .order_by(PushSubscription.id)
            .with_for_update()
        )
        if endpoint_hash is not None:
            query = query.where(PushSubscription.endpoint_hash == endpoint_hash)

        rows = db.scalars(query).all()
        for row in rows:
            row.is_active = False
            row.revoked_at = now
            row.revoke_reason = "user_revoked"
        db.commit()
        return len(rows)

    revoked_count = run_with_concurrency_retry(db, _attempt)
    return PushUnsubscribeResponse(revoked_count=revoked_count)
