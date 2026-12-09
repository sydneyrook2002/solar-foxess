"""Why each plant's power line drops: stops (nothing made, or no readings) with what the inverter recorded, and on the last day asked
for, stretches well under what is usual for that time, checked against its own panel readings, earlier days and solar model, with plants
close by as support (solar_model.cloud), and its daily shade hours.

The fault log and the electrical readings are only asked for on a plant-day that needs them, so a smooth day costs no extra FoxESS
calls. No routes.
"""

from __future__ import annotations

import math
import threading
import time
from contextvars import copy_context
from datetime import date, datetime, timedelta
from typing import Any

from accounts_store import get_account_or_404, load_accounts
from cache import held_answer, past_result, run_in_pool, settings_mark
from history_service import fault_history_raw, history_range, parse_faults
from overview_service import overview_any_age
from orientation_service import orientation_check_data
from prediction_service import record_finish, record_verdicts
from solar_model.cloud import NEXT_DOOR_KM, in_shade, judge, less_light, low_stretches, overlaps, usual_kw
from solar_model.day_forecast import plant_day
from solar_model.geometry import sky_cover_pct
from solar_model.reference import clean_from
from solar_model.shade import clear_sky_kw
from solar_model.site import resolve_site_profile
from solar_model.stops import explain, find_stops
from solar_model.timeutil import SOLAR_TIMEZONE, parse_foxess_time
from storage import list_cleaning_logs, workspace_id
from sun import sun_phase
from weather_client import fetch_hourly_solar_weather

MAX_DAYS = 7
EARLIER_DAYS = 14
CLEAR_SKY_PCT = 12      # the satellite's missing share of clear-sky light, 09:00 to 15:00, on a clear day
LINE_DAYS = 45          # how far back cloud-free days are looked for, to draw a plant's expected line
NEAR_KM = 2.0
ELECTRICAL = ("RVolt", "pv1Volt", "pv1Current")


def _midnight_ms(day: date) -> int:
    return int(datetime.combine(day, datetime.min.time()).replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)


def _series(acc: Any, sn: str, day: date, *variables: str) -> dict[str, list[tuple[int, float]]]:
    begin = _midnight_ms(day)
    out: dict[str, list[tuple[int, float]]] = {}
    for series in history_range(acc, sn, begin, begin + 86_400_000 - 1000, list(variables)):
        for pt in series.get("data", []) or []:
            at = parse_foxess_time(str(pt.get("time", "")))
            try:
                value = float(pt.get("value"))
            except (TypeError, ValueError):
                continue
            if at is not None:
                out.setdefault(series.get("variable"), []).append((at.hour * 60 + at.minute, value))
    return out


