import random
import time
from collections.abc import Callable
from typing import TypeVar

from fastapi import HTTPException, status
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

T = TypeVar("T")

_TRANSIENT_PG_SQLSTATES = {"40P01", "40001"}


def is_transient_concurrency_error(error: BaseException) -> bool:
    """Return True only for PostgreSQL deadlock (40P01) or serialization (40001) errors."""
    if not isinstance(error, DBAPIError):
        return False
    orig = getattr(error, "orig", None)
    if orig is None:
        return False
    sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
    return sqlstate in _TRANSIENT_PG_SQLSTATES


def run_with_concurrency_retry(
    db: Session,
    operation: Callable[[], T],
    *,
    max_attempts: int = 3,
    base_delay_seconds: float = 0.015,
) -> T:
    """Execute a lock-and-commit DB transaction with bounded retry on deadlocks.

    Only safe pure-database operations with zero committed external side effects should
    use this helper. Each retry calls db.rollback() first so uncommitted mutations,
    status-history rows, or attempt counters cannot duplicate.
    """
    attempts = max(1, max_attempts)
    for attempt in range(1, attempts + 1):
        try:
            return operation()
        except Exception as error:
            if not is_transient_concurrency_error(error):
                raise
            db.rollback()
            if attempt >= attempts:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="The order is temporarily busy. Please try again.",
                ) from error
            jitter = random.uniform(0.0, base_delay_seconds)
            time.sleep((base_delay_seconds * attempt) + jitter)

    raise RuntimeError("Unreachable concurrency retry exit.")
