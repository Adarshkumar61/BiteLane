from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.headers import set_no_store_headers
from app.core.config import get_settings
from app.db.session import get_db

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str]:
    """Liveness probe. Does not require database credentials."""
    settings = get_settings()
    return {
        "status": "ok",
        "service": "bitelane-api",
        "environment": settings.app_env,
        "version": settings.app_version,
    }


@router.get("/ready")
def ready(response: Response, db: Session = Depends(get_db)) -> dict[str, str]:
    """Readiness probe verifying live database connectivity."""
    set_no_store_headers(response)
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is unavailable.",
        ) from error

    settings = get_settings()
    return {
        "status": "ready",
        "service": "bitelane-api",
        "database": "ok",
        "environment": settings.app_env,
        "version": settings.app_version,
    }
