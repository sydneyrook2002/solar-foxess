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
from history_service import days_series as _days_series, history_range as _history_range
from history_service import fault_history_raw as _fault_history_raw
from history_service import parse_faults
from history_service import report_raw as _report_raw
from windows import resolve_window as _resolve_window

router = APIRouter()


@router.get("/api/history/fill")
def get_history_fill() -> dict[str, Any]:
    """How many past days are still being fetched from FoxESS behind the screens (see history_fill). Costs nothing: no outside call."""
    import history_fill
    return history_fill.progress()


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
    # Any other window (a time of day, or the last N hours) is cut from the same whole days: database first, FoxESS only for what is missing.
    if start_date or end_date:
        begin_dt, end_dt = _resolve_window(start_date, end_date or start_date, days=1)
        begin_ms = int(begin_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        end_ms = int(end_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
    else:
        end_ms = int(time.time() * 1000)
        begin_ms = end_ms - hours * 3600 * 1000
    try:
        data = [{"deviceSN": sn, "datas": _history_range(acc, sn, begin_ms, end_ms, var_list)}]
    except FoxESSError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"hours": hours, "begin": begin_ms, "end": end_ms, "data": data}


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
    events = parse_faults(records)
    state = "available" if events else "empty"
    return _set_cached(cache_key, {"state": state, "events": events})
