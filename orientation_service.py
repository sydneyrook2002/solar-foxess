"""Does the roof angle entered in Settings match how the plant really behaves? Reads finished days only.

Takes the last few finished days of a plant's panel power (database first, so no FoxESS calls for finished days) and the measured
sunlight for the same days, hands both to solar_model.orientation, and returns the verdict with the numbers a person can check: what
is entered, what fits best, and how the real output compares with the entered angle in the morning, at midday and in the afternoon.
No routes.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from accounts_store import get_account_or_404
from cache import get_cached, set_cached
from history_service import history_range
from overview_service import overview_any_age
from solar_model.geometry import sun_position, tilted_irradiance
from solar_model.orientation import date_of, fit_orientation
from solar_model.profile import hour_kw_table, hour_profile
from solar_model.reference import MODEL_LAG_MS
from solar_model.shade import find_shade
from solar_model.yield_by_angle import suggest_rotation
from solar_model.site import resolve_site_profile
from solar_model.timeutil import SOLAR_TIMEZONE, parse_foxess_time
from weather_service import get_account_weather_data

DEFAULT_DAYS = 14
WEATHER_WINDOW_DAYS = 7


def _hourly_power(series_list: list[dict[str, Any]], variable: str) -> dict[tuple[str, int], float]:
    """Mean power per (date, hour label). The sunlight data labels an hour by its END, and real output trails it by MODEL_LAG."""
    points: list[tuple[int, float]] = []
    for series in series_list:
        if series.get("variable") != variable:
            continue
        for pt in series.get("data", []) or []:
            dt = parse_foxess_time(str(pt.get("time", "")))
            try:
                value = float(pt.get("value"))
            except (TypeError, ValueError):
                continue
            if dt is not None and value >= 0:
                points.append((int(dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000), value))
    buckets: dict[tuple[str, int], list[float]] = {}
    for ts, value in points:
        local = datetime.fromtimestamp((ts - MODEL_LAG_MS) / 1000, SOLAR_TIMEZONE)
        label = local.hour + 1
        buckets.setdefault((local.strftime("%Y-%m-%d"), label), []).append(value)
    return {k: sum(v) / len(v) for k, v in buckets.items() if len(v) >= 3}


def _half_hour_power(series_list: list[dict[str, Any]], variable: str) -> dict[tuple[Any, float], float]:
    """Mean power per (date, half-hour start), on the inverter's own clock."""
    buckets: dict[tuple[Any, float], list[float]] = {}
    for series in series_list:
        if series.get("variable") != variable:
            continue
        for pt in series.get("data", []) or []:
            dt = parse_foxess_time(str(pt.get("time", "")))
            try:
                value = float(pt.get("value"))
            except (TypeError, ValueError):
                continue
            if dt is not None and value >= 0:
                buckets.setdefault((dt.date(), dt.hour + (0.5 if dt.minute >= 30 else 0.0)), []).append(value)
    return {k: sum(v) / len(v) for k, v in buckets.items() if len(v) >= 3}


