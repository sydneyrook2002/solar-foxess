"""FastAPI backend for the FoxESS Multi-Account Solar Dashboard."""

from __future__ import annotations

import base64
import calendar
import hashlib
import hmac
import json
import logging
import math
import os
import re
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Lock, Thread
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from analytics import (
    SOLAR_TIMEZONE,
    CLEAR_CUF,
    build_clear_benchmark,
    clean_from,
    clear_day_cutoff_kwh,
    compute_cleaning_analytics,
    compute_diagnostics,
    diagnostic_variables,
    assess_plant_pr,
    export_timeline_csv,
    parse_array_spec,
    pick_clear_days,
    resolve_site_profile,
    summarize_single_plant_weather,
)
from api_key import FoxESSAuthError, retrieve_or_create_foxess_api_key
from foxess_client import call_stats as foxess_call_stats, drain_pending_calls, foxess_purpose, register_key_label
from foxess_client import FoxESSError
from foxess_gateway import FoxessConnection, add_call_listener, foxess, foxess_for_key, foxess_reason, _REASON as _REASON_VAR
NEIGHBOUR_KM = float(os.environ.get("SOLAR_NEIGHBOUR_KM", "1.0"))
from weather_client import store_contributed_weather, drain_weather_calls, fetch_hourly_solar_weather, fetch_model_daily_ghi, fetch_nasa_daily_ghi, get_last_weather_error, resolve_location_query
from storage import (
    DB_STATS,
    add_foxess_usage,
    add_usage_log,
    get_usage_log,
    get_weather_cache,
    put_weather_cache,
    get_foxess_usage,
    get_history_days,
    OWNER_WORKSPACE,
    StoredAccount,
    _verify_password,
    check_storage,
    create_cleaning_log,
    create_or_link_stored_account,
    create_stored_account,
    delete_cleaning_log,
    delete_or_unlink_stored_account,
    delete_stored_account,
    export_config_snapshot,
    export_vault_snapshot,
    get_history_day,
    put_history_day,
    get_login_record,
    get_settings,
    get_storage_mode,
    import_config_snapshot,
    init_storage,
    list_cleaning_logs,
    list_stored_accounts,
    load_project_env,
    restore_vault_snapshot,
    update_account_primary_sn,
    update_settings,
    contribute_plant_details,
    resolve_community_suggestion,
    set_link_overrides,
    update_stored_account,
    upsert_foxess_workspace_login,
    workspace_account_count,
    workspace_id,
)

load_project_env()

from config import (
    CACHE_TTL_SECONDS,
    DEVICE_METADATA_SECONDS,
    LIVE_CACHE_SECONDS,
    RUNNING_ON_RENDER,
    SESSION_COOKIE_NAME,
    SESSION_MAX_AGE_SECONDS,
)
# Sign-in plumbing lives in auth.py; the old private names stay so the rest of this file reads as before.
from auth import (
    credential_version as _credential_version,
    current_session_user as _current_session_user,
    decrypt_vault as _decrypt_vault,
    encrypt_vault as _encrypt_vault,
    header_safe as _header_safe,
    limit_auth as _limit_auth,
    make_session_token as _make_session_token,
    session_secret as _session_secret,
    set_session_cookie as _set_session_cookie,
    verify_session_token as _verify_session_token,
)
from auth import auth_required as _auth_required

# Plants, cache and warmer live in accounts_store.py and cache.py; the old private names stay so the rest of this file reads as before.
from accounts_store import get_account_or_404, invalidate_accounts_cache, load_accounts
from cache import (
    WARM_WHILE_ACTIVE_SECONDS,
    _cache_lock,
    _swr_registry,
    _workspace_activity,
    cached_foxess_read as _cached_foxess_read,
    clear_all_caches as _clear_all_caches,
    clear_cache as _clear_cache,
    get_cached as _get_cached,
    overview_lock as _overview_lock,
    peek_cached,
    run_in_pool as _run_in_pool,
    set_cached as _set_cached,
    swr as _swr,
    touch_activity as _touch_activity,
    warm_once as _warm_once,
    warmer_loop as _warmer_loop,
)

# Readings and reports (database first, then FoxESS) live in history_service.py.
from history_service import (
    days_series as _days_series,
    fault_history_raw as _fault_history_raw,
    fetch_monthly_daily_kwh as _fetch_monthly_daily_kwh,
    history_day_series as _history_day_series,
    history_range as _history_range,
    report_raw as _report_raw,
)

