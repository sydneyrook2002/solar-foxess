"""Side-by-side views of the plants: power curves, energy reports and month-by-month totals.

Each function takes plain values and returns the payload; the routes in server.py only declare the query parameters. Plants come from the
last overview (any age, so these views never trigger live FoxESS reads) and their numbers from history_service (database first).
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from accounts_store import get_account_or_404
from analytics import SOLAR_TIMEZONE
from cache import get_cached, set_cached
from history_service import history_range, report_raw
from overview_service import overview_any_age
from windows import bucket_time_label


def first_device_sn(acc_snap: dict[str, Any]) -> str | None:
    """The serial number of a plant's first inverter, or None if it has none."""
    devices = acc_snap.get("devices", [])
    return (devices[0].get("deviceSN") or None) if devices else None


def compare_history_data(hours: int, variables: str, refresh: bool) -> dict[str, Any]:
    var_list = [v.strip() for v in variables.split(",") if v.strip()]
    cache_key = f"compare:history:{hours}:{','.join(var_list)}"
    cached = get_cached(cache_key, force_refresh=refresh)
    if cached is not None:
        return cached

    overview = overview_any_age()
    end_ms = int(time.time() * 1000)
    begin_ms = end_ms - hours * 3600 * 1000

    series_by_var: dict[str, dict[str, dict[str, Any]]] = {v: {} for v in var_list}
    account_meta: list[dict[str, Any]] = []
    unavailable: list[str] = []

    for acc_snap in overview.get("accounts", []):
        acc_id = acc_snap["id"]
        acc_name = acc_snap["name"]
        sn = first_device_sn(acc_snap)
        if not sn:
            continue
        account_meta.append({"id": acc_id, "name": acc_name, "sn": sn})

        acc_cfg = get_account_or_404(acc_id)
        try:
            res = [{"datas": history_range(acc_cfg, sn, begin_ms, end_ms, var_list)}]
        except Exception:
            unavailable.append(acc_name)
            continue

        if not isinstance(res, list) or not res:
            unavailable.append(acc_name)
            continue
        for item in res[0].get("datas", []):
            var_name = item.get("variable")
            if var_name not in series_by_var:
                continue
            for pt in item.get("data", []):
                bucket = bucket_time_label(pt.get("time", ""))
                if not bucket:
                    continue
                if bucket not in series_by_var[var_name]:
                    series_by_var[var_name][bucket] = {
                        "time": bucket.split(" ")[-1] if hours <= 24 else bucket,
                        "fullTime": bucket,
                    }
                series_by_var[var_name][bucket][acc_name] = pt.get("value")

    formatted_series = {
        var_name: [buckets[k] for k in sorted(buckets.keys())]
        for var_name, buckets in series_by_var.items()
    }

    return set_cached(
        cache_key,
        {"hours": hours, "accounts": account_meta, "series": formatted_series, "unavailable": unavailable},
    )


def compare_report_data(dimension: str, refresh: bool) -> dict[str, Any]:
    now = datetime.now()
    cache_key = f"compare:report:{dimension}:{now.year}:{now.month}:{now.day}"
    cached = get_cached(cache_key, force_refresh=refresh)
    if cached is not None:
        return cached

    overview = overview_any_age()
    by_slot: dict[int, dict[str, Any]] = {}
    account_names: list[str] = []

    for acc_snap in overview.get("accounts", []):
        acc_id = acc_snap["id"]
        acc_name = acc_snap["name"]
        sn = first_device_sn(acc_snap)
        if not sn:
            continue
        account_names.append(acc_name)

        acc_cfg = get_account_or_404(acc_id)
        try:
            res = report_raw(acc_cfg, sn, dimension, now.year, now.month if dimension in ("day", "month") else None, now.day if dimension == "day" else None, ["generation"])
        except Exception:
            continue

        if not isinstance(res, list) or not res:
            continue
        values = res[0].get("values", [])
        for idx, val in enumerate(values):
            slot = idx + 1
            if slot not in by_slot:
                label = f"{slot:02d}:00" if dimension == "day" else str(slot)
                by_slot[slot] = {"slot": slot, "label": label}
            by_slot[slot][acc_name] = round(float(val), 2) if isinstance(val, (int, float)) else 0.0

    rows = [by_slot[k] for k in sorted(by_slot.keys())]
    return set_cached(cache_key, {"dimension": dimension, "accounts": account_names, "rows": rows})


def compare_monthly_data(year: int | None, account_ids: list[str] | None, refresh: bool) -> dict[str, Any]:
    """Compare month-by-month energy totals across N selected plants since commissioning."""
    now = datetime.now(SOLAR_TIMEZONE)
    y = year or now.year
    ids_key = ",".join(account_ids) if account_ids else "all"
    cache_key = f"compare:monthly:{y}:{ids_key}"
    cached = get_cached(cache_key, force_refresh=refresh, ttl=900)
    if cached is not None:
        return cached

    overview = overview_any_age()
    acc_list = overview.get("accounts", [])
    if account_ids:
        wanted = set(account_ids)
        acc_list = [a for a in acc_list if a["id"] in wanted]

    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    plants_out: list[dict[str, Any]] = []
    active_month_indices: set[int] = set()

    for acc_snap in acc_list:
        acc_id = acc_snap["id"]
        sn = first_device_sn(acc_snap)
        if not sn:
            continue
        acc_cfg = get_account_or_404(acc_id)
        values: list[float] = [0.0] * 12
        data_available = False
        try:
            res = report_raw(acc_cfg, sn, "year", y, None, None, ["generation"])
            if isinstance(res, list) and res:
                data_available = True
                raw_vals = res[0].get("values", [])
                for idx in range(min(12, len(raw_vals))):
                    val = round(float(raw_vals[idx]), 2) if isinstance(raw_vals[idx], (int, float)) else 0.0
                    values[idx] = val
                    if val > 0.1:
                        active_month_indices.add(idx)
        except Exception:
            pass

        plants_out.append({
            "id": acc_id,
            "name": acc_snap["name"],
            "city": (acc_snap.get("plant") or {}).get("city"),
            "installDate": ((acc_snap.get("plant") or {}).get("createDate") or "")[:10] or None,
            "dcCapacityKwp": acc_snap.get("dcCapacityKwp"),
            "cumulativeKwh": acc_snap.get("totals", {}).get("cumulativeGeneration"),
            "monthlyKwh": values,
            "dataAvailable": data_available,  # False means FoxESS did not answer; zeros are not real readings
        })

    if not active_month_indices:
        active_indices = [max(0, now.month - 1)]
    else:
        first_active = min(active_month_indices)
        last_active = max(max(active_month_indices), now.month - 1 if y == now.year else max(active_month_indices))
        active_indices = list(range(first_active, last_active + 1))

    return set_cached(
        cache_key,
        {
            "year": y,
            "months": [months[i] for i in active_indices],
            "monthIndices": active_indices,
            "plants": plants_out,
        },
    )
