"""Eastern Time (``America/New_York``) date and time formatting helpers."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

EASTERN_TZ = ZoneInfo("America/New_York")


def today_et() -> str:
    """Return today's calendar date in ``America/New_York`` as ``YYYY-MM-DD``."""
    return datetime.now(EASTERN_TZ).strftime("%Y-%m-%d")


def parse_utc_to_et(start_time_utc: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp and convert it to ``America/New_York``."""
    cleaned = start_time_utc.strip()
    if cleaned.endswith("Z"):
        cleaned = f"{cleaned[:-1]}+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=ZoneInfo("UTC"))
    return dt.astimezone(EASTERN_TZ)


def format_et_date(dt_et: datetime) -> str:
    """Format an Eastern Time datetime as ``Mon. Dec. 21`` (``%a. %b. %d``)."""
    localized = dt_et.astimezone(EASTERN_TZ) if dt_et.tzinfo else dt_et
    return localized.strftime("%a. %b. %d")


def format_et_time(dt_et: datetime) -> str:
    """Format an Eastern Time datetime as ``2:00 PM ET`` (leading zero stripped)."""
    localized = dt_et.astimezone(EASTERN_TZ) if dt_et.tzinfo else dt_et
    return localized.strftime("%I:%M %p ET").lstrip("0")