# The overview (every plant's live state) lives in overview_service.py.
import overview_service
from overview_service import live_ttl as _live_ttl, overview_any_age as _overview_any_age, overview_compute as _overview_compute

# Sunlight and expected-versus-actual output live in weather_service.py.
import weather_service
from weather_service import fleet_weather_fallback as _fleet_weather_fallback

# Side-by-side views live in compare_service.py.
import compare_service

# Clear-day benchmark and sunlight check live in benchmark_service.py.
import benchmark_service
from benchmark_service import day_power_points as _day_power_points

# The cleaning tracker lives in cleaning_service.py.
import cleaning_service

# Side-by-side diagnostics live in diagnostics_service.py.
import diagnostics_service

# Usage records live in usage.py; the old private names stay so the rest of this file reads as before.
import usage
from usage import (
    _usage_pending,
    flush_usage as _flush_usage,
    record_db_work as _record_db_work,
    record_foxess_event as _record_foxess_event,
    route_reason as _route_reason,
    usage_add as _usage_add,
    usage_flush_loop as _usage_flush_loop,
)

# Dates and windows live in windows.py; the old private names stay so the rest of this file reads as before.
from windows import (
    bucket_time_label as _bucket_time_label,
    local_ms as _local_ms,
    parse_dt_param as _parse_dt_param,
    period_end as _period_end,
    resolve_window as _resolve_window,
)

# Sun window and day finality live in sun.py; the old private names stay so the rest of this file reads as before.
from sun import (
    day_window_hours as _day_window_hours,
    is_daytime as _is_daytime,
    solar_day_final as _solar_day_final,
    sun_times as _sun_times,
    update_site_center as _update_site_center,
)

AccountConfig = StoredAccount


app = FastAPI(title="FoxESS Solar Monitor API", version="1.1.0")


@app.middleware("http")
async def require_dashboard_auth(request: Request, call_next):
    path = request.url.path
    # Serve SPA shell, static PWA files, health check, and auth routes openly so the React Login UI handles sign-in
    if path.startswith("/api/auth/"):
        if path not in {"/api/auth/session", "/api/auth/foxess", "/api/auth/logout"}:
            return JSONResponse({"detail": "Sign in with FoxCloud."}, status_code=404, headers={"Cache-Control": "no-store"})
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    if not path.startswith("/api/") or path == "/api/health":
        return await call_next(request)

    if RUNNING_ON_RENDER and path.startswith("/api/config/"):
        return JSONResponse({"detail": "Not found."}, status_code=404, headers={"Cache-Control": "no-store"})

    stats: list[Any] = [0, 0.0, {}]
    DB_STATS.set(stats)
    _reason_token = _REASON_VAR.set(_route_reason(path))
    started = time.perf_counter()

    async def _timed(req: Request) -> Any:
        resp = await call_next(req)
        resp.headers["X-DB-Queries"] = str(int(stats[0]))
        resp.headers["X-DB-Ms"] = str(int(stats[1]))
        top = "; ".join(f"{n}x {q.strip()}" for q, n in sorted(stats[2].items(), key=lambda kv: -kv[1])[:4])
        resp.headers["X-DB-Top"] = _header_safe(top)
        total_ms = (time.perf_counter() - started) * 1000
        resp.headers["X-Total-Ms"] = str(int(total_ms))
        _record_db_work(_route_reason(path), stats, total_ms)
        return resp

    if not await run_in_threadpool(_auth_required):
        _touch_activity(workspace_id.get())
        try:
            return await _timed(request)
        finally:
            _REASON_VAR.reset(_reason_token)

    user = await run_in_threadpool(_current_session_user, request)
    if not user:
        _REASON_VAR.reset(_reason_token)
        return JSONResponse(
            {"detail": "Sign in required."},
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )
    _touch_activity(user["id"])
    scope = workspace_id.set(user["id"])
    try:
        if user["id"] != OWNER_WORKSPACE and path in {"/api/config/vault", "/api/config/restore-vault"}:
            return JSONResponse({"detail": "This backup feature is available to the deployment owner only."}, status_code=403)
        response = await _timed(request)
        response.headers["Cache-Control"] = "no-store"
        return response
    finally:
        workspace_id.reset(scope)
        _REASON_VAR.reset(_reason_token)


