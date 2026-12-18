"""Campus restaurant opening/closing schedule evaluation (default Asia/Kolkata)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from typing import Iterable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DEFAULT_CAMPUS_TIMEZONE = "Asia/Kolkata"
WEEKDAY_SLUGS: tuple[str, ...] = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_WEEKDAY_SET = frozenset(WEEKDAY_SLUGS)


@dataclass(frozen=True)
class RestaurantScheduleStatus:
    is_closed: bool
    opening_time: Optional[str]
    closing_time: Optional[str]
    closed_days: list[str]
    timezone: str
    is_open_now: bool
    next_open_at: Optional[datetime]


def normalize_closed_days(values: Optional[Iterable[str]]) -> list[str]:
    """Validate and normalize weekday slugs into canonical mon..sun order."""
    if not values:
        return []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            raise ValueError("Closed days must be strings.")
        slug = raw.strip().lower()
        if slug not in _WEEKDAY_SET:
            raise ValueError(
                f"Invalid closed day '{raw}'. Expected one of {', '.join(WEEKDAY_SLUGS)}."
            )
        seen.add(slug)
    return [day for day in WEEKDAY_SLUGS if day in seen]


def validate_timezone_name(raw_timezone: str) -> str:
    cleaned = raw_timezone.strip()
    if not cleaned:
        raise ValueError("Timezone cannot be empty.")
    try:
        ZoneInfo(cleaned)
    except ZoneInfoNotFoundError as error:
        raise ValueError(f"Unknown IANA timezone '{cleaned}'.") from error
    return cleaned


def resolve_zoneinfo(raw_timezone: Optional[str]) -> tuple[str, ZoneInfo]:
    candidate = (raw_timezone or DEFAULT_CAMPUS_TIMEZONE).strip() or DEFAULT_CAMPUS_TIMEZONE
    try:
        return candidate, ZoneInfo(candidate)
    except ZoneInfoNotFoundError:
        return DEFAULT_CAMPUS_TIMEZONE, ZoneInfo(DEFAULT_CAMPUS_TIMEZONE)


def format_schedule_time(value: Optional[time]) -> Optional[str]:
    if value is None:
        return None
    return value.strftime("%H:%M")


def parse_schedule_time(raw_value: Optional[str | time]) -> Optional[time]:
    if raw_value is None:
        return None
    if isinstance(raw_value, time):
        return raw_value.replace(second=0, microsecond=0, tzinfo=None)
    cleaned = raw_value.strip()
    if not cleaned:
        return None
    for fmt in ("%H:%M", "%H:%M:%S"):
        try:
            parsed = datetime.strptime(cleaned, fmt).time()
            return parsed.replace(second=0, microsecond=0)
        except ValueError:
            continue
    raise ValueError("Time must use 24-hour HH:MM format (e.g. 09:00 or 22:30).")


def _utc_now(now: Optional[datetime]) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _shift_window_for_date(
    local_date,
    *,
    opening_time: Optional[time],
    closing_time: Optional[time],
    closed_days: set[str],
    tz: ZoneInfo,
) -> Optional[tuple[datetime, datetime]]:
    weekday_slug = WEEKDAY_SLUGS[local_date.weekday()]
    if weekday_slug in closed_days:
        return None

    if opening_time is None or closing_time is None:
        start = datetime.combine(local_date, time(0, 0), tzinfo=tz)
        end = datetime.combine(local_date + timedelta(days=1), time(0, 0), tzinfo=tz)
        return start, end

    start = datetime.combine(local_date, opening_time.replace(tzinfo=None), tzinfo=tz)
    if opening_time < closing_time:
        end = datetime.combine(local_date, closing_time.replace(tzinfo=None), tzinfo=tz)
    else:
        # Overnight schedule (e.g. 20:00 -> 02:00) closes on the following calendar day.
        end = datetime.combine(
            local_date + timedelta(days=1),
            closing_time.replace(tzinfo=None),
            tzinfo=tz,
        )
    return start, end


def evaluate_restaurant_schedule(
    *,
    is_closed: bool,
    opening_time: Optional[time],
    closing_time: Optional[time],
    closed_days: Optional[Iterable[str]],
    timezone_name: Optional[str],
    now: Optional[datetime] = None,
) -> RestaurantScheduleStatus:
    tz_name, tz = resolve_zoneinfo(timezone_name)
    normalized_days = normalize_closed_days(closed_days) if closed_days else []
    closed_day_set = set(normalized_days)
    open_str = format_schedule_time(opening_time)
    close_str = format_schedule_time(closing_time)

    if is_closed:
        return RestaurantScheduleStatus(
            is_closed=True,
            opening_time=open_str,
            closing_time=close_str,
            closed_days=normalized_days,
            timezone=tz_name,
            is_open_now=False,
            next_open_at=None,
        )

    # Check active service window from yesterday (for overnight schedules) or today.
    utc_current = _utc_now(now)
    local_current = utc_current.astimezone(tz)
    today = local_current.date()

    for offset in (-1, 0):
        candidate_date = today + timedelta(days=offset)
        window = _shift_window_for_date(
            candidate_date,
            opening_time=opening_time,
            closing_time=closing_time,
            closed_days=closed_day_set,
            tz=tz,
        )
        if window is not None:
            start, end = window
            if start <= local_current < end:
                return RestaurantScheduleStatus(
                    is_closed=False,
                    opening_time=open_str,
                    closing_time=close_str,
                    closed_days=normalized_days,
                    timezone=tz_name,
                    is_open_now=True,
                    next_open_at=None,
                )

    next_open_at: Optional[datetime] = None
    for offset in range(0, 8):
        candidate_date = today + timedelta(days=offset)
        window = _shift_window_for_date(
            candidate_date,
            opening_time=opening_time,
            closing_time=closing_time,
            closed_days=closed_day_set,
            tz=tz,
        )
        if window is None:
            continue
        start, _end = window
        if start > local_current:
            next_open_at = start
            break

    return RestaurantScheduleStatus(
        is_closed=False,
        opening_time=open_str,
        closing_time=close_str,
        closed_days=normalized_days,
        timezone=tz_name,
        is_open_now=False,
        next_open_at=next_open_at,
    )
