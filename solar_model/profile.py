"""What a plant does at each hour of the day against the sunlight model, learned from its own finished days, for the hour-by-hour chart.

Repeating shadows are found separately, in solar_model.shade.

Pure functions: observations in, tables out.
"""

from __future__ import annotations

from statistics import median
from typing import Any

PROFILE_HOURS = range(8, 17)       # hour labels (the hour's end): 07:00 to 16:00
MIN_SUNLIGHT_WM2 = 150.0


def hour_profile(obs: list[dict[str, Any]]) -> dict[str, Any]:
    """obs: dicts with date, hour (label), ghi (W/m2 horizontal), kw (real power). The hours with usable data and the days behind them."""
    by_hour: dict[int, set[Any]] = {}
    for o in obs:
        if o["hour"] in PROFILE_HOURS and o["ghi"] >= MIN_SUNLIGHT_WM2 and o["kw"] > 0.0:
            by_hour.setdefault(o["hour"], set()).add(o["date"])
    return {"days": len(set().union(*by_hour.values())) if by_hour else 0,
            "hours": [{"hour": h, "days": len(by_hour[h])} for h in sorted(by_hour)]}


def hour_kw_table(rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    """Real output against the solar model for the same hours, in kW, so the gap can be drawn instead of described.

    rows: dicts with date, hour (label), real (AC kW the plant made), model (kW the solar model gives that hour), optional alt (kW the model would give at another roof angle). Per hour label it returns the
    median of each, the share of the model the plant made (median of the per-day ratios), and every day's real kW (for dots showing the spread)."""
    by_hour: dict[int, list[dict[str, Any]]] = {}
    for r in rows:
        if r["model"] > 0.05 and r["real"] >= 0:
            by_hour.setdefault(r["hour"], []).append(r)
    out: dict[int, dict[str, Any]] = {}
    for hour, items in by_hour.items():
        out[hour] = {
            "realKw": round(median(i["real"] for i in items), 3),
            "modelKw": round(median(i["model"] for i in items), 3),
            "pctOfModel": round(100 * median(i["real"] / i["model"] for i in items)),
            **({"altKw": round(median(i["alt"] for i in items if i.get("alt") is not None), 3)} if any(i.get("alt") is not None for i in items) else {}),
            "dayKw": [round(i["real"], 2) for i in sorted(items, key=lambda i: str(i["date"]))],
            "kwDays": len(items),
        }
    return out