_cors_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:8000",
    "http://127.0.0.1:8000",
]
_render_url = os.getenv("RENDER_EXTERNAL_URL", "").strip().rstrip("/")
if _render_url:
    _cors_origins.append(_render_url)
_extra_origins = os.getenv("ALLOWED_ORIGINS", "").strip()
if _extra_origins:
    _cors_origins.extend(o.strip().rstrip("/") for o in _extra_origins.split(",") if o.strip())

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(dict.fromkeys(_cors_origins)),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

@app.get("/api/usage")
def get_foxess_usage_report(days: int = Query(7, ge=1, le=60)) -> dict[str, Any]:
    """FoxESS calls made by this server, per day, split by why they were made and per plant."""
    return usage.build_report(days)


@app.on_event("shutdown")
def _flush_local_first_on_exit() -> None:
    """A deploy stops the server: send whatever is still queued for Neon so nothing is lost."""
    import local_first

    local_first.stop()


@app.get("/api/usage/recent")
def get_recent_foxess_calls(limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    """The newest FoxESS calls and skipped calls of this server process, with who caused each (for debugging)."""
    from foxess_gateway import recent_calls
    return {"calls": recent_calls(limit)}


@app.on_event("startup")
def _start_warmer() -> None:
    # On Render (it sets RENDER) or when asked for with SOLAR_WARMER=1; never inside tests, which start the app with a cleared environment.
    if os.environ.get("SOLAR_WARMER") == "1" or (os.environ.get("RENDER") and os.environ.get("SOLAR_WARMER") != "0"):
        Thread(target=_warmer_loop, daemon=True, name="cache-warmer").start()
        Thread(target=_usage_flush_loop, daemon=True, name="usage-flush").start()


class AccountPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    apiKey: str | None = Field(None, min_length=6)
    foxessUsername: str | None = Field(None, min_length=2, max_length=120)
    foxessPassword: str | None = Field(None, min_length=1, max_length=200)
    createIfMissing: bool = False
    forComparison: bool = False
    baseUrl: str = Field("https://www.foxesscloud.com")
    dcCapacityKwp: float | None = Field(None, gt=0)
    arraySpec: str | None = Field(None, max_length=200)
    siteMeta: dict[str, Any] | None = None


class AccountUpdatePayload(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    apiKey: str | None = Field(None, min_length=6)
    foxessUsername: str | None = Field(None, min_length=2, max_length=120)
    foxessPassword: str | None = Field(None, min_length=1, max_length=200)
    createIfMissing: bool = False
    baseUrl: str | None = None
    dcCapacityKwp: float | None = Field(None, gt=0)
    clearDcCapacity: bool = False
    arraySpec: str | None = Field(None, max_length=200)
    clearArraySpec: bool = False
    siteMeta: dict[str, Any] | None = None
    clearSiteMeta: bool = False


class WeatherContribution(BaseModel):
    latitude: float
    longitude: float
    tiltDeg: float | None = None
    facingDeg: float | None = None
    tilted: bool = False
    hours: list[dict[str, Any]] = Field(default_factory=list, max_length=24 * 70)
    minutely15: list[dict[str, Any]] = Field(default_factory=list, max_length=96 * 70)


@app.post("/api/weather/contribute")
def contribute_weather(payload: WeatherContribution) -> dict[str, Any]:
    """The browser asked Open-Meteo itself (the server's address is refused) and hands the answer over. Accepted only for a
    place one of this workspace's own plants is pinned at, and only plausible values are kept."""
    def pinned(a: Any) -> bool:
        m = a.site_meta or {}
        try:
            return abs(float(m["latitude"]) - payload.latitude) < 0.0006 and abs(float(m["longitude"]) - payload.longitude) < 0.0006
        except (KeyError, TypeError, ValueError):
            return False
    if not any(pinned(a) for a in load_accounts()):
        raise HTTPException(status_code=400, detail="Sunlight data is only accepted for a place one of your plants is pinned at.")
    kept = store_contributed_weather(payload.latitude, payload.longitude, payload.tiltDeg, payload.facingDeg, payload.hours, payload.minutely15, payload.tilted)
    return {"daysKept": kept}


class FoxESSLoginPayload(BaseModel):
    username: str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=1, max_length=200)
    baseUrl: str = Field("https://www.foxesscloud.com")
    createIfMissing: bool = False


class LocationResolvePayload(BaseModel):
    query: str = Field(..., min_length=2, max_length=500)


class AccountTestPayload(BaseModel):
    apiKey: str = Field(..., min_length=6)
    baseUrl: str = Field("https://www.foxesscloud.com")


class SettingsPayload(BaseModel):
    currencySymbol: str | None = Field(None, min_length=1, max_length=4)
    currencyCode: str | None = Field(None, min_length=1, max_length=6)
    tariffPerKwh: float | None = Field(None, ge=0)
    co2KgPerKwh: float | None = Field(None, ge=0)


class ConfigImportPayload(BaseModel):
    settings: dict[str, Any] | None = None
    accounts: list[dict[str, Any]] = Field(default_factory=list)
    replace: bool = False


class VaultRestorePayload(BaseModel):
    vault: str = Field(..., min_length=16)


class FoxessWorkspaceAuthPayload(BaseModel):
    username: str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=1, max_length=200)
    remember: bool = True
    createIfMissing: bool = False


