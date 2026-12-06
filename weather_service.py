"""Sunlight and expected-versus-actual output for one plant.

Combines the plant's pinned location and panel layout, hourly sunlight from weather_client, and the plant's own recent output (history_service)
into the numbers analytics.summarize_single_plant_weather turns into expected kW, performance ratio and messages. Also finds the clean-panel
reference: the first fortnight after the latest logged wash. No routes.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from fastapi import HTTPException

from accounts_store import get_account_or_404
from analytics import SOLAR_TIMEZONE, assess_plant_pr, clean_from, resolve_site_profile, summarize_single_plant_weather
from cache import get_cached, set_cached, swr
from history_service import fetch_monthly_daily_kwh, history_range
from overview_service import get_overview_data, overview_any_age
from storage import list_cleaning_logs
from weather_client import fetch_hourly_solar_weather, get_last_weather_error
from windows import resolve_window


def fleet_weather_fallback(acc_list: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, float | None, float | None, str | None]:
    """Plants are in different places, so a plant without its own location gets no sunlight data.

    It used to borrow the first pinned plant's coordinates, which gave other plants the wrong sky.
    """
    return None, None, None, None


def latest_wash_before(account_id: str, cutoff: date) -> date | None:
    """First clean day of the most recent wash that began before `cutoff`, or None."""
    found = None
    for log in list_cleaning_logs():
        if log.get("accountId") != account_id:
            continue
        try:
            d = datetime.strptime(str(log["cleanedDate"])[:10], "%Y-%m-%d").date()
        except (KeyError, ValueError):
            continue
        c = datetime.strptime(clean_from(d.isoformat(), log.get("washTime") or "evening"), "%Y-%m-%d").date()
        if c < cutoff and (found is None or c > found):
            found = c
    return found


def plant_weather_calibration(acc, sn: str, cutoff: date, capacity: float, profile: dict):
    # Pinned to the first 14 days after the latest wash so the baseline is clean-panel efficiency and does not
    # drift down with the dust; with no wash logged it falls back to the 14 days before the viewed day.
    wash = latest_wash_before(acc.id, cutoff)
    if wash:
        start = wash  # first clean day: the day after an evening wash, the wash day itself after a morning one
        last = min(cutoff - timedelta(days=1), start + timedelta(days=13))
    else:
        start = cutoff - timedelta(days=14)
        last = cutoff - timedelta(days=1)
    if last < start:
        return None, {"status": "insufficient-paired-data", "pairedDays": 0}
    key = repr(("plant-pr-v3", acc.id, sn, cutoff, capacity, profile, wash))
    cached = get_cached(key, ttl=3600)
    if cached is not None:
        return cached["calibration"], cached["diagnostics"]

    weather = fetch_hourly_solar_weather(
        None, start, last,
        latitude=profile["latitude"], longitude=profile["longitude"],
        location_label=profile.get("locationLabel"), tilt_deg=profile.get("tiltDeg"),
        compass_facing_deg=profile.get("facingDeg"),
    )
    if not weather:
        return None, {"status": "weather-unavailable"}

    generation = {}
    report_unavailable = False
    for year, month in sorted({(day.year, day.month) for day in (start, last)}):
        try:
            generation.update(fetch_monthly_daily_kwh(acc, sn, year, month, fail_on_error=True))
        except Exception:
            report_unavailable = True
    generation = {day: energy for day, energy in generation.items() if start.isoformat() <= day <= last.isoformat()}
    calibration, diagnostics = assess_plant_pr(weather, generation, capacity)
    if not calibration and report_unavailable:
        diagnostics["status"] = "generation-unavailable"
    if not report_unavailable or calibration:
        set_cached(key, {"calibration": calibration, "diagnostics": diagnostics})
    return calibration, diagnostics


def account_weather_compute(account_id: str, hours: int, start_date: str | None, end_date: str | None, refresh: bool) -> dict[str, Any]:
    acc = get_account_or_404(account_id)
    # A finished day needs no live reading, so it must not trigger FoxESS calls; only a window that includes today does.
    includes_today = not start_date or (end_date or start_date) >= datetime.now(SOLAR_TIMEZONE).date().isoformat()
    overview = get_overview_data(refresh=False) if includes_today else overview_any_age()
    acc_list = overview.get("accounts", [])
    acc_snap = next((a for a in acc_list if a["id"] == account_id), None)
    if not acc_snap:
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")

    if start_date:
        begin_dt, end_dt = resolve_window(start_date, end_date or start_date, days=1)
        begin_ms = int(begin_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        end_ms = int(end_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
    else:
        now_dt = datetime.now(SOLAR_TIMEZONE).replace(tzinfo=None)
        end_dt = now_dt
        begin_dt = now_dt - timedelta(hours=hours)
        end_ms = int(end_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        begin_ms = end_ms - hours * 3600 * 1000

    cache_key = repr(("account-weather", account_id, begin_dt.date(), end_dt.date(), begin_ms // 60_000, end_ms // 60_000))
    cached = get_cached(cache_key, force_refresh=refresh)
    if cached is not None:
        return cached

    profile = resolve_site_profile(acc.site_meta, acc.array_spec)
    fb_plant, fb_lat, fb_lon, fb_label = fleet_weather_fallback(acc_list)
    lat = profile.get("latitude") if profile.get("latitude") is not None else fb_lat
    lon = profile.get("longitude") if profile.get("longitude") is not None else fb_lon
    loc_label = profile.get("locationLabel") or fb_label
    plant_geo = acc_snap.get("plant") or fb_plant

    weather_data = None
    wx_err = None
    try:
        weather_data = fetch_hourly_solar_weather(
            plant_geo,
            begin_dt.date(),
            end_dt.date(),
            latitude=lat,
            longitude=lon,
            location_label=loc_label,
            tilt_deg=profile.get("tiltDeg"),
            compass_facing_deg=profile.get("facingDeg"),
        )
        if not weather_data:
            wx_err = get_last_weather_error() or "Location not pinned or Open-Meteo unreachable"
    except Exception as exc:
        weather_data = None
        wx_err = str(exc)

    # Fetch lightweight AC/PV series for Expected vs Actual & PR in Overview
    history_series: list[dict[str, Any]] = []
    devs = acc_snap.get("devices") or []
    sn = devs[0].get("deviceSN") if devs else None
    today_gen = devs[0].get("generation", {}).get("today") if devs else None
    if sn:
        var_list = ["generationPower"]
        h_key = f"weather-hist:{account_id}:{sn}:{begin_ms // 60_000}:{end_ms // 60_000}"
        history_series = get_cached(h_key, force_refresh=refresh) or []
        if not history_series:
            try:
                history_series = history_range(acc, sn, begin_ms, end_ms, var_list)
                set_cached(h_key, history_series)
            except Exception:
                history_series = []

    dc_kwp = acc_snap.get("dcCapacityKwp") or acc_snap.get("totals", {}).get("dcCapacityKwp")
    calibration = None
    calibration_diagnostics = {"status": "site-setup-required"}
    if sn and dc_kwp and weather_data and weather_data.get("tiltedPlane") and profile.get("latitude") is not None and profile.get("longitude") is not None:
        try:
            calibration, calibration_diagnostics = plant_weather_calibration(acc, sn, begin_dt.date(), dc_kwp, profile)
        except Exception:
            calibration_diagnostics = {"status": "calibration-unavailable"}
    elif not weather_data or not weather_data.get("tiltedPlane"):
        calibration_diagnostics = {"status": "weather-unavailable"}
    summary = summarize_single_plant_weather(
        history_series,
        weather_data,
        dc_kwp,
        site_meta=acc.site_meta,
        array_spec=acc.array_spec,
        begin_ms=begin_ms,
        end_ms=end_ms,
        today_generation_kwh=today_gen if begin_dt.date() == end_dt.date() == datetime.now(SOLAR_TIMEZONE).date() else None,
        calibration=calibration,
    )
    if summary and summary.get("available"):
        summary["calibration"] = calibration_diagnostics
        if weather_data and weather_data.get("stale"):
            # Old sunlight data served because Open-Meteo refused us: say so, with its age, and do not keep it so the next try can recover.
            summary["stale"] = True
            summary["asOf"] = weather_data.get("asOf")
            summary["error"] = wx_err
            # What the browser needs to fetch fresh sunlight itself (from your own connection) and rebuild the day.
            basics = summarize_single_plant_weather(
                history_series, None, dc_kwp, site_meta=acc.site_meta, array_spec=acc.array_spec,
                begin_ms=begin_ms, end_ms=end_ms,
                today_generation_kwh=today_gen if begin_dt.date() == end_dt.date() == datetime.now(SOLAR_TIMEZONE).date() else None,
            ) or {}
            summary.update({
                "hourlyActualKw": basics.get("hourlyActualKw") or {},
                "startDate": begin_dt.date().isoformat(),
                "endDate": end_dt.date().isoformat(),
                "endHourIso": f"{end_dt.strftime('%Y-%m-%d %H')}:00",
                "fallbackLat": lat,
                "fallbackLon": lon,
            })
            return summary
        return set_cached(cache_key, summary)
    return {
        **(summary or {"available": False, "siteProfile": profile, "dcCapacityKwp": dc_kwp}),
        "error": wx_err,
        "startDate": begin_dt.date().isoformat(),
        "endDate": end_dt.date().isoformat(),
        "endHourIso": f"{end_dt.strftime('%Y-%m-%d %H')}:00",
        "fallbackLat": lat,
        "fallbackLon": lon,
        "fallbackLocationLabel": loc_label or (plant_geo.get("city") if isinstance(plant_geo, dict) else None),
    }


def get_account_weather_data(account_id: str, hours: int, start_date: str | None, end_date: str | None, refresh: bool) -> dict[str, Any]:
    """Expected-vs-actual output for one plant. Same sky and readings for a few minutes: an answer under 10 minutes old is shown
    at once and refreshed behind the scenes."""
    get_account_or_404(account_id)
    key = repr(("account-weather-swr", account_id, hours, start_date, end_date))
    return swr(
        key, 120, 600,
        lambda: account_weather_compute(account_id, hours, start_date, end_date, refresh),
        force=refresh,
        cacheable=lambda r: bool(r.get("available")) and not r.get("stale"),
    )
