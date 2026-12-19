from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from app.db.session import _build_engine_kwargs, get_db
from app.main import app

client = TestClient(app)


def test_health_returns_ok() -> None:
    response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "bitelane-api"
    assert "version" in payload


def test_ready_reports_ready_when_database_is_reachable() -> None:
    engine = create_engine("sqlite://")
    testing_session = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)

    def override_get_db() -> Iterator[Session]:
        db = testing_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    try:
        response = client.get("/ready")
        assert response.status_code == 200
        payload = response.json()
        assert payload["status"] == "ready"
        assert payload["database"] == "ok"
        assert response.headers["cache-control"] == "no-store, private"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_ready_returns_503_when_database_is_unconfigured_or_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.db.session as db_session_module

    monkeypatch.setattr(db_session_module, "_SessionLocal", None)
    monkeypatch.setattr(db_session_module, "_engine", None)
    monkeypatch.setenv("DATABASE_URL", "")
    from app.core.config import get_settings

    get_settings.cache_clear()
    try:
        unconfigured = client.get("/ready")
        assert unconfigured.status_code == 503
        assert unconfigured.json()["detail"] == "Database is not configured."
    finally:
        get_settings.cache_clear()

    class _FailingSession:
        def execute(self, *_args, **_kwargs) -> None:
            raise OperationalError("SELECT 1", {}, RuntimeError("connection refused"))

        def close(self) -> None:
            return None

    def failing_get_db() -> Iterator[Session]:
        yield _FailingSession()  # type: ignore[misc]

    app.dependency_overrides[get_db] = failing_get_db
    try:
        unavailable = client.get("/ready")
        assert unavailable.status_code == 503
        assert unavailable.json()["detail"] == "Database is unavailable."
    finally:
        app.dependency_overrides.clear()


def test_build_engine_kwargs_configures_postgresql_pool_and_supabase_pooler() -> None:
    pg_kwargs = _build_engine_kwargs(
        "postgresql+psycopg://postgres.ref:pw@aws-1-ap-south-1.pooler.supabase.com:6543/postgres"
    )
    assert pg_kwargs["pool_pre_ping"] is True
    assert pg_kwargs["pool_size"] == 5
    assert pg_kwargs["max_overflow"] == 10
    assert pg_kwargs["pool_timeout"] == 30
    assert pg_kwargs["pool_recycle"] == 1800
    assert pg_kwargs["connect_args"] == {"connect_timeout": 10, "prepare_threshold": None}

    sqlite_kwargs = _build_engine_kwargs("sqlite:///./local.db")
    assert sqlite_kwargs["pool_pre_ping"] is True
    assert "pool_size" not in sqlite_kwargs
    assert sqlite_kwargs["connect_args"] == {}
