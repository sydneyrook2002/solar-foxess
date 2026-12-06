"""One inverter's readings: report, history and faults."""

from __future__ import annotations

from datetime import date
from datetime import datetime
from datetime import timedelta
from typing import Any
import time

from fastapi import APIRouter, HTTPException, Query
from accounts_store import get_account_or_404
from analytics import SOLAR_TIMEZONE
from cache import get_cached as _get_cached
from cache import set_cached as _set_cached
from foxess_client import FoxESSError
from foxess_gateway import foxess
from history_service import days_series as _days_series
from history_service import fault_history_raw as _fault_history_raw
from history_service import report_raw as _report_raw
from sun import solar_day_final as _solar_day_final
from windows import local_ms as _local_ms
from windows import resolve_window as _resolve_window

router = APIRouter()


@router.get("/api/accounts/{account_id}/devices/{sn}/report")
def get_device_report(
    account_id: str,
    sn: str,
    dimension: str = Query("month", pattern="^(day|month|year)$"),
    year: int | None = Query(None),
    month: int | None = Query(None),
    day: int | None = Query(None),
) -> dict[str, Any]:
    acc = get_account_or_404(account_id, sn)
    now = datetime.now(SOLAR_TIMEZONE)
    y = year or now.year
    m = month or now.month
    d = day or now.day

    cache_key = f"report:{account_id}:{sn}:{dimension}:{y}:{m}:{d}"
    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    try:
        data = _report_raw(acc, sn, dimension, y, m if dimension in ("day", "month") else None, d if dimension == "day" else None)
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and isinstance(item.get("values"), list):
                    item["values"] = [
                        round(float(v), 2) if isinstance(v, (int, float)) else v
                        for v in item["values"]
                    ]
    except FoxESSError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return _set_cached(cache_key, {"dimension": dimension, "year": y, "month": m, "day": d, "data": data})


@router.get("/api/accounts/{account_id}/devices/{sn}/history")
def get_device_history(
    account_id: str,
    sn: str,
    hours: int = Query(24, ge=1, le=72),
    start_date: str | None = Query(None, description="YYYY-MM-DD or YYYY-MM-DDTHH:MM"),
    end_date: str | None = Query(None, description="YYYY-MM-DD or YYYY-MM-DDTHH:MM"),
    variables: str = Query("pvPower,loadsPower,feedinPower,gridConsumptionPower,SoC"),
) -> dict[str, Any]:
    acc = get_account_or_404(account_id, sn)
    var_list = [v.strip() for v in variables.split(",") if v.strip()]
    if start_date and end_date and "T" not in start_date and "T" not in end_date:
        # Whole days: finished days come from the database, so each is only ever fetched from FoxESS once.
        begin_dt, end_dt = _resolve_window(start_date, end_date, days=1)
        day_list = [(begin_dt.date() + timedelta(days=i)).isoformat() for i in range((end_dt.date() - begin_dt.date()).days + 1)]
        cache_key = f"history:{account_id}:{sn}:days:{day_list[0]}:{day_list[-1]}:{int(time.time() // 60)}:{','.join(var_list)}"
        cached = _get_cached(cache_key)
        if cached is not None:
            return cached
        try:
            per_day = _days_series(acc, sn, day_list, var_list)
        except FoxESSError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        merged: dict[str, dict[str, Any]] = {}
        for series_map in per_day:
            for v, series in series_map.items():
                slot = merged.setdefault(v, {**{k: val for k, val in series.items() if k != "data"}, "data": []})
                slot["data"].extend(series.get("data", []))
        begin_ms = int(begin_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        end_ms = int(end_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        data = [{"deviceSN": sn, "datas": [merged[v] for v in var_list if v in merged]}]
        return _set_cached(cache_key, {"hours": hours, "begin": begin_ms, "end": end_ms, "data": data})
    if start_date or end_date:
        begin_dt, end_dt = _resolve_window(start_date, end_date or start_date, days=1)
        begin_ms = int(begin_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        end_ms = int(end_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        cache_key = f"history:{account_id}:{sn}:range:{begin_ms}:{end_ms // 60_000}:{','.join(var_list)}"
        window_days = [(begin_dt.date() + timedelta(days=i)).isoformat() for i in range((end_dt.date() - begin_dt.date()).days + 1)]
        if all(time.time() >= _solar_day_final(d) for d in window_days):
            # A custom time range inside finished days is cut from the stored whole days, so it never calls FoxESS again.
            cached = _get_cached(cache_key)
            if cached is not None:
                return cached
            day_list = [(begin_dt.date() + timedelta(days=i)).isoformat() for i in range((end_dt.date() - begin_dt.date()).days + 1)]
            try:
                per_day = _days_series(acc, sn, day_list, var_list)
            except FoxESSError as exc:
                raise HTTPException(status_code=502, detail=str(exc)) from exc
            merged: dict[str, dict[str, Any]] = {}
            for series_map in per_day:
                for v, series in series_map.items():
                    slot = merged.setdefault(v, {**{k: val for k, val in series.items() if k != "data"}, "data": []})
                    for pt in series.get("data", []):
                        try:
                            ts = _local_ms(pt["time"])
                            if ts is None:
                                continue
                        except (KeyError, ValueError):
                            continue
                        if begin_ms <= ts <= end_ms:
                            slot["data"].append(pt)
            data = [{"deviceSN": sn, "datas": [merged[v] for v in var_list if v in merged]}]
            return _set_cached(cache_key, {"hours": hours, "begin": begin_ms, "end": end_ms, "data": data})
    else:
        end_ms = int(time.time() * 1000)
        begin_ms = end_ms - hours * 3600 * 1000
        cache_key = f"history:{account_id}:{sn}:{hours}:{','.join(var_list)}"

    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    client = foxess(acc)
    try:
        data = client.get_history_data(sn=sn, variables=var_list, begin_ms=begin_ms, end_ms=end_ms)
    except FoxESSError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return _set_cached(cache_key, {"hours": hours, "begin": begin_ms, "end": end_ms, "data": data})


@router.get("/api/accounts/{account_id}/devices/{sn}/faults")
def get_device_faults(account_id: str, sn: str, day: date) -> dict[str, Any]:
    acc = get_account_or_404(account_id, sn)
    today = datetime.now(SOLAR_TIMEZONE).date()
    if day > today:
        raise HTTPException(status_code=422, detail="Choose a plant-local date today or earlier.")
    cache_key = f"fault-history:{account_id}:{sn}:{day}"
    cached = _get_cached(cache_key, ttl=300 if day == today else 3600)
    if cached is not None:
        return cached

    try:
        data = _fault_history_raw(acc, sn, day.isoformat())
    except FoxESSError as exc:
        status = "unavailable" if any(code in str(exc) for code in ("40256", "40257", "403")) else "failed"
        return {"state": status, "events": []}
    except Exception:
        return {"state": "failed", "events": []}
    records = data.get("faults") if isinstance(data, dict) else None
    if not isinstance(records, list):
        return {"state": "unavailable", "events": []}
    events = []
    for item in records:
        if not isinstance(item, dict):
            continue
        raw_ts = item.get("timestamp")
        try:
            ts_num = int(float(raw_ts)) if raw_ts is not None else 0
        except (TypeError, ValueError):
            ts_num = 0
        if ts_num <= 0:
            continue
        events.append({
            "timestamp": ts_num,
            "code": str(item.get("faultCode") or ""),
            "message": str(item.get("faultMessage") or "Inverter fault"),
        })
    state = "available" if events else "empty"
    return _set_cached(cache_key, {"state": state, "events": sorted(events, key=lambda item: item["timestamp"])})
