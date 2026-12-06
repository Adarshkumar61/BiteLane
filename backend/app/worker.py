import argparse
import logging
import signal
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from threading import Event

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings, validate_notification_settings
from app.core.logging import configure_logging
from app.db.session import get_engine
from app.services.auto_cancel import process_due_order_cancellations
from app.services.notifications import (
    NotificationBatchSummary,
    RealtimeBroadcaster,
    WebPushSender,
    process_due_notifications,
    prune_stale_notification_records,
)
from app.services.razorpay_client import RazorpayClient
from app.services.refunds import process_due_refunds

logger = logging.getLogger("bitelane.worker")


@dataclass(frozen=True)
class WorkerTickSummary:
    scanned_orders: int
    cancelled_orders: int
    reconciliation_orders: int
    processed_refunds: int
    refund_dispatch_skipped: bool
    notifications_sent: int = 0
    notifications_retried: int = 0
    notifications_dead_letter: int = 0
    notifications_obsolete: int = 0
    notifications_realtime_skipped: bool = False
    notifications_push_skipped: bool = False


def _build_session_factory() -> sessionmaker[Session]:
    engine = get_engine()
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def run_worker_tick(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    razorpay_factory: Callable[[], RazorpayClient] | None = None,
    realtime_broadcaster_factory: Callable[[], RealtimeBroadcaster] | None = None,
    webpush_sender_factory: Callable[[], WebPushSender] | None = None,
    now: datetime | None = None,
    stop_event: Event | None = None,
) -> WorkerTickSummary:
    current_time = now or datetime.now(timezone.utc)
    cancel_summary = process_due_order_cancellations(
        session_factory,
        settings,
        now=current_time,
    )

    processed_refunds = 0
    refund_dispatch_skipped = False
    if razorpay_factory is None:
        if settings.razorpay_key_id and settings.razorpay_key_secret:
            razorpay_factory = lambda: RazorpayClient(
                settings.razorpay_key_id or "",
                settings.razorpay_key_secret or "",
            )
        else:
            refund_dispatch_skipped = True

    if razorpay_factory is not None:
        processed_refunds = process_due_refunds(
            session_factory,
            settings,
            razorpay_factory,
            now=current_time,
        )

    notification_summary = NotificationBatchSummary(
        scanned_count=0,
        sent_count=0,
        retried_count=0,
        dead_letter_count=0,
        obsolete_count=0,
        realtime_skipped=False,
        push_skipped=False,
    )
    try:
        notification_summary = process_due_notifications(
            session_factory,
            settings,
            realtime_broadcaster_factory=realtime_broadcaster_factory,
            webpush_sender_factory=webpush_sender_factory,
            now=current_time,
            stop_event=stop_event,
        )
    except SQLAlchemyError:
        raise
    except Exception as error:
        logger.warning(
            "Notification dispatch batch failed without affecting order/refund work",
            extra={"error_type": type(error).__name__},
        )

    return WorkerTickSummary(
        scanned_orders=cancel_summary.scanned_count,
        cancelled_orders=cancel_summary.cancelled_count,
        reconciliation_orders=cancel_summary.reconciliation_count,
        processed_refunds=processed_refunds,
        refund_dispatch_skipped=refund_dispatch_skipped,
        notifications_sent=notification_summary.sent_count,
        notifications_retried=notification_summary.retried_count,
        notifications_dead_letter=notification_summary.dead_letter_count,
        notifications_obsolete=notification_summary.obsolete_count,
        notifications_realtime_skipped=notification_summary.realtime_skipped,
        notifications_push_skipped=notification_summary.push_skipped,
    )


