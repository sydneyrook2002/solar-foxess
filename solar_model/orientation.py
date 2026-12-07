"""What roof angle fits a plant's real output? Compares the angle entered in Settings with the best fit over finished days.

A plant's output over the day has a shape. Sunlight on the roof has the same shape only if the roof angle is right, so searching
tilt and direction for the best match to the hourly output tells whether the entered angle is wrong. If no angle matches, the
output has a dip that sunlight cannot explain and the usual cause is a shadow at those hours.

Pure functions: observations in, a verdict out. No database, no FoxESS, no HTTP.
"""

from __future__ import annotations

import math
from datetime import date
from statistics import median
from typing import Any

from solar_model.geometry import sky_cover_pct, tilted_irradiance

# Hours with the sun well up, where the sunlight model is accurate (it drifts at dawn and dusk).
FIT_HOURS = range(9, 16)
MIN_SUNLIGHT_WM2 = 150.0
MAX_SKY_COVER_PCT = 12       # only hours with an (almost) clear sky: passing cloud makes hourly output and satellite sunlight disagree
TILT_GRID = tuple(range(0, 51, 5))
FACING_GRID = tuple(range(0, 360, 10))
MIN_OBSERVATIONS = 20
GOOD_FIT_RMS = 0.20          # plants that fit well show about 15-17% hourly error on clear hours (satellite hours against real output); within this is a good fit
CLEAR_GAIN = 0.05            # the best angle must beat the entered one by this much to say the entered angle is wrong
WINDOWS = (("morning", 9, 10), ("midday", 11, 13), ("afternoon", 14, 15))


def _predictions(obs: list[dict[str, Any]], lat: float, lon: float, tilt: float, facing: float) -> list[float]:
    return [tilted_irradiance(o["ghi"], lat, lon, o["date"], o["hour"], tilt, facing) for o in obs]


def _score(obs: list[dict[str, Any]], pred: list[float]) -> tuple[float, float]:
    """(relative RMS error, scale). The scale (kW per W/m2) is free: it is the plant's size and efficiency, not its angle."""
    ratios = [o["kw"] / p for o, p in zip(obs, pred) if p > 1.0]
    if len(ratios) < MIN_OBSERVATIONS:
        return math.inf, 0.0
    scale = median(ratios)
    if scale <= 0:
        return math.inf, 0.0
    rms = math.sqrt(sum((r / scale - 1.0) ** 2 for r in ratios) / len(ratios))
    return rms, scale


def _window_ratios(obs: list[dict[str, Any]], pred: list[float], scale: float) -> dict[str, dict[str, float] | None]:
    """Per part of the day: the real mean power and what the entered angle predicts (scaled to the plant's own overall level), in kW."""
    out: dict[str, dict[str, float] | None] = {}
    for name, lo, hi in WINDOWS:
        sel = [(o["kw"], scale * p) for o, p in zip(obs, pred) if lo <= o["hour"] <= hi]
        if not sel:
            out[name] = None
            continue
        real = sum(a for a, _ in sel) / len(sel)
        expected = sum(e for _, e in sel) / len(sel)
        out[name] = {"realKw": round(real, 2), "expectedKw": round(expected, 2), "pct": round(100.0 * real / expected) if expected > 0 else None}
    return out


