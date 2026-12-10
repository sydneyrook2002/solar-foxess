"""Checks of the plant against itself and against the sky.

clear_benchmark_data: the plant's own typical output curve on its clearest days (the yardstick for "how did today compare").
sunlight_check_data: Open-Meteo sunlight against satellite and weather models and NASA POWER, so the sunlight model itself can be trusted.
No routes; the routes in server.py call these.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from threading import Lock
from typing import Any

from fastapi import HTTPException

from accounts_store import get_account_or_404
from analytics import CLEAR_CUF, SOLAR_TIMEZONE, build_clear_benchmark, clear_day_cutoff_kwh, pick_clear_days, resolve_site_profile
from cache import peek_cached, run_in_pool, set_cached, swr
from foxess_gateway import FoxESSError
from history_service import fetch_monthly_daily_kwh, history_day_series
from overview_service import overview_any_age
from solar_model.season import season_adjust
from storage import StoredAccount, get_history_days, get_weather_cache, put_weather_cache, workspace_id
from sun import solar_day_final
from weather_client import fetch_hourly_solar_weather
from weather_satellite import fetch_model_daily_ghi, fetch_nasa_daily_ghi


_BENCH_DAY_CACHE: dict[tuple[str, str, str], list[tuple[int, float]]] = {}
_BENCH_CACHE: dict[tuple, tuple[float, dict[str, Any]]] = {}
_BENCH_LOCK = Lock()


def day_power_points(acc: StoredAccount, sn: str, day_iso: str, prefetched: dict[str, Any] | None = None) -> list[tuple[int, float]]:
    """(minute of day, AC kW) for one past day. A finished day never changes, so it is kept."""
    key = (acc.id, sn, day_iso)
    with _BENCH_LOCK:
        if key in _BENCH_DAY_CACHE:
            return _BENCH_DAY_CACHE[key]
    got = history_day_series(acc, sn, day_iso, ["generationPower"], prefetched)
    series = [got["generationPower"]] if "generationPower" in got else []
    pts: list[tuple[int, float]] = []
    for s in series:
        if s.get("variable") != "generationPower":
            continue
        for p in s.get("data", []):
            t, v = str(p.get("time", "")), p.get("value")
            if len(t) >= 16 and t[:10] == day_iso and isinstance(v, (int, float)):
                pts.append((int(t[11:13]) * 60 + int(t[14:16]), max(0.0, float(v))))
    with _BENCH_LOCK:
        if len(_BENCH_DAY_CACHE) > 400:
            _BENCH_DAY_CACHE.clear()
        _BENCH_DAY_CACHE[key] = pts
    return pts


def clear_benchmark_data(account_id: str, sn: str, date_text: str) -> dict[str, Any]:
    """The plant's own typical output curve on its clear days, set by capacity utilisation factor."""
    acc = get_account_or_404(account_id, sn)
    try:
        viewed = datetime.strptime(date_text, "%Y-%m-%d").date()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Enter a valid date.") from exc
    kwp = acc.dc_capacity_kwp
    if not kwp or kwp <= 0:
        return {"available": False, "reason": "size", "message": "Enter the panel size first: the clear-day cut-off depends on it."}
    today = datetime.now(SOLAR_TIMEZONE).date()
    key = (acc.id, sn, round(float(kwp), 3), viewed.isoformat(), today.isoformat())
    with _BENCH_LOCK:
        hit = _BENCH_CACHE.get(key)
        if hit and time.monotonic() - hit[0] < 3 * 3600:
            return hit[1]
    daily: dict[str, float] = {}
    first = today - timedelta(days=75)
    for year, month in sorted({(first.year, first.month), (today.year, today.month), ((today - timedelta(days=40)).year, (today - timedelta(days=40)).month)}):
        daily.update(fetch_monthly_daily_kwh(acc, sn, year, month))
    cutoff = clear_day_cutoff_kwh(float(kwp), daily, today.isoformat())
    chosen = pick_clear_days(daily, cutoff, min(today, viewed).isoformat() if viewed <= today else today.isoformat(), exclude=None, limit=6)
    if len(chosen) < 3:
        out = {"available": False, "reason": "history", "cutoffKwh": cutoff, "message": f"Needs at least 3 clear days (above {cutoff} kWh) before this day; found {len(chosen)}."}
    else:
        try:
            pre = get_history_days(sn, [d for d in chosen if time.time() >= solar_day_final(d)], ["generationPower"])
            day_pts = run_in_pool(lambda d: day_power_points(acc, sn, d, pre.get(d, {}) if d in pre or time.time() >= solar_day_final(d) else None), chosen, 3)
        except FoxESSError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        bins = build_clear_benchmark(day_pts)
        site = resolve_site_profile(acc.site_meta, acc.array_spec)
        adjusted = site.get("latitude") is not None and site.get("longitude") is not None
        if bins and adjusted:  # compare with those days as the sun stands on the viewed date, not clock time for clock time
            bins = season_adjust(bins, [datetime.strptime(d, "%Y-%m-%d").date() for d in chosen], viewed, float(site["latitude"]),
                                 float(site["longitude"]), float(site.get("tiltDeg") or 0), float(site.get("facingDeg") or 180))
        out = {
            "available": bool(bins), "kwp": float(kwp), "cutoffKwh": cutoff, "cuf": CLEAR_CUF, "days": sorted(chosen),
            "kwhOfDays": {d: daily[d] for d in chosen}, "bins": bins, "seasonAdjusted": adjusted,
        }
    with _BENCH_LOCK:
        if len(_BENCH_CACHE) > 100:
            _BENCH_CACHE.clear()
        _BENCH_CACHE[key] = (time.monotonic(), out)
    return out




