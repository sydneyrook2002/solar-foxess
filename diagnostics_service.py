"""Side-by-side diagnostics of the selected plants over a window of up to seven days.

`build_diagnostics_payload` runs small steps: work out the window, the plants and the reference; describe each plant (size, firmware,
state); load each plant's readings (database first, one request per plant side by side); fetch the sunlight for each distinct place;
then hand everything to analytics.compute_diagnostics. The result is kept in memory for a short time. No routes.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

from fastapi import HTTPException

from accounts_store import get_account_or_404
from analytics import SOLAR_TIMEZONE, compute_diagnostics, diagnostic_variables, resolve_site_profile
from cache import get_cached, run_in_pool, set_cached
from history_service import history_range
from overview_service import overview_any_age
from weather_client import fetch_hourly_solar_weather
from weather_service import fleet_weather_fallback
from windows import resolve_window


def resolve_selection(
    acc_list: list[dict[str, Any]], account_ids: list[str] | None, reference_id: str | None, reference: str | None
) -> tuple[list[dict[str, Any]], dict[str, str], str]:
    """The selected plants, a unique label for each (id to label), and the reference plant's label."""
    if account_ids:
        wanted = set(account_ids)
        acc_list = [a for a in acc_list if a["id"] in wanted]
        if wanted != {a["id"] for a in acc_list}:
            raise HTTPException(status_code=422, detail="A selected plant is no longer configured.")
    names: dict[str, str] = {}
    for acc in acc_list:
        label = acc["name"]
        while label in names.values():
            label += f" ({acc['id']})"
        names[acc["id"]] = label
    if reference_id and reference_id not in names:
        raise HTTPException(status_code=422, detail="The reference must be a selected plant.")
    ref_name = names.get(reference_id) or reference or next(iter(names.values()), "")
    return acc_list, names, ref_name


def plant_meta_entry(acc_snap: dict[str, Any], acc_name: str, dev: dict[str, Any]) -> dict[str, Any]:
    """What the diagnostics need to know about one plant and its inverter."""
    detail = dev.get("detail", {})
    metric_map = dev.get("metricMap", {})
    return {
        "id": acc_snap["id"],
        "name": acc_name,
        "dcCapacityKwp": acc_snap.get("dcCapacityKwp") or acc_snap.get("totals", {}).get("dcCapacityKwp"),
        "dcCapacitySource": acc_snap.get("dcCapacitySource"),
        "arraySpec": acc_snap.get("arraySpec"),
        "siteMeta": acc_snap.get("siteMeta"),
        "inverterCapacityKw": detail.get("capacity") or 0.0,
        "deviceSN": dev.get("deviceSN"),
        "deviceType": dev.get("deviceType"),
        "productType": detail.get("productType"),
        "hardwareVersion": detail.get("hardwareVersion"),
        "masterVersion": detail.get("masterVersion"),
        "slaveVersion": detail.get("slaveVersion"),
        "managerVersion": detail.get("managerVersion"),
        "afciVersion": detail.get("afciVersion"),
        "runningState": metric_map.get("runningState", {}).get("value"),
        "faultCount": metric_map.get("currentFaultCount", {}).get("value"),
        "batteryFree": dev.get("hasBattery") is False and detail.get("batteryList") == [],
        "todayGeneration": dev.get("generation", {}).get("today"),
        "monthGeneration": dev.get("generation", {}).get("month"),
        "cumulativeGeneration": dev.get("generation", {}).get("cumulative"),
    }


