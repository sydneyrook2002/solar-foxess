"""Move a plant's clear-day curve to another date of the year.

The sun rises later and sets at a different time as the months pass, so a curve taken weeks ago cannot be compared clock time by clock
time: a late-October morning against a December one reads as a loss that is only the season. Only the SHAPE through the day is moved
(how high each hour stands against solar noon). The level stays the plant's own, because how clear and cool the air is cannot be told
from geometry.
"""

from __future__ import annotations

from datetime import date
from statistics import median
from typing import Any

from solar_model.geometry import IST_MERIDIAN_DEG, MIN_CLEAR_SKY_WM2, clear_sky_ghi, sun_position, tilted_irradiance
from solar_model.reference import MODEL_LAG_MS

_LAG_HOURS = MODEL_LAG_MS / 3_600_000


def _clear_on_roof(lat: float, lon: float, day: date, clock_hour: float, tilt: float, facing: float) -> float:
    """Clear-sky sunlight on the roof behind the output at this clock time (output trails sunlight)."""
    hour = clock_hour - _LAG_HOURS
    cos_z, _ = sun_position(lat, lon, day, hour)
    if cos_z <= 0:
        return 0.0
    return tilted_irradiance(clear_sky_ghi(cos_z), lat, lon, day, hour + 0.5, tilt, facing)


def season_adjust(bins: list[dict[str, Any]], bench_days: list[date], viewed: date, lat: float, lon: float,
                  tilt: float, facing: float) -> list[dict[str, Any]]:
    """The clear-day bins (minute, kw, lo, hi) reshaped to the sun of `viewed`."""
    noon = 12.0 + (IST_MERIDIAN_DEG - lon) * 4.0 / 60.0 + _LAG_HOURS

    def ratio(hour: float) -> float | None:
        then = median(_clear_on_roof(lat, lon, d, hour, tilt, facing) for d in bench_days)
        return _clear_on_roof(lat, lon, viewed, hour, tilt, facing) / then if then >= MIN_CLEAR_SKY_WM2 else None

    at_noon = ratio(noon)
    if not at_noon:
        return bins
    out = []
    for b in bins:
        r = ratio(b["minute"] / 60.0)
        if r is None:  # dawn and dusk: the sun is too low for the correction to mean anything, so no yardstick there
            continue
        scale = min(1.3, r / at_noon)
        out.append({**b, **{k: round(b[k] * scale, 3) for k in ("kw", "lo", "hi") if b.get(k) is not None}})
    return out