def sunlight_check_data(days: int, refresh: bool) -> dict[str, Any]:
    """Open-Meteo daily sunlight against NASA POWER (free satellite series) per site, so the sunlight model can be checked."""
    key = repr(("sunlight-check", days))
    stored_key = f"answer:{workspace_id.get()}:{key}"   # about finished days, so the saved copy is good to show for days

    def compute() -> dict[str, Any]:
        result = sunlight_check_payload(days)
        if result["sites"] and all(site.get("available") for site in result["sites"]):
            put_weather_cache(stored_key, result)
        return result

    if peek_cached(key) is None:
        stored = get_weather_cache(stored_key)
        if stored is not None:
            set_cached(key, stored[0], age=time.time() - stored[1])
    return swr(key, 6 * 3600, 3 * 86_400, compute, force=refresh)


def sunlight_check_payload(days: int) -> dict[str, Any]:
    from statistics import median as _med
    accounts = overview_any_age().get("accounts", [])
    sites: dict[tuple[float, float], list[str]] = {}
    for a in accounts:
        m = a.get("siteMeta") or {}
        if m.get("latitude") is None or m.get("longitude") is None:
            continue
        sites.setdefault((round(float(m["latitude"]), 1), round(float(m["longitude"]), 1)), []).append(a["name"])
    today = datetime.now(SOLAR_TIMEZONE).date()
    begin = today - timedelta(days=days)
    out = []
    for (lat, lon), names in sites.items():
        try:
            nasa = fetch_nasa_daily_ghi(lat, lon, begin, today)
            om = fetch_hourly_solar_weather(None, begin, today - timedelta(days=1), latitude=lat, longitude=lon, location_label="check")
        except Exception as exc:  # noqa: BLE001 - a failed free service must not break the page
            out.append({"plants": names, "available": False, "reason": f"{type(exc).__name__}"})
            continue
        daily: dict[str, float] = {}
        for h in (om or {}).get("hours") or []:
            if h.get("ghiWm2") is not None and h.get("date"):
                daily[h["date"]] = daily.get(h["date"], 0.0) + max(0.0, float(h["ghiWm2"])) / 1000.0
        models = fetch_model_daily_ghi(lat, lon, begin, today - timedelta(days=1))
        rows = []
        for d in sorted(daily):
            if daily[d] <= 0:
                continue
            votes = {"satellite": daily[d], **{m.split("_")[0]: v[d] for m, v in models.items() if d in v and v[d] > 0}}
            mid = _med(list(votes.values()))
            spread = (max(votes.values()) - min(votes.values())) / mid * 100.0 if len(votes) >= 2 and mid > 0 else None
            rows.append({
                "date": d, "openMeteo": round(daily[d], 2), "nasa": round(nasa[d], 2) if d in nasa and nasa[d] > 0.5 else None,
                "sources": {k: round(v, 2) for k, v in votes.items()}, "consensus": round(mid, 2),
                "disagreementPct": round(spread, 1) if spread is not None else None,
                "reliable": spread is not None and spread <= 15.0,
            })
        if len(rows) < 5:
            out.append({"plants": names, "available": False, "reason": "too few days yet", "days": len(rows)})
            continue
        with_nasa = [r for r in rows if r["nasa"]]
        agree = [r for r in rows if r["disagreementPct"] is not None]
        sat_vs_consensus = _med([r["openMeteo"] / r["consensus"] * 100 for r in rows])
        out.append({
            "plants": names, "available": True, "latitude": lat, "longitude": lon, "days": len(rows),
            "sourcesUsed": sorted({k for r in rows for k in r["sources"]}),
            "reliableDaysPct": round(100.0 * sum(1 for r in agree if r["reliable"]) / len(agree)) if agree else None,
            "satelliteVsConsensusPct": round(sat_vs_consensus, 1),
            # NASA POWER is a coarse (about 50 km) cross-check: shown for context, not used to judge the sunlight data.
            "nasaVsSatellitePct": round(_med([r["openMeteo"] / r["nasa"] * 100 for r in with_nasa]), 1) if len(with_nasa) >= 5 else None,
            "rows": rows[-14:],
        })
    return {"sites": out, "source": "Open-Meteo satellite vs ECMWF and ICON models, with NASA POWER as a coarse cross-check"}
