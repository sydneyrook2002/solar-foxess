"""The overview: every plant's live state, built from FoxESS and the database.

`overview_compute` answers "what is happening now" for the whole workspace. After dark, or while a stored copy is still fresh, it
is served from the database with no FoxESS call. Otherwise `fetch_account_snapshot` builds one plant from small steps, each of which
asks FoxESS only through foxess_gateway (which labels the call and enforces "no live reads for an offline inverter").

Steps of one plant, in order: empty skeleton, device list, plant details and modules (owner only), API quota, then per device the live
reading, today's generation, device detail and scheduler, which are added into the plant totals; finally capacity, specific yield,
primary device, efficiency and rounding. No routes here.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime, timedelta
from typing import Any

from accounts_store import invalidate_accounts_cache, load_accounts
from analytics import SOLAR_TIMEZONE, resolve_site_profile
from cache import get_cached, overview_lock, peek_cached, set_cached, swr, cached_foxess_read
from config import DEVICE_METADATA_SECONDS, LIVE_CACHE_SECONDS, RUNNING_ON_RENDER
from foxess_client import call_stats as foxess_call_stats
from foxess_gateway import FoxessConnection, foxess
from solar_model.timeutil import parse_foxess_time
from storage import (
    OWNER_WORKSPACE,
    StoredAccount,
    get_settings,
    get_storage_mode,
    get_weather_cache,
    put_weather_cache,
    update_account_primary_sn,
    workspace_id,
)
from sun import day_window_hours, is_daytime, update_site_center, sun_phase
from usage import note_saved
from history_service import history_day_series

_TOTAL_KEYS_TO_ROUND = (
    "dcCapacityKwp", "inverterCapacityKw", "pvPower", "generationPower", "loadsPower", "feedinPower",
    "gridConsumptionPower", "todayGeneration", "monthGeneration", "cumulativeGeneration",
)


# ---- one plant, step by step -------------------------------------------------------------------------------------

def extract_metric_map(real_datas: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    metrics: dict[str, dict[str, Any]] = {}
    for item in real_datas:
        var = item.get("variable")
        if var:
            metrics[var] = {"name": item.get("name", var), "value": item.get("value"), "unit": item.get("unit", "")}
    return metrics


def empty_account_data(acc: StoredAccount) -> dict[str, Any]:
    """The plant as it looks before anything is read: configured facts and zeroed totals."""
    return {
        "id": acc.id,
        "name": acc.name,
        "baseUrl": acc.base_url,
        "dcCapacityKwp": acc.dc_capacity_kwp,
        "arraySpec": acc.array_spec,
        "siteMeta": acc.site_meta,
        "siteSource": getattr(acc, "site_source", None),
        "dcSource": getattr(acc, "dc_source", None),
        "suggestion": getattr(acc, "suggestion", None),
        "keyPreview": acc.key_preview,
        "accessRole": acc.access_role,
        "canEdit": acc.can_edit,
        "isPrimary": acc.is_primary,
        "status": "ok",
        "error": None,
        "plant": None,
        "modules": [],
        "wifi": None,
        "apiQuota": None,
        "devices": [],
        "totals": {
            "deviceCount": 0,
            "onlineCount": 0,
            "dcCapacityKwp": acc.dc_capacity_kwp,
            "inverterCapacityKw": 0.0,
            "pvPower": 0.0,
            "generationPower": 0.0,
            "loadsPower": 0.0,
            "feedinPower": 0.0,
            "gridConsumptionPower": 0.0,
            "todayGeneration": None,
            "monthGeneration": None,
            "cumulativeGeneration": None,
            "specificYieldToday": None,
            "specificYieldMonth": None,
            "efficiencyPct": None,
            "avgSoc": None,
            "pv1Volt": None,
            "pv1Current": None,
            "pv1Power": None,
            "rVolt": None,
            "rCurrent": None,
            "rFreq": None,
            "invTemp": None,
            "boostTemp": None,
            "ambientTemp": None,
            "faultCount": 0,
        },
    }


KEEP_DETAILS_SECONDS = 24 * 3600   # plant, module and device settings: shown from the saved copy for a day, renewed behind the scenes
SIGNAL_SECONDS = 900   # how long a Wi-Fi signal reading is shown before asking again


def device_list_ttl(acc_id: str, now: datetime) -> int:
    """The inverter list carries the online/offline flag. It is kept 15 minutes, but only 2 while the sun is up and a reading is overdue,
    so an inverter that has gone offline is not shown as online."""
    if sun_phase(now) != "up":
        return 900
    for account in (peek_cached("overview") or {}).get("accounts", []):
        for device in account.get("devices", []) if account.get("id") == acc_id else []:
            last = parse_foxess_time(str(device.get("lastUpdateTime") or ""))
            if device.get("status") == 1 and last is not None and now - last.replace(tzinfo=SOLAR_TIMEZONE) > OVERDUE_AFTER:
                return 120
    return 900


def load_devices(acc: StoredAccount, client: FoxessConnection, refresh: bool = False) -> list[dict[str, Any]]:
    """The plant's inverters (kept in the database copy for a while). A comparison plant only shows its own device.
    The Refresh button asks again about one held as offline, so one that is back does not stay offline on screen."""
    def shown(resp: Any) -> list[dict[str, Any]]:
        raw = resp.get("data", []) if isinstance(resp, dict) else []
        return raw if acc.can_edit else [device for device in raw if acc.primary_sn and device.get("deviceSN") == acc.primary_sn]

    key = f"devices:{acc.id}"
    devices = shown(cached_foxess_read(key, device_list_ttl(acc.id, datetime.now(SOLAR_TIMEZONE)), client.list_devices, acc.name))
    if refresh and any(device.get("status") != 1 for device in devices):
        devices = shown(set_cached(key, client.list_devices()))
    return devices


def load_plant_metadata(acc: StoredAccount, client: FoxessConnection, account_data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Exact DC kWp, city, timezone and install date from FoxCloud, plus the logger modules. Owner plants only."""
    plant_details_by_id: dict[str, dict[str, Any]] = {}
    if not acc.can_edit:
        return plant_details_by_id
    try:
        plant_list_resp = cached_foxess_read(f"plants:{acc.id}", DEVICE_METADATA_SECONDS, client.get_plant_list, acc.name, keep=KEEP_DETAILS_SECONDS)
        plant_items = plant_list_resp.get("data", []) if isinstance(plant_list_resp, dict) else []
        for p_item in plant_items[:3]:
            sid = p_item.get("stationID")
            if not sid:
                continue
            try:
                p_det = cached_foxess_read(f"plant:{acc.id}:{sid}", DEVICE_METADATA_SECONDS, lambda sid=sid: client.get_plant_detail(sid), acc.name, keep=KEEP_DETAILS_SECONDS)
                if isinstance(p_det, dict):
                    plant_details_by_id[sid] = {
                        "stationID": sid,
                        "stationName": p_det.get("stationName") or p_item.get("name"),
                        "capacityKwp": p_det.get("capacity"),
                        "city": p_det.get("city"),
                        "country": p_det.get("country"),
                        "address": p_det.get("address"),
                        "postcode": p_det.get("postcode"),
                        "timezone": p_det.get("timezone") or p_item.get("ianaTimezone"),
                        "createDate": p_det.get("createDate"),
                        "vppControl": p_item.get("vppControl"),
                    }
            except Exception:
                plant_details_by_id[sid] = {
                    "stationID": sid,
                    "stationName": p_item.get("name"),
                    "timezone": p_item.get("ianaTimezone"),
                }
        if plant_details_by_id:
            account_data["plant"] = next(iter(plant_details_by_id.values()))
    except Exception:
        pass
    try:
        mod_resp = cached_foxess_read(f"modules:{acc.id}", DEVICE_METADATA_SECONDS, client.get_module_list, acc.name, keep=KEEP_DETAILS_SECONDS)
        if isinstance(mod_resp, dict):
            account_data["modules"] = mod_resp.get("data", [])
    except Exception:
        pass
    return plant_details_by_id