class CleaningLogPayload(BaseModel):
    accountId: str = Field(..., min_length=1, max_length=80)
    cleanedDate: str = Field(..., min_length=10, max_length=10)
    note: str | None = Field(None, max_length=160)
    washTime: str = Field("evening", pattern="^(evening|morning)$")


@app.get("/api/auth/session")
def get_auth_session(request: Request) -> dict[str, Any]:
    required = _auth_required()
    user = _current_session_user(request) if required else None
    return {
        "authRequired": required,
        "authenticated": bool(not required or user),
        "username": user["email"] if user else None if required else "local",
        "storageMode": get_storage_mode(),
        "persistent": get_storage_mode() == "postgres",
    }


@app.post("/api/auth/foxess")
def login_dashboard_with_foxess(payload: FoxessWorkspaceAuthPayload, request: Request) -> JSONResponse:
    """Authenticate with FoxESS once (auto-extracting/creating API key), then fast-verify via DB hash next time."""
    _limit_auth(request, "foxess-auth", 15)
    clean_user = payload.username.strip().lower()
    existing = get_login_record(clean_user)
    if existing and (existing["auth_source"] == "foxess") and _verify_password(payload.password, existing["password_hash"]):
        if workspace_account_count(existing["id"]) > 0:
            resp = JSONResponse({
                "authenticated": True,
                "username": existing["email"],
                "mode": "db",
                "remember": payload.remember,
            })
            _set_session_cookie(resp, request, existing, payload.remember)
            return resp

    key_info = _extract_foxess_key_from_login(
        payload.username.strip(),
        payload.password,
        "https://www.foxesscloud.com",
        payload.createIfMissing,
    )
    try:
        inspection = _inspect_foxess_connection(key_info["apiKey"], "https://www.foxesscloud.com")
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail="FoxESS login succeeded, but inverter details could not be verified. Try again.",
        ) from exc

    plant_info = inspection.get("plant") or {}
    devs = inspection.get("devices") or []
    first_sn = devs[0].get("deviceSN") if devs else None
    cap_raw = plant_info.get("capacityKwp")
    cap_val = float(cap_raw) if isinstance(cap_raw, (int, float)) and cap_raw > 0 else None
    try:
        record = upsert_foxess_workspace_login(
            clean_user,
            payload.password,
            foxess_api_key=key_info["apiKey"],
            plant_name=plant_info.get("stationName") or key_info.get("foxessName"),
            base_url="https://www.foxesscloud.com",
            dc_capacity_kwp=cap_val,
            primary_sn=first_sn,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    _clear_all_caches()

    resp = JSONResponse({
        "authenticated": True,
        "username": record["email"],
        "mode": "foxess",
        "action": key_info["action"],
        "deviceCount": inspection.get("deviceCount", 0),
        "remember": payload.remember,
    })
    _set_session_cookie(resp, request, record, payload.remember)
    return resp


@app.post("/api/auth/logout")
def logout_dashboard() -> JSONResponse:
    resp = JSONResponse({"authenticated": False})
    resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return resp


@app.get("/api/health")
def health() -> dict[str, Any]:
    try:
        if RUNNING_ON_RENDER and (get_storage_mode() != "postgres" or not os.getenv("SESSION_SECRET", "").strip()):
            raise RuntimeError("Render requires DATABASE_URL and SESSION_SECRET.")
        check_storage()
    except Exception as exc:
        logging.getLogger("uvicorn.error").error(
            "Health check failed: %s: %s (storage=%s, render=%s, session_secret_set=%s, database_url_set=%s)",
            type(exc).__name__, exc, get_storage_mode(), RUNNING_ON_RENDER,
            bool(os.getenv("SESSION_SECRET", "").strip()), bool(os.getenv("DATABASE_URL", "").strip()),
        )
        raise HTTPException(status_code=503, detail="Storage or deployment configuration is unavailable.") from None
    return {
        "status": "ok",
        "timestamp": int(time.time() * 1000),
        "storageMode": get_storage_mode(),
        **({} if _auth_required() else {"accountCount": len(list_stored_accounts())}),
    }


def _serialize_account_summary(acc: AccountConfig) -> dict[str, Any]:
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
    }


