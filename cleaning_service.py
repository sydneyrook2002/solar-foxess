"""Panel cleaning tracker: has dirt cost this plant output, and when was it last washed?

`cleaning_payload` gathers what analytics.compute_cleaning_analytics needs, in small steps:
select the plants, work out which calendar months the window touches, load each plant's daily kWh (database first), fetch the sunlight over
the window, flag days far below what the sky allowed (and look up inverter faults for those), and find which plants share a sky and a roof
direction so twins can vouch for each other. Washes are logged and removed here too. No routes.
"""

from __future__ import annotations

import math
import os
from datetime import date, datetime, timedelta
from typing import Any

from accounts_store import get_account_or_404
from analytics import EXPECTED_PR_FACTOR, SOLAR_TIMEZONE, compute_cleaning_analytics, resolve_site_profile
from cache import clear_all_caches, get_cached, run_in_pool, set_cached, swr
from history_service import fault_history_raw, fetch_monthly_daily_kwh
from overview_service import overview_any_age
from storage import create_cleaning_log, delete_cleaning_log, get_history_days, list_cleaning_logs
from weather_client import fetch_hourly_solar_weather
from weather_service import fleet_weather_fallback

from fastapi import HTTPException

LOW_VS_SKY = 0.65  # a day below this share of what the sky allowed is checked for faults
LOW_VS_REFERENCE = 0.55  # or below this share of the reference plant's day
MIN_EXPECTED_KWH = 3.0
MIN_REFERENCE_KWH = 5.0
FAULT_DAYS_PER_PLANT = 4


def neighbour_km() -> float:
    """How close plants must be to share a sky (SOLAR_NEIGHBOUR_KM, default 1 km). Read when used, so .env is already loaded."""
    return float(os.environ.get("SOLAR_NEIGHBOUR_KM", "1.0"))


# ---- steps --------------------------------------------------------------------------------------------------------

def select_plants(acc_list: list[dict[str, Any]], account_ids: list[str] | None) -> list[dict[str, Any]]:
    if account_ids:
        wanted = set(account_ids)
        return [a for a in acc_list if a["id"] in wanted]
    return acc_list


def months_touched(today_date: date, days: int) -> list[tuple[int, int]]:
    """Every calendar month the requested window touches (a 90-day window spans up to four)."""
    return sorted({
        ((today_date - timedelta(days=offset)).year, (today_date - timedelta(days=offset)).month)
        for offset in range(0, days + 1)
    })


def label_plants(acc_list: list[dict[str, Any]], months_needed: list[tuple[int, int]]):
    """Give each plant a unique label and set up its monthly report jobs. Plants with no inverter get a label but no jobs."""
    name_by_id: dict[str, str] = {}
    daily_by_plant: dict[str, dict[str, float]] = {}
    plant_capacities: dict[str, float | None] = {}
    cfg_by_label: dict[str, tuple[Any, dict[str, Any]]] = {}
    monthly_jobs: list[tuple[Any, ...]] = []
    for acc_snap in acc_list:
        acc_id = acc_snap["id"]
        label = acc_snap["name"]
        while label in name_by_id.values():
            label += f" ({acc_id})"
        name_by_id[acc_id] = label
        plant_capacities[label] = acc_snap.get("dcCapacityKwp") or acc_snap.get("totals", {}).get("dcCapacityKwp")
        daily_by_plant[label] = {}
        devs = acc_snap.get("devices") or []
        sn = devs[0].get("deviceSN") if devs else None
        if not sn:
            continue
        acc_cfg = get_account_or_404(acc_id)
        cfg_by_label[label] = (acc_cfg, acc_snap)
        monthly_jobs.extend((label, acc_cfg, sn, y, m) for y, m in months_needed)
    return name_by_id, daily_by_plant, plant_capacities, cfg_by_label, monthly_jobs


def load_monthly_kwh(monthly_jobs: list[tuple[Any, ...]], months_needed: list[tuple[int, int]], daily_by_plant: dict[str, dict[str, float]], refresh: bool) -> None:
    """Fill daily_by_plant with each plant's daily kWh. One database query per plant for all its months (stored as report:YYYY-MM)."""
    stored_months = {
        sn_: get_history_days(sn_, [f"report:{y:04d}-{m:02d}" for y, m in months_needed], ["generation"])
        for sn_ in {j[2] for j in monthly_jobs}
    } if not refresh else {}

    def _month(job):
        job_label, job_cfg, job_sn, jy, jm = job
        pre = stored_months.get(job_sn, {}).get(f"report:{jy:04d}-{jm:02d}", {}) if stored_months else None
        return job_label, fetch_monthly_daily_kwh(job_cfg, job_sn, jy, jm, refresh=refresh, stored=pre)

    for job_label, month_data in run_in_pool(_month, monthly_jobs, 8):
        daily_by_plant[job_label].update(month_data)


