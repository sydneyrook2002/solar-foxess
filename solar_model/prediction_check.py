"""How a prediction turned out, once its day is over.

A finish forecast is held against what the plant then made. A "less light" verdict is held against the satellite's hourly sunlight for
those hours, which the verdict never saw: it was made from the inverter's own readings. The satellite is a rough referee: an hourly
average over a few kilometres, so it misses small clouds. On Pugal, 1 to 7 December, it read under 90% in 9 of the 13 hours the plant was
under three quarters of usual, and in 2 of the 20 hours the plant was normal.

Minutes are after midnight, IST. Sunlight rows are {hour: W/m2}, where hour 11 is 10:00 to 11:00. Pure functions: figures in, figures out.
"""

from __future__ import annotations

from typing import Any

from solar_model.day_forecast import energy
from solar_model.stops import find_stops

DAY_SEEN = 17 * 60      # readings that end before this leave the rest of the day unknown, not zero
SKY_MIN = 30            # the satellite figure is an hour's average over a few kilometres: a shorter dip does not show in it
SKY_DAYS = 5
SKY_LESS = 0.9


def check_finish(logged: dict[str, Any], readings: list[tuple[int, float]]) -> dict[str, Any] | None:
    """{actual, predicted, miss (+ means we said too much), within, stoppedMin}, from the finished day's readings.
    None when they are not all there (a plant gone silent): it cannot be judged."""
    day = sorted(readings)
    if not day or day[-1][0] < DAY_SEEN:
        return None
    at = logged["at"]
    came = energy(day, at, 24 * 60)
    miss = logged["rest"] - came
    stopped = sum(s["to"] - max(s["from"], at) for s in find_stops(day) if s["to"] > at)
    return {"predicted": round(logged["made"] + logged["rest"], 2), "actual": round(energy(day, 0, 24 * 60), 2),
            "miss": round(miss, 2), "within": None if logged.get("give") is None else abs(miss) <= logged["give"] + 0.05, "stoppedMin": stopped}


def check_sky(start: int, end: int, day: dict[int, float], earlier: list[dict[int, float]]) -> dict[str, Any] | None:
    """{sun: "less" | "normal" | "tooShort", pct}: sunlight in those hours against the brighter of recent days.
    None when the sunlight figures are not there to judge by."""
    if end - start < SKY_MIN:
        return {"sun": "tooShort", "pct": None}
    got = usual = 0.0
    for hour in range(start // 60 + 1, (end - 1) // 60 + 2):
        minutes = min(end, hour * 60) - max(start, (hour - 1) * 60)
        past = sorted(d[hour] for d in earlier if d.get(hour) is not None)
        if day.get(hour) is None or len(past) < SKY_DAYS:
            return None
        got += minutes * day[hour]
        usual += minutes * past[round(0.8 * (len(past) - 1))]
    if usual <= 0:
        return None
    share = got / usual
    return {"sun": "less" if share < SKY_LESS else "normal", "pct": round(100 * share)}