def _faults(acc: Any, sn: str, day: date) -> list[tuple[int, str]] | None:
    try:
        raw = fault_history_raw(acc, sn, day.isoformat())
    except Exception:
        return None
    if not isinstance(raw, dict) or not isinstance(raw.get("faults"), list):
        return None
    midnight = _midnight_ms(day)
    return [((e["timestamp"] - midnight) // 60_000, e["message"]) for e in parse_faults(raw["faults"])]


def _place(acc: Any) -> tuple[float, float] | None:
    meta = acc.site_meta or {}
    try:
        return float(meta["latitude"]), float(meta["longitude"])
    except (KeyError, TypeError, ValueError):
        return None


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    east = math.radians(b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    return 6371 * math.hypot(east, math.radians(b[0] - a[0]))


def _kw(acc: Any, sn: str, day: date) -> list[tuple[int, float]]:
    return _series(acc, sn, day, "generationPower").get("generationPower", [])


def _earlier(acc: Any, sn: str, day: date) -> list[list[tuple[int, float]]]:
    """Output readings of each of the fortnight before this day (finished days, so they come from the database)."""
    return list(_earlier_by_day(acc, sn, day).values())


def _earlier_by_day(acc: Any, sn: str, day: date, back: int = EARLIER_DAYS) -> dict[str, list[tuple[int, float]]]:
    begin = _midnight_ms(day - timedelta(days=back))
    days: dict[str, list[tuple[int, float]]] = {}
    try:
        found = history_range(acc, sn, begin, _midnight_ms(day) - 1000, ["generationPower"])
    except Exception:
        return {}
    for series in found:
        for pt in series.get("data", []) or []:
            at = parse_foxess_time(str(pt.get("time", "")))
            try:
                value = float(pt.get("value"))
            except (TypeError, ValueError):
                continue
            if at is not None:
                days.setdefault(at.date().isoformat(), []).append((at.hour * 60 + at.minute, value))
    return days


def _clear_kw(acc: Any, day: date, minute: int) -> float | None:
    """What the solar model for this roof says a clear sky gives at this time."""
    here = _place(acc)
    profile = resolve_site_profile(acc.site_meta, acc.array_spec)
    if not here or not acc.dc_capacity_kwp or profile.get("tiltDeg") is None or profile.get("facingDeg") is None:
        return None
    return clear_sky_kw(here[0], here[1], day, minute / 60 - 0.25, float(profile["tiltDeg"]), float(profile["facingDeg"]), float(acc.dc_capacity_kwp))


def _level(acc: Any, sn: str, day: date) -> tuple[Any, bool]:
    """What this plant should be making at a minute of the day: its own better days, or the solar model when it has too few.
    Also whether that came from its own days."""
    earlier = _earlier(acc, sn, day)
    own = usual_kw(earlier, 12 * 60) is not None
    held: dict[int, float | None] = {}

    def level(minute: int) -> float | None:
        if minute not in held:
            held[minute] = usual_kw(earlier, minute) if own else _clear_kw(acc, day, minute)
        return held[minute]

    return level, own


def _shade_hours(acc: Any) -> list[dict[str, Any]]:
    try:
        return (orientation_check_data(acc.id).get("hourProfile") or {}).get("lowWindows") or []
    except Exception:
        return []


def _low(acc: Any, sn: str, readings: list[tuple[int, float]], day: date, others: list[tuple[Any, str]], electrical: Any,
         faults_for: Any, stops: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Stretches well under usual, each with the verdict, and the daily shade hours in which the day was short as usual."""
    kwp = float(acc.dc_capacity_kwp or 0)
    if kwp <= 0:
        return []
    windows = _shade_hours(acc)
    level, own = _level(acc, sn, day)
    # A restart after a stop climbs back for a few minutes: that belongs to the stop.
    seen_readings = [(m, kw) for m, kw in readings if not any(s["from"] <= m <= s["to"] + 10 for s in stops if s["kind"] == "zero")]
    found = low_stretches(seen_readings, level, kwp)
    shade = []
    for w in windows:
        first, last = int(w["from"] * 60), int(w["to"] * 60)
        got = [(kw, _clear_kw(acc, day, m)) for m, kw in readings if first <= m < last]
        got = [(kw, clear) for kw, clear in got if clear]
        if got and sum(kw for kw, _ in got) < 0.75 * sum(c for _, c in got):
            shade.append({"kind": "drop", "cause": "shade", "from": first, "to": min(last, max(m for m, _ in readings)), "open": False,
                          "kw": round(sum(k for k, _ in got) / len(got), 2), "clear": round(sum(c for _, c in got) / len(got), 2),
                          "days": w.get("days"), "lowDays": w.get("lowDays"), "fell": [], "nextDoorHeld": [], "checked": 0})
    if not found:
        return shade
    here = _place(acc)
    near = []
    for other, other_sn in others if here else []:
        there = _place(other)
        if other.id != acc.id and there and _km(here, there) <= NEAR_KM and other.dc_capacity_kwp:
            try:
                other_level, _ = _level(other, other_sn, day)
                theirs = _kw(other, other_sn, day)
                near.append((other, _km(here, there), other_level, low_stretches(theirs, other_level, float(other.dc_capacity_kwp))))
            except Exception:
                pass
    got = electrical()
    faults = faults_for()
    out = []
    for stretch in found:
        # A shortfall the inverter logged a fault for is explained by the fault, not by the sky.
        if any(stretch["from"] - 6 <= m <= stretch["to"] + 5 for m, _ in faults or []):
            continue
        # Inside shade hours already shown as shade there is nothing more that can honestly be said.
        if shade and in_shade(stretch, [{"from": s["from"] / 60, "to": s["to"] / 60} for s in shade]):
            continue
        fell, held, checked = [], [], 0
        for other, km, other_level, theirs in near:
            # A neighbour counts only if it usually makes at least half as much for its size then: a shaded roof has little to lose.
            their_usual = other_level(stretch["from"])
            if their_usual is None or their_usual / float(other.dc_capacity_kwp) < 0.5 * stretch["usual"] / kwp:
                continue
            checked += 1
            if any(overlaps(stretch, t) for t in theirs):
                fell.append(other.name)
            elif km <= NEXT_DOOR_KM:
                held.append(other.name)
        light = less_light(stretch, got.get("pv1Volt", []), readings)
        out.append({"kind": "drop", "cause": judge(light, stretch, in_shade(stretch, windows)), "from": stretch["from"], "to": stretch["to"],
                    "open": stretch["open"] and day == datetime.now(SOLAR_TIMEZONE).date(), "kw": round(stretch["kw"], 2),
                    "usual": round(stretch["usual"], 2), "lost": round(stretch["lost"], 2), "ownDays": own,
                    "fell": fell, "nextDoorHeld": held, "checked": checked})
    return out + shade


def _when_needed(acc: Any, sn: str, day: date) -> tuple[Any, Any]:
    """The day's electrical readings and fault log, each read only if something asks for it, and only once."""
    held: dict[str, Any] = {}

    def electrical() -> dict[str, list[tuple[int, float]]]:
        if not held:
            try:
                held.update(_series(acc, sn, day, *ELECTRICAL) or {"RVolt": []})
            except Exception:
                held["RVolt"] = []
        return held

    held_faults: list[Any] = []

    def faults_for() -> list[tuple[int, str]] | None:
        if not held_faults:
            held_faults.append(_faults(acc, sn, day))
        return held_faults[0]

    return electrical, faults_for


def cloud_hours(acc: Any, sn: str, day: date) -> list[tuple[float, float]]:
    """(from, to) in clock hours of the day's stretches judged likely cloud."""
    if day >= datetime.now(SOLAR_TIMEZONE).date():
        return _cloud_hours(acc, sn, day)
    return [(a, b) for a, b in past_result(f"cloud-hours:{sn}:{day.isoformat()}", day, lambda: _cloud_hours(acc, sn, day))]


def _cloud_hours(acc: Any, sn: str, day: date) -> list[tuple[float, float]]:
    now = datetime.now(SOLAR_TIMEZONE)
    readings = _kw(acc, sn, day)
    if not readings:
        return []
    electrical, faults_for = _when_needed(acc, sn, day)
    stops = find_stops(readings, now.hour * 60 + now.minute if day == now.date() else None)
    drops = _low(acc, sn, readings, day, [], electrical, faults_for, stops)  # plants close by only add support, so none are read here
    return [(d["from"] / 60, d["to"] / 60) for d in drops if d["cause"] == "cloud"]


def _one_day(acc: Any, sn: str, day: date, others: list[tuple[Any, str]] | None) -> list[dict[str, Any]]:
    """`others` (plants with their inverter) is given when sharp falls should be looked at too."""
    now = datetime.now(SOLAR_TIMEZONE)
    readings = _kw(acc, sn, day)
    stops = find_stops(readings, now.hour * 60 + now.minute if day == now.date() else None)
    electrical, faults_for = _when_needed(acc, sn, day)
    told = [explain(s, faults_for()) for s in stops]
    if any(s["cause"] in ("none", "unread") and s["kind"] == "zero" for s in told):
        got = electrical()
        told = [explain(s, faults_for(), got.get("RVolt"), got.get("pv1Volt")) for s in stops]
    drops = _low(acc, sn, readings, day, others, electrical, faults_for, stops) if others is not None and readings else []
    record_verdicts(acc.id, sn, day, drops)
    midnight = _midnight_ms(day)
    return sorted([{**s, "date": day.isoformat(), **{k: midnight + s[k] * 60_000 for k in ("from", "to", "at") if k in s}} for s in told + drops], key=lambda s: s["from"])


def stops_data(account_ids: list[str], start_date: str, end_date: str) -> dict[str, Any]:
    first, last = date.fromisoformat(start_date), date.fromisoformat(end_date)
    last = min(last, datetime.now(SOLAR_TIMEZONE).date())
    first = max(min(first, last), last - timedelta(days=MAX_DAYS - 1))
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    mark = settings_mark([get_account_or_404(i) for i in account_ids])
    return held_answer(("compare-stops", tuple(account_ids), first.isoformat(), last.isoformat()), last, lambda: _stops(account_ids, days, last), mark)


def _stops(account_ids: list[str], days: list[date], last: date) -> dict[str, Any]:
    known = {a["id"]: a for a in overview_any_age().get("accounts", [])}

    def inverter(account_id: str) -> str | None:
        return next(iter(known.get(account_id, {}).get("devices", [])), {}).get("deviceSN")

    others: list[tuple[Any, str]] = []
    for account_id, item in known.items():
        try:
            if inverter(account_id):
                others.append((get_account_or_404(account_id), inverter(account_id)))
        except Exception:
            pass

    def one(account_id: str) -> dict[str, Any]:
        acc = get_account_or_404(account_id)
        sn = inverter(account_id)
        stops: list[dict[str, Any]] = []
        unread = []
        for day in days:
            try:
                stops += _one_day(acc, sn, day, others if day == last else None) if sn else []
                if sn and day == datetime.now(SOLAR_TIMEZONE).date():
                    _forecast(acc, sn, day)  # logged for every plant looked at today, not only the ones whose page is open
            except Exception:
                unread.append(day.isoformat())
        return {"id": account_id, "name": acc.name, "stops": stops, "unread": unread if sn else [d.isoformat() for d in days]}

    return {"plants": run_in_pool(one, account_ids, 3)}


def day_forecast_data(account_id: str, day: str | None = None) -> dict[str, Any]:
    """The plant's expected line for a day and, for today, where it is likely to finish (solar_model.day_forecast)."""
    acc = get_account_or_404(account_id)
    snap = next((a for a in overview_any_age().get("accounts", []) if a["id"] == account_id), None)
    sn = next(iter((snap or {}).get("devices", [])), {}).get("deviceSN")
    today = datetime.now(SOLAR_TIMEZONE).date()
    wanted = min(date.fromisoformat(day), today) if day else today
    if not sn:
        return {"line": [], "rest": None}
    if wanted == today:
        return _forecast(acc, sn, today)
    return past_result(f"plant-line-v8:{sn}:{wanted.isoformat()}:{settings_mark([acc])}", wanted, lambda: _plant_day(acc, sn, wanted))


def _sunlight(acc: Any, begin: date, end: date) -> tuple[dict[str, dict[int, float]], dict[str, dict[int, int]]]:
    """({day: {hour: W/m2 on the roof}}, {day: {hour: % of clear-sky light missing}}): satellite for the hours gone, the forecast
    ahead. Empty when it cannot be had."""
    here, profile = _place(acc), resolve_site_profile(acc.site_meta, acc.array_spec)
    if not here:
        return {}, {}
    try:
        found = fetch_hourly_solar_weather(None, begin, end, latitude=here[0], longitude=here[1], location_label=profile.get("locationLabel"),
                                           tilt_deg=profile.get("tiltDeg"), compass_facing_deg=profile.get("facingDeg"))
    except Exception:
        return {}, {}
    out: dict[str, dict[int, float]] = {}
    cover: dict[str, dict[int, int]] = {}
    for row in (found or {}).get("hours", []):
        day, hour = str(row.get("date"))[:10], int(row.get("hour", -1))
        if row.get("tilted") is not False and row.get("gtiWm2") is not None:
            out.setdefault(day, {})[hour] = float(row["gtiWm2"])
        hidden = sky_cover_pct(row.get("ghiWm2"), here[0], here[1], date.fromisoformat(day), hour)
        if hidden is not None:
            cover.setdefault(day, {})[hour] = hidden
    return out, cover


def _clear_days(cover: dict[str, dict[int, int]]) -> set[str]:
    """The days the satellite saw a clear sky from 09:00 to 15:00."""
    midday = {d: [v for h, v in hours.items() if 10 <= h <= 15] for d, hours in cover.items()}
    return {d for d, v in midday.items() if len(v) == 6 and sum(v) / len(v) <= CLEAR_SKY_PCT}


def _washed_by(account_id: str, day: date) -> str | None:
    """First clean day of the latest wash on or before this day."""
    firsts = [clean_from(str(log["cleanedDate"])[:10], log.get("washTime") or "evening")
              for log in list_cleaning_logs() if log.get("accountId") == account_id and log.get("cleanedDate")]
    return max((d for d in firsts if d <= day.isoformat()), default=None)


def _plant_day(acc: Any, sn: str, day: date, readings: list[tuple[int, float]] | None = None) -> dict[str, Any]:
    readings = _kw(acc, sn, day) if readings is None else readings
    sun, cover = _sunlight(acc, day - timedelta(days=LINE_DAYS), day)
    history = {d: (r, sun.get(d, {})) for d, r in _earlier_by_day(acc, sn, day, LINE_DAYS).items()}
    out = plant_day(readings, history, sun.get(day.isoformat()), _washed_by(acc.id, day), _clear_days(cover))
    return out


def _forecast(acc: Any, sn: str, today: date) -> dict[str, Any]:
    """Today's line and finish, the finish noted in the prediction log."""
    readings = _kw(acc, sn, today)
    found = _plant_day(acc, sn, today, readings)
    record_finish(acc.id, sn, today, readings, found)
    return found


_logged_hour: dict[Any, tuple[str, int]] = {}


def log_predictions_for_all_plants() -> None:
    """Whoever opens the app, every plant's finish forecast for this clock hour is noted in the prediction log, not only the plant
    on screen. Runs behind the response, at most once an hour per workspace, and only while the sun is up."""
    now = datetime.now(SOLAR_TIMEZONE)
    ws = workspace_id.get()
    mark = (now.date().isoformat(), now.hour)
    if sun_phase(now) != "up" or _logged_hour.get(ws) == mark:
        return
    _logged_hour[ws] = mark

    def work() -> None:
        try:
            for acc in load_accounts():
                sn = next(iter(next((a for a in overview_any_age().get("accounts", []) if a["id"] == acc.id), {}).get("devices", [])), {}).get("deviceSN")
                if sn:
                    _forecast(acc, sn, now.date())
        except Exception:  # noqa: BLE001 - a missed note is not worth a failed visit
            _logged_hour.pop(ws, None)

    threading.Thread(target=copy_context().run, args=(work,), daemon=True, name="prediction-log").start()
