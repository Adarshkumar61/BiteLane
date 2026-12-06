from dataclasses import dataclass
from functools import lru_cache
from uuid import UUID

import jwt
from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jwt import PyJWKClient, PyJWKClientConnectionError, PyJWKSetError
from jwt.exceptions import PyJWKClientError, PyJWTError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import get_db
from app.models import Profile, Restaurant, RestaurantMember, RestaurantStatus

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
    if not settings.supabase_url:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Supabase authentication is not configured",
        )

    issuer = f"{settings.supabase_url.rstrip('/')}/auth/v1"
    jwks_url = f"{issuer}/.well-known/jwks.json"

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
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Supabase signing keys are temporarily unavailable",
        ) from error
    except PyJWKSetError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Supabase JWKS has no asymmetric signing keys; configure an "
                "asymmetric JWT signing key"
            ),
        ) from error
    except (PyJWKClientError, PyJWTError, ValueError, TypeError) as error:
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


def get_current_profile(
    current_user: AuthenticatedUser = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Profile:
    profile = db.get(Profile, current_user.id)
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