def load_wifi(acc: StoredAccount, client: FoxessConnection, dev: dict[str, Any]) -> dict[str, Any] | None:
    """The Wi-Fi the plant's data logger is on, for every plant: whoever linked it holds its API key, which reads this anyway.
    The last name read is kept, so it still shows while the logger is offline, which is when it is wanted."""
    module_sn = dev.get("moduleSN")
    if not module_sn:
        return None
    key = f"wifi:{acc.id}:{module_sn}"
    try:
        if dev.get("status") != 1:
            raise LookupError("offline")  # FoxESS refuses an offline logger, so do not spend a call or the wait on it
        info = cached_foxess_read(key, DEVICE_METADATA_SECONDS, lambda: client.get_wifi_info(module_sn), acc.name, keep=KEEP_DETAILS_SECONDS)
    except Exception:
        stored = get_weather_cache(f"fx:{key}")
        info = stored[0] if stored else None
    info = info if isinstance(info, dict) else {}
    wifi = {"name": info.get("ssid") or None, "ip": info.get("ip"), "gateway": info.get("gateway"), "signalDbm": None, "firmware": None}
    try:
        modules = cached_foxess_read(f"modules:{acc.id}", DEVICE_METADATA_SECONDS, client.get_module_list, acc.name, keep=KEEP_DETAILS_SECONDS)
        wifi["firmware"] = next((m.get("softVersion") for m in modules.get("data", []) if m.get("moduleSN") == module_sn), None)
    except Exception:
        pass
    if dev.get("status") == 1:  # an offline logger has no signal to report
        try:
            got = cached_foxess_read(f"signal:{acc.id}:{module_sn}", SIGNAL_SECONDS, lambda: client.get_module_signal(module_sn), acc.name)
            wifi["signalDbm"] = got.get("signal")
        except Exception:
            pass
    return wifi


