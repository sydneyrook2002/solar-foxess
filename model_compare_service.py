"""Expected against generated for several plants over the same days, each by its OWN solar model. No plant is a yardstick for another.

The figures are the ones each plant's own page shows (the healthy-plant model from weather_service and the same generated energy), so
the two pages cannot disagree. The shade hours come from the same check as the plant page. No routes.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from accounts_store import get_account_or_404
from cache import run_in_pool
from history_service import history_range
from orientation_service import orientation_check_data
from overview_service import overview_any_age
from solar_model.day_gap import half_hours, split_day
from solar_model.site import resolve_site_profile
from solar_model.timeutil import SOLAR_TIMEZONE, parse_foxess_time
from stops_service import cloud_hours
from weather_service import get_account_weather_data

MAX_DAYS = 7


def _readings(acc: Any, sn: str, day: date) -> list[tuple[float, float]]:
    begin = int(datetime.combine(day, datetime.min.time()).replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
    out = []
    for series in history_range(acc, sn, begin, begin + 86_400_000 - 1000, ["generationPower"]):
        for pt in series.get("data", []) or []:
            at = parse_foxess_time(str(pt.get("time", "")))
            try:
                kw = float(pt.get("value"))
            except (TypeError, ValueError):
                continue
            if at is not None and kw >= 0:
                out.append((at.hour + at.minute / 60, kw))
    return out


def _one_plant(account_id: str, days: list[date]) -> dict[str, Any]:
    acc = get_account_or_404(account_id)
    snap = next((a for a in overview_any_age().get("accounts", []) if a["id"] == account_id), None)
    sn = next(iter((snap or {}).get("devices", [])), {}).get("deviceSN")
    profile = resolve_site_profile(acc.site_meta, acc.array_spec)
    shape: dict[str, Any] = {}
    try:
        shape = orientation_check_data(account_id).get("hourProfile") or {}
    except Exception:
        pass
    windows = shape.get("lowWindows") or []
    now = datetime.now(SOLAR_TIMEZONE)
    rows: list[dict[str, Any]] = []
    series: list[list[Any]] = []
    for day in days:
        iso = day.isoformat()
        row: dict[str, Any] = {"date": iso, "expected": None, "made": None}
        rows.append(row)
        try:
            w = get_account_weather_data(account_id, 24, iso, iso, False) or {}
            readings = _readings(acc, sn, day) if sn else []
        except Exception:
            continue
        own, ref = w.get("expectedPrFactor"), w.get("referencePrFactor")
        row["made"] = w.get("actualAcKwh")
        if not own or not ref or w.get("expectedAcKwh") is None:
            continue  # no sunlight figure for this day: say nothing rather than guess
        scale = float(ref) / float(own)
        hourly = {h["hour"]: float(h["expectedKw"]) * scale for h in w.get("hourly", []) if h.get("date") == iso and h.get("expectedKw") is not None}
        row["expected"] = round(float(w["expectedAcKwh"]) * scale, 2)
        until = now.hour + now.minute / 60 - 0.25 if day == now.date() else None
        if row["made"] is not None:
            try:
                clouds = cloud_hours(acc, sn, day) if sn else []
            except Exception:
                clouds = []  # then that part stays unexplained
            row.update(split_day(readings, hourly, windows, row["expected"], float(row["made"]), until, clouds))
        midnight = int(datetime.combine(day, datetime.min.time()).replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        series += [[midnight + int(at * 3_600_000), made, expected if until is None or at < until else None]
                   for at, made, expected in half_hours(readings, hourly)]
        series.append([midnight + 22 * 3_600_000, None, None])  # a break, so the chart does not join one day to the next
    return {
        "id": account_id, "name": acc.name, "windows": windows, "shadeJudged": bool(shape.get("shadeJudged")), "proof": shape.get("byDay") or [],
        "facingDeg": profile.get("facingDeg"), "facingCardinal": profile.get("facingCardinal"), "tiltDeg": profile.get("tiltDeg"),
        "kwp": acc.dc_capacity_kwp or profile.get("specCapacityKwp"), "days": rows, "series": series,
    }


def model_compare_data(account_ids: list[str], start_date: str, end_date: str) -> dict[str, Any]:
    first, last = date.fromisoformat(start_date), date.fromisoformat(end_date)
    last = min(last, datetime.now(SOLAR_TIMEZONE).date())
    first = max(min(first, last), last - timedelta(days=MAX_DAYS - 1))
    days = [first + timedelta(days=i) for i in range((last - first).days + 1)]
    return {"startDate": first.isoformat(), "endDate": last.isoformat(), "plants": run_in_pool(lambda i: _one_plant(i, days), account_ids, 3)}
