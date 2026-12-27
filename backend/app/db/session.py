from typing import Generator, Optional

from fastapi import HTTPException, status
from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.engine.url import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings

_engine: Optional[Engine] = None
_SessionLocal: Optional[sessionmaker[Session]] = None


def _build_connect_args(database_url: str) -> dict[str, object]:
    """Configure safe timeouts and transaction-pooler compatibility without logging URLs."""
    try:
        parsed = make_url(database_url)
    except Exception:
        return {}
    if parsed.get_backend_name() != "postgresql":
        return {}
    connect_args: dict[str, object] = {"connect_timeout": 10}
    if parsed.get_driver_name() == "psycopg":
        # Supabase pooler (port 6543) runs in transaction mode and rejects prepared statements.
        if parsed.port == 6543 or (parsed.host and "pooler" in parsed.host):
            connect_args["prepare_threshold"] = None
    return connect_args


def _build_engine_kwargs(database_url: str) -> dict[str, object]:
    """Configure pooling and pre-ping appropriate for PostgreSQL hosts."""
    kwargs: dict[str, object] = {
        "connect_args": _build_connect_args(database_url),
        "pool_pre_ping": True,
        "future": True,
    }
    try:
        parsed = make_url(database_url)
    except Exception:
        return kwargs
    if parsed.get_backend_name() == "postgresql":
        kwargs.update(
            {
                "pool_size": 5,
                "max_overflow": 10,
                "pool_timeout": 30,
                "pool_recycle": 1800,
            }
        )
    return kwargs


def get_engine() -> Engine:
    """Create the SQLAlchemy engine when DATABASE_URL is configured."""
    global _engine, _SessionLocal

    settings = get_settings()
    if not settings.database_url:
        raise RuntimeError(
            "DATABASE_URL is not configured. The landing page and /health do not require a database."
        )

    if _engine is None:
        _engine = create_engine(
            settings.database_url,
            **_build_engine_kwargs(settings.database_url),
        )
        _SessionLocal = sessionmaker(bind=_engine, autoflush=False, autocommit=False, future=True)

    return _engine


def get_session_factory() -> sessionmaker[Session]:
    """Return the shared SQLAlchemy sessionmaker, initializing the engine if needed."""
    if _SessionLocal is None:
        get_engine()
    assert _SessionLocal is not None
    return _SessionLocal


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency for a request-scoped database session."""
    try:
        session_factory = get_session_factory()
    except RuntimeError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is not configured.",
        ) from error
    db = session_factory()
    try:
        yield db
    finally:
        db.close()
