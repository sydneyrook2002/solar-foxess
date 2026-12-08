"""Which half hours of the day does a plant fall far short, again and again, against what IT should make under a clear sky?

The yardstick is built from this plant's own place, size and roof angle and nothing else: no neighbouring plant, and not the plant's own
usual level either (a plant that is shaded most of the day has a low usual level, so its shadow would look normal). Clouds come and go
but a fixed shadow is there every day, so each half hour is judged on the plant's BETTER days. The measured sunlight is used only to
check that the sky really was clear at that time on a few of the days; without that, a cloudy fortnight would read as shade.

Pure functions: readings in, windows out.
"""

from __future__ import annotations

from datetime import date
from statistics import median
from typing import Any

from solar_model.geometry import clear_sky_ghi, optical_factor, sun_position, tilted_irradiance
from solar_model.healthy import hour_pr

SLOTS = [8 + i / 2 for i in range(16)]   # half hours starting 08:00 to 15:30; earlier and later the clear-sky figure is too rough to judge
GOOD_DAY = 0.8                           # "better days": the level reached or beaten on one day in five
LOW_BELOW = 0.70                         # a sound plant stays above this on its better days (checked on the unshaded Salem roof)
MIN_DAYS = 5
MIN_CLEAR_DAYS = 3
CLEAR_SKY_INDEX = 0.7                    # measured sunlight at least this share of a clear sky counts as clear (it reads low late in the day)
MIN_JUDGED_SLOTS = 10
_COMPASS = ["north", "north-east", "east", "south-east", "south", "south-west", "west", "north-west"]


def clear_sky_kw(lat: float, lon: float, day: date, slot: float, tilt: float, facing: float, kwp: float) -> float:
    """AC kW a healthy plant of this size makes in the half hour starting at `slot` (IST hours) under a clear sky."""
    middle = slot + 0.25
    label = middle + 0.5                 # the geometry functions take the END of an hour centred on the moment wanted
    ghi = clear_sky_ghi(sun_position(lat, lon, day, middle)[0])
    poa = tilted_irradiance(ghi, lat, lon, day, label, tilt, facing)
    if poa <= 0:
        return 0.0
    return kwp * poa / 1000.0 * hour_pr(None, poa) * optical_factor(ghi, lat, lon, day, label, tilt, facing)


def _quantile(values: list[float], q: float) -> float:
    v = sorted(values)
    at = q * (len(v) - 1)
    lo = int(at)
    return v[lo] + (v[min(lo + 1, len(v) - 1)] - v[lo]) * (at - lo)


def _compass(lat: float, lon: float, day: date, hour: float) -> str:
    return _COMPASS[int((sun_position(lat, lon, day, hour)[1] + 22.5) // 45) % 8]


def _share(power: dict[tuple[date, float], float], day: date, slots: list[float], place: tuple[float, float, float, float, float]) -> float | None:
    """What the plant made over these half hours of one day, as a share of its clear-sky figure for the ones it reported."""
    lat, lon, tilt, facing, kwp = place
    have = [s for s in slots if (day, s) in power]
    expected = sum(clear_sky_kw(lat, lon, day, s, tilt, facing, kwp) for s in have)
    return sum(power[(day, s)] for s in have) / expected if expected > 0 else None


def _sky(sunlight: dict[tuple[date, int], float], day: date, slots: list[float], lat: float, lon: float) -> float | None:
    """Measured sunlight over these half hours as a share of a clear sky."""
    got = clear = 0.0
    for slot in slots:
        label = int(slot) + 1
        if (day, label) in sunlight:
            got += sunlight[(day, label)]
            clear += clear_sky_ghi(sun_position(lat, lon, day, label - 0.5)[0])
    return got / clear if clear > 0 else None


def find_shade(power: dict[tuple[date, float], float], sunlight: dict[tuple[date, int], float],
               lat: float, lon: float, tilt: float, facing: float, kwp: float) -> dict[str, Any]:
    """power: mean AC kW per (day, half-hour start). sunlight: measured horizontal W/m2 per (day, hour label = the hour's end).

    Returns {judged, days, windows, byDay}. byDay is the proof, one row per day: what the plant made in the low hours and in the other
    half hours (each as a share of its clear-sky figure), and how clear the sky was in the low hours (in all of them if none is low). A window is at least an hour long; `pct` is what the better days reached in it as a share of the
    clear-sky figure, `lowDays` of `days` is how many days fell short over the whole window, and `look` is where the sun stands then (where to look for the
    thing in the way). judged is False when too few half hours had enough days with a clear sky."""
    days = sorted({d for d, _ in power})
    low: list[dict[str, Any]] = []
    judged = 0
    for slot in SLOTS:
        ratios, clear_days = [], 0
        for d in days:
            if (d, slot) not in power:
                continue
            expected = clear_sky_kw(lat, lon, d, slot, tilt, facing, kwp)
            if expected <= 0:
                continue
            ratios.append(power[(d, slot)] / expected)
            label = int(slot) + 1
            clear = clear_sky_ghi(sun_position(lat, lon, d, label - 0.5)[0])
            if clear > 0 and sunlight.get((d, label), 0.0) >= CLEAR_SKY_INDEX * clear:
                clear_days += 1
        if len(ratios) < MIN_DAYS or clear_days < MIN_CLEAR_DAYS:
            continue
        judged += 1
        good = _quantile(ratios, GOOD_DAY)
        if good < LOW_BELOW:
            low.append({"slot": slot, "good": good})
    runs: list[list[dict[str, Any]]] = []
    for s in low:
        if runs and runs[-1][-1]["slot"] + 0.5 == s["slot"]:
            runs[-1].append(s)
        else:
            runs.append([s])
    place = (lat, lon, tilt, facing, kwp)
    windows = []
    shaded: list[float] = []
    for run in runs:
        if len(run) < 2:
            continue
        start, end = run[0]["slot"], run[-1]["slot"] + 0.5
        first, last = _compass(lat, lon, days[-1], start + 0.25), _compass(lat, lon, days[-1], end - 0.25)
        slots = [s["slot"] for s in run]
        shaded += slots
        shares = [x for x in (_share(power, d, slots, place) for d in days) if x is not None]
        windows.append({
            "from": start, "to": end, "pct": round(100 * median(s["good"] for s in run)),
            "days": len(shares), "lowDays": sum(1 for x in shares if x < LOW_BELOW),
            "look": first if first == last else f"{first} to {last}",
        })
    pct = lambda x: None if x is None else round(100 * x)
    rows = [{"date": d.isoformat(), "low": pct(_share(power, d, shaded, place)),
             "rest": pct(_share(power, d, [s for s in SLOTS if s not in shaded], place)),
             "sky": pct(min(1.0, _sky(sunlight, d, shaded or SLOTS, lat, lon) or 0.0) or None)} for d in days]
    return {"judged": bool(windows) or judged >= MIN_JUDGED_SLOTS, "days": len(days), "windows": windows, "byDay": rows}
