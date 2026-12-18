import math
import time
from collections import deque
from threading import Lock

from fastapi import HTTPException, Request, status


class InMemoryRateLimiter:
    """Bounded per-process sliding-window rate limiter.

    Acts as an initial abuse guard per worker process. Multi-worker production
    deployments should pair this with edge or shared-store rate limiting.
    """

    def __init__(self, *, max_tracked_keys: int = 10_000) -> None:
        self._max_tracked_keys = max(100, max_tracked_keys)
        self._buckets: dict[str, deque[float]] = {}
        self._lock = Lock()

    def check(
        self,
        key: str,
        *,
        max_requests: int,
        window_seconds: int,
        detail: str = "Too many requests. Please wait before trying again.",
    ) -> None:
        now = time.monotonic()
        cutoff = now - max(1, window_seconds)
        with self._lock:
            if (
                key not in self._buckets
                and len(self._buckets) >= self._max_tracked_keys
            ):
                stale_keys = [
                    existing_key
                    for existing_key, timestamps in self._buckets.items()
                    if not timestamps or timestamps[-1] <= cutoff
                ]
                for stale_key in stale_keys:
                    self._buckets.pop(stale_key, None)
                if len(self._buckets) >= self._max_tracked_keys:
                    oldest_key = next(iter(self._buckets))
                    self._buckets.pop(oldest_key, None)

            bucket = self._buckets.setdefault(key, deque())
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= max_requests:
                retry_after = max(1, math.ceil((bucket[0] + window_seconds) - now))
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=detail,
                    headers={"Retry-After": str(retry_after)},
                )

            bucket.append(now)

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


pickup_code_read_rate_limiter = InMemoryRateLimiter()
pickup_verify_rate_limiter = InMemoryRateLimiter()
pickup_bypass_rate_limiter = InMemoryRateLimiter()
pickup_reissue_rate_limiter = InMemoryRateLimiter()
push_subscribe_rate_limiter = InMemoryRateLimiter()
push_unsubscribe_rate_limiter = InMemoryRateLimiter()
profile_update_rate_limiter = InMemoryRateLimiter()


def client_ip_from_request(request: Request) -> str:
    if request.client is not None and request.client.host:
        return request.client.host
    return "unknown"
