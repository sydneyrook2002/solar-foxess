"""Which roof direction and tilt would give the most energy over a year here, and how much does the installed one give up?

This is a DESIGN estimate from the sunlight model, not something the plant's own readings can show: a few winter weeks cannot tell
a year's best angle (see orientation.py for what the readings can show). A year of typical sunlight is built from a clear sky scaled
by one typical clearness index, then put on each candidate roof angle with the same transposition the rest of the model uses. The
absolute level is not claimed; only the RELATIVE yield between angles is, and that ranking is steady because every angle sees the same
sky. It assumes a typical year: a monsoon-heavy place favours flatter, more diffuse-friendly angles slightly more than shown.

Pure functions: no data, no network.
"""

from __future__ import annotations

from datetime import date, timedelta
from functools import lru_cache
from typing import Any

from solar_model.geometry import clear_sky_ghi, sun_position, tilted_irradiance

CLEARNESS = 0.72                    # typical share of the clear-sky sunlight that arrives over a year in a mostly sunny climate
SAMPLE_DAYS = tuple(range(7, 366, 15))
HOURS = range(6, 19)
TILTS = tuple(range(0, 41, 5))
FACINGS = tuple(range(0, 360, 10))
WORTH_SAYING_PCT = 3.0              # a gain smaller than this is not worth a roof job; say the installed angle is already close


@lru_cache(maxsize=64)
def _sky(lat: float, lon: float) -> tuple[tuple[date, int, float], ...]:
    """(day, hour label, horizontal sunlight in W/m2) for a typical year, sampled every 15 days."""
    out = []
    for doy in SAMPLE_DAYS:
        day = date(2026, 1, 1) + timedelta(days=doy - 1)
        for hour in HOURS:
            cos_z, _ = sun_position(lat, lon, day, hour - 0.5)
            ghi = clear_sky_ghi(cos_z) * CLEARNESS
            if ghi > 0:
                out.append((day, hour, ghi))
    return tuple(out)


def yearly_index(lat: float, lon: float, tilt: float, facing: float) -> float:
    """Typical-year sunlight on a roof at this angle, in kWh/m2 (relative use only)."""
    return sum(tilted_irradiance(g, lat, lon, d, h, tilt, facing) for d, h, g in _sky(round(lat, 2), round(lon, 2))) * 15 / 1000.0


@lru_cache(maxsize=64)
def _grid(lat: float, lon: float) -> tuple[tuple[float, int, int], ...]:
    return tuple((yearly_index(lat, lon, t, f if t > 0 else 180), t, f) for t in TILTS for f in (FACINGS if t > 0 else (180,)))


def suggest_rotation(lat: float, lon: float, tilt: float | None, facing: float | None, mounting: str | None = None) -> dict[str, Any] | None:
    """What a different direction and tilt would give over a year, against the installed one. None when the angle is unknown."""
    if tilt is None or facing is None:
        return None
    lat, lon = round(lat, 2), round(lon, 2)
    here = yearly_index(lat, lon, tilt, facing)
    if here <= 0:
        return None
    grid = _grid(lat, lon)
    best = max(grid)
    same_tilt = max((v, t, f) for v, t, f in grid if t == min(TILTS, key=lambda x: abs(x - tilt)))
    gain = lambda v: round(100.0 * (v / here - 1.0), 1)   # noqa: E731
    out = {
        "installed": {"tiltDeg": tilt, "facingDeg": facing},
        "bestRotation": {"tiltDeg": same_tilt[1], "facingDeg": same_tilt[2], "gainPct": gain(same_tilt[0])},
        "best": {"tiltDeg": best[1], "facingDeg": best[2], "gainPct": gain(best[0])},
        "worthSaying": gain(same_tilt[0]) >= WORTH_SAYING_PCT or gain(best[0]) >= WORTH_SAYING_PCT,
        "mounting": mounting,
        "basis": "A typical year of sunlight from the sunlight model (relative yield between angles only), not this plant's readings.",
    }
    return out
