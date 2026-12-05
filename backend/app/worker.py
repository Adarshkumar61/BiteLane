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

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.db.session import get_engine
from app.services.auto_cancel import process_due_order_cancellations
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


def _build_session_factory() -> sessionmaker[Session]:
    engine = get_engine()
    return sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)


def run_worker_tick(
    session_factory: sessionmaker[Session],
    settings: Settings,
    *,
    razorpay_factory: Callable[[], RazorpayClient] | None = None,
    now: datetime | None = None,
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

    return WorkerTickSummary(
        scanned_orders=cancel_summary.scanned_count,
        cancelled_orders=cancel_summary.cancelled_count,
        reconciliation_orders=cancel_summary.reconciliation_count,
        processed_refunds=processed_refunds,
        refund_dispatch_skipped=refund_dispatch_skipped,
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

    while not shutdown.is_set():
        if max_ticks is not None and ticks >= max_ticks:
            break
        ticks += 1
        try:
            summary = run_worker_tick(
                factory,
                settings,
                razorpay_factory=razorpay_factory,
            )
            consecutive_db_failures = 0
            if summary.refund_dispatch_skipped and not warned_missing_razorpay:
                warned_missing_razorpay = True
                logger.warning(
                    "Razorpay credentials are not configured; pending refund dispatch paused"
                )
            if (
                summary.cancelled_orders > 0
                or summary.reconciliation_orders > 0
                or summary.processed_refunds > 0
            ):
                logger.info(
                    "Worker tick completed",
                    extra={
                        "cancelled_orders": summary.cancelled_orders,
                        "reconciliation_orders": summary.reconciliation_orders,
                        "processed_refunds": summary.processed_refunds,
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