def fit_orientation(obs: list[dict[str, Any]], lat: float, lon: float, entered_tilt: float | None, entered_facing: float | None) -> dict[str, Any]:
    """obs: dicts with date (datetime.date), hour (label, the hour's end), ghi (W/m2 horizontal) and kw (real panel power that hour).

    Returns the entered angle's fit, the best angle's fit, the range of angles that fit about as well, real and expected power per part
    of the day for the entered angle, and a verdict: "ok" (the entered angle explains the output), "mismatch" (it does not) or "unknown".
    On a mismatch, `angleFits` says whether SOME roof angle explains the output within the noise. If so, either the entered angle is wrong
    or the low hours are shaded (a morning shadow looks like a roof leaning west); if not, no roof angle can explain it, so shade
    or another fault is the likelier cause."""
    obs = [o for o in obs if o["hour"] in FIT_HOURS and o["ghi"] >= MIN_SUNLIGHT_WM2 and o["kw"] > 0.0
           and (sky_cover_pct(o["ghi"], lat, lon, o["date"], o["hour"]) or 0) <= MAX_SKY_COVER_PCT]
    if len(obs) < MIN_OBSERVATIONS:
        return {"verdict": "unknown", "observations": len(obs), "reason": "Not enough clear-sky hours on finished days to judge the roof angle yet."}
    results: list[tuple[float, float, float, float]] = []   # (rms, tilt, facing, scale)
    for tilt in TILT_GRID:
        for facing in FACING_GRID if tilt > 0 else (180,):  # a flat roof has no direction
            rms, scale = _score(obs, _predictions(obs, lat, lon, tilt, facing))
            if math.isfinite(rms):
                results.append((rms, float(tilt), float(facing), scale))
    if not results:
        return {"verdict": "unknown", "observations": len(obs), "reason": "The output could not be matched to sunlight."}
    best = min(results)
    near = [r for r in results if r[0] <= best[0] + 0.01]
    entered: dict[str, Any] | None = None
    verdict = "ok"
    if entered_tilt is not None and entered_facing is not None:
        pred = _predictions(obs, lat, lon, entered_tilt, entered_facing)
        rms, scale = _score(obs, pred)
        entered = {"tiltDeg": entered_tilt, "facingDeg": entered_facing, "rms": round(rms, 3), "windows": _window_ratios(obs, pred, scale)}
        if rms > GOOD_FIT_RMS:
            verdict = "mismatch"
    angular = lambda a, b: abs((a - b + 180) % 360 - 180)  # noqa: E731
    direction_tilt = entered_tilt if entered_tilt is not None else best[1]
    return {
        "direction": direction_estimate(obs, lat, lon, direction_tilt),
        "verdict": verdict,
        "angleFits": best[0] <= GOOD_FIT_RMS and (entered is None or entered["rms"] - best[0] >= CLEAR_GAIN),
        "noiseFloor": GOOD_FIT_RMS,
        "observations": len(obs),
        "days": len({o["date"] for o in obs}),
        "entered": entered,
        "best": {"tiltDeg": best[1], "facingDeg": best[2], "rms": round(best[0], 3)},
        "alsoFits": {
            "tiltMin": min(r[1] for r in near), "tiltMax": max(r[1] for r in near),
            "facingSpreadDeg": max((angular(a[2], b[2]) for a in near for b in near), default=0),
            "count": len(near),
        },
    }


def direction_estimate(obs: list[dict[str, Any]], lat: float, lon: float, tilt: float) -> dict[str, Any]:
    """Which way the panels face, going only by the output, at the tilt entered. `obs` are already the clear hours.

    Says so only when the output really pins it down: some direction explains the day, turning the roof changes the fit by more than
    the noise, and the directions that fit about as well span a quarter turn at most. Otherwise `canTell` is False and `why` says which
    of those failed. On low roofs this is the usual answer: turning a nearly flat panel hardly changes what it makes."""
    scores = [(_score(obs, _predictions(obs, lat, lon, tilt, f))[0], f) for f in FACING_GRID]
    scores = [s for s in scores if math.isfinite(s[0])]
    if not scores:
        return {"canTell": False, "why": "few"}
    best_rms, best = min(scores)
    if max(scores)[0] - best_rms < CLEAR_GAIN:
        return {"canTell": False, "why": "flat"}
    if best_rms > GOOD_FIT_RMS:
        return {"canTell": False, "why": "noFit"}
    offsets = [(f - best + 180) % 360 - 180 for r, f in scores if r <= best_rms + 0.01]
    if max(offsets) - min(offsets) > 90:
        return {"canTell": False, "why": "wide"}
    return {"canTell": True, "facingDeg": best, "fromDeg": (best + min(offsets)) % 360, "toDeg": (best + max(offsets)) % 360}


def date_of(iso: str) -> date:
    y, m, d = (int(x) for x in iso[:10].split("-"))
    return date(y, m, d)
