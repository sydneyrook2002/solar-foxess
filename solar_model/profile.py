"""What a plant does at each hour of the day compared with what the sunlight model says, learned from its own finished days.

Works for any plant, with or without neighbours: the measured sunlight already contains the cloud, so every hour with sunlight can be
used (not only clear ones). One hour on one day is noisy, because a cloud smaller than the satellite's view can pass over a roof; an hour
that is low on most days is not noise. So an hour is only called low when it is low on most of the days seen, and the number of days
behind every figure is returned so the page can say how much to trust it.

Pure functions: observations in, a profile out.
"""

from __future__ import annotations

from statistics import median
from typing import Any

from solar_model.geometry import tilted_irradiance

PROFILE_HOURS = range(8, 17)       # hour labels (the hour's end): 07:00 to 16:00
MIN_SUNLIGHT_WM2 = 150.0
LOW_BELOW = 0.80                   # an hour is "low" on a day when it makes under 80% of what its own overall level predicts
MIN_DAYS_PER_HOUR = 4
LOW_SHARE = 0.6                    # ... and an hour is called consistently low when it is low on at least this share of its days


def hour_profile(obs: list[dict[str, Any]], lat: float, lon: float, tilt: float, facing: float) -> dict[str, Any]:
    """obs: dicts with date, hour (label), ghi (W/m2 horizontal), kw (real power). tilt/facing: the roof angle to judge against.

    Returns per-hour medians (percent of the plant's own overall level, so 100 means "as expected for this plant"), the days behind
    each, and the consistently low windows."""
    rows = []
    for o in obs:
        if o["hour"] not in PROFILE_HOURS or o["ghi"] < MIN_SUNLIGHT_WM2 or o["kw"] <= 0.0:
            continue
        pred = tilted_irradiance(o["ghi"], lat, lon, o["date"], o["hour"], tilt, facing)
        if pred > 1.0:
            rows.append((o["date"], o["hour"], o["kw"] / pred))
    if not rows:
        return {"days": 0, "hours": [], "lowWindows": []}
    scale = median(r for _, _, r in rows)
    if scale <= 0:
        return {"days": 0, "hours": [], "lowWindows": []}
    by_hour: dict[int, dict[Any, float]] = {}
    for day, hour, r in rows:
        by_hour.setdefault(hour, {})[day] = r / scale
    hours = []
    low_hours = []
    for hour in sorted(by_hour):
        vals = list(by_hour[hour].values())
        med = median(vals)
        low = sum(1 for v in vals if v < LOW_BELOW)
        hours.append({"hour": hour, "medianPct": round(100 * med), "days": len(vals), "lowDays": low})
        if len(vals) >= MIN_DAYS_PER_HOUR and med < LOW_BELOW and low >= LOW_SHARE * len(vals):
            low_hours.append(hours[-1])
    windows: list[dict[str, Any]] = []
    for h in low_hours:
        if windows and windows[-1]["to"] == h["hour"] - 1:
            w = windows[-1]
            w["to"] = h["hour"]
            w["medianPct"] = min(w["medianPct"], h["medianPct"])
            w["days"] = max(w["days"], h["days"])
            w["lowDays"] = min(w["lowDays"], h["lowDays"])
        else:
            windows.append({"from": h["hour"] - 1, "to": h["hour"], "medianPct": h["medianPct"], "days": h["days"], "lowDays": h["lowDays"]})
    return {"days": len({d for d, _, _ in rows}), "hours": hours, "lowWindows": windows}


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
