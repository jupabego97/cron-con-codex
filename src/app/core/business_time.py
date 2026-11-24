"""Business-calendar helpers shared by operational workflows."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

BUSINESS_TIMEZONE = ZoneInfo("America/Bogota")


def business_today() -> date:
    return datetime.now(BUSINESS_TIMEZONE).date()


def nightly_data_is_stale(finished_at: datetime | None, *, now: datetime | None = None) -> bool:
    """Allow the 05:15 fallback run and its processing window through 06:30."""
    if finished_at is None:
        return True
    local = (now or datetime.now(BUSINESS_TIMEZONE)).astimezone(BUSINESS_TIMEZONE)
    last_expected = local.date() - timedelta(days=int(local.time() < time(6, 30)))
    return finished_at.astimezone(BUSINESS_TIMEZONE).date() < last_expected