def active_dates(daily_by_plant: dict[str, dict[str, float]], today_date: date, days: int) -> list[str]:
    """Days (up to `days` of them, newest) on which any plant produced something."""
    dates = sorted({
        d
        for p_map in daily_by_plant.values()
        for d, kwh in p_map.items()
        if d <= today_date.isoformat() and kwh is not None and kwh > 0.05
    })
    if days > 0 and len(dates) > days:
        dates = dates[-days:]
    return dates


def fetch_plant_weather(
    cfg_by_label: dict[str, tuple[Any, dict[str, Any]]], acc_list: list[dict[str, Any]], wx_begin: date, today_date: date
) -> dict[str, dict[str, Any] | None]:
    """Sunlight over the window for each plant, so a cloudy day is not read as dust. Plants at the same place share one request."""
    fb_plant, fb_lat, fb_lon, fb_label = fleet_weather_fallback(acc_list)
    wx_memo: dict[tuple[Any, ...], dict[str, Any] | None] = {}
    plant_weather_map: dict[str, dict[str, Any] | None] = {}
    for label, (acc_cfg, acc_snap) in cfg_by_label.items():
        prof = resolve_site_profile(acc_cfg.site_meta, acc_cfg.array_spec)
        lat = prof.get("latitude") if prof.get("latitude") is not None else fb_lat
        lon = prof.get("longitude") if prof.get("longitude") is not None else fb_lon
        loc_label = prof.get("locationLabel") or fb_label
        plant_geo = acc_snap.get("plant") or fb_plant
        tilt_deg = prof.get("tiltDeg")
        facing_deg = prof.get("facingDeg")
        memo_key = (
            round(lat, 4) if lat is not None else None,
            round(lon, 4) if lon is not None else None,
            round(tilt_deg, 1) if tilt_deg is not None else None,
            round(facing_deg, 1) if facing_deg is not None else None,
            str((plant_geo or {}).get("city") or ""),
            wx_begin.isoformat(),
            today_date.isoformat(),
        )
        if memo_key not in wx_memo:
            try:
                wx_memo[memo_key] = fetch_hourly_solar_weather(
                    plant_geo, wx_begin, today_date,
                    latitude=lat, longitude=lon, location_label=loc_label,
                    tilt_deg=tilt_deg, compass_facing_deg=facing_deg,
                )
            except Exception:
                wx_memo[memo_key] = None
        plant_weather_map[label] = wx_memo[memo_key]
    return plant_weather_map


def daily_irradiance(wx_obj: dict[str, Any] | None, capacity: float | None) -> dict[str, float]:
    """kWh/m2 of usable sunlight per day (5:00 to 19:00), on the tilted plane when the plant's tilt is known."""
    daily_irrad: dict[str, float] = {}
    if wx_obj and capacity and capacity > 0:
        use_tilted = bool(wx_obj.get("tiltedPlane"))
        for h in wx_obj.get("hours") or []:
            d_s = h.get("date")
            if not d_s or not (5 <= h.get("hour", -1) <= 19):
                continue
            v = h.get("gtiWm2") if use_tilted else h.get("ghiWm2")
            if v is None:
                v = h.get("ghiWm2")
            daily_irrad[d_s] = daily_irrad.get(d_s, 0.0) + max(0.0, float(v or 0.0)) / 1000.0
    return daily_irrad


