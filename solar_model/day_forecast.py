"""What this plant is expected to make over a day, and where it is likely to finish.

1. The expected line: the sunlight on this roof (satellite for the hours gone, the weather forecast ahead) times what this plant makes of
   such sunlight at each time of day on cloud-free days, those since its last wash first. A day is cloud-free if the satellite saw a
   clear sky or the plant's own curve is smooth, so it needs no other plant; a day the plant itself did badly on is left out. With no such
   days, its recent days; with under three days at all, no line.
2. The plant is the better witness for the hours gone: where it made clearly more than the satellite's sunlight allows, the sky there was
   clearer than the satellite saw, and the line is raised to match, never above a clear day.
3. Finish: what it has made, plus the rest of the day read two ways and mixed: from the forecast, and from a clear day dimmed as much as
   the plant has found today. The plant's own reading counts for more as the day goes on.

Replayed on 156 plant-days with no long stop (day-before forecasts, average of four): the rest of the day was out by 0.8 kWh on average
from 9:00 to 15:00. A power cut cannot be foreseen and is not in that figure.

Minutes are after midnight, IST. Sunlight is {hour: W/m2 on the roof}, where hour 11 is 10:00 to 11:00. Pure functions.
"""

from __future__ import annotations

from statistics import median
from typing import Any

from solar_model.stops import find_stops

Day = list[tuple[int, float]]
Sun = dict[int, float]
LAST = 16 * 60                     # later there is too little left to say
MIN_DAYS = 5
GAP_MIN = 15
PACE_MAX = 1.4
RECENT_MIN = 60
RECENT_READINGS = 8                # fewer in the last hour means a gap, which says nothing about the sky
STEP = 15                          # the plant's performance is measured for each quarter hour
SLOTS = range(6 * 60, 19 * 60, STEP)
SINCE = 7 * 60                     # today is compared with the line from here; before it the sun is too low to tell much
PLANT_FROM = 8 * 60                # before this the plant has seen too little of the sky
PLANT_WEIGHT = (0.15, 0.65)        # how much its own reading of the sky counts: at 9:00, rising to this by 15:00
TRUST = 1.1                        # made this much over what the satellite's sunlight allows: the satellite was wrong there
SMOOTH_SLOTS = 3                   # the line's shape is read over this many quarter hours either side
SMOOTH = 1.8                       # a power curve that only rises and falls scores 1; passing cloud makes it saw up and down
BAD_DAY = 0.85                     # a cloud-free day making under this share of the others was the plant's own bad day
WIDEN = 1.25                       # past days are replayed with the sunlight as it turned out; today has only a forecast
ENDS = 16 * 60 + 30                # a day whose readings stop earlier is not a whole day


def energy(day: Day, start: int, end: int) -> float:
    total = 0.0
    for (m0, a), (m1, b) in zip(day, day[1:]):
        if start <= m0 and m1 <= end and m1 - m0 <= GAP_MIN:
            total += (a + b) / 2 * (m1 - m0) / 60
    return total


def _full(day: Day) -> bool:
    """A day with most of its readings and some sun, so that it can stand for the plant."""
    return len(day) > 80 and energy(day, 0, 24 * 60) > 4


def _usual(today: Day, history: list[Day], cut: int) -> float:
    usual_so_far = median(energy(d, 0, cut) for d in history)
    pace = energy(today, 0, cut) / usual_so_far if usual_so_far > 0.3 else 1.0
    since = cut - RECENT_MIN
    usual_lately = median(energy(d, since, cut) for d in history)
    if usual_lately > 0.1 and sum(since <= m <= cut for m, _ in today) >= RECENT_READINGS:
        pace = (pace + energy(today, since, cut) / usual_lately) / 2
    pace = min(PACE_MAX, pace)
    return median(energy(d, cut, 24 * 60) for d in history) * (0.5 + 0.5 * pace)