def load_quota(acc: StoredAccount, client: FoxessConnection, account_data: dict[str, Any], force_refresh: bool) -> None:
    """Every linked plant's key has its own daily allowance, so the owner and the people comparing can all see it."""
    try:
        quota_key = f"quota:{acc.id}"
        quota_resp = client.get_access_count() if force_refresh else cached_foxess_read(quota_key, 900, client.get_access_count, acc.name)  # free: it does not count against the allowance
        if force_refresh and quota_resp is not None:
            set_cached(quota_key, quota_resp)
        if isinstance(quota_resp, dict):
            account_data["apiQuota"] = quota_resp
    except Exception as exc:
        account_data["apiQuotaError"] = str(exc)[:160]


def read_live(client: FoxessConnection, sn: str, online: bool) -> tuple[dict[str, Any], list[dict[str, Any]], str | None]:
    """Today's live reading. An offline inverter is never asked (the gateway records the skip)."""
    real_entry: dict[str, Any] = {}
    real_datas: list[dict[str, Any]] = []
    real_error: str | None = None
    if sn and client.allow_live("get_real_time_data", online):
        try:
            real_res = client.get_real_time_data(sn=sn, variables=None)
            if isinstance(real_res, list) and real_res:
                real_entry = real_res[0]
                real_datas = real_entry.get("datas", [])
        except Exception as exc:
            real_error = str(exc)
    return real_entry, real_datas, real_error


def read_generation(client: FoxessConnection, sn: str) -> dict[str, Any]:
    if not sn:
        return {}
    try:
        gen_res = client.get_generation(sn=sn)
        if isinstance(gen_res, dict):
            return {
                k: (round(float(v), 2) if k in ("today", "month", "cumulative") and isinstance(v, (int, float)) else v)
                for k, v in gen_res.items()
            }
    except Exception:
        pass
    return {}


def honest_generation(data: dict[str, Any], status: Any) -> dict[str, Any]:
    """An inverter that is offline reports 0 for "today" even on a day it produced. That is no figure, not zero."""
    if status != 1 and not data.get("today") and sun_phase() != "before":
        return {k: v for k, v in data.items() if k != "today"}
    return data


def meter_today(points: list[dict[str, Any]]) -> dict[str, Any]:
    """Today's energy from the inverter's lifetime meter readings, the figure the FoxESS app shows for an offline inverter."""
    read = [p for p in points if isinstance(p.get("value"), (int, float)) and p["value"] > 0]
    if len(read) < 2:
        return {}
    return {"today": round(read[-1]["value"] - read[0]["value"], 2), "todayUpTo": str(read[-1].get("time", ""))}


def generation_for(acc: StoredAccount, client: FoxessConnection, dev: dict[str, Any]) -> dict[str, Any]:
    """The inverter's counters. When "today" is no figure, it is worked out from the meter readings that did arrive."""
    sn = dev.get("deviceSN", "")
    counters = read_generation(client, sn)
    data = honest_generation(counters, dev.get("status"))
    if data is counters or not sn:
        return data
    try:
        today = datetime.now(SOLAR_TIMEZONE).date().isoformat()
        series = history_day_series(acc, sn, today, ["generation"]).get("generation", {})
        return {**data, **meter_today(series.get("data", []))}
    except Exception:  # noqa: BLE001 - without the meter readings the total stays unknown
        return data


