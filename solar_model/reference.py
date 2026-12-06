"""The expected performance ratio (PR) of a plant: the fixed baseline, the fitted one, and the wash-anchored one."""

from __future__ import annotations

import math
from datetime import datetime
from datetime import timedelta
from statistics import median
from typing import Any


EXPECTED_PR_FACTOR = 0.78


# Real output trails the sunlight model. Checked on the clearest days of Oct-Nov 2026 for three plants (two on one street, one
# 100 km away): the best fit was a 20 minute delay for all three, cutting the hourly error by about 40%. Overcast days are
# dominated by cloud error and show no clear preference, so the shift is judged on clear days only.
MODEL_LAG_MS = 1_200_000


def _fit_reference_pr(ratios: list[float]) -> tuple[float, int] | None:
    usable = [value for value in ratios if .35 <= value <= 1.15]
    if len(usable) < 5:
        return None
    middle = median(usable)
    typical = [value for value in usable if abs(value - middle) <= middle * .25]
    return (round(median(typical), 4), len(typical)) if len(typical) >= 5 else None


def clean_from(wash_date: str, wash_time: str = "evening") -> str:
    """First day the panels were clean. A wash after sunset (the default) leaves the wash day as dirty output;
    a morning wash makes the wash day itself the first clean day."""
    if wash_time == "morning":
        return wash_date
    return (datetime.strptime(wash_date, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()


def _anchored_baseline(history: list[tuple[str, float]], wash_dates: list[Any], day: str) -> tuple[float, int] | None:
    """Clean-panel efficiency a plant is judged against.

    A rolling window would follow the plant's own decline as dust builds, so the baseline is pinned instead:
    the first 14 days after the latest wash on or before `day`; with no wash logged, the better half of all
    earlier days (dirt only ever lowers the ratio). Returns (ratio, days) or None when there is too little data.
    """
    earlier = [(d, r) for d, r in history if d < day]
    starts = [clean_from(*(w if isinstance(w, tuple) else (w,))) for w in wash_dates]
    starts = [c for c in starts if c <= day]
    if starts:
        start = max(starts)
        end = (datetime.strptime(start, "%Y-%m-%d").date() + timedelta(days=14)).isoformat()
        return _fit_reference_pr([r for d, r in earlier if start <= d < end])
    usable = [r for _, r in earlier if .35 <= r <= 1.15]
    if len(usable) < 5:
        return None
    mid = median(usable)
    return _fit_reference_pr([r for r in usable if r >= mid])


def assess_plant_pr(weather: dict[str, Any], generation: dict[str, float], capacity: float) -> tuple[tuple[float, int] | None, dict[str, Any]]:
    """Fit completed days and report which input limited calibration."""
    days: dict[str, dict[int, float]] = {}
    for row in weather.get("hours", []):
        day, hour, value = row.get("date"), row.get("hour"), row.get("gtiWm2")
        if row.get("tilted") is not False and isinstance(hour, int) and 5 <= hour <= 19 and isinstance(value, (int, float)) and math.isfinite(value):
            days.setdefault(day, {})[hour] = max(0, value)
    irradiation = {day: sum(hours.values()) / 1000 for day, hours in days.items() if len(hours) == 15}
    paired = {day: energy for day, energy in generation.items() if day in irradiation and irradiation[day] >= 1.8}
    fit = _fit_reference_pr([energy / (capacity * irradiation[day]) for day, energy in paired.items()]) if capacity > 0 else None
    return fit, {
        "generationDays": len(generation),
        "completeIrradianceDays": len(irradiation),
        "pairedDays": len(paired),
        "status": "fitted" if fit else "insufficient-paired-data" if len(paired) < 5 else "inconsistent-days",
    }


def estimate_plant_pr(weather: dict[str, Any], generation: dict[str, float], capacity: float) -> tuple[float, int] | None:
    return assess_plant_pr(weather, generation, capacity)[0]
