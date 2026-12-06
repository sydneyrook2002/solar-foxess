"""Dates, windows and time labels: small pure helpers shared by history, compare, cleaning and diagnostics.

Times are local plant time (SOLAR_TIMEZONE). Nothing here touches the database, the cache or FoxESS.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import HTTPException

from analytics import SOLAR_TIMEZONE


def local_ms(text: str) -> int | None:
    try:
        # fromisoformat is many times faster than strptime, and this runs once per reading (tens of thousands per page).
        return int(datetime.fromisoformat(str(text)[:19]).replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
    except ValueError:
        return None


def period_end(dimension: str, year: int, month: int | None, day: int | None) -> float:
    if dimension == "day":
        start = datetime(year, month or 1, day or 1)
        end = start + timedelta(days=1)
    elif dimension == "month":
        end = datetime(year + (month == 12), (month or 1) % 12 + 1, 1)
    else:
        end = datetime(year + 1, 1, 1)
    return end.replace(tzinfo=SOLAR_TIMEZONE).timestamp()


def bucket_time_label(time_str: str) -> str:
    """Round HH:MM to 5-minute buckets so multi-account points align cleanly."""
    if len(time_str) >= 16:
        date_part = time_str[5:10]
        hh = time_str[11:13]
        mm = int(time_str[14:16])
        bucket_mm = (mm // 5) * 5
        return f"{date_part} {hh}:{bucket_mm:02d}"
    return time_str


def parse_dt_param(val: str, is_end: bool) -> datetime:
    if "T" in val:
        return datetime.strptime(val[:16], "%Y-%m-%dT%H:%M")
    dt = datetime.strptime(val[:10], "%Y-%m-%d")
    return dt.replace(hour=23, minute=59, second=59, microsecond=0) if is_end else dt.replace(
        hour=0, minute=0, second=0, microsecond=0
    )


def resolve_window(start_date: str | None, end_date: str | None, days: int) -> tuple[datetime, datetime]:
    now = datetime.now(SOLAR_TIMEZONE).replace(tzinfo=None)
    if bool(start_date) != bool(end_date):
        raise HTTPException(status_code=422, detail="Provide both a start and an end date.")
    if start_date and end_date:
        try:
            begin_dt = parse_dt_param(start_date, is_end=False)
            end_dt = min(parse_dt_param(end_date, is_end=True), now)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Enter a valid date and time.") from exc
        if not timedelta(0) < end_dt - begin_dt <= timedelta(days=7):
            raise HTTPException(status_code=422, detail="Choose a past window of up to seven days, with an end after its start.")
        return begin_dt, end_dt
    end_dt = now
    begin_dt = (now - timedelta(days=max(days - 1, 0))).replace(hour=0, minute=0, second=0, microsecond=0)
    return begin_dt, end_dt