def read_device_detail(acc: StoredAccount, client: FoxessConnection, sn: str) -> dict[str, Any]:
    if not sn:
        return {}
    try:
        det_res = cached_foxess_read(f"device:{acc.id}:{sn}", DEVICE_METADATA_SECONDS, lambda: client.get_device_detail(sn=sn), acc.name, keep=KEEP_DETAILS_SECONDS)
        if isinstance(det_res, dict):
            return det_res
    except Exception:
        pass
    return {}


def read_scheduler(acc: StoredAccount, client: FoxessConnection, sn: str, detail_data: dict[str, Any]) -> dict[str, Any] | None:
    if sn and isinstance(detail_data.get("function"), dict) and detail_data["function"].get("scheduler"):
        try:
            sched_res = cached_foxess_read(f"scheduler:{acc.id}:{sn}", 900, lambda: client.get_scheduler(sn=sn), acc.name)
            if isinstance(sched_res, dict):
                return sched_res
        except Exception:
            pass
    return None


def _num(metric_map: dict[str, dict[str, Any]], var_names: list[str]) -> float:
    for vn in var_names:
        val = metric_map.get(vn, {}).get("value")
        if isinstance(val, (int, float)):
            return float(val)
    return 0.0


def _opt_num(metric_map: dict[str, dict[str, Any]], var_name: str) -> float | None:
    val = metric_map.get(var_name, {}).get("value")
    return float(val) if isinstance(val, (int, float)) else None


def add_device_to_totals(
    totals: dict[str, Any],
    metric_map: dict[str, dict[str, Any]],
    generation_data: dict[str, Any],
    detail_data: dict[str, Any],
    soc_values: list[float],
) -> None:
    """Add one inverter's readings into the plant totals. The first inverter also supplies the single-string readings."""
    cap = detail_data.get("capacity")
    if isinstance(cap, (int, float)):
        totals["inverterCapacityKw"] += float(cap)

    totals["pvPower"] += _num(metric_map, ["pvPower"])
    totals["generationPower"] += _num(metric_map, ["generationPower"])
    totals["loadsPower"] += _num(metric_map, ["loadsPower"])
    totals["feedinPower"] += _num(metric_map, ["feedinPower"])
    totals["gridConsumptionPower"] += _num(metric_map, ["gridConsumptionPower"])

    fault_raw = metric_map.get("currentFaultCount", {}).get("value")
    try:
        totals["faultCount"] += int(fault_raw or 0)
    except (TypeError, ValueError):
        pass

    if totals["pv1Volt"] is None:
        totals["pv1Volt"] = _opt_num(metric_map, "pv1Volt")
        totals["pv1Current"] = _opt_num(metric_map, "pv1Current")
        totals["pv1Power"] = _opt_num(metric_map, "pv1Power")
        totals["rVolt"] = _opt_num(metric_map, "RVolt")
        totals["rCurrent"] = _opt_num(metric_map, "RCurrent")
        totals["rFreq"] = _opt_num(metric_map, "RFreq")
        totals["invTemp"] = _opt_num(metric_map, "invTemperation")
        totals["boostTemp"] = _opt_num(metric_map, "boostTemperation")
        totals["ambientTemp"] = _opt_num(metric_map, "ambientTemperation")

    soc_val = metric_map.get("SoC", {}).get("value")
    if isinstance(soc_val, (int, float)):
        soc_values.append(float(soc_val))

    for source_key, total_key in (("today", "todayGeneration"), ("month", "monthGeneration"), ("cumulative", "cumulativeGeneration")):
        value = generation_data.get(source_key)
        if isinstance(value, (int, float)) and value >= 0:
            totals[total_key] = (totals[total_key] or 0.0) + float(value)


def device_entry(
    dev: dict[str, Any], detail_data: dict[str, Any], real_entry: dict[str, Any], real_error: str | None, real_datas: list[dict[str, Any]],
    metric_map: dict[str, dict[str, Any]], generation_data: dict[str, Any], scheduler_data: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "deviceSN": dev.get("deviceSN", ""),
        "deviceType": dev.get("deviceType"),
        "stationName": dev.get("stationName"),
        "stationID": dev.get("stationID") or detail_data.get("stationID"),
        "moduleSN": dev.get("moduleSN"),
        "status": dev.get("status"),
        "hasBattery": dev.get("hasBattery"),
        "hasPV": dev.get("hasPV"),
        "lastUpdateTime": real_entry.get("time"),
        "realTimeError": real_error,
        "variables": real_datas,
        "metricMap": metric_map,
        "generation": generation_data,
        "detail": detail_data,
        "scheduler": scheduler_data,
        "rawDevice": dev,
    }


