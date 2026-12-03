"""FastAPI backend for the FoxESS Multi-Account Solar Dashboard."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Lock
from typing import Any

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from analytics import (
    SOLAR_TIMEZONE,
    compute_diagnostics,
    diagnostic_variables,
    export_timeline_csv,
    parse_array_spec,
    resolve_site_profile,
    summarize_single_plant_weather,
)
from foxess_client import FoxESSClient, FoxESSError
from weather_client import fetch_hourly_solar_weather, get_last_weather_error, resolve_location_query
from storage import (
    StoredAccount,
    create_stored_account,
    delete_stored_account,
    export_config_snapshot,
    export_vault_snapshot,
    get_auth_user_count,
    get_settings,
    get_storage_mode,
    import_config_snapshot,
    init_storage,
    list_stored_accounts,
    restore_vault_snapshot,
    update_settings,
    update_stored_account,
    upsert_user_credentials,
    verify_user_credentials,
)

load_dotenv()

CACHE_TTL_SECONDS = 120
LIVE_CACHE_SECONDS = 270
DEVICE_METADATA_SECONDS = 3600
RUNNING_ON_RENDER = os.getenv("RENDER", "").lower() == "true"
SESSION_COOKIE_NAME = "solar_session"
SESSION_MAX_AGE_SECONDS = 30 * 24 * 3600

AccountConfig = StoredAccount


def load_accounts() -> list[AccountConfig]:
    """Load configured FoxESS accounts from persistent storage (seeded from .env on first run)."""
    return list_stored_accounts()


def get_account_or_404(account_id: str) -> AccountConfig:
    for acc in load_accounts():
        if acc.id == account_id:
            return acc
    raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")


app = FastAPI(title="FoxESS Solar Monitor API", version="1.1.0")


def _session_secret() -> bytes:
    seed = (
        os.getenv("SESSION_SECRET", "").strip()
        or os.getenv("SOLAR_WEB_PASSWORD", "").strip()
        or os.getenv("DATABASE_URL", "").strip()
        or "foxess-solar-monitor-session-key"
    )
    return hashlib.sha256(seed.encode("utf-8")).digest()


def _make_session_token(username: str, ttl_seconds: int = SESSION_MAX_AGE_SECONDS) -> str:
    payload = json.dumps({"u": username, "exp": int(time.time()) + ttl_seconds}, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    sig = hmac.new(_session_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _verify_session_token(token: str | None) -> str | None:
    if not token or "." not in token:
        return None
    try:
        b64, sig = token.split(".", 1)
        expected = hmac.new(_session_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        padded = b64 + "=" * (-len(b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        user = str(data.get("u") or "").strip()
        return user or None
    except Exception:
        return None


def _auth_required() -> bool:
    return RUNNING_ON_RENDER or bool(os.getenv("SOLAR_WEB_PASSWORD", "").strip()) or get_auth_user_count() > 0


def _current_session_user(request: Request) -> str | None:
    cookie_user = _verify_session_token(request.cookies.get(SESSION_COOKIE_NAME))
    if cookie_user:
        return cookie_user
    # Optional Basic Auth fallback for curl/API scripts (without triggering browser popup)
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "basic":
        try:
            decoded = base64.b64decode(token, validate=True).decode("utf-8")
            if ":" in decoded:
                u, p = decoded.split(":", 1)
                return verify_user_credentials(u, p)
        except Exception:
            pass
    return None


@app.middleware("http")
async def require_dashboard_auth(request: Request, call_next):
    path = request.url.path
    # Serve SPA shell, static PWA files, health check, and auth routes openly so the React Login UI handles sign-in
    if not path.startswith("/api/") or path == "/api/health" or path.startswith("/api/auth/"):
        return await call_next(request)

    if not _auth_required():
        return await call_next(request)

    user = _current_session_user(request)
    if not user:
        return JSONResponse(
            {"detail": "Sign in required."},
            status_code=401,
            headers={"Cache-Control": "no-store"},
        )
    request.state.user = user
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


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

_cache: OrderedDict[str, tuple[float, Any]] = OrderedDict()
_cache_lock = Lock()
_overview_lock = Lock()


def _get_cached(key: str, force_refresh: bool = False, ttl: int = CACHE_TTL_SECONDS) -> Any | None:
    if force_refresh:
        return None
    with _cache_lock:
        entry = _cache.get(key)
        if entry is None or time.monotonic() - entry[0] >= ttl:
            return None
        _cache.move_to_end(key)
        return entry[1]


def _set_cached(key: str, data: Any) -> Any:
    with _cache_lock:
        _cache[key] = (time.monotonic(), data)
        _cache.move_to_end(key)
        while len(_cache) > 128:
            _cache.popitem(last=False)
    return data


def _clear_cache() -> None:
    with _overview_lock, _cache_lock:
        _cache.clear()


def _cached_foxess_read(key: str, ttl: int, fetch):
    cached = _get_cached(key, ttl=ttl)
    return cached if cached is not None else _set_cached(key, fetch())


def _extract_metric_map(real_datas: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    metrics: dict[str, dict[str, Any]] = {}
    for item in real_datas:
        var = item.get("variable")
        if var:
            metrics[var] = {
                "name": item.get("name", var),
                "value": item.get("value"),
                "unit": item.get("unit", ""),
            }
    return metrics


def _fetch_account_snapshot(acc: AccountConfig, force_refresh: bool = False) -> dict[str, Any]:
    account_data: dict[str, Any] = {
        "id": acc.id,
        "name": acc.name,
        "baseUrl": acc.base_url,
        "dcCapacityKwp": acc.dc_capacity_kwp,
        "arraySpec": acc.array_spec,
        "siteMeta": acc.site_meta,
        "keyPreview": acc.key_preview,
        "status": "ok",
        "error": None,
        "plant": None,
        "modules": [],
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

    try:
        client = FoxESSClient(api_key=acc.api_key, base_url=acc.base_url)
        devices_resp = _cached_foxess_read(f"devices:{acc.id}", 900, client.list_devices)
        raw_devices = devices_resp.get("data", []) if isinstance(devices_resp, dict) else []
    except Exception as exc:
        account_data["status"] = "error"
        account_data["error"] = str(exc)
        return account_data

    # Enrich with plant metadata (exact DC kWp capacity, city, timezone, install date), logger modules, and API quota
    plant_details_by_id: dict[str, dict[str, Any]] = {}
    try:
        plant_list_resp = _cached_foxess_read(f"plants:{acc.id}", DEVICE_METADATA_SECONDS, client.get_plant_list)
        plant_items = plant_list_resp.get("data", []) if isinstance(plant_list_resp, dict) else []
        for p_item in plant_items[:3]:
            sid = p_item.get("stationID")
            if not sid:
                continue
            try:
                p_det = _cached_foxess_read(f"plant:{acc.id}:{sid}", DEVICE_METADATA_SECONDS, lambda: client.get_plant_detail(sid))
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
        mod_resp = _cached_foxess_read(f"modules:{acc.id}", DEVICE_METADATA_SECONDS, client.get_module_list)
        if isinstance(mod_resp, dict):
            account_data["modules"] = mod_resp.get("data", [])
    except Exception:
        pass

    try:
        quota_key = f"quota:{acc.id}"
        quota_resp = client.get_access_count() if force_refresh else _cached_foxess_read(quota_key, 120, client.get_access_count)
        if force_refresh and quota_resp is not None:
            _set_cached(quota_key, quota_resp)
        if isinstance(quota_resp, dict):
            account_data["apiQuota"] = quota_resp
    except Exception:
        pass

    soc_values: list[float] = []

    for dev in raw_devices:
        sn = dev.get("deviceSN", "")
        dev_status = dev.get("status")
        account_data["totals"]["deviceCount"] += 1
        if dev_status == 1:
            account_data["totals"]["onlineCount"] += 1

        real_entry: dict[str, Any] = {}
        real_datas: list[dict[str, Any]] = []
        real_error: str | None = None
        if sn:
            try:
                real_res = client.get_real_time_data(sn=sn, variables=None)
                if isinstance(real_res, list) and real_res:
                    real_entry = real_res[0]
                    real_datas = real_entry.get("datas", [])
            except Exception as exc:
                real_error = str(exc)

        generation_data: dict[str, Any] = {}
        if sn:
            try:
                gen_res = client.get_generation(sn=sn)
                if isinstance(gen_res, dict):
                    generation_data = {
                        k: (round(float(v), 2) if k in ("today", "month", "cumulative") and isinstance(v, (int, float)) else v)
                        for k, v in gen_res.items()
                    }
            except Exception:
                generation_data = {}

        detail_data: dict[str, Any] = {}
        if sn:
            try:
                det_res = _cached_foxess_read(f"device:{acc.id}:{sn}", DEVICE_METADATA_SECONDS, lambda: client.get_device_detail(sn=sn))
                if isinstance(det_res, dict):
                    detail_data = det_res
            except Exception:
                detail_data = {}

        metric_map = _extract_metric_map(real_datas)

        def _num(var_names: list[str]) -> float:
            for vn in var_names:
                val = metric_map.get(vn, {}).get("value")
                if isinstance(val, (int, float)):
                    return float(val)
            return 0.0

        def _opt_num(var_name: str) -> float | None:
            val = metric_map.get(var_name, {}).get("value")
            return float(val) if isinstance(val, (int, float)) else None

        cap = detail_data.get("capacity")
        if isinstance(cap, (int, float)):
            account_data["totals"]["inverterCapacityKw"] += float(cap)

        account_data["totals"]["pvPower"] += _num(["pvPower"])
        account_data["totals"]["generationPower"] += _num(["generationPower"])
        account_data["totals"]["loadsPower"] += _num(["loadsPower"])
        account_data["totals"]["feedinPower"] += _num(["feedinPower"])
        account_data["totals"]["gridConsumptionPower"] += _num(["gridConsumptionPower"])

        fault_raw = metric_map.get("currentFaultCount", {}).get("value")
        try:
            account_data["totals"]["faultCount"] += int(fault_raw or 0)
        except (TypeError, ValueError):
            pass

        if account_data["totals"]["pv1Volt"] is None:
            account_data["totals"]["pv1Volt"] = _opt_num("pv1Volt")
            account_data["totals"]["pv1Current"] = _opt_num("pv1Current")
            account_data["totals"]["pv1Power"] = _opt_num("pv1Power")
            account_data["totals"]["rVolt"] = _opt_num("RVolt")
            account_data["totals"]["rCurrent"] = _opt_num("RCurrent")
            account_data["totals"]["rFreq"] = _opt_num("RFreq")
            account_data["totals"]["invTemp"] = _opt_num("invTemperation")
            account_data["totals"]["boostTemp"] = _opt_num("boostTemperation")
            account_data["totals"]["ambientTemp"] = _opt_num("ambientTemperation")

        soc_val = metric_map.get("SoC", {}).get("value")
        if isinstance(soc_val, (int, float)):
            soc_values.append(float(soc_val))

        for source_key, total_key in (("today", "todayGeneration"), ("month", "monthGeneration"), ("cumulative", "cumulativeGeneration")):
            value = generation_data.get(source_key)
            if isinstance(value, (int, float)) and value >= 0:
                totals = account_data["totals"]
                totals[total_key] = (totals[total_key] or 0.0) + float(value)

        scheduler_data: dict[str, Any] | None = None
        if sn and isinstance(detail_data.get("function"), dict) and detail_data["function"].get("scheduler"):
            try:
                sched_res = _cached_foxess_read(f"scheduler:{acc.id}:{sn}", 900, lambda: client.get_scheduler(sn=sn))
                if isinstance(sched_res, dict):
                    scheduler_data = sched_res
            except Exception:
                scheduler_data = None

        account_data["devices"].append(
            {
                "deviceSN": sn,
                "deviceType": dev.get("deviceType"),
                "stationName": dev.get("stationName"),
                "stationID": dev.get("stationID") or detail_data.get("stationID"),
                "moduleSN": dev.get("moduleSN"),
                "status": dev_status,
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
        )

    if soc_values:
        account_data["totals"]["avgSoc"] = round(sum(soc_values) / len(soc_values), 1)

    plant_dc_kwp = None
    if isinstance(account_data.get("plant"), dict):
        cap_val = account_data["plant"].get("capacityKwp")
        if isinstance(cap_val, (int, float)) and cap_val > 0:
            plant_dc_kwp = float(cap_val)

    site_prof = resolve_site_profile(acc.site_meta, acc.array_spec)
    effective_dc_kwp = acc.dc_capacity_kwp or plant_dc_kwp or site_prof.get("specCapacityKwp")
    if site_prof.get("specCapacityKwp") and acc.dc_capacity_kwp is None:
        effective_dc_kwp = site_prof["specCapacityKwp"]
    if effective_dc_kwp:
        account_data["dcCapacityKwp"] = effective_dc_kwp
        account_data["totals"]["dcCapacityKwp"] = effective_dc_kwp

    totals = account_data["totals"]
    if effective_dc_kwp and effective_dc_kwp > 0:
        for yield_key, generation_key in (("specificYieldToday", "todayGeneration"), ("specificYieldMonth", "monthGeneration")):
            if totals[generation_key] is not None:
                totals[yield_key] = round(totals[generation_key] / effective_dc_kwp, 2)

    devices = account_data["devices"]
    if len(devices) == 1 and devices[0]["hasBattery"] is False and devices[0]["detail"].get("batteryList") == []:
        metrics = devices[0]["metricMap"]
        pv_p = metrics.get("pvPower", {}).get("value")
        gen_p = metrics.get("generationPower", {}).get("value")
        if isinstance(pv_p, (int, float)) and pv_p >= 0.2 and isinstance(gen_p, (int, float)) and 0 <= gen_p <= pv_p:
            totals["efficiencyPct"] = round(gen_p / pv_p * 100, 1)

    for key in (
        "dcCapacityKwp",
        "inverterCapacityKw",
        "pvPower",
        "generationPower",
        "loadsPower",
        "feedinPower",
        "gridConsumptionPower",
        "todayGeneration",
        "monthGeneration",
        "cumulativeGeneration",
    ):
        if account_data["totals"][key] is not None:
            account_data["totals"][key] = round(account_data["totals"][key], 3)

    return account_data


class AccountPayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=80)
    apiKey: str = Field(..., min_length=6)
    baseUrl: str = Field("https://www.foxesscloud.com")
    dcCapacityKwp: float | None = Field(None, gt=0)
    arraySpec: str | None = Field(None, max_length=200)
    siteMeta: dict[str, Any] | None = None


class AccountUpdatePayload(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=80)
    apiKey: str | None = Field(None, min_length=6)
    baseUrl: str | None = None
    dcCapacityKwp: float | None = Field(None, gt=0)
    clearDcCapacity: bool = False
    arraySpec: str | None = Field(None, max_length=200)
    clearArraySpec: bool = False
    siteMeta: dict[str, Any] | None = None
    clearSiteMeta: bool = False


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


def _vault_keys() -> tuple[bytes, bytes]:
    base = _session_secret()
    enc_key = hashlib.sha256(base + b":vault-enc").digest()
    mac_key = hashlib.sha256(base + b":vault-mac").digest()
    return enc_key, mac_key


def _xor_keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks = []
    counter = 0
    total = 0
    while total < length:
        blocks.append(hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest())
        counter += 1
        total += 32
    return b"".join(blocks)[:length]


def _encrypt_vault(data: dict[str, Any]) -> str:
    enc_key, mac_key = _vault_keys()
    nonce = os.urandom(16)
    plaintext = json.dumps(data, separators=(",", ":")).encode("utf-8")
    stream = _xor_keystream(enc_key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    blob = nonce + ciphertext
    mac = hmac.new(mac_key, blob, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(blob + mac).decode("ascii")


def _decrypt_vault(token: str) -> dict[str, Any] | None:
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
        if len(raw) < 16 + 32 + 2:
            return None
        enc_key, mac_key = _vault_keys()
        blob, mac = raw[:-32], raw[-32:]
        expected = hmac.new(mac_key, blob, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected):
            return None
        nonce, ciphertext = blob[:16], blob[16:]
        stream = _xor_keystream(enc_key, nonce, len(ciphertext))
        plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream))
        parsed = json.loads(plaintext.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


class LoginPayload(BaseModel):
    username: str = Field(..., min_length=1, max_length=120)
    password: str = Field(..., min_length=1, max_length=200)
    remember: bool = True


class SetupAuthPayload(BaseModel):
    username: str = Field(..., min_length=2, max_length=120)
    password: str = Field(..., min_length=4, max_length=200)
    remember: bool = True


class UpdateCredentialsPayload(BaseModel):
    currentPassword: str | None = Field(None, max_length=200)
    newUsername: str = Field(..., min_length=2, max_length=120)
    newPassword: str = Field(..., min_length=4, max_length=200)


def _set_session_cookie(response: JSONResponse, request: Request, username: str, remember: bool) -> None:
    is_https = RUNNING_ON_RENDER or request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=_make_session_token(username),
        max_age=SESSION_MAX_AGE_SECONDS if remember else None,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )


@app.get("/api/auth/session")
def get_auth_session(request: Request) -> dict[str, Any]:
    required = _auth_required()
    user_count = get_auth_user_count()
    env_pw = bool(os.getenv("SOLAR_WEB_PASSWORD", "").strip())
    needs_setup = required and user_count == 0 and not env_pw
    user = _current_session_user(request) if required else "local"
    return {
        "authRequired": required,
        "authenticated": bool(not required or user),
        "needsSetup": needs_setup,
        "username": user,
        "storageMode": get_storage_mode(),
        "persistent": get_storage_mode() == "postgres",
    }


@app.post("/api/auth/login")
def login_dashboard(payload: LoginPayload, request: Request) -> JSONResponse:
    user = verify_user_credentials(payload.username, payload.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid username or password.")
    resp = JSONResponse({"authenticated": True, "username": user, "remember": payload.remember})
    _set_session_cookie(resp, request, user, payload.remember)
    return resp


@app.post("/api/auth/setup")
def setup_dashboard_user(payload: SetupAuthPayload, request: Request) -> JSONResponse:
    if get_auth_user_count() > 0 or bool(os.getenv("SOLAR_WEB_PASSWORD", "").strip()):
        raise HTTPException(status_code=409, detail="Dashboard sign-in is already configured. Sign in instead.")
    try:
        user = upsert_user_credentials(payload.username, payload.password)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    resp = JSONResponse({"authenticated": True, "username": user})
    _set_session_cookie(resp, request, user, payload.remember)
    return resp


@app.post("/api/auth/logout")
def logout_dashboard() -> JSONResponse:
    resp = JSONResponse({"authenticated": False})
    resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return resp


@app.put("/api/auth/credentials")
def update_dashboard_credentials(payload: UpdateCredentialsPayload, request: Request) -> JSONResponse:
    required = _auth_required()
    current_user = _current_session_user(request) if required else "local"
    if required and not current_user:
        raise HTTPException(status_code=401, detail="Sign in required.")
    if required and (get_auth_user_count() > 0 or os.getenv("SOLAR_WEB_PASSWORD", "").strip()):
        if not payload.currentPassword or not verify_user_credentials(current_user or "", payload.currentPassword):
            raise HTTPException(status_code=403, detail="Current password is incorrect.")
    try:
        updated_user = upsert_user_credentials(payload.newUsername, payload.newPassword)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    resp = JSONResponse({"authenticated": True, "username": updated_user})
    _set_session_cookie(resp, request, updated_user, True)
    return resp


@app.get("/api/health")
def health() -> dict[str, Any]:
    init_storage()
    return {
        "status": "ok",
        "timestamp": int(time.time() * 1000),
        "storageMode": get_storage_mode(),
        "accountCount": len(list_stored_accounts()),
    }


def _serialize_account_summary(acc: AccountConfig) -> dict[str, Any]:
    return {
        "id": acc.id,
        "name": acc.name,
        "baseUrl": acc.base_url,
        "dcCapacityKwp": acc.dc_capacity_kwp,
        "arraySpec": acc.array_spec,
        "siteMeta": acc.site_meta,
        "keyPreview": acc.key_preview,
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


@app.post("/api/accounts/test")
def test_account_connection(payload: AccountTestPayload) -> dict[str, Any]:
    try:
        client = FoxESSClient(api_key=payload.apiKey, base_url=payload.baseUrl)
        devs = client.list_devices()
        dev_list = devs.get("data", []) if isinstance(devs, dict) else []
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"FoxESS connection failed: {exc}") from exc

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


@app.post("/api/accounts")
def add_account(payload: AccountPayload) -> dict[str, Any]:
    created = create_stored_account(
        name=payload.name,
        api_key=payload.apiKey,
        base_url=payload.baseUrl,
        dc_capacity_kwp=payload.dcCapacityKwp,
        array_spec=payload.arraySpec,
        site_meta=payload.siteMeta,
    )
    _clear_cache()
    return _serialize_account_summary(created)


@app.put("/api/accounts/{account_id}")
def edit_account(account_id: str, payload: AccountUpdatePayload) -> dict[str, Any]:
    updated = update_stored_account(
        account_id,
        name=payload.name,
        api_key=payload.apiKey,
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
    _clear_cache()
    return _serialize_account_summary(updated)


@app.delete("/api/accounts/{account_id}")
def remove_account(account_id: str) -> dict[str, Any]:
    if not delete_stored_account(account_id):
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")
    _clear_cache()
    return {"deleted": True, "id": account_id}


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
    with _overview_lock:
        cached = _get_cached("overview", ttl=30 if refresh else LIVE_CACHE_SECONDS)
        if cached is not None:
            return {**cached, "cached": True}

        accounts = load_accounts()
        with ThreadPoolExecutor(max_workers=4) as executor:
            snapshots = list(executor.map(lambda a: _fetch_account_snapshot(a, force_refresh=refresh), accounts))
        result = {
            "fetchedAt": datetime.now(SOLAR_TIMEZONE).isoformat(timespec="seconds"),
            "cacheTtlSeconds": LIVE_CACHE_SECONDS,
            "settings": {
                **get_settings(),
                "temporaryStorage": RUNNING_ON_RENDER and get_storage_mode() == "sqlite",
                "persistent": get_storage_mode() == "postgres",
            },
            "accounts": snapshots,
            "cached": False,
        }
        return _set_cached("overview", result)


@app.get("/api/variables")
def get_variable_catalog(refresh: bool = Query(False)) -> dict[str, Any]:
    cached = _get_cached("variables", force_refresh=refresh)
    if cached is not None:
        return cached

    accounts = load_accounts()
    if not accounts:
        raise HTTPException(status_code=400, detail="No FoxESS accounts configured in .env.")

    client = FoxESSClient(api_key=accounts[0].api_key, base_url=accounts[0].base_url)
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
    acc = get_account_or_404(account_id)
    now = datetime.now(SOLAR_TIMEZONE)
    y = year or now.year
    m = month or now.month
    d = day or now.day

    cache_key = f"report:{account_id}:{sn}:{dimension}:{y}:{m}:{d}"
    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    client = FoxESSClient(api_key=acc.api_key, base_url=acc.base_url)
    try:
        data = client.get_report(
            sn=sn,
            dimension=dimension,
            year=y,
            month=m if dimension in ("day", "month") else None,
            day=d if dimension == "day" else None,
        )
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
    acc = get_account_or_404(account_id)
    var_list = [v.strip() for v in variables.split(",") if v.strip()]
    if start_date or end_date:
        begin_dt, end_dt = _resolve_window(start_date, end_date or start_date, days=1)
        begin_ms = int(begin_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        end_ms = int(end_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        cache_key = f"history:{account_id}:{sn}:range:{begin_ms}:{end_ms // 60_000}:{','.join(var_list)}"
    else:
        end_ms = int(time.time() * 1000)
        begin_ms = end_ms - hours * 3600 * 1000
        cache_key = f"history:{account_id}:{sn}:{hours}:{','.join(var_list)}"

    cached = _get_cached(cache_key)
    if cached is not None:
        return cached

    client = FoxESSClient(api_key=acc.api_key, base_url=acc.base_url)
    try:
        data = client.get_history_data(sn=sn, variables=var_list, begin_ms=begin_ms, end_ms=end_ms)
    except FoxESSError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return _set_cached(cache_key, {"hours": hours, "begin": begin_ms, "end": end_ms, "data": data})


def _fleet_weather_fallback(acc_list: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, float | None, float | None, str | None]:
    """Find best fleet location fallback from any pinned plant coordinates or FoxESS plant address."""
    for a in acc_list:
        prof = resolve_site_profile(a.get("siteMeta"), a.get("arraySpec"))
        if prof.get("latitude") is not None and prof.get("longitude") is not None:
            return a.get("plant"), prof["latitude"], prof["longitude"], prof.get("locationLabel")
    wx_plant = next(
        (a.get("plant") for a in acc_list if isinstance(a.get("plant"), dict) and (a["plant"].get("city") or a["plant"].get("address"))),
        None,
    )
    return wx_plant, None, None, None


@app.get("/api/accounts/{account_id}/weather")
def get_account_weather(
    account_id: str,
    hours: int = Query(24, ge=1, le=72),
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    acc = get_account_or_404(account_id)
    overview = get_overview(refresh=False)
    acc_list = overview.get("accounts", [])
    acc_snap = next((a for a in acc_list if a["id"] == account_id), None)
    if not acc_snap:
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")

    if start_date:
        begin_dt, end_dt = _resolve_window(start_date, end_date or start_date, days=1)
        begin_ms = int(begin_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        end_ms = int(end_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
    else:
        now_dt = datetime.now(SOLAR_TIMEZONE).replace(tzinfo=None)
        end_dt = now_dt
        begin_dt = now_dt - timedelta(hours=hours)
        end_ms = int(end_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
        begin_ms = end_ms - hours * 3600 * 1000

    cache_key = repr(("account-weather", account_id, begin_dt.date(), end_dt.date(), begin_ms // 60_000, end_ms // 60_000))
    cached = _get_cached(cache_key, force_refresh=refresh)
    if cached is not None:
        return cached

    profile = resolve_site_profile(acc.site_meta, acc.array_spec)
    fb_plant, fb_lat, fb_lon, fb_label = _fleet_weather_fallback(acc_list)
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
        var_list = ["generationPower", "pvPower", "pv1Power"]
        h_key = f"weather-hist:{account_id}:{sn}:{begin_ms // 60_000}:{end_ms // 60_000}"
        history_series = _get_cached(h_key, force_refresh=refresh) or []
        if not history_series:
            try:
                client = FoxESSClient(api_key=acc.api_key, base_url=acc.base_url)
                res = client.get_history_data(sn=sn, variables=var_list, begin_ms=begin_ms, end_ms=end_ms)
                history_series = res[0].get("datas", []) if isinstance(res, list) and res else []
                _set_cached(h_key, history_series)
            except Exception:
                history_series = []

    dc_kwp = acc_snap.get("dcCapacityKwp") or acc_snap.get("totals", {}).get("dcCapacityKwp")
    summary = summarize_single_plant_weather(
        history_series,
        weather_data,
        dc_kwp,
        site_meta=acc.site_meta,
        array_spec=acc.array_spec,
        begin_ms=begin_ms,
        end_ms=end_ms,
        today_generation_kwh=today_gen if begin_dt.date() == end_dt.date() == datetime.now(SOLAR_TIMEZONE).date() else None,
    )
    if summary and summary.get("available"):
        return _set_cached(cache_key, summary)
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


@app.get("/api/accounts/{account_id}/devices/{sn}/faults")
def get_device_faults(account_id: str, sn: str, day: date) -> dict[str, Any]:
    acc = get_account_or_404(account_id)
    today = datetime.now(SOLAR_TIMEZONE).date()
    if day > today:
        raise HTTPException(status_code=422, detail="Choose a plant-local date today or earlier.")
    cache_key = f"fault-history:{account_id}:{sn}:{day}"
    cached = _get_cached(cache_key, ttl=300 if day == today else 3600)
    if cached is not None:
        return cached

    client = FoxESSClient(api_key=acc.api_key, base_url=acc.base_url)
    try:
        data = client.get_fault_history(sn, day.isoformat())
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


def _bucket_time_label(time_str: str) -> str:
    """Round HH:MM to 5-minute buckets so multi-account points align cleanly."""
    if len(time_str) >= 16:
        date_part = time_str[5:10]
        hh = time_str[11:13]
        mm = int(time_str[14:16])
        bucket_mm = (mm // 5) * 5
        return f"{date_part} {hh}:{bucket_mm:02d}"
    return time_str


@app.get("/api/compare/history")
def compare_history(
    hours: int = Query(24, ge=1, le=72),
    variables: str = Query("pv1Power,pv1Volt,pv1Current,generationPower,RVolt,invTemperation"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    var_list = [v.strip() for v in variables.split(",") if v.strip()]
    cache_key = f"compare:history:{hours}:{','.join(var_list)}"
    cached = _get_cached(cache_key, force_refresh=refresh)
    if cached is not None:
        return cached

    overview = get_overview(refresh=False)
    end_ms = int(time.time() * 1000)
    begin_ms = end_ms - hours * 3600 * 1000

    series_by_var: dict[str, dict[str, dict[str, Any]]] = {v: {} for v in var_list}
    account_meta: list[dict[str, Any]] = []

    for acc_snap in overview.get("accounts", []):
        acc_id = acc_snap["id"]
        acc_name = acc_snap["name"]
        devices = acc_snap.get("devices", [])
        if not devices:
            continue
        sn = devices[0].get("deviceSN")
        if not sn:
            continue
        account_meta.append({"id": acc_id, "name": acc_name, "sn": sn})

        acc_cfg = get_account_or_404(acc_id)
        client = FoxESSClient(api_key=acc_cfg.api_key, base_url=acc_cfg.base_url)
        try:
            res = client.get_history_data(sn=sn, variables=var_list, begin_ms=begin_ms, end_ms=end_ms)
        except Exception:
            continue

        if not isinstance(res, list) or not res:
            continue
        for item in res[0].get("datas", []):
            var_name = item.get("variable")
            if var_name not in series_by_var:
                continue
            for pt in item.get("data", []):
                bucket = _bucket_time_label(pt.get("time", ""))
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

    return _set_cached(
        cache_key,
        {"hours": hours, "accounts": account_meta, "series": formatted_series},
    )


@app.get("/api/compare/report")
def compare_report(
    dimension: str = Query("month", pattern="^(day|month|year)$"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    now = datetime.now()
    cache_key = f"compare:report:{dimension}:{now.year}:{now.month}:{now.day}"
    cached = _get_cached(cache_key, force_refresh=refresh)
    if cached is not None:
        return cached

    overview = get_overview(refresh=False)
    by_slot: dict[int, dict[str, Any]] = {}
    account_names: list[str] = []

    for acc_snap in overview.get("accounts", []):
        acc_id = acc_snap["id"]
        acc_name = acc_snap["name"]
        devices = acc_snap.get("devices", [])
        if not devices:
            continue
        sn = devices[0].get("deviceSN")
        if not sn:
            continue
        account_names.append(acc_name)

        acc_cfg = get_account_or_404(acc_id)
        client = FoxESSClient(api_key=acc_cfg.api_key, base_url=acc_cfg.base_url)
        try:
            res = client.get_report(
                sn=sn,
                dimension=dimension,
                year=now.year,
                month=now.month if dimension in ("day", "month") else None,
                day=now.day if dimension == "day" else None,
                variables=["generation"],
            )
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
    return _set_cached(cache_key, {"dimension": dimension, "accounts": account_names, "rows": rows})


@app.get("/api/compare/monthly")
def compare_monthly_drift(
    year: int | None = Query(None),
    account_ids: list[str] | None = Query(None),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    """Compare month-by-month energy totals across N selected plants since commissioning."""
    now = datetime.now(SOLAR_TIMEZONE)
    y = year or now.year
    ids_key = ",".join(account_ids) if account_ids else "all"
    cache_key = f"compare:monthly:{y}:{ids_key}"
    cached = _get_cached(cache_key, force_refresh=refresh, ttl=900)
    if cached is not None:
        return cached

    overview = get_overview(refresh=False)
    acc_list = overview.get("accounts", [])
    if account_ids:
        wanted = set(account_ids)
        acc_list = [a for a in acc_list if a["id"] in wanted]

    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    plants_out: list[dict[str, Any]] = []
    active_month_indices: set[int] = set()

    for acc_snap in acc_list:
        acc_id = acc_snap["id"]
        devices = acc_snap.get("devices", [])
        if not devices:
            continue
        sn = devices[0].get("deviceSN")
        if not sn:
            continue
        acc_cfg = get_account_or_404(acc_id)
        client = FoxESSClient(api_key=acc_cfg.api_key, base_url=acc_cfg.base_url)
        values: list[float] = [0.0] * 12
        try:
            res = client.get_report(sn=sn, dimension="year", year=y, variables=["generation"])
            if isinstance(res, list) and res:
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
        })

    if not active_month_indices:
        active_indices = [max(0, now.month - 1)]
    else:
        first_active = min(active_month_indices)
        last_active = max(max(active_month_indices), now.month - 1 if y == now.year else max(active_month_indices))
        active_indices = list(range(first_active, last_active + 1))

    return _set_cached(
        cache_key,
        {
            "year": y,
            "months": [months[i] for i in active_indices],
            "monthIndices": active_indices,
            "plants": plants_out,
        },
    )


def _parse_dt_param(val: str, is_end: bool) -> datetime:
    if "T" in val:
        return datetime.strptime(val[:16], "%Y-%m-%dT%H:%M")
    dt = datetime.strptime(val[:10], "%Y-%m-%d")
    return dt.replace(hour=23, minute=59, second=59, microsecond=0) if is_end else dt.replace(
        hour=0, minute=0, second=0, microsecond=0
    )


def _resolve_window(start_date: str | None, end_date: str | None, days: int) -> tuple[datetime, datetime]:
    now = datetime.now(SOLAR_TIMEZONE).replace(tzinfo=None)
    if bool(start_date) != bool(end_date):
        raise HTTPException(status_code=422, detail="Provide both a start and an end date.")
    if start_date and end_date:
        try:
            begin_dt = _parse_dt_param(start_date, is_end=False)
            end_dt = min(_parse_dt_param(end_date, is_end=True), now)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Enter a valid date and time.") from exc
        if not timedelta(0) < end_dt - begin_dt <= timedelta(days=7):
            raise HTTPException(status_code=422, detail="Choose a past window of up to seven days, with an end after its start.")
        return begin_dt, end_dt
    end_dt = now
    begin_dt = (now - timedelta(days=max(days - 1, 0))).replace(hour=0, minute=0, second=0, microsecond=0)
    return begin_dt, end_dt


def _build_diagnostics_payload(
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
    begin_dt, end_dt = _resolve_window(start_date, end_date, days)
    overview = get_overview(refresh=False)
    acc_list = overview.get("accounts", [])
    if account_ids:
        wanted = set(account_ids)
        acc_list = [a for a in acc_list if a["id"] in wanted]
        if wanted != {a["id"] for a in acc_list}:
            raise HTTPException(status_code=422, detail="A selected plant is no longer configured.")
    names = {}
    for acc in acc_list:
        label = acc["name"]
        while label in names.values():
            label += f" ({acc['id']})"
        names[acc["id"]] = label
    if reference_id and reference_id not in names:
        raise HTTPException(status_code=422, detail="The reference must be a selected plant.")
    ref_name = names.get(reference_id) or reference or next(iter(names.values()), "")
    cache_key = repr(("diagnostics", begin_dt, end_dt.replace(second=0, microsecond=0),
                      tuple(names), ref_name, volt_threshold, bin_width))
    cached = _get_cached(cache_key, force_refresh=refresh)
    if cached is not None:
        return cached

    begin_ms = int(begin_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
    end_ms = int(end_dt.replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)

    plant_histories: dict[str, list[dict[str, Any]]] = {}
    plant_meta: dict[str, dict[str, Any]] = {}

    for acc_snap in acc_list:
        acc_id = acc_snap["id"]
        acc_name = names[acc_id]
        dev = next(iter(acc_snap.get("devices", [])), {})
        sn = dev.get("deviceSN")

        detail = dev.get("detail", {})
        metric_map = dev.get("metricMap", {})
        inv_cap = detail.get("capacity") or 0.0
        dc_cap = acc_snap.get("dcCapacityKwp") or acc_snap.get("totals", {}).get("dcCapacityKwp")
        plant_meta[acc_name] = {
            "id": acc_id,
            "name": acc_name,
            "dcCapacityKwp": dc_cap,
            "arraySpec": acc_snap.get("arraySpec"),
            "siteMeta": acc_snap.get("siteMeta"),
            "inverterCapacityKw": inv_cap,
            "deviceSN": sn,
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

        if not sn:
            continue
        plant_meta[acc_name]["deviceCount"] = len(acc_snap["devices"])

        history_key = repr(("diagnostic-history", acc_id, sn, begin_ms, end_ms // 60_000))
        history = _get_cached(history_key, force_refresh=refresh)
        try:
            if history is None:
                acc_cfg = get_account_or_404(acc_id)
                client = FoxESSClient(api_key=acc_cfg.api_key, base_url=acc_cfg.base_url)
                res = client.get_history_data(
                    sn=sn,
                    variables=diagnostic_variables(metric_map),
                    begin_ms=begin_ms,
                    end_ms=end_ms,
                )
                history = res[0].get("datas", []) if isinstance(res, list) and res else []
                _set_cached(history_key, history)
            plant_histories[acc_name] = history
        except Exception:
            plant_histories[acc_name] = []
            plant_meta[acc_name]["historyUnavailable"] = True

    fb_plant, fb_lat, fb_lon, fb_label = _fleet_weather_fallback(acc_list)
    plant_weather_map: dict[str, dict[str, Any]] = {}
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
        unique_specs[spec_key] = {
            "plant": plant_geo,
            "lat": lat,
            "lon": lon,
            "label": loc_label,
            "tilt": tilt,
            "facing": facing,
        }
        plant_req_keys[acc_name] = spec_key

    fetched_wx: dict[tuple[Any, ...], dict[str, Any] | None] = {}
    if unique_specs:
        def _fetch_wx(item: tuple[tuple[Any, ...], dict[str, Any]]) -> tuple[tuple[Any, ...], dict[str, Any] | None]:
            k, cfg = item
            try:
                return k, fetch_hourly_solar_weather(
                    cfg["plant"],
                    begin_dt.date(),
                    end_dt.date(),
                    latitude=cfg["lat"],
                    longitude=cfg["lon"],
                    location_label=cfg["label"],
                    tilt_deg=cfg["tilt"],
                    compass_facing_deg=cfg["facing"],
                )
            except Exception:
                return k, None

        with ThreadPoolExecutor(max_workers=4) as executor:
            for k, wx_res in executor.map(_fetch_wx, unique_specs.items()):
                fetched_wx[k] = wx_res

    for acc_name, k in plant_req_keys.items():
        if fetched_wx.get(k):
            plant_weather_map[acc_name] = fetched_wx[k]  # type: ignore[assignment]

    weather_data = None
    if fb_lat is not None or fb_plant:
        try:
            weather_data = fetch_hourly_solar_weather(
                fb_plant,
                begin_dt.date(),
                end_dt.date(),
                latitude=fb_lat,
                longitude=fb_lon,
                location_label=fb_label,
            )
        except Exception:
            weather_data = None
    if weather_data is None and plant_weather_map:
        weather_data = next(iter(plant_weather_map.values()))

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
    return _set_cached(cache_key, result)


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
    return _build_diagnostics_payload(start_date, end_date, days, reference, volt_threshold, bin_width, refresh, account_ids, reference_id)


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
    diag = _build_diagnostics_payload(start_date, end_date, days, reference, volt_threshold, bin_width, False, account_ids, reference_id)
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
    diag = _build_diagnostics_payload(start_date, end_date, days, reference, volt_threshold, bin_width, False, account_ids, reference_id)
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
