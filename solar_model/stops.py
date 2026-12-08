"""Every time a plant's output fell to nothing in daylight, or its readings stopped, and what the records say about it.

Only recorded things are given as a cause: the inverter's own fault log first, then the grid voltage it measured. When neither says
anything, the answer is that no cause was recorded; nothing is guessed. Times are minutes after midnight, IST.

Pure functions: readings and fault records in, stops out.
"""

from __future__ import annotations

import re
from typing import Any

ZERO_KW = 0.05
PRODUCING_KW = 0.1
FIRST, LAST = 7 * 60, 17 * 60        # outside these a zero is just dawn or dusk
SURELY_UP = 8 * 60 + 30              # by now a plant should be making something even if it has made nothing yet
QUIET_FIRST, QUIET_LAST = 8 * 60, 16 * 60 + 30
GAP_MIN = 20                         # readings come every five minutes, so this is at least three missed
LATE_MIN = 30                        # today: how far behind the clock the newest reading may be (uploads lag a little)
BEFORE, AFTER = 6, 5                 # minutes around a stop within which a logged fault belongs to it
GRID_OFF_V = 50
_CUT = re.compile(r"utility|mains|power cut", re.I)


def find_stops(readings: list[tuple[int, float]], now: int | None = None) -> list[dict[str, Any]]:
    """readings: (minute, kW). `now` is given only for a day still in progress.

    kind 'zero': the inverter reported nothing being made. kind 'silent': it sent no readings. `to` is when output was seen again
    (or the last zero reading when it never was, with open=True)."""
    pts = sorted(readings)
    stops: list[dict[str, Any]] = []
    produced = False
    run: dict[str, Any] | None = None
    prev: int | None = None
    for minute, kw in pts:
        if prev is not None and minute - prev >= GAP_MIN and min(minute, QUIET_LAST) - max(prev, QUIET_FIRST) >= GAP_MIN:
            stops.append({"kind": "silent", "from": prev, "to": minute, "open": False})
        prev = minute
        if kw < ZERO_KW and FIRST <= minute <= LAST and (produced or minute >= SURELY_UP):
            if run is None:
                run = {"kind": "zero", "from": minute, "to": minute, "open": True}
                stops.append(run)
            else:
                run["to"] = minute
        elif run is not None:
            if kw >= ZERO_KW:
                run["to"], run["open"] = minute, False
            run = None
        produced = produced or kw > PRODUCING_KW
    if now is not None and pts:
        last = pts[-1][0]
        if min(now, QUIET_LAST) - max(last, QUIET_FIRST) >= LATE_MIN:
            stops.append({"kind": "silent", "from": last, "to": min(now, QUIET_LAST), "open": True})
    return sorted(stops, key=lambda s: s["from"])


def explain(stop: dict[str, Any], faults: list[tuple[int, str]] | None, grid: list[tuple[int, float]] | None = None,
            panels: list[tuple[int, float]] | None = None) -> dict[str, Any]:
    """faults: (minute, message) for the day, or None when the log could not be read. grid and panels: (minute, volts) at the grid
    and on the panel string.

    cause: 'cut' (the inverter logged that the grid was off), 'fault' (it logged something else), 'noGrid' (it measured no voltage),
    'unread' (the log could not be read), 'none' (nothing recorded)."""
    start, end = stop["from"] - BEFORE, stop["to"] + AFTER
    near = [(m, msg) for m, msg in faults or [] if start <= m <= end]
    cut = next(((m, msg) for m, msg in near if _CUT.search(msg)), None)
    stopped = lambda m: stop["from"] <= m and (m < stop["to"] or stop["open"] or m == stop["from"])
    volts = [v for m, v in grid or [] if stopped(m)]
    # The last point of a stop that ended is the reading where output was back, so it is left out of both voltages.
    low = round(min(volts)) if volts else None
    if cut or near:
        at, message = cut or near[0]
        return {**stop, "cause": "cut" if cut else "fault", "at": at, "message": message, "gridV": low}
    if low is not None and low < GRID_OFF_V:
        return {**stop, "cause": "noGrid", "gridV": low}
    # Voltage still on the panels while nothing was made shows the sun was up and the inverter was not drawing on it.
    dc = [v for m, v in panels or [] if stopped(m)]
    return {**stop, "cause": "unread" if faults is None else "none", "gridV": low, "panelV": round(sorted(dc)[len(dc) // 2]) if dc else None}