def _slots(day: Day) -> list[float]:
    """kWh made in each quarter hour; a gap between readings belongs to the one holding its middle."""
    out = [0.0] * len(SLOTS)
    for (m0, a), (m1, b) in zip(day, day[1:]):
        i = int(((m0 + m1) / 2 - SLOTS.start) // STEP)
        if m1 - m0 <= GAP_MIN and 0 <= i < len(out):
            out[i] += (a + b) / 2 * (m1 - m0) / 60
    return out


def _light(sun: Sun) -> list[float]:
    """kWh per square metre on the roof in each quarter hour, read along the line joining the middles of the hours."""
    def at(minute: float) -> float:
        hour = int((minute + 30) // 60)                       # the hour whose middle is just before this minute
        part = (minute - (hour * 60 - 30)) / 60
        return sun.get(hour, 0.0) * (1 - part) + sun.get(hour + 1, 0.0) * part
    return [at(s + STEP / 2) * STEP / 60 / 1000 for s in SLOTS]


def _measured(day: Day, sun: Sun) -> tuple[list[float], list[float]]:
    """A day as (made, sunlight) by quarter hour, with the time it stood stopped left out of both."""
    made, light = _slots(day), _light(sun)
    for stop in find_stops(day):
        for i, s in enumerate(SLOTS):
            if stop["from"] < s + STEP and stop["to"] > s:
                made[i] = light[i] = 0.0
    return made, light


def _between(slots: list[float], start: float, end: float) -> float:
    return sum(v * max(0.0, min(end, s + STEP) - max(start, s)) / STEP for s, v in zip(SLOTS, slots))


def cloud_free(day: Day) -> bool:
    values = [kw for _, kw in sorted(day)]
    top = max(values, default=0)
    return top > 0 and sum(abs(b - a) for a, b in zip(values, values[1:])) / (2 * top) < SMOOTH


def basis_days(history: dict[str, tuple[Day, Sun]], washed: str | None, clear_sky: set[str] = frozenset()) -> tuple[list[str], str]:
    """The days the line is drawn from, and how they were chosen. `history` is {ISO day: (readings, sunlight)} before the day shown;
    `clear_sky` is the days the satellite saw no cloud over this roof, which shade cannot hide the way it saws a plant's own curve."""
    whole = sorted((d for d, (r, s) in history.items() if s and _full(r) and sorted(r)[-1][0] >= ENDS), reverse=True)

    def share(d: str) -> float:
        made, light = _measured(sorted(history[d][0]), history[d][1])
        return sum(made) / sum(light) if sum(light) else 0.0
    clear = [d for d in whole if d in clear_sky or cloud_free(history[d][0])]
    if len(clear) >= 3:                                    # a clear day on which the plant itself did badly must not set what is expected
        usual = median(share(d) for d in clear)
        clear = [d for d in clear if share(d) >= BAD_DAY * usual]
    since = [d for d in clear if washed and d >= washed]
    if len(since) >= 2:
        return since, "cloud-free days since the wash"
    if len(clear) >= 2:
        return clear, "cloud-free days"
    return (whole[:14], "recent days") if len(whole) >= 3 else ([], "none")


def expected_line(past: list[tuple[list[float], list[float]]], sun: Sun) -> list[float]:
    """kWh this plant is expected to make in each quarter hour of a day with this sunlight."""
    def around(k: int) -> list[float]:                     # each quarter hour with its neighbours, so one day's passing dip is not copied
        each = [sum(p[k][i] for p in past) for i in range(len(SLOTS))]
        return [sum(each[max(0, i - SMOOTH_SLOTS):i + SMOOTH_SLOTS + 1]) for i in range(len(SLOTS))]
    made, light = around(0), around(1)
    overall = sum(made) / sum(light) if sum(light) else 0.0
    return [now * (made[i] / light[i] if light[i] > 0.02 else overall) for i, now in enumerate(_light(sun))]


def compared(today: Day, line: list[float], cut: int) -> tuple[float, float]:
    """(made, expected) kWh from 7:00 to this time; stopped time and gaps left out of both."""
    end = cut - cut % STEP
    upto = [r for r in sorted(today) if r[0] <= cut]
    got, due = _slots(upto), list(line)
    stops = find_stops(upto)
    for i, s in enumerate(SLOTS):
        if not any(s <= m < s + STEP for m, _ in upto) or any(x["from"] < s + STEP and x["to"] > s for x in stops):
            got[i] = due[i] = 0.0
    return _between(got, SINCE, end), _between(due, SINCE, end)


def so_far(today: Day, line: list[float], cut: int) -> float | None:
    made, expected = compared(today, line, cut)
    return made / expected if expected > 0.5 else None


def clear_day_sun(suns: list[Sun]) -> Sun:
    """The sunlight of a clear day here: the middle one of the days the line is drawn from, hour by hour."""
    return {h: median(s.get(h, 0.0) for s in suns) for h in range(24)}


def seen_sun(today: Day, past: list[tuple[list[float], list[float]]], sun: Sun, clear: Sun, cut: int) -> Sun:
    """The satellite's sunlight, raised for each finished hour in which the plant made clearly more than it allows, towards a clear
    day's by as much as the plant came up to one."""
    upto = [r for r in sorted(today) if r[0] <= cut]
    got, allowed, full, stops = _slots(upto), expected_line(past, sun), expected_line(past, clear), find_stops(upto)
    for i, s in enumerate(SLOTS):
        if not any(s <= m < s + STEP for m, _ in upto) or any(x["from"] < s + STEP and x["to"] > s for x in stops):
            got[i] = allowed[i] = full[i] = 0.0
    out = dict(sun)
    for hour in range(SINCE // 60 + 1, cut // 60 + 1):
        made, due, best = (_between(v, (hour - 1) * 60, hour * 60) for v in (got, allowed, full))
        if made > 0.1 and best > 0 and made > TRUST * due:
            out[hour] = max(sun.get(hour, 0.0), clear.get(hour, 0.0) * min(1.0, made / best))
    return out


def rest_of_line(today: Day, line: list[float], clear_line: list[float], cut: int) -> float:
    ahead, clear = _between(line, cut, 24 * 60), _between(clear_line, cut, 24 * 60)
    found = so_far(today, clear_line, cut) if cut >= PLANT_FROM else None
    if found is None:
        return ahead
    low, high = PLANT_WEIGHT
    weight = min(high, low + max(0, cut - 9 * 60) / (6 * 60) * (high - low))
    return (1 - weight) * ahead + weight * clear * min(1.0, max(0.1, found))


def plant_day(today: Day, history: dict[str, tuple[Day, Sun]], sun: Sun | None, washed: str | None = None,
              clear_sky: set[str] = frozenset()) -> dict[str, Any]:
    """The line and the finish for one day. {line: [(minute, kW)], lineKwh, soFarPct, rest, give, days, at, usual, basis, clearer, shortKwh, lift, liftDay}; rest is
    None once there is nothing useful left to say, and the line is empty without sunlight figures."""
    today = sorted(today)
    cut = today[-1][0] if today else 0
    names, basis = basis_days(history, washed, clear_sky) if sun else ([], "none")
    past = {d: _measured(sorted(history[d][0]), history[d][1]) for d in names}
    line = clear_line = None
    clear: Sun = {}
    if past:
        clear = clear_day_sun([history[d][1] for d in names])
        clear_line = expected_line(list(past.values()), clear)
        seen = seen_sun(today, list(past.values()), sun, clear, cut)
        line = expected_line(list(past.values()), seen)
    recent = [sorted(history[d][0]) for d in sorted(history, reverse=True) if _full(sorted(history[d][0]))][:14]
    # So far: where the plant made more than the satellite's sunlight allows, the plant is believed, up to what a clear day gives.
    # So it is "ahead" only when it beats a clear day, never merely because the satellite saw cloud that was not there.
    made = expected = allowed = clear_due = 0.0
    lift: list[tuple[int, float]] = []
    if line:   # how much the line was raised, so that the healthy-plant figure beside it can be raised with it
        satellite = expected_line(list(past.values()), sun)
        lift = [(s, round(v / was, 3)) for s, v, was in zip(SLOTS, line, satellite) if was > 0.002 and v > was * 1.005]
    if line and today:
        made, expected = compared(today, line, cut)
        allowed, clear_due = compared(today, expected_line(list(past.values()), sun), cut)[1], compared(today, clear_line, cut)[1]
        if made > expected:
            expected = min(made, max(expected, clear_due))
    pace = made / expected if expected > 0.5 else None
    raised = made > TRUST * allowed and clear_due > TRUST * allowed and pace is not None
    out = {"line": [(s + STEP // 2, round(v * 60 / STEP, 3)) for s, v in zip(SLOTS, line)] if line else [],
           "lineKwh": round(sum(line), 2) if line else None, "soFarPct": round(pace * 100) if pace is not None else None,
           "rest": None, "give": None, "days": len(names), "at": cut, "usual": None, "basis": basis, "clearer": raised,
           "shortKwh": round(max(0.0, expected - made), 2) if pace is not None else None,
           "lift": lift, "liftDay": round(sum(line) / sum(satellite), 3) if line and sum(satellite) else 1.0}
    if cut > LAST or (not line and (len(recent) < MIN_DAYS or cut < 8 * 60)):
        return out
    usual = _usual(today, recent, cut) if len(recent) >= MIN_DAYS else None
    # The same sum done for recent days shows how far out it tends to be; widened so that about four times in five it is closer.
    if line:
        misses = []
        for d in sorted((d for d in history if history[d][1] and _full(sorted(history[d][0]))), reverse=True)[:14]:
            readings, others = sorted(history[d][0]), [v for name, v in past.items() if name != d]
            if others:
                said = rest_of_line(readings, expected_line(others, history[d][1]), expected_line(others, clear), cut)
                misses.append(abs(said - energy(readings, cut, 24 * 60)))
    else:
        misses = [abs(_usual(r, recent[:i] + recent[i + 1:], cut) - energy(r, cut, 24 * 60)) for i, r in enumerate(recent)]
    misses.sort()
    out.update(rest=round(rest_of_line(today, line, clear_line, cut) if line else usual, 2), usual=None if usual is None else round(usual, 2),
               give=round(misses[round(0.8 * (len(misses) - 1))] * (WIDEN if line else 1), 1) if misses else None)
    return out