def flag_low_output_days(
    cfg_by_label: dict[str, tuple[Any, dict[str, Any]]],
    daily_by_plant: dict[str, dict[str, float]],
    plant_capacities: dict[str, float | None],
    plant_weather_map: dict[str, dict[str, Any] | None],
    dates: list[str],
    today_iso: str,
) -> list[tuple[Any, ...]]:
    """Past days well below what the sky allowed (or below the reference plant): these are checked for inverter faults."""
    fault_jobs: list[tuple[Any, ...]] = []
    ref_label = next(iter(daily_by_plant.keys()), None)
    for label, (acc_cfg, acc_snap) in cfg_by_label.items():
        devs = acc_snap.get("devices") or []
        sn = devs[0].get("deviceSN") if devs else None
        if not sn:
            continue
        cap = plant_capacities.get(label)
        daily_irrad = daily_irradiance(plant_weather_map.get(label), cap)
        flagged_days: list[str] = []
        for d_s in dates:
            if d_s >= today_iso:
                continue
            kwh = daily_by_plant[label].get(d_s)
            if kwh is None:
                continue
            exp_kwh = (daily_irrad.get(d_s, 0.0) * cap * EXPECTED_PR_FACTOR) if (cap and cap > 0) else None
            ref_kwh = daily_by_plant.get(ref_label or "", {}).get(d_s)
            if (exp_kwh and exp_kwh >= MIN_EXPECTED_KWH and kwh < exp_kwh * LOW_VS_SKY) or (
                ref_kwh and ref_kwh >= MIN_REFERENCE_KWH and label != ref_label and kwh < ref_kwh * LOW_VS_REFERENCE
            ):
                flagged_days.append(d_s)
        fault_jobs.extend((label, acc_cfg, sn, d_s) for d_s in flagged_days[-FAULT_DAYS_PER_PLANT:])
    return fault_jobs


def load_fault_events(fault_jobs: list[tuple[Any, ...]], refresh: bool) -> dict[str, dict[str, list[dict[str, Any]]]]:
    """Distinct inverter fault codes for each flagged plant-day (kept for a day; a finished day is also in the database)."""
    faults_by_plant_day: dict[str, dict[str, list[dict[str, Any]]]] = {}

    def _fault_day(job):
        job_label, job_cfg, job_sn, job_day = job
        fc_key = f"fault-hist-clean:{job_cfg.id}:{job_sn}:{job_day}"
        evs = get_cached(fc_key, ttl=86400, force_refresh=refresh)
        if evs is None:
            try:
                raw_faults = fault_history_raw(job_cfg, job_sn, job_day)
                recs = raw_faults.get("faults") if isinstance(raw_faults, dict) else []
                evs = []
                seen_codes: set[str] = set()
                for item in recs or []:
                    if not isinstance(item, dict):
                        continue
                    code = str(item.get("faultCode") or "").strip()
                    msg = str(item.get("faultMessage") or "Inverter fault").strip()
                    key_cm = f"{code}:{msg}"
                    if key_cm in seen_codes:
                        continue
                    seen_codes.add(key_cm)
                    evs.append({"code": code, "message": msg})
            except Exception:
                evs = []
            set_cached(fc_key, evs)
        return job_label, job_day, evs

    for job_label, job_day, evs in run_in_pool(_fault_day, fault_jobs, 8):
        if evs:
            faults_by_plant_day.setdefault(job_label, {})[job_day] = evs
    return faults_by_plant_day


def is_near(a_meta: dict[str, Any] | None, b_meta: dict[str, Any] | None) -> bool:
    """Close enough to share a sky (within SOLAR_NEIGHBOUR_KM). Only these may vouch for, or against, each other."""
    try:
        la1, lo1 = float(a_meta["latitude"]), float(a_meta["longitude"])
        la2, lo2 = float(b_meta["latitude"]), float(b_meta["longitude"])
    except (TypeError, KeyError, ValueError):
        return False
    dlat, dlon = math.radians(la2 - la1), math.radians(lo2 - lo1)
    h = math.sin(dlat / 2) ** 2 + math.cos(math.radians(la1)) * math.cos(math.radians(la2)) * math.sin(dlon / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h)) <= neighbour_km()


def is_similar_roof(a_meta: dict[str, Any] | None, b_meta: dict[str, Any] | None) -> bool:
    """A true twin shares the sky AND faces the same way at a similar slope, so a daily total can be compared directly."""
    try:
        fa, fb = float(a_meta["facingDeg"]), float(b_meta["facingDeg"])
        ta, tb = float(a_meta.get("tiltDeg") if a_meta.get("tiltDeg") is not None else 15), float(b_meta.get("tiltDeg") if b_meta.get("tiltDeg") is not None else 15)
    except (TypeError, KeyError, ValueError, AttributeError):
        return False
    return abs((fa - fb + 180.0) % 360.0 - 180.0) <= 30.0 and abs(ta - tb) <= 10.0