@app.get("/api/accounts")
def list_accounts() -> dict[str, Any]:
    return {"accounts": [_serialize_account_summary(a) for a in load_accounts()]}


@app.post("/api/location/resolve")
def resolve_location(payload: LocationResolvePayload) -> dict[str, Any]:
    res = resolve_location_query(payload.query)
    if not res:
        raise HTTPException(status_code=422, detail="Could not find coordinates for that link, coordinate pair, or town.")
    return {"ok": True, **res}


def _inspect_foxess_connection(api_key: str, base_url: str) -> dict[str, Any]:
    client = foxess_for_key(api_key, base_url)
    dev_list = _verified_foxess_devices(client)

    plant_info: dict[str, Any] = {}
    try:
        plants = client.get_plant_list()
        p_data = plants.get("data", []) if isinstance(plants, dict) else []
        if p_data:
            sid = p_data[0].get("stationID")
            if sid:
                p_det = client.get_plant_detail(sid)
                plant_info = {
                    "stationName": p_det.get("stationName") or p_data[0].get("name"),
                    "capacityKwp": p_det.get("capacity"),
                    "city": p_det.get("city"),
                    "country": p_det.get("country"),
                }
    except Exception:
        pass

    quota = None
    try:
        quota = client.get_access_count()
    except Exception:
        pass

    return {
        "ok": True,
        "deviceCount": len(dev_list),
        "devices": [
            {"deviceSN": d.get("deviceSN"), "deviceType": d.get("deviceType"), "stationName": d.get("stationName")}
            for d in dev_list
        ],
        "plant": plant_info,
        "apiQuota": quota,
    }


def _extract_foxess_key_from_login(username: str, password: str, base_url: str, create_if_missing: bool) -> dict[str, Any]:
    clean_url = (base_url or "https://www.foxesscloud.com").strip().rstrip("/")
    if clean_url == "https://portal.foxesscloud.us":
        raise HTTPException(
            status_code=422,
            detail="Automatic FoxESS portal login currently supports Global / EU accounts. Switch to Manual API key for United States.",
        )
    try:
        return retrieve_or_create_foxess_api_key(
            username=username,
            password=password,
            create_if_missing=create_if_missing,
            quiet=True,
        )
    except FoxESSAuthError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc


@app.post("/api/accounts/test")
def test_account_connection(payload: AccountTestPayload) -> dict[str, Any]:
    try:
        return _inspect_foxess_connection(payload.apiKey, payload.baseUrl)
    except FoxESSError as exc:
        detail = str(exc) if exc.status_code == 401 else "Could not read from FoxESS. Check the key and region, then try again."
        raise HTTPException(status_code=400, detail=detail) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Could not read from FoxESS. Check the key and region, then try again.") from exc


@app.post("/api/accounts/foxess-login")
def foxess_login_extract_key(payload: FoxESSLoginPayload, request: Request) -> dict[str, Any]:
    _limit_auth(request, "foxess-login", 15)
    key_info = _extract_foxess_key_from_login(
        payload.username,
        payload.password,
        payload.baseUrl,
        payload.createIfMissing,
    )
    try:
        inspection = _inspect_foxess_connection(key_info["apiKey"], payload.baseUrl)
    except Exception as exc:
        raise HTTPException(
            status_code=400,
            detail="Extracted your FoxESS API key, but verifying inverters against FoxESS Open API failed. Try testing again.",
        ) from exc
    return {
        **inspection,
        "apiKey": key_info["apiKey"],
        "action": key_info["action"],
        "maskedKey": key_info["maskedKey"],
        "foxessUsername": key_info["foxessUsername"],
    }


