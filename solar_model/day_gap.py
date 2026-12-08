"""One day of one plant against its own solar model: where the difference between expected and generated came from.

Four parts, which always add up to expected minus generated:
  - stopped: daylight when the model expected output and the inverter made none or sent nothing (power cut, switched off, offline);
  - shade: how far short it was during its own repeating shade hours (solar_model.shade);
  - cloud: how much further short it was during stretches judged likely cloud (solar_model.cloud) than in its other hours that day,
    so the loss it has anyway is not put down to the sky;
  - other: everything else. It can be negative, when the plant beat the model at other times.

Pure functions: readings and the day's expected output in, figures out.
"""

from __future__ import annotations

from typing import Any

STEP_H = 1 / 12                  # five-minute steps
FIRST_STEP, LAST_STEP = 5 * 12, 20 * 12
WORTH_EXPECTING_KW = 0.3         # below this (dawn, dusk) a silent or idle inverter is normal
IDLE_KW = 0.02
LAG_H = 1 / 3                    # real output trails the satellite sunlight by about 20 minutes


def _expected_kw(hourly: dict[int, float], step: int) -> float:
    """The model's kW for a five-minute step; `hourly` is keyed by the hour's END (label 11 is 10:00 to 11:00)."""
    return hourly.get(int((step + 0.5) * STEP_H - LAG_H) + 1, 0.0)


def _by_step(readings: list[tuple[float, float]]) -> dict[int, float]:
    """readings: (IST clock hours, kW). Mean per five-minute step."""
    got: dict[int, list[float]] = {}
    for hour, kw in readings:
        got.setdefault(int(hour / STEP_H), []).append(kw)
    steps = {k: sum(v) / len(v) for k, v in got.items()}
    # Readings arrive a little unevenly, so one can leave a step empty without the inverter having been silent: a single empty step
    # takes its neighbour's value. Two or more in a row are a real gap.
    for k in [k + 1 for k in steps if k + 1 not in steps and k + 2 in steps]:
        steps[k] = (steps[k - 1] + steps[k + 1]) / 2
    return steps


def split_day(readings: list[tuple[float, float]], hourly: dict[int, float], windows: list[dict[str, Any]],
              expected_kwh: float, made_kwh: float, until: float | None = None,
              clouds: list[tuple[float, float]] | None = None) -> dict[str, float]:
    """Where expected minus made went. `until` (IST hours) ends a day still in progress; later steps are not counted."""
    steps = _by_step(readings)
    stopped = shade = clouded = clouded_expected = rest = rest_expected = 0.0
    for step in range(FIRST_STEP, LAST_STEP):
        clock = step * STEP_H
        if until is not None and clock >= until:
            break
        kw = _expected_kw(hourly, step)
        if kw <= 0:
            continue
        real = steps.get(step)
        if kw > WORTH_EXPECTING_KW and (real is None or real < IDLE_KW):
            stopped += (kw - (real or 0.0)) * STEP_H
        elif real is not None and any(w["from"] <= clock < w["to"] for w in windows):
            shade += (kw - real) * STEP_H
        elif real is not None and any(a <= clock < b for a, b in clouds or []):
            clouded += (kw - real) * STEP_H
            clouded_expected += kw * STEP_H
        elif real is not None:
            rest += (kw - real) * STEP_H
            rest_expected += kw * STEP_H
    usual = max(0.0, rest / rest_expected) if rest_expected else 0.0  # the share it was short by when no cloud was seen
    shade, cloud = max(0.0, shade), max(0.0, clouded - usual * clouded_expected)
    return {"stopped": round(stopped, 2), "shade": round(shade, 2), "cloud": round(cloud, 2),
            "other": round(expected_kwh - made_kwh - stopped - shade - cloud, 2)}


def half_hours(readings: list[tuple[float, float]], hourly: dict[int, float]) -> list[tuple[float, float | None, float]]:
    """(half-hour start, kW made or None, kW expected) for the chart, over the hours the model expects anything or the plant reported."""
    steps = _by_step(readings)
    out = []
    for first in range(FIRST_STEP, LAST_STEP, 6):
        real = [steps[s] for s in range(first, first + 6) if s in steps]
        expected = sum(_expected_kw(hourly, s) for s in range(first, first + 6)) / 6
        if expected > 0 or any(v > IDLE_KW for v in real):
            out.append((first * STEP_H, round(sum(real) / len(real), 3) if real else None, round(expected, 3)))
    return out