def build_neighbour_maps(cfg_by_label: dict[str, tuple[Any, dict[str, Any]]]):
    """sky_by_plant: plants under the same sky. nearby_by_plant: those that are also true twins (same roof direction and slope)."""
    sky_by_plant = {
        a: {b for b, (cfg_b, _) in cfg_by_label.items() if b != a and is_near(cfg_a.site_meta, cfg_b.site_meta)}
        for a, (cfg_a, _) in cfg_by_label.items()
    }
    nearby_by_plant = {
        a: {b for b in near if is_similar_roof(cfg_by_label[a][0].site_meta, cfg_by_label[b][0].site_meta)}
        for a, near in sky_by_plant.items()
    }
    return sky_by_plant, nearby_by_plant


# ---- the whole payload --------------------------------------------------------------------------------------------

def cleaning_payload(account_ids: list[str] | None, reference_id: str | None, days: int, refresh: bool) -> dict[str, Any]:
    acc_list = select_plants(overview_any_age().get("accounts", []), account_ids)
    now = datetime.now(SOLAR_TIMEZONE)
    today_date = now.date()
    months_needed = months_touched(today_date, days)

    name_by_id, daily_by_plant, plant_capacities, cfg_by_label, monthly_jobs = label_plants(acc_list, months_needed)
    load_monthly_kwh(monthly_jobs, months_needed, daily_by_plant, refresh)

    dates = active_dates(daily_by_plant, today_date, days)
    wx_begin = datetime.strptime(dates[0], "%Y-%m-%d").date() if dates else (today_date - timedelta(days=min(days, 45)))
    plant_weather_map = fetch_plant_weather(cfg_by_label, acc_list, wx_begin, today_date)

    fault_jobs = flag_low_output_days(cfg_by_label, daily_by_plant, plant_capacities, plant_weather_map, dates, today_date.isoformat())
    faults_by_plant_day = load_fault_events(fault_jobs, refresh)

    ref_name = name_by_id.get(reference_id or "") or next(iter(name_by_id.values()), None)
    filtered_logs = [
        {**log, "plantName": name_by_id[log["accountId"]]}
        for log in list_cleaning_logs()
        if log["accountId"] in name_by_id
    ]
    sky_by_plant, nearby_by_plant = build_neighbour_maps(cfg_by_label)
    return compute_cleaning_analytics(
        nearby_by_plant=nearby_by_plant,
        sky_by_plant=sky_by_plant,
        daily_by_plant=daily_by_plant,
        plant_capacities=plant_capacities,
        cleaning_logs=filtered_logs,
        reference_plant=ref_name,
        today_date=today_date.isoformat(),
        max_days=days,
        plant_weather_map=plant_weather_map,
        now_ist=now.replace(tzinfo=None),
        faults_by_plant_day=faults_by_plant_day,
    )


def get_cleaning_data(account_ids: list[str] | None, reference_id: str | None, days: int, refresh: bool) -> dict[str, Any]:
    """Daily figures move slowly: an answer under half an hour old is shown at once and refreshed behind the scenes."""
    key = repr(("cleaning-response", tuple(sorted(account_ids or [])), reference_id, days))
    return swr(key, 120, 1800, lambda: cleaning_payload(account_ids, reference_id, days, refresh), force=refresh)


def add_wash(account_id: str, cleaned_date: str, note: str | None, wash_time: str) -> dict[str, Any]:
    acc = get_account_or_404(account_id)
    if not acc.can_edit:
        raise HTTPException(status_code=403, detail="Comparison plants are read-only. Only the plant owner can log washes.")
    today_str = datetime.now(SOLAR_TIMEZONE).date().isoformat()
    try:
        parsed_date = datetime.strptime(cleaned_date.strip()[:10], "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Enter a valid cleaning date (YYYY-MM-DD).") from exc
    if parsed_date > today_str:
        raise HTTPException(status_code=422, detail="Cleaning date cannot be in the future.")
    try:
        created = create_cleaning_log(account_id, parsed_date, note, wash_time)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    clear_all_caches()
    return created


def remove_wash(log_id: str) -> dict[str, Any]:
    if not delete_cleaning_log(log_id):
        raise HTTPException(status_code=404, detail="Cleaning log entry not found or you do not have edit access.")
    clear_all_caches()
    return {"deleted": True, "id": log_id}