def _verified_foxess_devices(client: FoxessConnection) -> list[dict[str, Any]]:
    key = hashlib.sha256(client.api_key.encode()).hexdigest()
    response = _cached_foxess_read(f"key-check:{client.base_url}:{key}", 120, client.list_devices)
    return response.get("data", []) if isinstance(response, dict) else []


def _require_valid_foxess_key(api_key: str, base_url: str) -> str | None:
    try:
        devices = _verified_foxess_devices(foxess_for_key(api_key, base_url))
    except FoxESSError as exc:
        detail = str(exc) if exc.status_code == 401 else "Could not read from FoxESS. Check the key and region, then try again."
        raise HTTPException(status_code=400, detail=detail) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Could not read from FoxESS. Check the key and region, then try again.") from exc
    if not devices:
        raise HTTPException(status_code=422, detail="FoxESS accepted this key, but returned no inverters.")
    return devices[0].get("deviceSN")


@app.post("/api/accounts")
def add_account(payload: AccountPayload, request: Request) -> dict[str, Any]:
    api_key = (payload.apiKey or "").strip()
    for_comparison = _auth_required() or payload.forComparison
    if not api_key and payload.foxessUsername and payload.foxessPassword:
        _limit_auth(request, "foxess-login", 15)
        api_key = _extract_foxess_key_from_login(
            payload.foxessUsername,
            payload.foxessPassword,
            payload.baseUrl,
            payload.createIfMissing,
        )["apiKey"]
    if len(api_key) < 6:
        raise HTTPException(status_code=422, detail="Provide the plant's Open API key.")
    first_sn = _require_valid_foxess_key(api_key, payload.baseUrl)
    created = create_or_link_stored_account(
        name=payload.name,
        api_key=api_key,
        base_url=payload.baseUrl,
        dc_capacity_kwp=None if for_comparison else payload.dcCapacityKwp,
        array_spec=None if for_comparison else payload.arraySpec,
        site_meta=None if for_comparison else payload.siteMeta,
        primary_sn=first_sn,
        for_comparison=for_comparison,
    )
    _clear_cache()
    return _serialize_account_summary(created)


@app.put("/api/accounts/{account_id}")
def edit_account(account_id: str, payload: AccountUpdatePayload, request: Request) -> dict[str, Any]:
    previous = get_account_or_404(account_id)
    if not previous.can_edit:
        # A viewer may record their own details for the plant (used for their comparisons) but cannot change the owner's record.
        if payload.apiKey or payload.baseUrl or payload.foxessUsername:
            raise HTTPException(status_code=403, detail="Comparison plants are read-only. Only the plant owner can change its key or region.")
        saved = contribute_plant_details(
            account_id,
            site_meta=payload.siteMeta,
            dc_capacity_kwp=payload.dcCapacityKwp,
            clear_site_meta=bool(payload.clearSiteMeta),
            clear_dc=bool(payload.clearDcCapacity),
        )
        _clear_all_caches()
        return {**_serialize_account_summary(get_account_or_404(account_id)), "detailsSaved": saved}
    api_key = (payload.apiKey or "").strip() or None
    base_url = payload.baseUrl or previous.base_url
    if not api_key and payload.foxessUsername and payload.foxessPassword:
        _limit_auth(request, "foxess-login", 15)
        api_key = _extract_foxess_key_from_login(
            payload.foxessUsername,
            payload.foxessPassword,
            base_url,
            payload.createIfMissing,
        )["apiKey"]
    if api_key or payload.baseUrl:
        sn = _require_valid_foxess_key(api_key or previous.api_key, base_url)
        if sn and not previous.primary_sn:
            update_account_primary_sn(account_id, sn)
    updated = update_stored_account(
        account_id,
        name=payload.name,
        api_key=api_key,
        base_url=payload.baseUrl,
        dc_capacity_kwp=payload.dcCapacityKwp,
        clear_dc_capacity=payload.clearDcCapacity,
        array_spec=payload.arraySpec,
        clear_array_spec=payload.clearArraySpec,
        site_meta=payload.siteMeta,
        clear_site_meta=payload.clearSiteMeta,
    )
    if not updated:
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")
    _clear_all_caches()
    return _serialize_account_summary(updated)


