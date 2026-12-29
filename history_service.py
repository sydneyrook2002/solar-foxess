"""Readings and reports from FoxESS, read from the database first.

A finished day (see sun.solar_day_final) is fetched from FoxESS once, saved, and not fetched again, unless it has a hole the inverter may
have filled since (see late_upload_possible); today is fetched live and shared for a few minutes. Every function here follows the same order: memory, then database, then FoxESS (through foxess_gateway, labelled with why). `copy_is_good` and
`stored_copy` are the one rule for whether a saved copy is still good.
No routes. The route handlers in server.py call these.
"""

from __future__ import annotations

import calendar
import contextlib
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from analytics import SOLAR_TIMEZONE
from cache import get_cached, run_in_pool, set_cached, peek_cached
from config import CACHE_TTL_SECONDS
from diagnostics.variables import HISTORY_VARIABLES
from solar_model.timeutil import parse_foxess_time
from foxess_gateway import foxess, foxess_note, foxess_purpose
from storage import StoredAccount, drop_history_day, get_history_day, get_history_days, put_history_day
from sun import day_window_hours, is_daytime, solar_day_final, sun_phase
from usage import note_saved
from windows import local_ms, period_end


@contextlib.contextmanager
def fetch_purpose(finished: bool):
    """Label a FoxESS call: a finished day is a one-time "past-day" fetch, anything else is "today-live"."""
    with foxess_purpose("past-day" if finished else "today-live"):
        yield


def copy_is_good(hit: tuple[Any, int] | None, final_at: float, fresh_for: float = 0) -> bool:
    """The one rule for a saved copy (payload, saved_at): good if it was saved after the thing stopped changing (final_at),
    or, for something still running, saved less than fresh_for seconds ago."""
    return bool(hit) and (hit[1] >= final_at or time.time() - hit[1] < fresh_for)


def stored_copy(sn: str, store_key: str, name: str, final_at: float, fresh_for: float = 0, prefetched: dict[str, Any] | None = None) -> Any | None:
    """Database first: the saved payload for (sn, store_key, name) if it is still good, else None (the caller then asks FoxESS and saves).
    With nothing fresh allowed and the thing not finished yet, no copy can be good, so the database is not even asked."""
    if prefetched is None and fresh_for <= 0 and time.time() < final_at:
        return None
    hit = (prefetched if prefetched is not None else get_history_day(sn, store_key, [name])).get(name)
    return hit[0] if copy_is_good(hit, final_at, fresh_for) else None


def last_report(sn: str) -> datetime | None:
    """When this inverter last reported, going by the overview held in memory."""
    reports = [
        parse_foxess_time(str(device.get("lastUpdateTime") or ""))
        for account in (peek_cached("overview") or {}).get("accounts", [])
        for device in account.get("devices", [])
        if device.get("deviceSN") == sn
    ]
    return next((r for r in reports if r is not None), None)


def done_copy(key: str, sn: str) -> Any | None:
    """Today's copy under `key`, once the day is over for this inverter: the sun has set, it has been quiet for 15 minutes,
    and the copy was taken after it went quiet. Nothing more can arrive, so FoxESS is not asked again."""
    report = last_report(sn)
    if report is None or sun_phase() != "down":
        return None
    quiet_for = time.time() - report.replace(tzinfo=SOLAR_TIMEZONE).timestamp()
    return get_cached(key, ttl=int(quiet_for - 600)) if quiet_for > 900 else None


def behind_last_report(series: dict[str, dict[str, Any]], sn: str) -> bool:
    """Whether the overview has a newer report from this inverter than the newest reading in these series."""
    report = last_report(sn)
    if report is None:
        return False
    times = [parse_foxess_time(str(point.get("time") or "")) for s in series.values() for point in s.get("data", [])[-1:]]
    newest = max((t for t in times if t is not None), default=None)
    return newest is None or newest < report


def has_daylight_gap(series: list[dict[str, Any]], day_iso: str) -> bool:
    """Whether more than 90 minutes between sunrise and sunset have no reading at all."""
    start, end = day_window_hours(datetime.strptime(day_iso, "%Y-%m-%d").date())
    rise, sset = start + 0.5, end - 1.5
    times = (parse_foxess_time(str(p.get("time") or "")) for s in series for p in s.get("data", []))
    hours = sorted(t.hour + t.minute / 60 for t in times if t is not None)
    marks = [rise, *[h for h in hours if rise < h < sset], sset]
    return max(b - a for a, b in zip(marks, marks[1:])) > 1.5