def run_worker_loop(
    settings: Settings,
    *,
    stop_event: Event | None = None,
    session_factory: sessionmaker[Session] | None = None,
    razorpay_factory: Callable[[], RazorpayClient] | None = None,
    max_ticks: int | None = None,
) -> None:
    shutdown = stop_event or Event()
    configure_logging(settings)
    for warning in validate_notification_settings(settings):
        logger.warning(warning)
    factory = session_factory or _build_session_factory()
    logger.info(
        "BiteLane worker starting",
        extra={
            "poll_interval_seconds": settings.worker_poll_interval_seconds,
            "batch_size": settings.worker_batch_size,
            "acceptance_timeout_seconds": settings.order_acceptance_timeout_seconds,
        },
    )

    ticks = 0
    consecutive_db_failures = 0
    warned_missing_razorpay = False
    warned_missing_realtime = False
    warned_missing_push = False

    while not shutdown.is_set():
        if max_ticks is not None and ticks >= max_ticks:
            break
        ticks += 1
        try:
            summary = run_worker_tick(
                factory,
                settings,
                razorpay_factory=razorpay_factory,
                stop_event=shutdown,
            )
            if ticks % 300 == 0 and not shutdown.is_set():
                try:
                    pruned_outbox, pruned_subs = prune_stale_notification_records(
                        factory,
                        settings,
                    )
                    if pruned_outbox > 0 or pruned_subs > 0:
                        logger.info(
                            "Pruned expired notification records",
                            extra={
                                "pruned_outbox": pruned_outbox,
                                "pruned_push_subscriptions": pruned_subs,
                            },
                        )
                except Exception as prune_error:
                    logger.warning(
                        "Notification retention cleanup failed",
                        extra={"error_type": type(prune_error).__name__},
                    )
            consecutive_db_failures = 0
            if summary.refund_dispatch_skipped and not warned_missing_razorpay:
                warned_missing_razorpay = True
                logger.warning(
                    "Razorpay credentials are not configured; pending refund dispatch paused"
                )
            if summary.notifications_realtime_skipped and not warned_missing_realtime:
                warned_missing_realtime = True
                logger.warning(
                    "Supabase service role credentials are not configured; realtime broadcast dispatch paused"
                )
            if summary.notifications_push_skipped and not warned_missing_push:
                warned_missing_push = True
                logger.warning(
                    "VAPID credentials are not configured; web push dispatch paused"
                )
            if (
                summary.cancelled_orders > 0
                or summary.reconciliation_orders > 0
                or summary.processed_refunds > 0
                or summary.notifications_sent > 0
                or summary.notifications_retried > 0
                or summary.notifications_dead_letter > 0
                or summary.notifications_obsolete > 0
            ):
                logger.info(
                    "Worker tick completed",
                    extra={
                        "cancelled_orders": summary.cancelled_orders,
                        "reconciliation_orders": summary.reconciliation_orders,
                        "processed_refunds": summary.processed_refunds,
                        "notifications_sent": summary.notifications_sent,
                        "notifications_retried": summary.notifications_retried,
                        "notifications_dead_letter": summary.notifications_dead_letter,
                        "notifications_obsolete": summary.notifications_obsolete,
                    },
                )
        except SQLAlchemyError as error:
            consecutive_db_failures += 1
            logger.error(
                "Worker database error; disposing connection pool before retry",
                extra={
                    "consecutive_failures": consecutive_db_failures,
                    "error_type": type(error).__name__,
                },
            )
            try:
                bind = factory.kw.get("bind")
                if bind is not None:
                    bind.dispose()
            except Exception:
                pass
            backoff = min(30.0, settings.worker_poll_interval_seconds * (2 ** min(5, consecutive_db_failures)))
            shutdown.wait(backoff)
            continue
        except Exception as error:
            logger.error(
                "Unexpected worker iteration error",
                extra={"error_type": type(error).__name__},
            )

        if max_ticks is not None and ticks >= max_ticks:
            break
        shutdown.wait(settings.worker_poll_interval_seconds)

    logger.info("BiteLane worker stopped")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="BiteLane background cancellation & refund worker.")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single polling tick and exit.",
    )
    args = parser.parse_args(argv)

    settings = get_settings()
    stop_event = Event()

    def _handle_signal(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGINT, _handle_signal)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_signal)

    run_worker_loop(
        settings,
        stop_event=stop_event,
        max_ticks=1 if args.once else None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
