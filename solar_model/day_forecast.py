"""Where this plant is likely to finish today, from its own recent days and how today has gone so far.

The rest of the day is what the plant made after this time of day on its recent days (the middle one), moved half way towards today's
pace. It was the steadiest of the ways tried on 43 plant-days of real readings (typical miss 1.5 kWh at 10:00, 0.7 at noon, 0.4 at
14:00). Its own shade and losses are in it already. It knows nothing about clouds still to come.

Minutes are after midnight, IST. Pure functions: readings in, figures out.
"""

from __future__ import annotations

from statistics import median
from typing import Any

Day = list[tuple[int, float]]
FIRST, LAST = 8 * 60, 16 * 60      # earlier there is too little of today to go on, later too little left to say
MIN_DAYS = 5
GAP_MIN = 15
PACE_MAX = 1.4


def energy(day: Day, start: int, end: int) -> float:
    total = 0.0
    for (m0, a), (m1, b) in zip(day, day[1:]):
        if start <= m0 and m1 <= end and m1 - m0 <= GAP_MIN:
            total += (a + b) / 2 * (m1 - m0) / 60
    return total


def _full(day: Day) -> bool:
    """A day with most of its readings and some sun, so that it can stand for the plant."""
    return len(day) > 80 and energy(day, 0, 24 * 60) > 4


def _rest(today: Day, history: list[Day], cut: int) -> float:
    usual_so_far = median(energy(d, 0, cut) for d in history)
    pace = min(PACE_MAX, energy(today, 0, cut) / usual_so_far) if usual_so_far > 0.3 else 1.0
    return median(energy(d, cut, 24 * 60) for d in history) * (0.5 + 0.5 * pace)


def forecast_rest(today: Day, history: list[Day]) -> dict[str, Any] | None:
    """{rest: kWh still to come, give: how far such a figure was out on this plant's own days, days, at: minute}, or None."""
    today = sorted(today)
    days = [d for d in (sorted(h) for h in history) if _full(d)]
    if not today or len(days) < MIN_DAYS or not FIRST <= today[-1][0] <= LAST:
        return None
    cut = today[-1][0]
    # The same sum done for each recent day from the other days shows how far out it tends to be (four times in five it was closer).
    misses = sorted(abs(_rest(d, days[:i] + days[i + 1:], cut) - energy(d, cut, 24 * 60)) for i, d in enumerate(days))
    return {"rest": round(_rest(today, days, cut), 2), "give": round(misses[round(0.8 * (len(misses) - 1))], 1), "days": len(days), "at": cut}