def late_upload_possible(hits: list[tuple[Any, int]], sn: str, day_iso: str) -> bool:
    """An inverter that was out of contact sends what it missed to FoxESS after it reconnects. So a saved day from the past week with a
    hole in it is asked for again, if the inverter has been heard from since the copy was taken (at most once an hour)."""
    now = time.time()
    if not hits or now - solar_day_final(day_iso) > 7 * 86_400:
        return False
    saved_at = min(at for _, at in hits)
    if now - saved_at < 3600:
        return False
    report = last_report(sn)
    if report is None or report.replace(tzinfo=SOLAR_TIMEZONE).timestamp() <= saved_at:
        return False
    return has_daylight_gap([series for series, _ in hits], day_iso)


_day_locks: dict[tuple[str, str], threading.Lock] = {}


def _day_lock(sn: str, day_iso: str) -> threading.Lock:
    """One lock per inverter and day: screens that load together wait for one FoxESS answer instead of each asking."""
    return _day_locks.setdefault((sn, day_iso), threading.Lock())


def history_day_series(acc: StoredAccount, sn: str, day_iso: str, variables: list[str], prefetched: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """variable -> series for one solar day. A finished day is read from the database; only what it lacks is fetched
    from FoxESS (and kept). Today is still changing, so it is held in memory for a few minutes. Either way, one call to FoxESS
    brings every reading the app uses (HISTORY_VARIABLES)."""
    held_already = _day_series(acc, sn, day_iso, variables, prefetched, fetch=False)
    if held_already is not None:
        return held_already
    with _day_lock(sn, day_iso):
        return _day_series(acc, sn, day_iso, variables, None, fetch=True)  # looked up again: someone else may have just fetched it


def _day_series(acc: StoredAccount, sn: str, day_iso: str, variables: list[str], prefetched: dict[str, Any] | None, *, fetch: bool) -> dict[str, dict[str, Any]] | None:
    """history_day_series without the lock. With fetch=False it answers only from memory or the database, else None."""
    day_start = int(datetime.strptime(day_iso, "%Y-%m-%d").replace(tzinfo=SOLAR_TIMEZONE).timestamp())
    day_end = day_start + 86_400
    now = time.time()
    final_ts = solar_day_final(day_iso)
    finished = now >= final_ts
    stored = (prefetched if prefetched is not None else get_history_day(sn, day_iso, variables)) if finished else {}
    live_key = None
    if not finished:
        # Today is still changing, but FoxESS only reports every 5 minutes. Every screen, period and check shares one copy per
        # inverter for four minutes, whichever readings it wants, instead of each asking FoxESS again.
        live_key = f"live-day:{sn}:{day_iso}"
        # Before sunrise there is nothing to read yet.
        if now < day_start or (now < day_end and sun_phase() == "before"):
            note_saved("asleep", getattr(acc, "name", "unknown"), "get_history_data")
            return {v: {"variable": v, "unit": "", "name": v, "data": []} for v in variables}
        over = done_copy(live_key, sn)
        if over is not None and all(v in over for v in variables):
            note_saved("asleep", getattr(acc, "name", "unknown"), "get_history_data")
            return {v: over[v] for v in variables}
        shared = get_cached(live_key, ttl=240)
        # ... unless the inverter has since reported something this copy does not have (asked at most once a minute).
        if shared is not None and all(v in shared for v in variables) and (not behind_last_report(shared, sn) or get_cached(live_key, ttl=60) is not None):
            return {v: shared[v] for v in variables}
    # Kept only if fetched after the day's data stopped changing; otherwise fetch it once more and keep that.
    good = {v: stored[v] for v in variables if copy_is_good(stored.get(v), final_ts)}
    held = {v: hit[0] for v, hit in good.items()} if late_upload_possible(list(good.values()), sn, day_iso) else {}
    out = {v: good[v][0] for v in variables if v in good and v not in held}
    missing = [v for v in variables if v not in out]
    if not missing:
        note_saved("database", getattr(acc, "name", "unknown"), "get_history_data")
        return out
    if not fetch:
        return None
    # Asking anyway, so bring everything else the app uses that is not already kept.
    if finished:
        others = [v for v in HISTORY_VARIABLES if v not in variables]
        kept = get_history_day(sn, day_iso, others) if others else {}
        kept = {v: hit for v, hit in kept.items() if copy_is_good(hit, final_ts)}
        if held:  # the day is being asked for again because readings may have arrived late: refresh all of it
            held.update({v: hit[0] for v, hit in kept.items()})
        ask = list(dict.fromkeys([*missing, *held, *[v for v in others if v not in kept]]))
    else:
        ask = list(dict.fromkeys([*HISTORY_VARIABLES, *variables, *(peek_cached(live_key) or {})]))
    client = foxess(acc)
    with fetch_purpose(finished), foxess_note("late" if held else ""):
        res = client.get_history_data(sn=sn, variables=ask, begin_ms=day_start * 1000, end_ms=min(day_end * 1000 - 1000, int(now * 1000)))
    got = {s.get("variable"): s for item in (res if isinstance(res, list) else []) for s in item.get("datas", [])}
    fresh = {v: got.get(v) or {"variable": v, "unit": "", "name": v, "data": []} for v in ask}
    grew = False
    for v, old in held.items():
        if len(fresh[v]["data"]) > len(old.get("data", [])):
            grew = True
        else:
            fresh[v] = old  # never trade readings we have for fewer
    if grew:
        # Readings arrived late, so the fault list and energy totals saved earlier may be short too.
        on = datetime.strptime(day_iso, "%Y-%m-%d")
        drop_history_day(sn, day_iso, ["faults"])
        drop_history_day(sn, f"rep:day:{on.year}-{on.month}-{on.day}")
        drop_history_day(sn, f"report:{on.year:04d}-{on.month:02d}")  # the month's daily totals
    # A blank answer for the whole day is not kept (it may be a hiccup, and asking again is cheap); a day with
    # any data is, including variables that are quiet that day.
    # A day that is a few days old and still empty is genuinely empty (before the plant existed or was installed): keep that too,
    # or every longer view would ask FoxESS about those days again and again.
    long_gone = day_end <= now - 2 * 86_400
    if finished and (any(v.get("data") for v in fresh.values()) or long_gone):
        put_history_day(sn, day_iso, fresh)
    if live_key is not None:
        set_cached(live_key, fresh)
    out.update({v: fresh[v] for v in missing})
    return out


FOREGROUND_DAYS = 3   # a screen waits for at most this many finished days it lacks; older ones are filled in behind it


def missing_days(acc: StoredAccount, sn: str, days: list[str], variables: list[str], stored_days: dict[str, Any] | None = None) -> list[str]:
    """The finished days of these that have no good saved copy (so asking would mean a FoxESS call), newest first."""
    now = time.time()
    done = [d for d in days if now >= solar_day_final(d)]
    if stored_days is None:
        stored_days = get_history_days(sn, done, variables) if done else {}
    late = [d for d in done if _day_series(acc, sn, d, variables, stored_days.get(d, {}), fetch=False) is None]
    return sorted(late, reverse=True)


def days_series(acc: StoredAccount, sn: str, days: list[str], variables: list[str]) -> list[dict[str, dict[str, Any]]]:
    """history_day_series for several days, with every finished day read from the database in ONE query (a trip to the
    database costs ~200 ms from Render, so one per day made a week-long page wait seconds).

    Only the newest few days that are not saved yet are fetched from FoxESS while the screen waits; the older ones are queued for
    history_fill and come back empty for now (the screen counts the days it has, and says more are on the way)."""
    now = time.time()
    done = [d for d in days if now >= solar_day_final(d)]
    stored_days = get_history_days(sn, done, variables) if done else {}
    later = set(missing_days(acc, sn, days, variables, stored_days)[FOREGROUND_DAYS:])
    if later:
        import history_fill
        history_fill.enqueue(acc, sn, sorted(later))

    def one(d: str) -> dict[str, dict[str, Any]]:
        if d in later:
            return {v: {"variable": v, "unit": "", "name": v, "data": []} for v in variables}
        return history_day_series(acc, sn, d, variables, stored_days.get(d, {}) if d in done else None)

    return run_in_pool(one, days, 3)


def history_range(acc: StoredAccount, sn: str, begin_ms: int, end_ms: int, variables: list[str]) -> list[dict[str, Any]]:
    """The series for a window, built from whole days that come from the database (see history_day_series)."""
    first = datetime.fromtimestamp(begin_ms / 1000, SOLAR_TIMEZONE).date()
    last = datetime.fromtimestamp(end_ms / 1000, SOLAR_TIMEZONE).date()
    days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
    merged: dict[str, dict[str, Any]] = {}
    for series_map in days_series(acc, sn, days, variables):
        for v, series in series_map.items():
            slot = merged.setdefault(v, {**{k: val for k, val in series.items() if k != "data"}, "data": []})
            for pt in series.get("data", []):
                ms = local_ms(pt.get("time", ""))
                if ms is not None and begin_ms <= ms <= end_ms:
                    slot["data"].append(pt)
    return [merged[v] for v in variables if v in merged]


def report_raw(acc: StoredAccount, sn: str, dimension: str, year: int, month: int | None, day: int | None, variables: list[str] | None = None) -> Any:
    """An energy report (day, month or year). A finished period is read from the database for good; the running one briefly."""
    store_key = f"rep:{dimension}:{year}-{month or 0}-{day or 0}"
    var = ",".join(variables or ["default"])
    night = not is_daytime()
    running_fresh = 6 * 3600 if night else (CACHE_TTL_SECONDS if dimension == "day" else 900)  # after dark nothing changes
    final = solar_day_final(f"{year:04d}-{month or 1:02d}-{day or 1:02d}") if dimension == "day" else period_end(dimension, year, month, day) + 3600
    saved = stored_copy(sn, store_key, var, final, running_fresh)
    if saved is not None:
        note_saved("database", getattr(acc, "name", "unknown"), "get_report")
        return saved["res"]
    client = foxess(acc)
    with fetch_purpose(time.time() >= final):
        res = client.get_report(sn=sn, dimension=dimension, year=year, month=month, day=day, variables=variables)
    put_history_day(sn, store_key, {var: {"variable": var, "res": res}})
    return res


def parse_faults(records: list[Any]) -> list[dict[str, Any]]:
    """FoxESS fault records as {timestamp (ms), code, message}, oldest first. Records without a time are dropped."""
    events = []
    for item in records:
        if not isinstance(item, dict):
            continue
        try:
            ts = int(float(item.get("timestamp") or 0))
        except (TypeError, ValueError):
            continue
        if ts > 0:
            events.append({"timestamp": ts, "code": str(item.get("faultCode") or ""), "message": str(item.get("faultMessage") or "Inverter fault")})
    return sorted(events, key=lambda e: e["timestamp"])


def fault_history_raw(acc: StoredAccount, sn: str, day_iso: str) -> Any:
    """Fault records for one day. A finished day is read from the database; today's are shared for four minutes, like its readings."""
    final_ts = solar_day_final(day_iso)
    finished = time.time() >= final_ts
    saved = stored_copy(sn, day_iso, "faults", final_ts)
    if saved is not None:
        note_saved("database", getattr(acc, "name", "unknown"), "get_fault_history")
        return saved["raw"]
    live_key = f"live-faults:{sn}:{day_iso}"
    over = None if finished else done_copy(live_key, sn)
    if over is not None:
        note_saved("asleep", getattr(acc, "name", "unknown"), "get_fault_history")
        return over
    shared = None if finished else get_cached(live_key, ttl=240)
    if shared is not None:
        return shared
    with _day_lock(sn, f"faults:{day_iso}"):
        # Someone else may have fetched it while this one waited.
        again = stored_copy(sn, day_iso, "faults", solar_day_final(day_iso)) if finished else None
        if again is not None:
            return again["raw"]
        shared = None if finished else get_cached(live_key, ttl=240)
        if shared is not None:
            return shared
        with fetch_purpose(finished):
            raw = foxess(acc).get_fault_history(sn, day_iso)
        if finished:
            put_history_day(sn, day_iso, {"faults": {"variable": "faults", "raw": raw}})
        else:
            set_cached(live_key, raw)
        return raw


def fetch_monthly_daily_kwh(acc_cfg: StoredAccount, sn: str, year: int, month: int, refresh: bool = False, *, fail_on_error: bool = False, stored: dict[str, Any] | None = None) -> dict[str, float]:
    cache_key = f"daily-report:{acc_cfg.id}:{sn}:{year}:{month:02d}"
    cached = get_cached(cache_key, force_refresh=refresh, ttl=1800)
    if cached is not None:
        return cached
    # A finished month is read from the database for good; the running month is kept for half an hour.
    store_key = f"report:{year:04d}-{month:02d}"
    if not refresh:
        month_end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=SOLAR_TIMEZONE).timestamp()
        saved = stored_copy(sn, store_key, "generation", month_end + 86_400, 1800, prefetched=stored)
        if saved is not None:
            note_saved("database", getattr(acc_cfg, "name", "unknown"), "get_report")
            return set_cached(cache_key, saved["days"])
    client = foxess(acc_cfg)
    daily_map: dict[str, float] = {}
    try:
        with fetch_purpose(time.time() >= period_end("month", year, month, None) + 3600):
            res = client.get_report(sn=sn, dimension="month", year=year, month=month, variables=["generation"])
        if isinstance(res, list) and res:
            for idx, val in enumerate(res[0].get("values", [])[:calendar.monthrange(year, month)[1]], start=1):
                if isinstance(val, (int, float)) and val > 0:
                    daily_map[f"{year:04d}-{month:02d}-{idx:02d}"] = round(float(val), 3)
    except Exception:
        if fail_on_error:
            raise
        return {}
    put_history_day(sn, store_key, {"generation": {"variable": "generation", "days": daily_map}})
    return set_cached(cache_key, daily_map)
