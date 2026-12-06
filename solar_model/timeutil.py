"""Time zone and time-stamp helpers shared by the solar model and the diagnostics."""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from datetime import timezone
from functools import lru_cache


SOLAR_TIMEZONE = timezone(timedelta(hours=5, minutes=30))


BUCKET_MS = 5 * 60 * 1000


@lru_cache(maxsize=16)
def _tz_from_offset(offset: str):
    # A handful of distinct offsets, parsed tens of thousands of times: parse each once.
    return datetime.strptime(offset, "%z").tzinfo


def parse_foxess_time(time_str: str) -> datetime | None:
    """Parse FoxESS timestamp like '2026-12-01 06:21:29 IST+0530' into naive local datetime."""
    if not time_str or len(time_str) < 19:
        return None
    try:
        dt = datetime.fromisoformat(time_str[:19])
        offset = time_str[-6:] if time_str[-6:-5] in ("+", "-") else time_str[-5:]
        if time_str.endswith("Z"):
            dt = dt.replace(tzinfo=timezone.utc)
        elif offset[:1] in ("+", "-"):
            dt = dt.replace(tzinfo=_tz_from_offset(offset))
        if dt.tzinfo is not None:
            return dt.astimezone(SOLAR_TIMEZONE).replace(tzinfo=None)
        return dt
    except ValueError:
        return None


def bucket_5min(dt: datetime) -> datetime:
    """Floor datetime to the nearest 5-minute boundary."""
    minute = (dt.minute // 5) * 5
    return dt.replace(minute=minute, second=0, microsecond=0)