def resolve_dc_capacity(acc: StoredAccount, account_data: dict[str, Any]) -> float | None:
    """The plant's DC size: what was configured, else FoxCloud's own figure (unverified), else the panel array description."""
    plant_dc_kwp = None
    if isinstance(account_data.get("plant"), dict):
        cap_val = account_data["plant"].get("capacityKwp")
        if isinstance(cap_val, (int, float)) and cap_val > 0:
            plant_dc_kwp = float(cap_val)

    site_prof = resolve_site_profile(acc.site_meta, acc.array_spec)
    effective_dc_kwp = acc.dc_capacity_kwp or plant_dc_kwp or site_prof.get("specCapacityKwp")
    dc_source = "configured" if acc.dc_capacity_kwp else "foxcloud" if plant_dc_kwp else "array-spec" if site_prof.get("specCapacityKwp") else None
    if site_prof.get("specCapacityKwp") and acc.dc_capacity_kwp is None:
        effective_dc_kwp = site_prof["specCapacityKwp"]
        dc_source = "array-spec"
    if effective_dc_kwp:
        account_data["dcCapacitySource"] = dc_source  # "foxcloud" means unverified: FoxCloud's own plant size
        account_data["dcCapacityKwp"] = effective_dc_kwp
        account_data["totals"]["dcCapacityKwp"] = effective_dc_kwp
    return effective_dc_kwp


def apply_specific_yield(totals: dict[str, Any], effective_dc_kwp: float | None) -> None:
    """kWh per kWp for today and this month."""
    if effective_dc_kwp and effective_dc_kwp > 0:
        for yield_key, generation_key in (("specificYieldToday", "todayGeneration"), ("specificYieldMonth", "monthGeneration")):
            if totals[generation_key] is not None:
                totals[yield_key] = round(totals[generation_key] / effective_dc_kwp, 2)


def remember_primary_device(acc: StoredAccount, devices: list[dict[str, Any]]) -> None:
    """A plant with no chosen main inverter gets its first one saved, so a comparison viewer always shows the same device."""
    if devices and not acc.primary_sn:
        first_sn = devices[0].get("deviceSN")
        if first_sn:
            try:
                update_account_primary_sn(acc.id, first_sn)
                invalidate_accounts_cache(all_workspaces=True)
            except Exception:
                pass


def apply_efficiency(totals: dict[str, Any], devices: list[dict[str, Any]]) -> None:
    """DC to AC efficiency, only for a single inverter without a battery (otherwise the two sides are not comparable)."""
    if len(devices) == 1 and devices[0]["hasBattery"] is False and devices[0]["detail"].get("batteryList") == []:
        metrics = devices[0]["metricMap"]
        pv_p = metrics.get("pvPower", {}).get("value")
        gen_p = metrics.get("generationPower", {}).get("value")
        if isinstance(pv_p, (int, float)) and pv_p >= 0.2 and isinstance(gen_p, (int, float)) and 0 <= gen_p <= pv_p:
            totals["efficiencyPct"] = round(gen_p / pv_p * 100, 1)


def round_totals(totals: dict[str, Any]) -> None:
    for key in _TOTAL_KEYS_TO_ROUND:
        if totals[key] is not None:
            totals[key] = round(totals[key], 3)