class SuggestionPayload(BaseModel):
    action: str = Field(pattern="^(accept|dismiss)$")


@app.post("/api/accounts/{account_id}/suggestion")
def answer_suggestion(account_id: str, payload: SuggestionPayload) -> dict[str, Any]:
    acc = get_account_or_404(account_id)
    if not acc.can_edit:
        raise HTTPException(status_code=403, detail="Only the plant owner can answer suggestions.")
    if not resolve_community_suggestion(account_id, payload.action):
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")
    _clear_all_caches()
    return _serialize_account_summary(get_account_or_404(account_id))


@app.delete("/api/accounts/{account_id}")
def remove_account(account_id: str) -> dict[str, Any]:
    outcome = delete_or_unlink_stored_account(account_id)
    if not outcome:
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")
    if outcome == "deleted":
        _clear_all_caches()
    else:
        _clear_cache()
    return {"deleted": outcome == "deleted", "unlinked": outcome == "unlinked", "id": account_id}


@app.get("/api/settings")
def read_settings() -> dict[str, Any]:
    return get_settings()


@app.put("/api/settings")
def write_settings(payload: SettingsPayload) -> dict[str, Any]:
    updated = update_settings(
        currency_symbol=payload.currencySymbol,
        currency_code=payload.currencyCode,
        tariff_per_kwh=payload.tariffPerKwh,
        co2_kg_per_kwh=payload.co2KgPerKwh,
    )
    _clear_cache()
    return updated


@app.get("/api/config/export")
def export_config() -> JSONResponse:
    return JSONResponse(
        content=export_config_snapshot(),
        headers={"Content-Disposition": "attachment; filename=foxess_solar_backup.json"},
    )


@app.post("/api/config/import")
def import_config(payload: ConfigImportPayload) -> dict[str, Any]:
    res = import_config_snapshot(payload.model_dump(), replace=payload.replace)
    _clear_cache()
    return res


@app.get("/api/config/vault")
def get_config_vault() -> dict[str, str]:
    return {"vault": _encrypt_vault(export_vault_snapshot())}


@app.post("/api/config/restore-vault")
def post_restore_vault(payload: VaultRestorePayload) -> dict[str, Any]:
    decoded = _decrypt_vault(payload.vault)
    if not decoded:
        raise HTTPException(status_code=400, detail="Saved device vault could not be verified.")
    res = restore_vault_snapshot(decoded)
    _clear_cache()
    return res


@app.get("/api/overview")
def get_overview(refresh: bool = Query(False)) -> dict[str, Any]:
    return overview_service.get_overview_data(refresh)


@app.get("/api/variables")
def get_variable_catalog(refresh: bool = Query(False)) -> dict[str, Any]:
    cached = _get_cached("variables", force_refresh=refresh)
    if cached is not None:
        return cached

    accounts = load_accounts()
    if not accounts:
        raise HTTPException(status_code=400, detail="No FoxESS accounts configured in .env.")

    client = foxess(accounts[0])
    try:
        catalog = client.get_variables()
    except FoxESSError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return _set_cached("variables", {"variables": catalog})


@app.get("/api/accounts/{account_id}/devices/{sn}/report")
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


@app.get("/api/accounts/{account_id}/devices/{sn}/history")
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


