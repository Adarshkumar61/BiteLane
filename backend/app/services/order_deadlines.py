from datetime import datetime, timedelta, timezone

from app.core.config import Settings
from app.models import Order


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def acceptance_deadline(order: Order, settings: Settings) -> datetime | None:
    if order.paid_at is None:
        return None
    return as_utc(order.paid_at) + timedelta(
        seconds=settings.order_acceptance_timeout_seconds
    )
