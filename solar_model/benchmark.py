"""The clear-day benchmark: a plant's own typical output curve on its clearest days."""

from __future__ import annotations

from datetime import datetime
from datetime import timedelta
from statistics import median
from typing import Any


# ---------------------------------------------------------------- clear-day benchmark
# A plant's own best days are the fairest yardstick for a sunny day: same panels, same roof, same shadows, so a dip against
# them is a real loss and not a modelling guess. "Best" is set by capacity utilisation factor (CUF): the day's energy over
# kWp x 24 h. In Tamil Nadu a clear day lands near 20% (a 3.66 kWp plant makes about 18 kWh), so the cut-off scales with size.
CLEAR_CUF = 0.205


CLEAR_CUF_FLOOR = 0.17  # the shorter days of winter peak lower, so never ask for more than the plant's own recent best allows


BENCH_STEP_MIN = 15


def clear_day_cutoff_kwh(kwp: float, daily_kwh: dict[str, float], today_iso: str, lookback_days: int = 45) -> float:
    full = float(kwp) * 24.0
    since = (datetime.fromisoformat(today_iso) - timedelta(days=lookback_days)).date().isoformat()
    recent = [v for d, v in daily_kwh.items() if since <= d < today_iso and v > 0]
    best = max(recent) if recent else 0.0
    cutoff = min(CLEAR_CUF * full, 0.88 * best) if best else CLEAR_CUF * full
    return round(max(CLEAR_CUF_FLOOR * full, cutoff), 2)


def pick_clear_days(daily_kwh: dict[str, float], cutoff: float, today_iso: str, exclude: set[str] | None = None, limit: int = 6) -> list[str]:
    skip = exclude or set()
    days = sorted((d for d, v in daily_kwh.items() if v >= cutoff and d < today_iso and d not in skip), reverse=True)
    return days[:limit]


def build_clear_benchmark(day_points: list[list[tuple[int, float]]], min_days: int = 3) -> list[dict[str, Any]]:
    """day_points: for each clear day, (minute of day, kW) samples. Returns one row per 15 minutes with the median output of
    those days and the spread between their quartiles."""
    rows: list[dict[str, Any]] = []
    for start in range(330, 1141, BENCH_STEP_MIN):
        per_day: list[float] = []
        for pts in day_points:
            vals = [kw for minute, kw in pts if start <= minute < start + BENCH_STEP_MIN]
            if vals:
                per_day.append(sum(vals) / len(vals))
        if len(per_day) < min_days:
            continue
        per_day.sort()
        q = lambda p: per_day[min(len(per_day) - 1, int(round(p * (len(per_day) - 1))))]
        rows.append({"minute": start + BENCH_STEP_MIN // 2, "kw": round(median(per_day), 3), "lo": round(q(0.25), 3), "hi": round(q(0.75), 3)})
    return rows
