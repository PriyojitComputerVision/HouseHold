"""Single source of truth for 'now' and 'today'.

The current date is always taken from the system clock and interpreted in the
application time zone (IST / Asia/Kolkata by default), regardless of the
server's local time zone. Timestamps are stored in UTC.
"""

from __future__ import annotations

import calendar
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from app.core.config import get_settings


def app_tz() -> ZoneInfo:
    return ZoneInfo(get_settings().app_timezone)


def utcnow() -> datetime:
    """Timezone-aware current UTC time (used for stored timestamps)."""
    return datetime.now(UTC)


def now_local() -> datetime:
    """Current time in the application time zone (IST)."""
    return datetime.now(app_tz())


def today() -> date:
    """Today's date in IST, from the system clock."""
    return now_local().date()


def to_local(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(app_tz())


def ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def month_bounds(year: int, month: int) -> tuple[date, date]:
    last = calendar.monthrange(year, month)[1]
    return date(year, month, 1), date(year, month, last)


def add_months(year: int, month: int, delta: int) -> tuple[int, int]:
    idx = year * 12 + (month - 1) + delta
    return idx // 12, idx % 12 + 1


def month_label(year: int, month: int) -> str:
    return f"{calendar.month_name[month]} {year}"
