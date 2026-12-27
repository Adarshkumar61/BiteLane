from collections.abc import Callable
import hmac
import logging
from threading import Event, Timer

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.db.session import get_session_factory
from app.services.notifications import (
    RealtimeBroadcaster,
    WebPushSender,
    prune_stale_notification_records,
)
from app.services.rate_limit import InMemoryRateLimiter
from app.services.razorpay_client import RazorpayClient
from app.worker import run_worker_tick

logger = logging.getLogger("bitelane.internal_jobs")

router = APIRouter(prefix="/internal/jobs", tags=["internal-jobs"])
_internal_job_rate_limiter = InMemoryRateLimiter()


class InternalJobTickResponse(BaseModel):
    scanned_orders: int
    cancelled_orders: int
    reconciliation_orders: int
    processed_refunds: int
    refund_dispatch_skipped: bool
    notifications_sent: int
    notifications_retried: int
    notifications_dead_letter: int
    notifications_obsolete: int
    pruned_outbox: int
    pruned_push_subscriptions: int
    timed_out: bool


def _get_session_factory() -> sessionmaker[Session]:
    try:
        return get_session_factory()
    except RuntimeError as error:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database is not configured.",
        ) from error


def _get_razorpay_factory() -> Callable[[], RazorpayClient] | None:
    return None


def _get_realtime_factory() -> Callable[[], RealtimeBroadcaster] | None:
    return None


def _get_webpush_factory() -> Callable[[], WebPushSender] | None:
    return None


@router.post("/tick", response_model=InternalJobTickResponse)
def trigger_worker_tick(
    request: Request,
    x_internal_job_secret: str | None = Header(default=None, alias="X-Internal-Job-Secret"),
    settings: Settings = Depends(get_settings),
    session_factory: sessionmaker[Session] = Depends(_get_session_factory),
    razorpay_factory: Callable[[], RazorpayClient] | None = Depends(_get_razorpay_factory),
    realtime_factory: Callable[[], RealtimeBroadcaster] | None = Depends(_get_realtime_factory),
    webpush_factory: Callable[[], WebPushSender] | None = Depends(_get_webpush_factory),
) -> InternalJobTickResponse:
    client_host = request.client.host if request.client else "unknown"
    _internal_job_rate_limiter.check(
        f"internal-jobs-tick:{client_host}",
        max_requests=settings.internal_job_rate_limit_max,
        window_seconds=settings.internal_job_rate_limit_window_seconds,
        detail="Internal job tick rate limit exceeded.",
    )

    expected_secret = (settings.internal_job_secret or "").strip()
    if not expected_secret:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Internal job endpoint is not configured.",
        )

    if not hmac.compare_digest(x_internal_job_secret or "", expected_secret):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid internal job secret.",
        )

    stop_event = Event()
    timer = Timer(settings.internal_job_max_seconds, stop_event.set)
    timer.daemon = True
    timer.start()

    pruned_outbox = 0
    pruned_push_subscriptions = 0
    try:
        summary = run_worker_tick(
            session_factory,
            settings,
            razorpay_factory=razorpay_factory,
            realtime_broadcaster_factory=realtime_factory,
            webpush_sender_factory=webpush_factory,
            stop_event=stop_event,
        )
        if not stop_event.is_set():
            try:
                pruned_outbox, pruned_push_subscriptions = prune_stale_notification_records(
                    session_factory,
                    settings,
                )
            except Exception as prune_error:
                logger.warning(
                    "Notification retention cleanup failed during internal tick",
                    extra={"error_type": type(prune_error).__name__},
                )
    finally:
        timer.cancel()

    return InternalJobTickResponse(
        scanned_orders=summary.scanned_orders,
        cancelled_orders=summary.cancelled_orders,
        reconciliation_orders=summary.reconciliation_orders,
        processed_refunds=summary.processed_refunds,
        refund_dispatch_skipped=summary.refund_dispatch_skipped,
        notifications_sent=summary.notifications_sent,
        notifications_retried=summary.notifications_retried,
        notifications_dead_letter=summary.notifications_dead_letter,
        notifications_obsolete=summary.notifications_obsolete,
        pruned_outbox=pruned_outbox,
        pruned_push_subscriptions=pruned_push_subscriptions,
        timed_out=stop_event.is_set(),
    )