def fetch_account_snapshot(acc: StoredAccount, force_refresh: bool = False) -> dict[str, Any]:
    """One plant: configured facts, FoxCloud details, quota and every device's live state, with totals."""
    account_data = empty_account_data(acc)
    try:
        client = foxess(acc)
        raw_devices = load_devices(acc, client, force_refresh)
    except Exception as exc:
        account_data["status"] = "error"
        account_data["error"] = str(exc)
        return account_data

    load_plant_metadata(acc, client, account_data)
    load_quota(acc, client, account_data, force_refresh)
    if raw_devices:
        account_data["wifi"] = load_wifi(acc, client, raw_devices[0])

    totals = account_data["totals"]
    soc_values: list[float] = []
    for dev in raw_devices:
        sn = dev.get("deviceSN", "")
        online = dev.get("status") == 1
        totals["deviceCount"] += 1
        if online:
            totals["onlineCount"] += 1
        real_entry, real_datas, real_error = read_live(client, sn, online)
        generation_data = generation_for(acc, client, dev)
        detail_data = read_device_detail(acc, client, sn)
        metric_map = extract_metric_map(real_datas)
        add_device_to_totals(totals, metric_map, generation_data, detail_data, soc_values)
        scheduler_data = read_scheduler(acc, client, sn, detail_data)
        account_data["devices"].append(device_entry(dev, detail_data, real_entry, real_error, real_datas, metric_map, generation_data, scheduler_data))

    if soc_values:
        totals["avgSoc"] = round(sum(soc_values) / len(soc_values), 1)
    effective_dc_kwp = resolve_dc_capacity(acc, account_data)
    apply_specific_yield(totals, effective_dc_kwp)
    remember_primary_device(acc, account_data["devices"])
    apply_efficiency(totals, account_data["devices"])
    round_totals(totals)
    return account_data


# ---- when FoxESS does not answer ---------------------------------------------------------------------------------

def _read_failure(snap: dict[str, Any]) -> str | None:
    """Why this plant got no live reading, or None if it got one. An offline inverter that was never asked is not a failure."""
    if snap.get("status") == "error":
        return snap.get("error") or "FoxESS could not be reached."
    errors = [d.get("realTimeError") for d in snap.get("devices", [])]
    return errors[0] if errors and all(errors) else None


def keep_last_readings(snapshots: list[dict[str, Any]], previous: dict[str, Any] | None, today: str) -> list[dict[str, Any]]:
    """A plant FoxESS did not answer for keeps its last reading from today, marked with when it was read and why it is old.

    Settings (name, size, location) stay as just loaded; only the readings are carried. A reading from an earlier day is never
    carried: its "today" figures would be a lie.
    """
    if not previous:
        return snapshots
    before = {a.get("id"): a for a in previous.get("accounts", [])}
    out = []
    for snap in snapshots:
        reason, old = _read_failure(snap), before.get(snap.get("id"))
        read_at = ((old or {}).get("staleReading") or {}).get("readAt") or previous.get("fetchedAt")
        usable = old is not None and (old.get("staleReading") or _read_failure(old) is None) and str(read_at or "")[:10] == today
        if not reason or not usable:
            out.append(snap)
            continue
        out.append({
            **snap, "status": "ok", "error": None,
            **{k: old.get(k) for k in ("devices", "totals", "plant", "modules", "wifi")},
            "staleReading": {"readAt": read_at, "reason": reason},
        })
    return out


def _seed_history(accounts: list[StoredAccount], snapshots: list[dict[str, Any]]) -> None:
    """A plant that has just been added has no saved past days: queue them for the background filler, once per process and inverter."""
    import history_fill
    by_id = {a.id: a for a in accounts}
    for snap in snapshots:
        acc = by_id.get(snap.get("id"))
        if acc is None or snap.get("status") == "error":
            continue
        for device in snap.get("devices", []):
            sn = device.get("deviceSN")
            if sn:
                ctx = copy_context()
                threading.Thread(target=ctx.run, args=(history_fill.seed, acc, sn), daemon=True, name="history-seed").start()


def _previous_overview() -> dict[str, Any] | None:
    previous = peek_cached("overview")
    if previous is None:
        stored = get_weather_cache(f"overview-snapshot:{workspace_id.get()}")
        previous = stored[0] if stored is not None else None
    return previous


# ---- when the next reading is due --------------------------------------------------------------------------------

REPORT_EVERY = timedelta(minutes=5)      # each inverter sends one reading per interval
CLOUD_DELAY = timedelta(seconds=30)      # time for FoxCloud to publish it
SILENT_AFTER = timedelta(minutes=15)     # an inverter quiet this long is not waited for
OVERDUE_AFTER = timedelta(minutes=7)     # a reading this old has missed its turn: look at the online/offline flag again
MIN_REASK = timedelta(seconds=60)        # a late report is asked for again, but never more often than this
MIN_WAKE = timedelta(seconds=15)         # plants report seconds apart: do not wake for each one separately
SILENT_RECHECK = timedelta(minutes=15)   # a silent inverter in daylight: how often to see whether it is back


