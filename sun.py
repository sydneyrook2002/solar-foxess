"""When the sun is up, from the plants' own location.

The working day runs from half an hour before sunrise (inverters log from about then) to an hour and a half after sunset, when every
inverter has stopped and the day's data no longer changes. Everything that must know "is it daytime" or "is this day finished" asks
here. Pure astronomy plus one remembered point (the centre of the plants); no database, no cache, no FoxESS.
"""

from __future__ import annotations

import math
from datetime import date, datetime
from typing import Any

from analytics import SOLAR_TIMEZONE

_FALLBACK_DAY = (6.0, 19.5)
_site_center: tuple[float, float] | None = None


def sun_times(lat: float, lon: float, on: date) -> tuple[float, float]:
    """Sunrise and sunset as IST hours (NOAA solar position approximation, within a couple of minutes)."""
    g = 2 * math.pi / 365 * (on.timetuple().tm_yday - 1)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g) - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    la = math.radians(lat)
    cos_ha = math.cos(math.radians(90.833)) / (math.cos(la) * math.cos(decl)) - math.tan(la) * math.tan(decl)
    ha = math.degrees(math.acos(max(-1.0, min(1.0, cos_ha))))
    rise_utc = 720 - 4 * (lon + ha) - eqtime
    set_utc = 720 - 4 * (lon - ha) - eqtime
    return (rise_utc + 330) / 60, (set_utc + 330) / 60


def day_window_hours(on: date | None = None) -> tuple[float, float]:
    if _site_center is None:
        return _FALLBACK_DAY
    today = on or datetime.now(SOLAR_TIMEZONE).date()
    rise, sset = sun_times(_site_center[0], _site_center[1], today)
    return max(0.0, rise - 0.5), min(23.9, sset + 1.5)


def update_site_center(accounts: list[dict[str, Any]]) -> None:
    global _site_center
    pts = []
    for a in accounts:
        m = a.get("siteMeta") or {}
        try:
            pts.append((float(m["latitude"]), float(m["longitude"])))
        except (KeyError, TypeError, ValueError):
            continue
    if pts:
        _site_center = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def is_daytime() -> bool:
    now = datetime.now(SOLAR_TIMEZONE)
    start, end = day_window_hours()
    return start <= now.hour + now.minute / 60 < end


def sun_phase(now: datetime | None = None) -> str:
    """'before' the working day starts, 'up', or 'down' once the sun has set."""
    now = now or datetime.now(SOLAR_TIMEZONE)
    start, end = day_window_hours(now.date())
    hour = now.hour + now.minute / 60
    if hour < start:
        return "before"
    return "down" if hour >= end - 1.5 else "up"


def solar_day_final(day_iso: str) -> float:
    """When a day's data stops changing: the end of that day's sun window (sunset plus 90 minutes), for today and for any past day.
    Anything fetched after that moment is the whole day and is kept for good; it is never fetched again."""
    d = datetime.strptime(day_iso, "%Y-%m-%d")
    start = d.replace(tzinfo=SOLAR_TIMEZONE).timestamp()
    return start + day_window_hours(d.date())[1] * 3600
