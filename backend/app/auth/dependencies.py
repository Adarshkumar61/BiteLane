from dataclasses import dataclass
from functools import lru_cache
import logging
from typing import Optional
from urllib.parse import urlparse
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient, PyJWKClientConnectionError, PyJWKSetError
from jwt.exceptions import PyJWKClientError, PyJWTError
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.base import Base
from app.db.session import get_db
from app.models import Profile, ProfileRole, Restaurant, RestaurantMember, RestaurantStatus

logger = logging.getLogger("bitelane.auth")

_bearer_scheme = HTTPBearer(auto_error=False)
_allowed_algorithms = ("ES256", "RS256")


@dataclass(frozen=True)
class AuthenticatedUser:
    id: UUID


@lru_cache(maxsize=8)
def get_jwks_client(jwks_url: str) -> PyJWKClient:
    return PyJWKClient(
        jwks_url,
        cache_keys=False,
        cache_jwk_set=True,
        lifespan=300,
        timeout=5,
    )


def verify_access_token(token: str) -> AuthenticatedUser:
    settings = get_settings()
    supabase_url = (settings.supabase_url or "").strip().rstrip("/")
    if not supabase_url:
        logger.warning(
            "Auth verification unavailable: SUPABASE_URL is unset",
            extra={"operation": "verify_access_token"},
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Supabase authentication is not configured",
        )

    issuer = f"{supabase_url}/auth/v1"
    jwks_url = f"{issuer}/.well-known/jwks.json"
    jwks_host = urlparse(jwks_url).hostname

    try:
        header = jwt.get_unverified_header(token)
        algorithm = header.get("alg")
        if algorithm not in _allowed_algorithms:
            raise jwt.InvalidTokenError("Unsupported signing algorithm")

        signing_key = get_jwks_client(jwks_url).get_signing_key_from_jwt(token)
        if signing_key.algorithm_name != algorithm:
            raise jwt.InvalidTokenError("JWT algorithm does not match the signing key")

        claims = jwt.decode(
            token,
            signing_key.key,
            algorithms=list(_allowed_algorithms),
            audience="authenticated",
            issuer=issuer,
            options={"require": ["exp", "iss", "aud", "sub"]},
        )
        if claims.get("role") != "authenticated":
            raise jwt.InvalidTokenError("JWT is not a Supabase user access token")
        user_id = UUID(claims["sub"])
    except PyJWKClientConnectionError as error:
        logger.warning(
            "Auth verification failed: unable to fetch Supabase JWKS",
            extra={
                "operation": "jwks_fetch",
                "jwks_host": jwks_host,
                "error_type": type(error).__name__,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Supabase signing keys are temporarily unavailable",
        ) from error
    except PyJWKSetError as error:
        logger.warning(
            "Auth verification failed: Supabase JWKS returned no usable asymmetric signing keys",
            extra={
                "operation": "jwks_set",
                "jwks_host": jwks_host,
                "error_type": type(error).__name__,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Supabase JWKS has no asymmetric signing keys; configure an "
                "asymmetric JWT signing key"
            ),
        ) from error
    except (PyJWKClientError, PyJWTError, ValueError, TypeError) as error:
        logger.info(
            "Rejected invalid or expired access token",
            extra={
                "operation": "verify_access_token",
                "error_type": type(error).__name__,
            },
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired access token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from error

    return AuthenticatedUser(id=user_id)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
) -> AuthenticatedUser:
    if credentials is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return verify_access_token(credentials.credentials)


def _extract_initial_name(raw_metadata: object) -> Optional[str]:
    if not isinstance(raw_metadata, dict):
        return None
    for key in ("full_name", "name"):
        candidate = raw_metadata.get(key)
        if isinstance(candidate, str):
            trimmed = " ".join(candidate.split())
            if trimmed:
                return trimmed[:200]
    return None


def _recover_missing_profile(db: Session, user_id: UUID) -> Optional[Profile]:
    """Idempotently provision a default customer profile when an auth.users row lacks one."""
    auth_users = Base.metadata.tables["auth.users"]
    auth_exists = db.execute(
        select(auth_users.c.id).where(auth_users.c.id == user_id)
    ).first()
    if auth_exists is None:
        return None

    email: Optional[str] = None
    full_name: Optional[str] = None
    dialect_name = db.bind.dialect.name if db.bind is not None else ""
    if dialect_name == "postgresql":
        row = (
            db.execute(
                text(
                    "SELECT email, raw_user_meta_data FROM auth.users WHERE id = :user_id"
                ),
                {"user_id": user_id},
            )
            .mappings()
            .first()
        )
        if row is not None:
            raw_email = row.get("email")
            if isinstance(raw_email, str) and raw_email.strip():
                email = raw_email.strip()[:320]
            full_name = _extract_initial_name(row.get("raw_user_meta_data"))

    try:
        if dialect_name == "postgresql":
            stmt = (
                pg_insert(Profile)
                .values(
                    id=user_id,
                    full_name=full_name,
                    email=email,
                    role=ProfileRole.CUSTOMER.value,
                )
                .on_conflict_do_nothing(index_elements=[Profile.id])
            )
            db.execute(stmt)
        else:
            with db.begin_nested():
                db.add(
                    Profile(
                        id=user_id,
                        full_name=full_name,
                        email=email,
                        role=ProfileRole.CUSTOMER.value,
                    )
                )
                db.flush()
        db.commit()
    except IntegrityError:
        db.rollback()
    except SQLAlchemyError:
        db.rollback()
        raise

    logger.info(
        "Recovered missing profile row for authenticated user",
        extra={"user_id": str(user_id)},
    )
    return db.get(Profile, user_id)


def get_current_profile(
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Profile:
    profile = db.get(Profile, current_user.id)
    if profile is None:
        profile = _recover_missing_profile(db, current_user.id)
    if profile is None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User profile is not provisioned",
        )
    if profile.disabled_at is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User account is disabled or suspended.",
        )
    return profile


def get_customer_profile(
    profile: Profile = Depends(get_current_profile),
) -> Profile:
    if profile.role != "customer":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Customer access required",
        )
    return profile


def get_admin_profile(
    profile: Profile = Depends(get_current_profile),
) -> Profile:
    if profile.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator access required",
        )
    return profile


def get_restaurant_member(
    restaurant_id: UUID,
    profile: Profile = Depends(get_current_profile),
    db: Session = Depends(get_db),
) -> RestaurantMember:
    membership = db.scalar(
        select(RestaurantMember).where(
            RestaurantMember.restaurant_id == restaurant_id,
            RestaurantMember.user_id == profile.id,
        )
    )
    if membership is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Restaurant not found",
        )
    return membership


def get_restaurant_owner_or_manager(
    membership: RestaurantMember = Depends(get_restaurant_member),
) -> RestaurantMember:
    if membership.role not in {"owner", "manager"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Restaurant owner or manager access required",
        )
    return membership


def get_approved_restaurant_member(
    membership: RestaurantMember = Depends(get_restaurant_member),
    db: Session = Depends(get_db),
) -> RestaurantMember:
    restaurant = db.get(Restaurant, membership.restaurant_id)
    if restaurant is None or restaurant.status != RestaurantStatus.APPROVED.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Restaurant operations are unavailable.",
        )
    return membership


def get_approved_restaurant_owner_or_manager(
    membership: RestaurantMember = Depends(get_approved_restaurant_member),
) -> RestaurantMember:
    if membership.role not in {"owner", "manager"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Restaurant owner or manager access required.",
        )
    return membership