def plant_due_at(snapshot: dict[str, Any], now: datetime) -> datetime | None:
    """When this plant's next reading should be fetched, from the time of its last one. None when it is not reporting.

    Every inverter reports on its own five-minute beat, so each plant is due at its own moment.
    """
    times = []
    for device in snapshot.get("devices", []):
        last = parse_foxess_time(str(device.get("lastUpdateTime") or ""))
        if last is not None:
            last = last.replace(tzinfo=SOLAR_TIMEZONE)
            if now - last < SILENT_AFTER:
                times.append(last + REPORT_EVERY + CLOUD_DELAY)
    if not times:
        return None
    read = snapshot.get("readAt")
    return max(min(times), datetime.fromisoformat(read) + MIN_REASK) if read else min(times)


def day_done(snapshot: dict[str, Any], now: datetime) -> bool:
    """The sun is not up and this plant's inverter is not reporting: there is nothing to ask FoxESS for."""
    return sun_phase(now) != "up" and plant_due_at(snapshot, now) is None


def needs_reading(snapshot: dict[str, Any], now: datetime) -> bool:
    """Whether to ask FoxESS about this plant again, or keep what was read for it."""
    read = snapshot.get("readAt")
    if not read or snapshot.get("staleReading") or snapshot.get("status") == "error":
        return True
    due = plant_due_at(snapshot, now)
    if due is None:  # silent or offline: look now and then while the sun is up, not at all once the day is done
        return sun_phase(now) == "up" and now - datetime.fromisoformat(read) >= SILENT_RECHECK
    return now >= due


def next_report_at(snapshots: list[dict[str, Any]], now: datetime) -> datetime | None:
    """The soonest moment any plant is due. None when no inverter is reporting (night, outage)."""
    due = [at for at in (plant_due_at(s, now) for s in snapshots) if at is not None]
    return max(min(due), now + MIN_WAKE) if due else None


def read_plants(accounts: list[StoredAccount], previous: dict[str, Any] | None, refresh: bool) -> list[dict[str, Any]]:
    """Every plant's snapshot: asked afresh when its reading is due (or on a forced refresh), else the one already held."""
    now = datetime.now(SOLAR_TIMEZONE)
    held = {} if previous is None else {a.get("id"): a for a in previous.get("accounts", [])}
    # The Refresh button re-reads everything except plants whose day is done.
    wanted = [a for a in accounts if a.id not in held or needs_reading(held[a.id], now) or (refresh and not day_done(held[a.id], now))]
    for account in accounts:
        if account not in wanted and day_done(held[account.id], now):
            note_saved("asleep", account.name, "get_real_time_data")
    fresh: dict[str, dict[str, Any]] = {}
    if wanted:
        with ThreadPoolExecutor(max_workers=8) as executor:
            jobs = [executor.submit(copy_context().run, fetch_account_snapshot, a, refresh) for a in wanted]
            for account, job in zip(wanted, jobs):
                fresh[account.id] = {**job.result(), "readAt": now.isoformat(timespec="seconds")}
    return [fresh[a.id] if a.id in fresh else held[a.id] for a in accounts]


def still_current(snapshot: dict[str, Any], age: float) -> bool:
    """Whether a fetched overview can still be served: until the next reading is due, else for the usual live lifetime."""
    due = snapshot.get("nextReportAt")
    if due and is_daytime():
        return datetime.now(SOLAR_TIMEZONE) < datetime.fromisoformat(due)
    return age < live_ttl()


# ---- the whole workspace -----------------------------------------------------------------------------------------

def overview_any_age() -> dict[str, Any]:
    """The plant list (names, devices, sizes, locations) of the last overview, however old.

    History, comparison and cleaning work only need that structure, not the live reading, so they must not make
    FoxESS calls just because the two-minute live reading expired.
    """
    cached = peek_cached("overview")
    return cached if cached is not None else get_overview_data(refresh=False)


def live_ttl() -> int:
    """How long a live reading stays fresh: 2 minutes in daylight, 30 minutes after dark, when nothing is changing."""
    return LIVE_CACHE_SECONDS if is_daytime() else 1800


def _age_of(snapshot: dict[str, Any]) -> float:
    fetched = snapshot.get("fetchedAt")
    return (datetime.now(SOLAR_TIMEZONE) - datetime.fromisoformat(fetched)).total_seconds() if fetched else 0.0