def orientation_check_data(account_id: str, days: int = DEFAULT_DAYS, refresh: bool = False) -> dict[str, Any]:
    today = datetime.now(SOLAR_TIMEZONE).date()
    last = today - timedelta(days=1)
    first = last - timedelta(days=days - 1)
    cache_key = repr(("orientation-check", account_id, first, last))
    cached = get_cached(cache_key, force_refresh=refresh, ttl=3600)
    if cached is not None:
        return cached

    acc = get_account_or_404(account_id)
    snap = next((a for a in overview_any_age().get("accounts", []) if a["id"] == account_id), None)
    device = next(iter((snap or {}).get("devices", [])), {})
    sn = device.get("deviceSN")
    profile = resolve_site_profile(acc.site_meta, acc.array_spec)
    lat, lon = profile.get("latitude"), profile.get("longitude")
    if not sn or lat is None or lon is None:
        return {"verdict": "unknown", "reason": "The plant needs a pinned location and an inverter before the roof angle can be checked."}

    hourly: list[dict[str, Any]] = []
    model_kw: dict[tuple[str, int], float] = {}   # what the solar model (healthy plant, this roof as entered) gives each hour
    for chunk_start in range(0, days, WEATHER_WINDOW_DAYS):  # the weather window is limited to a week at a time
        a = first + timedelta(days=chunk_start)
        b = min(last, a + timedelta(days=WEATHER_WINDOW_DAYS - 1))
        weather = get_account_weather_data(account_id, 24, a.isoformat(), b.isoformat(), False)
        hourly += [h for h in (weather or {}).get("hourly", []) if h.get("ghiWm2") is not None and h.get("date")]
        own, ref = (weather or {}).get("expectedPrFactor"), (weather or {}).get("referencePrFactor")
        if own and ref:  # the hourly expectation uses the plant's own efficiency; scale it to the physics model
            for h in (weather or {}).get("hourly", []):
                if h.get("expectedKw") is not None and h.get("date"):
                    model_kw[(h["date"], h["hour"])] = float(h["expectedKw"]) * float(ref) / float(own)
    begin_ms = int(datetime.combine(first, datetime.min.time()).replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
    end_ms = int(datetime.combine(last, datetime.max.time()).replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
    series = history_range(acc, sn, begin_ms, end_ms, ["pvPower", "generationPower"])
    power = _hourly_power(series, "pvPower") or _hourly_power(series, "generationPower")

    obs = []
    for h in hourly:
        kw = power.get((h["date"], h["hour"]))
        if kw is not None:
            obs.append({"date": date_of(h["date"]), "hour": h["hour"], "ghi": float(h["ghiWm2"]), "kw": kw})
    result = fit_orientation(obs, float(lat), float(lon), profile.get("tiltDeg"), profile.get("facingDeg"))
    # The same hour on many days, all weather: judged against the entered angle if there is one, else the best fit.
    angle = (result.get("entered") or result.get("best") or {})
    tilt_deg, facing_deg = angle.get("tiltDeg", profile.get("tiltDeg")), angle.get("facingDeg", profile.get("facingDeg"))
    if tilt_deg is not None and facing_deg is not None:
        result["hourProfile"] = hour_profile(obs)
        kwp = acc.dc_capacity_kwp or profile.get("specCapacityKwp")
        shade = find_shade(_half_hour_power(series, "generationPower"),
                           {(date_of(h["date"]), h["hour"]): float(h["ghiWm2"]) for h in hourly},
                           float(lat), float(lon), float(tilt_deg), float(facing_deg), float(kwp)) if kwp else None
        result["hourProfile"]["lowWindows"] = shade["windows"] if shade else []
        result["hourProfile"]["shadeJudged"] = bool(shade and shade["judged"])
        result["hourProfile"]["byDay"] = shade["byDay"] if shade else []
        # Real kW against the solar model's kW for the same hours (AC against AC), so the page can draw the gap.
        ac = _hourly_power(series, "generationPower")
        best = result.get("best") or {}
        ghi_of = {(h["date"], h["hour"]): float(h["ghiWm2"]) for h in hourly}

        def alt_kw(d: str, hr: int) -> float | None:
            """The model's kW for this hour if the roof were at the best-fit angle: entered-angle kW scaled by the sunlight ratio between the two angles."""
            ghi = ghi_of.get((d, hr))
            if ghi is None or best.get("tiltDeg") is None or best.get("facingDeg") is None:
                return None
            here = tilted_irradiance(ghi, float(lat), float(lon), date_of(d), hr, float(tilt_deg), float(facing_deg))
            there = tilted_irradiance(ghi, float(lat), float(lon), date_of(d), hr, float(best["tiltDeg"]), float(best["facingDeg"]))
            return model_kw[(d, hr)] * there / here if here > 1 else None

        table = hour_kw_table([
            {"date": d, "hour": hr, "real": kw, "model": model_kw[(d, hr)], "alt": alt_kw(d, hr)}
            for (d, hr), kw in ac.items() if (d, hr) in model_kw and 8 <= hr <= 17
        ])
        for entry in result["hourProfile"].get("hours", []):
            entry.update(table.get(entry["hour"], {}))
    # A design estimate, separate from the fit above: what a different direction or tilt would give over a typical year here.
    if profile.get("tiltDeg") is not None and profile.get("facingDeg") is not None:
        result["rotation"] = suggest_rotation(float(lat), float(lon), float(profile["tiltDeg"]), float(profile["facingDeg"]), profile.get("mounting"))
    result["window"] = {"from": first.isoformat(), "to": last.isoformat()}
    return set_cached(cache_key, result)