@app.get("/api/accounts/{account_id}/weather")
def get_account_weather(
    account_id: str,
    hours: int = Query(24, ge=1, le=72),
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    return weather_service.get_account_weather_data(account_id, hours, start_date, end_date, refresh)


@app.get("/api/accounts/{account_id}/devices/{sn}/faults")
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


@app.get("/api/compare/history")
def compare_history(
    hours: int = Query(24, ge=1, le=72),
    variables: str = Query("pv1Power,pv1Volt,pv1Current,generationPower,RVolt,invTemperation"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    return compare_service.compare_history_data(hours, variables, refresh)


@app.get("/api/compare/report")
def compare_report(
    dimension: str = Query("month", pattern="^(day|month|year)$"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    return compare_service.compare_report_data(dimension, refresh)


@app.get("/api/compare/monthly")
def compare_monthly_drift(
    year: int | None = Query(None),
    account_ids: list[str] | None = Query(None),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    """Compare month-by-month energy totals across N selected plants since commissioning."""
    return compare_service.compare_monthly_data(year, account_ids, refresh)


@app.get("/api/accounts/{account_id}/devices/{sn}/clear-benchmark")
def get_clear_benchmark(account_id: str, sn: str, date: str = Query(..., description="YYYY-MM-DD, the day being viewed")) -> dict[str, Any]:
    """The plant's own typical output curve on its clear days, set by capacity utilisation factor."""
    return benchmark_service.clear_benchmark_data(account_id, sn, date)


@app.get("/api/sunlight-check")
def get_sunlight_check(days: int = Query(30, ge=7, le=60), refresh: bool = Query(False)) -> dict[str, Any]:
    """Open-Meteo daily sunlight against NASA POWER (free satellite series) per site, so the sunlight model can be checked."""
    return benchmark_service.sunlight_check_data(days, refresh)


@app.get("/api/cleaning")
def get_cleaning_tracker(
    account_ids: list[str] | None = Query(None),
    reference_id: str | None = Query(None),
    days: int = Query(45, ge=7, le=90),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    return cleaning_service.get_cleaning_data(account_ids, reference_id, days, refresh)


@app.post("/api/cleaning")
def add_cleaning_entry(payload: CleaningLogPayload) -> dict[str, Any]:
    return cleaning_service.add_wash(payload.accountId, payload.cleanedDate, payload.note, payload.washTime)


@app.delete("/api/cleaning/{log_id}")
def remove_cleaning_entry(log_id: str) -> dict[str, Any]:
    return cleaning_service.remove_wash(log_id)


@app.get("/api/diagnostics")
def get_diagnostics(
    start_date: str | None = Query(None, description="YYYY-MM-DD or YYYY-MM-DDTHH:MM"),
    end_date: str | None = Query(None, description="YYYY-MM-DD or YYYY-MM-DDTHH:MM"),
    days: int = Query(2, ge=1, le=7),
    reference: str | None = Query(None),
    volt_threshold: float = Query(245.0, ge=100.0, le=500.0),
    bin_width: float = Query(0.5, ge=0.25, le=1.0),
    refresh: bool = Query(False),
    account_ids: list[str] | None = Query(None),
    reference_id: str | None = Query(None),
) -> dict[str, Any]:
    return diagnostics_service.build_diagnostics_payload(start_date, end_date, days, reference, volt_threshold, bin_width, refresh, account_ids, reference_id)


@app.get("/api/export/telemetry.csv")
def export_telemetry_csv(
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    days: int = Query(2, ge=1, le=7),
    reference: str | None = Query(None),
    volt_threshold: float = Query(245.0, ge=100.0, le=500.0),
    bin_width: float = Query(0.5, ge=0.25, le=1.0),
    account_ids: list[str] | None = Query(None),
    reference_id: str | None = Query(None),
) -> Response:
    diag = diagnostics_service.build_diagnostics_payload(start_date, end_date, days, reference, volt_threshold, bin_width, False, account_ids, reference_id)
    csv_text = export_timeline_csv(diag)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=foxess_aligned_telemetry.csv"},
    )


@app.get("/api/export/diagnostics.json")
def export_diagnostics_json(
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    days: int = Query(2, ge=1, le=7),
    reference: str | None = Query(None),
    volt_threshold: float = Query(245.0, ge=100.0, le=500.0),
    bin_width: float = Query(0.5, ge=0.25, le=1.0),
    account_ids: list[str] | None = Query(None),
    reference_id: str | None = Query(None),
) -> JSONResponse:
    diag = diagnostics_service.build_diagnostics_payload(start_date, end_date, days, reference, volt_threshold, bin_width, False, account_ids, reference_id)
    return JSONResponse(
        content=diag,
        headers={"Content-Disposition": "attachment; filename=foxess_diagnostics.json"},
    )


FRONTEND_DIST_DIR = Path(__file__).resolve().parent / "frontend" / "dist"
if FRONTEND_DIST_DIR.is_dir():
    assets_dir = FRONTEND_DIST_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def serve_spa(full_path: str) -> FileResponse:
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (FRONTEND_DIST_DIR / full_path).resolve()
        if (
            full_path
            and candidate.is_file()
            and FRONTEND_DIST_DIR.resolve() in candidate.parents
        ):
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST_DIR / "index.html", headers={"Cache-Control": "no-store"})
