from fastapi import APIRouter

from app.core.config import get_settings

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