def get_overview_data(refresh: bool = False) -> dict[str, Any]:
    if refresh:
        return overview_compute(True)
    # A reading up to 10 minutes old is shown at once and refreshed behind the scenes (the page labels the reading time and asks again
    # in a few seconds), so nobody waits on FoxESS to see the screen. When the inverters have something newer, refresh straight away.
    cached = peek_cached("overview")
    if cached is None:  # a restarted server: show today's saved copy at once, however old, and fetch the new one behind it
        stored = get_weather_cache(f"overview-snapshot:{workspace_id.get()}")
        if stored is not None and str(stored[0].get("fetchedAt", ""))[:10] == datetime.now(SOLAR_TIMEZONE).date().isoformat():
            update_site_center(stored[0].get("accounts", []))
            age = min(time.time() - stored[1], live_ttl() + 1)   # past its freshness at most, so it is served and then renewed
            cached = set_cached("overview", {**stored[0], "cached": True, "fromStore": True}, age=max(0, age))
    due = cached is not None and cached.get("nextReportAt") and is_daytime() and not still_current(cached, 0)
    # overview_compute stores its own result, so the wrapper does not.
    # Today's copy is shown at once however old (marked as old below) and renewed behind it: nobody waits on FoxESS after a gap.
    today_copy = cached is not None and str(cached.get("fetchedAt", ""))[:10] == datetime.now(SOLAR_TIMEZONE).date().isoformat()
    result = swr("overview", 0 if due else live_ttl(), 20 * 3600 if today_copy else max(600, live_ttl() * 4), lambda: overview_compute(False),
                 cacheable=lambda r: False, warm=LIVE_CACHE_SECONDS - 10)
    return _marked_if_old(result)


def _marked_if_old(result: dict[str, Any]) -> dict[str, Any]:
    """A stored copy whose next reading is well overdue says so on every plant, so no page judges it as live."""
    if not (is_daytime() and _age_of(result) > 600 and not still_current(result, _age_of(result))):
        return result
    return {**result, "accounts": [
        {**a, "staleReading": a.get("staleReading") or {"readAt": result["fetchedAt"], "source": "saved"}} for a in result.get("accounts", [])
    ]}


def overview_compute(refresh: bool) -> dict[str, Any]:
    with overview_lock():
        cached = get_cached("overview", ttl=30 if refresh else 1800)
        if cached is not None and (refresh or still_current(cached, _age_of(cached))):
            return {**cached, "cached": True}

        # A restart empties memory, but the last overview is kept in the database: after dark (or while it is still
        # fresh) it is served from there with no FoxESS call at all.
        if not refresh:
            stored = get_weather_cache(f"overview-snapshot:{workspace_id.get()}")
            if stored is not None:
                snap, saved_at = stored
                age = time.time() - saved_at
                if still_current(snap, age) or (not is_daytime() and age < 18 * 3600):
                    update_site_center(snap.get("accounts", []))
                    for plant in snap.get("accounts", []):
                        note_saved("database", plant.get("name", "unknown"), "overview")
                    return set_cached("overview", {**snap, "cached": True, "fromStore": True})

        accounts = load_accounts()
        # Only plants held in memory are reused: editing a plant clears that copy, so changed settings are always read afresh.
        snapshots = read_plants(accounts, peek_cached("overview"), refresh)
        snapshots = keep_last_readings(snapshots, _previous_overview(), datetime.now(SOLAR_TIMEZONE).date().isoformat())
        update_site_center(snapshots)
        _seed_history(accounts, snapshots)
        now = datetime.now(SOLAR_TIMEZONE)
        due = next_report_at(snapshots, now)
        result = {
            "fetchedAt": now.isoformat(timespec="seconds"),
            "nextReportAt": due.isoformat(timespec="seconds") if due else None,
            "dayWindow": {"startHour": round(day_window_hours()[0], 2), "endHour": round(day_window_hours()[1], 2)},
            "cacheTtlSeconds": LIVE_CACHE_SECONDS,
            "foxessCalls": {"lastHour": foxess_call_stats(3600), "last24h": foxess_call_stats(86400)["total"]},
            "settings": {
                **get_settings(),
                "temporaryStorage": RUNNING_ON_RENDER and get_storage_mode() == "sqlite",
                "persistent": get_storage_mode() == "postgres",
            },
            "accounts": snapshots,
            "cached": False,
            "legacyVault": workspace_id.get() == OWNER_WORKSPACE and get_storage_mode() == "sqlite",
        }
        try:
            put_weather_cache(f"overview-snapshot:{workspace_id.get()}", result)
        except Exception:
            pass
        return set_cached("overview", result)