def load_plant_histories(
    acc_list: list[dict[str, Any]], names: dict[str, str], begin_ms: int, end_ms: int, refresh: bool
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, dict[str, Any]]]:
    """Each plant's readings for the window and its description. One request per plant, run side by side."""
    plant_histories: dict[str, list[dict[str, Any]]] = {}
    plant_meta: dict[str, dict[str, Any]] = {}
    history_jobs: list[tuple[Any, ...]] = []
    for acc_snap in acc_list:
        acc_id = acc_snap["id"]
        acc_name = names[acc_id]
        dev = next(iter(acc_snap.get("devices", [])), {})
        sn = dev.get("deviceSN")
        plant_meta[acc_name] = plant_meta_entry(acc_snap, acc_name, dev)
        if not sn:
            continue
        plant_meta[acc_name]["deviceCount"] = len(acc_snap["devices"])
        history_key = repr(("diagnostic-history", acc_id, sn, begin_ms, end_ms // 60_000))
        history = get_cached(history_key, force_refresh=refresh)
        if history is not None:
            plant_histories[acc_name] = history
        else:
            history_jobs.append((acc_id, acc_name, sn, dev.get("metricMap", {}), history_key))

    def _fetch_history(job):
        job_id, job_name, job_sn, job_metrics, job_key = job
        try:
            acc_cfg = get_account_or_404(job_id)
            data = history_range(acc_cfg, job_sn, begin_ms, end_ms, list(diagnostic_variables(job_metrics)))
            set_cached(job_key, data)
            return job_name, data, False
        except Exception:
            return job_name, [], True

    for job_name, data, failed in run_in_pool(_fetch_history, history_jobs, 6):
        plant_histories[job_name] = data
        if failed:
            plant_meta[job_name]["historyUnavailable"] = True
    return plant_histories, plant_meta


def collect_weather_specs(
    acc_list: list[dict[str, Any]], names: dict[str, str], fallback: tuple[Any, Any, Any, Any]
) -> tuple[dict[tuple[Any, ...], dict[str, Any]], dict[str, tuple[Any, ...]]]:
    """The distinct places (with tilt and facing) to ask the sunlight service about, and which place each plant uses."""
    fb_plant, fb_lat, fb_lon, fb_label = fallback
    unique_specs: dict[tuple[Any, ...], dict[str, Any]] = {}
    plant_req_keys: dict[str, tuple[Any, ...]] = {}
    for acc_snap in acc_list:
        acc_name = names[acc_snap["id"]]
        prof = resolve_site_profile(acc_snap.get("siteMeta"), acc_snap.get("arraySpec"))
        lat = prof.get("latitude") if prof.get("latitude") is not None else fb_lat
        lon = prof.get("longitude") if prof.get("longitude") is not None else fb_lon
        loc_label = prof.get("locationLabel") or fb_label
        plant_geo = acc_snap.get("plant") or fb_plant
        tilt = prof.get("tiltDeg")
        facing = prof.get("facingDeg")
        if lat is None and lon is None and not plant_geo:
            continue
        spec_key = (round(lat, 4) if lat is not None else None, round(lon, 4) if lon is not None else None, tilt, facing)
        unique_specs[spec_key] = {"plant": plant_geo, "lat": lat, "lon": lon, "label": loc_label, "tilt": tilt, "facing": facing}
        plant_req_keys[acc_name] = spec_key
    return unique_specs, plant_req_keys


def fetch_weather_specs(unique_specs: dict[tuple[Any, ...], dict[str, Any]], begin_dt: datetime, end_dt: datetime) -> dict[tuple[Any, ...], dict[str, Any] | None]:
    """Sunlight for each distinct place, four at a time. A place that fails is None, never an error."""
    fetched_wx: dict[tuple[Any, ...], dict[str, Any] | None] = {}
    if not unique_specs:
        return fetched_wx

    def _fetch_wx(item: tuple[tuple[Any, ...], dict[str, Any]]) -> tuple[tuple[Any, ...], dict[str, Any] | None]:
        k, cfg = item
        try:
            return k, fetch_hourly_solar_weather(
                cfg["plant"], begin_dt.date(), end_dt.date(),
                latitude=cfg["lat"], longitude=cfg["lon"], location_label=cfg["label"],
                tilt_deg=cfg["tilt"], compass_facing_deg=cfg["facing"],
            )
        except Exception:
            return k, None

    with ThreadPoolExecutor(max_workers=4) as executor:
        for k, wx_res in executor.map(_fetch_wx, unique_specs.items()):
            fetched_wx[k] = wx_res
    return fetched_wx


def pick_fallback_weather(fallback: tuple[Any, Any, Any, Any], begin_dt: datetime, end_dt: datetime, plant_weather_map: dict[str, dict[str, Any]]):
    """One sunlight record to use for anything without its own: the fleet fallback if there is one, else the first plant's."""
    fb_plant, fb_lat, fb_lon, fb_label = fallback
    weather_data = None
    if fb_lat is not None or fb_plant:
        try:
            weather_data = fetch_hourly_solar_weather(fb_plant, begin_dt.date(), end_dt.date(), latitude=fb_lat, longitude=fb_lon, location_label=fb_label)
        except Exception:
            weather_data = None
    if weather_data is None and plant_weather_map:
        weather_data = next(iter(plant_weather_map.values()))
    return weather_data


def build_diagnostics_payload(
    start_date: str | None,
    end_date: str | None,
    days: int,
    reference: str | None,
    volt_threshold: float,
    bin_width: float,
    refresh: bool,
    account_ids: list[str] | None = None,
    reference_id: str | None = None,
) -> dict[str, Any]:
    begin_dt, end_dt = resolve_window(start_date, end_date, days)
    acc_list, names, ref_name = resolve_selection(overview_any_age().get("accounts", []), account_ids, reference_id, reference)
    cache_key = repr(("diagnostics", begin_dt, end_dt.replace(second=0, microsecond=0), tuple(names), ref_name, volt_threshold, bin_width))
    cached = get_cached(cache_key, force_refresh=refresh)
    if cached is not None:
        return cached

    begin_ms = int(begin_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
    end_ms = int(end_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
    plant_histories, plant_meta = load_plant_histories(acc_list, names, begin_ms, end_ms, refresh)

    fallback = fleet_weather_fallback(acc_list)
    unique_specs, plant_req_keys = collect_weather_specs(acc_list, names, fallback)
    fetched_wx = fetch_weather_specs(unique_specs, begin_dt, end_dt)
    plant_weather_map: dict[str, dict[str, Any]] = {name: fetched_wx[k] for name, k in plant_req_keys.items() if fetched_wx.get(k)}
    weather_data = pick_fallback_weather(fallback, begin_dt, end_dt, plant_weather_map)

    result = compute_diagnostics(
        plant_histories=plant_histories,
        plant_meta=plant_meta,
        reference_plant=ref_name,
        begin_dt=begin_dt,
        end_dt=end_dt,
        volt_threshold=volt_threshold,
        bin_width=bin_width,
        weather_data=weather_data,
        plant_weather_map=plant_weather_map,
    )
    return set_cached(cache_key, result)
