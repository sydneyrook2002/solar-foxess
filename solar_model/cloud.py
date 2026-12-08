"""Stretches where a plant made well under what it normally does at that time of day: was it cloud?

The yardstick is the plant's own: what it made at the same clock time on its better days of the last fortnight (the solar model for its
roof when there are too few days). A shadow that comes every day at the same time is already inside that figure, so shade can never be
counted as a loss here, nor as cloud; the plant's known shade hours are reported as shade. A stretch is called a likely cloud when the
inverter's readings also look like less light (panel voltage stayed normal, only the current was down) and the output either came back
or kept jumping up and down. The whole stretch is marked, from the first low reading until output is back.

Plants close by only add support and never decide. Minutes are after midnight, IST. Pure functions: readings in, stretches out.
"""

from __future__ import annotations

from typing import Any, Callable

FIRST, LAST = 7 * 60 + 30, 16 * 60 + 30
LOW = 0.75                 # a stretch starts when output is under this share of what is usual then ...
BACK = 0.85                # ... and ends when it is back above this
DEEP = 0.6                 # a single reading this low counts by itself
KW_PER_KWP = 0.1           # smaller shortfalls are wobble (0.37 kW on a 3.66 kWp roof)
GAP_MIN = 12               # a hole in the readings ends a stretch
JOIN_MIN = 10              # back for no longer than this is still the same cloudy stretch
LONG_MIN = 90
JUMP = 0.25                # a change between two readings this large, against the usual level, is the sky moving
USUAL_DAYS = 5             # fewer earlier days than this say nothing about what is usual
USUAL_SPAN = 8             # minutes either side that count as the same time of day
GOOD_DAY = 0.8             # the level reached or beaten on one day in five
NORMAL_VOLTS = (0.75, 1.2) # panel voltage against its own normal for the day
NEXT_DOOR_KM = 0.1
ZERO_KW = 0.05             # nothing at all is the business of solar_model.stops


def usual_kw(earlier: list[list[tuple[int, float]]], minute: int) -> float | None:
    """What the plant makes at this time of day on its better days, from the readings of earlier days (one list per day)."""
    levels = []
    for day in earlier:
        near = [kw for m, kw in day if abs(m - minute) <= USUAL_SPAN]
        if near:
            levels.append(sum(near) / len(near))
    if len(levels) < USUAL_DAYS:
        return None
    levels.sort()
    return levels[round(GOOD_DAY * (len(levels) - 1))]


def low_stretches(readings: list[tuple[int, float]], level: Callable[[int], float | None], kwp: float) -> list[dict[str, Any]]:
    """`level` gives what is usual at a minute. `to` is the reading where output was back; open=True if it had not come back."""
    out: list[dict[str, Any]] = []
    run: list[tuple[int, float, float]] = []

    def close(back_at: int | None) -> None:
        if run and (len(run) >= 2 or run[0][1] <= DEEP * run[0][2]):
            usual = sum(u for _, _, u in run) / len(run)
            made = sum(kw for _, kw, _ in run) / len(run)
            to = back_at if back_at is not None else run[-1][0]
            jumps = any(abs(b[1] - a[1]) >= JUMP * b[2] for a, b in zip(run, run[1:]))
            new = {"from": run[0][0], "to": to, "open": back_at is None, "kw": made, "usual": usual,
                   "lost": max(0.0, usual - made) * max(5, to - run[0][0]) / 60, "jumps": jumps}
            if out and new["from"] - out[-1]["to"] <= JOIN_MIN:
                old = out.pop()
                a, b = max(5, old["to"] - old["from"]), max(5, new["to"] - new["from"])
                new.update({"from": old["from"], "lost": old["lost"] + new["lost"], "jumps": True,
                            "kw": (old["kw"] * a + made * b) / (a + b), "usual": (old["usual"] * a + usual * b) / (a + b)})
            out.append(new)
        run.clear()

    for minute, kw in sorted(readings):
        if run and minute - run[-1][0] > GAP_MIN:
            close(None)
        usual = level(minute) if FIRST <= minute <= LAST else None
        if usual is None or kw < ZERO_KW:
            close(None)
        elif run:
            if kw >= BACK * usual:
                close(minute)
            else:
                run.append((minute, kw, usual))
        elif kw < LOW * usual and usual - kw >= KW_PER_KWP * kwp:
            run.append((minute, kw, usual))
    close(None)
    return out


def less_light(stretch: dict[str, Any], volts: list[tuple[int, float]], readings: list[tuple[int, float]]) -> bool | None:
    """Whether the panels' voltage stayed normal while less was made, as it does when light is lost. A switched-off or held-back
    inverter lets the voltage climb; a fault on the panels pulls it down. None without voltage readings."""
    producing = {m for m, kw in readings if kw > 0.1}
    normal = sorted(v for m, v in volts if m in producing)
    during = sorted(v for m, v in volts if stretch["from"] <= m <= stretch["to"] and m in producing)
    if not normal or not during:
        return None
    ratio = during[len(during) // 2] / normal[len(normal) // 2]
    return NORMAL_VOLTS[0] <= ratio <= NORMAL_VOLTS[1]


def in_shade(stretch: dict[str, Any], windows: list[dict[str, Any]]) -> bool:
    """Whether most of the stretch falls inside the plant's own daily shade hours (windows in clock hours)."""
    length = max(5, stretch["to"] - stretch["from"])
    inside = sum(max(0.0, min(stretch["to"] if stretch["to"] > stretch["from"] else stretch["from"] + 5, w["to"] * 60) - max(stretch["from"], w["from"] * 60)) for w in windows)
    return inside >= length / 2


def judge(light: bool | None, stretch: dict[str, Any], shaded: bool) -> str:
    """'cloud' likely cloud; 'long' low for hours and steady; 'other' not a plain loss of light; 'light' cannot tell."""
    if light is False:
        return "other"
    if light is None or shaded:
        return "light"       # inside the daily shade hours a cloud and the shadow cannot be told apart
    if not stretch["jumps"] and stretch["to"] - stretch["from"] > LONG_MIN:
        return "long"
    return "cloud"


def overlaps(a: dict[str, Any], b: dict[str, Any]) -> bool:
    return a["from"] <= b["to"] + 6 and b["from"] <= a["to"] + 6
