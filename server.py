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

CACHE_TTL_SECONDS = 120
LIVE_CACHE_SECONDS = 240  # FoxESS gets a new reading every 5 minutes; asking more often only spends the daily allowance
DEVICE_METADATA_SECONDS = 3600
RUNNING_ON_RENDER = os.getenv("RENDER", "").lower() == "true"
SESSION_COOKIE_NAME = "solar_session"
SESSION_MAX_AGE_SECONDS = 30 * 24 * 3600

AccountConfig = StoredAccount


_ACCOUNTS_CACHE: dict[str, tuple[float, list]] = {}
ACCOUNTS_CACHE_SECONDS = 20


def load_accounts() -> list[AccountConfig]:
    """Load configured FoxESS accounts from persistent storage (seeded from .env on first run)."""
    # Who owns or follows which plant changes only on an edit, so it is kept briefly per user and dropped on every edit.
    scope = workspace_id.get()
    with _cache_lock:
        hit = _ACCOUNTS_CACHE.get(scope)
        if hit and time.monotonic() - hit[0] < ACCOUNTS_CACHE_SECONDS:
            return list(hit[1])
    accounts = list_stored_accounts()
    for acc in accounts:
        register_key_label(acc.api_key, acc.name)
    with _cache_lock:
        _ACCOUNTS_CACHE[scope] = (time.monotonic(), accounts)
    return list(accounts)


def get_account_or_404(account_id: str, device_sn: str | None = None) -> AccountConfig:
    for acc in load_accounts():
        if acc.id == account_id and (device_sn is None or acc.can_edit or acc.primary_sn == device_sn):
            return acc
    raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")


app = FastAPI(title="FoxESS Solar Monitor API", version="1.1.0")


def _session_secret() -> bytes:
    seed = (
        os.getenv("SESSION_SECRET", "").strip()
        or os.getenv("DATABASE_URL", "").strip()
        or "foxess-solar-monitor-session-key"
    )
    return hashlib.sha256(seed.encode("utf-8")).digest()


def _credential_version(record) -> str:
    return hashlib.sha256(record["password_hash"].encode()).hexdigest()


def _make_session_token(record, ttl_seconds: int = SESSION_MAX_AGE_SECONDS) -> str:
    payload = json.dumps({
        "u": record["email"], "w": record["id"], "v": _credential_version(record),
        "exp": int(time.time()) + ttl_seconds,
    }, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    sig = hmac.new(_session_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def _header_safe(text: str) -> str:
    """HTTP header values must be printable ASCII with no space at either end, or the server refuses to send the response."""
    return "".join(c for c in text if " " <= c <= "~").strip()


_SESSION_CACHE: dict[str, tuple[float, Any]] = {}


def _verify_session_token(token: str | None):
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
        scope = data.get("w")
        if not user or not isinstance(scope, str):
            return None
        # The signature and expiry are checked above; the stored record (which can revoke a session) is looked up at most
        # once a minute per session instead of on every request, which cost a database round trip each time.
        hit = _SESSION_CACHE.get(token)
        if hit and time.monotonic() - hit[0] < 60:
            return hit[1]
        record = get_login_record(user, scope)
        result = record if record and data.get("v") == _credential_version(record) else None
        if result is not None:
            if len(_SESSION_CACHE) > 200:
                _SESSION_CACHE.clear()
            _SESSION_CACHE[token] = (time.monotonic(), result)
        return result
    except Exception:
        return None


def _auth_required() -> bool:
    return True


def _current_session_user(request: Request):
    cookie_user = _verify_session_token(request.cookies.get(SESSION_COOKIE_NAME))
    if cookie_user and cookie_user["auth_source"] == "foxess":
        return cookie_user
    return None



# --- usage log: why requests happen -------------------------------------------------------------------------------
# FoxESS calls and database work are added up in memory by (day, source, plant, reason, detail) and written once a minute.
FOXESS_DAILY_LIMIT = 1440  # FoxESS allows this many calls per interface per API key per day
_usage_pending: dict[tuple[str, str, str, str, str], dict[str, int]] = {}
_usage_pending_lock = Lock()


def _usage_add(key: tuple[str, str, str, str, str], *, n: int = 0, skipped: int = 0, queries: int = 0, ms: int = 0) -> None:
    with _usage_pending_lock:
        row = _usage_pending.setdefault(key, {"n": 0, "skipped": 0, "queries": 0, "ms": 0, "slowest_ms": 0})
        row["n"] += n
        row["skipped"] += skipped
        row["queries"] += queries
        row["ms"] += ms
        row["slowest_ms"] = max(row["slowest_ms"], ms)


def _route_reason(path: str) -> str:
    """"user:accounts/{id}/overview": ids collapsed so the same screen always lands in the same row."""
    parts = ["{id}" if any(c.isdigit() for c in seg) else seg for seg in path.removeprefix("/api/").split("/") if seg]
    return "user:" + "/".join(parts)


def _record_foxess_event(event: dict[str, Any]) -> None:
    day = datetime.fromtimestamp(event["at"], SOLAR_TIMEZONE).date().isoformat()
    key = (day, "foxess", event["plant"], event["reason"], event["op"])
    if event.get("skipped"):
        _usage_add(key, skipped=1)
    else:
        _usage_add(key, n=1, ms=event["ms"])


add_call_listener(_record_foxess_event)


def _record_db_work(reason: str, stats: list[Any], total_ms: float) -> None:
    """One request (or one warmer job): how many database queries it cost and how long it took in total."""
    if not stats[0]:
        return
    day = datetime.now(SOLAR_TIMEZONE).date().isoformat()
    _usage_add((day, "db", "", reason, "request"), n=1, queries=int(stats[0]), ms=int(total_ms))


# When a signed-in person last used the app, per workspace. Health pings and rejected requests do not count.
_workspace_activity: dict[str, float] = {}
WARM_WHILE_ACTIVE_SECONDS = 15 * 60


def _touch_activity(ws: str) -> None:
    _workspace_activity[ws] = time.monotonic()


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

_cache: OrderedDict[tuple[str, str], tuple[float, Any]] = OrderedDict()
_cache_lock = Lock()
_overview_locks = tuple(Lock() for _ in range(16))


def _overview_lock():
    return _overview_locks[hash(workspace_id.get()) % len(_overview_locks)]


def _get_cached(key: str, force_refresh: bool = False, ttl: int = CACHE_TTL_SECONDS) -> Any | None:
    if force_refresh:
        return None
    scoped_key = (workspace_id.get(), key)
    with _cache_lock:
        entry = _cache.get(scoped_key)
        if entry is None or time.monotonic() - entry[0] >= ttl:
            return None
        _cache.move_to_end(scoped_key)
        return entry[1]


def _set_cached(key: str, data: Any) -> Any:
    scoped_key = (workspace_id.get(), key)
    with _cache_lock:
        _cache[scoped_key] = (time.monotonic(), data)
        _cache.move_to_end(scoped_key)
        while len(_cache) > 128:
            _cache.popitem(last=False)
    return data


_swr_inflight: set[tuple[Any, str]] = set()
# Everything asked for recently, so a background warmer can keep it fresh and the next visitor never waits on FoxESS or Open-Meteo.
_swr_registry: dict[tuple[Any, str], dict[str, Any]] = {}


def _swr(key: str, fresh: int, stale: int, compute, *, force: bool = False, cacheable=lambda r: True, warm: int | None = None):
    """Stale-while-revalidate: an answer younger than `fresh` seconds is served as is; one up to `stale` seconds old
    is served at once while a background refresh runs; anything older (or a forced refresh) is computed now."""
    scoped_key = (workspace_id.get(), key)
    with _cache_lock:
        _swr_registry[scoped_key] = {
            "ws": scoped_key[0], "key": key, "compute": compute, "cacheable": cacheable,
            "warm": warm or int(stale * 0.8), "seen": time.monotonic(),
        }
        while len(_swr_registry) > 200:
            _swr_registry.pop(next(iter(_swr_registry)))
    if not force:
        with _cache_lock:
            entry = _cache.get(scoped_key)
        age = time.monotonic() - entry[0] if entry else None
        if entry is not None and age < fresh:
            return entry[1]
        if entry is not None and age < stale:
            with _cache_lock:
                if scoped_key in _swr_inflight:
                    return entry[1]
                _swr_inflight.add(scoped_key)

            def refresh() -> None:
                try:
                    result = compute()
                    if cacheable(result):
                        _set_cached(key, result)
                except Exception:
                    logging.getLogger("uvicorn.error").exception("background refresh failed for %s", key)
                finally:
                    with _cache_lock:
                        _swr_inflight.discard(scoped_key)

            Thread(target=copy_context().run, args=(refresh,), daemon=True).start()
            return entry[1]
    result = compute()
    if cacheable(result):
        _set_cached(key, result)
    return result


def _warm_once() -> None:
    now = time.monotonic()
    night = not _is_daytime()  # nothing changes overnight, so keep quiet and spare the free API limits
    for scoped_key, e in list(_swr_registry.items()):
        if now - e["seen"] > 6 * 3600:
            _swr_registry.pop(scoped_key, None)
            continue
        with _cache_lock:
            entry = _cache.get(scoped_key)
            busy = scoped_key in _swr_inflight
        age = now - entry[0] if entry else None
        # Nobody is looking: spend no FoxESS or Open-Meteo calls at all.
        if now - _workspace_activity.get(e["ws"], -1e9) > WARM_WHILE_ACTIVE_SECONDS:
            continue
        if busy or (age is not None and age < e["warm"] * (6 if night else 1)) or now < e.get("fail_until", 0):
            continue
        with _cache_lock:
            _swr_inflight.add(scoped_key)
        token = workspace_id.set(e["ws"])
        reason_token = _REASON_VAR.set("warmer")
        warm_stats: list[Any] = [0, 0.0, {}]
        DB_STATS.set(warm_stats)
        warm_started = time.perf_counter()
        try:
            result = e["compute"]()
            if e["cacheable"](result):
                _set_cached(e["key"], result)
        except HTTPException:
            _swr_registry.pop(scoped_key, None)  # a request that is simply invalid (e.g. a future date) is never worth retrying
        except Exception:  # noqa: BLE001
            e["fail_until"] = time.monotonic() + 600  # back off instead of retrying every 30 seconds
            logging.getLogger("uvicorn.error").exception("warmer failed for %s", e["key"])
        finally:
            workspace_id.reset(token)
            _REASON_VAR.reset(reason_token)
            _record_db_work("warmer", warm_stats, (time.perf_counter() - warm_started) * 1000)
            with _cache_lock:
                _swr_inflight.discard(scoped_key)


def _warmer_loop() -> None:
    time.sleep(3)
    while True:
        try:
            _warm_once()
        except Exception:  # noqa: BLE001
            logging.getLogger("uvicorn.error").exception("warmer loop error")
        time.sleep(30)


def _flush_usage() -> None:
    rows: dict[tuple[str, str, str, str], int] = {}
    for ts, host, label in drain_weather_calls():
        day = datetime.fromtimestamp(ts, SOLAR_TIMEZONE).date().isoformat()
        rows[(day, label, "weather", host)] = rows.get((day, label, "weather", host), 0) + 1
    for ts, path, purpose, plant in drain_pending_calls():
        day = datetime.fromtimestamp(ts, SOLAR_TIMEZONE).date().isoformat()
        key = (day, plant, purpose, path.rsplit("/", 1)[-1])
        rows[key] = rows.get(key, 0) + 1
    add_foxess_usage(rows)
    with _usage_pending_lock:
        pending = dict(_usage_pending)
        _usage_pending.clear()
    add_usage_log(pending)


def _usage_flush_loop() -> None:
    while True:
        time.sleep(60)
        try:
            _flush_usage()
        except Exception:  # noqa: BLE001
            logging.getLogger("uvicorn.error").exception("usage flush failed")


@app.get("/api/usage")
def get_foxess_usage_report(days: int = Query(7, ge=1, le=60)) -> dict[str, Any]:
    """FoxESS calls made by this server, per day, split by why they were made and per plant."""
    _flush_usage()
    since = (datetime.now(SOLAR_TIMEZONE).date() - timedelta(days=days - 1)).isoformat()
    rows = get_foxess_usage(since)
    per_day: dict[str, dict[str, Any]] = {}
    for r in rows:
        d = per_day.setdefault(r["day"], {"day": r["day"], "total": 0, "byPurpose": {}, "byPlant": {}, "weather": {}})
        if r["purpose"] == "weather":  # sunlight-provider requests are counted apart from FoxESS calls
            d["weather"][r["plant"]] = d["weather"].get(r["plant"], 0) + r["n"]
            continue
        d["total"] += r["n"]
        d["byPurpose"][r["purpose"]] = d["byPurpose"].get(r["purpose"], 0) + r["n"]
        d["byPlant"][r["plant"]] = d["byPlant"].get(r["plant"], 0) + r["n"]
    # Why: FoxESS calls by the reason that started them, per day, and the database cost per screen or job.
    log = get_usage_log(since)
    today = datetime.now(SOLAR_TIMEZONE).date().isoformat()
    by_reason: dict[str, dict[str, Any]] = {}
    db_by_reason: dict[str, dict[str, Any]] = {}
    today_by_plant_op: dict[tuple[str, str], int] = {}
    for r in log:
        if r["source"] == "foxess":
            row = by_reason.setdefault(r["reason"], {"reason": r["reason"], "calls": 0, "skipped": 0, "ms": 0, "today": 0})
            row["calls"] += r["n"]
            row["skipped"] += r["skipped"]
            row["ms"] += r["ms"]
            if r["day"] == today:
                row["today"] += r["n"]
                today_by_plant_op[(r["plant"], r["detail"])] = today_by_plant_op.get((r["plant"], r["detail"]), 0) + r["n"]
        elif r["source"] == "db":
            row = db_by_reason.setdefault(r["reason"], {"reason": r["reason"], "requests": 0, "queries": 0, "ms": 0, "slowestMs": 0})
            row["requests"] += r["n"]
            row["queries"] += r["queries"]
            row["ms"] += r["ms"]
            row["slowestMs"] = max(row["slowestMs"], r["slowest_ms"])
    # FoxESS limits each interface per key per day: the busiest one decides how close a plant is to its limit.
    quota: dict[str, dict[str, Any]] = {}
    for (plant, op), n in today_by_plant_op.items():
        q = quota.setdefault(plant, {"plant": plant, "busiestCalls": 0, "busiestOp": "", "limit": FOXESS_DAILY_LIMIT})
        if n > q["busiestCalls"]:
            q["busiestCalls"], q["busiestOp"] = n, op
    warnings: list[str] = []
    for q in quota.values():
        q["usedPct"] = round(100 * q["busiestCalls"] / FOXESS_DAILY_LIMIT, 1)
        if q["usedPct"] >= 60:
            warnings.append(f"{q['plant']} has used {q['usedPct']}% of today's FoxESS allowance on '{q['busiestOp']}'.")
    total_today = sum(r["today"] for r in by_reason.values())
    for r in by_reason.values():
        if total_today >= 50 and r["today"] / total_today >= 0.7:
            warnings.append(f"'{r['reason']}' caused {round(100 * r['today'] / total_today)}% of today's FoxESS calls.")
    import local_first

    return {
        "sync": local_first.status(),
        "byReason": sorted(by_reason.values(), key=lambda x: -x["calls"]),
        "db": sorted(db_by_reason.values(), key=lambda x: -x["ms"]),
        "quota": sorted(quota.values(), key=lambda x: -x["usedPct"]),
        "warnings": warnings,
        "days": sorted(per_day.values(), key=lambda x: x["day"], reverse=True),
        "meaning": {
            "reasons": "Who started a request: user:<screen> is a person opening or refreshing a screen, warmer is the background refresher.",
            "today-live": "Today's readings. These change until the day ends, so they are the calls that should keep happening.",
            "past-day": "A finished day or report fetched once and then stored. Should fall to zero once the data is stored.",
            "metadata": "Device list, plant details and quota. Kept in memory for up to an hour.",
        },
    }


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


def _clear_cache() -> None:
    with _overview_lock(), _cache_lock:
        _ACCOUNTS_CACHE.pop(workspace_id.get(), None)
        for key in list(_cache):
            if key[0] == workspace_id.get():
                del _cache[key]


def _run_in_pool(fn, items, workers: int) -> list[Any]:
    """Run fn over items side by side. Each task gets a copy of the request context, so it still sees the signed-in workspace."""
    import contextvars

    items = list(items)
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(items)))) as pool:
        futures = [pool.submit(contextvars.copy_context().run, fn, item) for item in items]
        return [f.result() for f in futures]


def _clear_all_caches() -> None:
    with _cache_lock:
        _cache.clear()
        _ACCOUNTS_CACHE.clear()


def _cached_foxess_read(key: str, ttl: int, fetch):
    """Memory first, then the database, and only then FoxESS. After dark nothing changes, so a stored copy stays good for hours;
    a restart therefore costs no metadata calls."""
    cached = _get_cached(key, ttl=ttl)
    if cached is not None:
        return cached
    store_key = f"fx:{key}"
    stored = get_weather_cache(store_key)
    if stored is not None:
        payload, saved_at = stored
        if time.time() - saved_at < (ttl if _is_daytime() else max(ttl, 6 * 3600)):
            return _set_cached(key, payload)
    result = fetch()
    try:
        put_weather_cache(store_key, result)
    except Exception:
        pass
    return _set_cached(key, result)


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
        client = foxess(acc)
        devices_resp = _cached_foxess_read(f"devices:{acc.id}", 900, client.list_devices)
        raw_devices = devices_resp.get("data", []) if isinstance(devices_resp, dict) else []
        if not acc.can_edit:
            raw_devices = [device for device in raw_devices if acc.primary_sn and device.get("deviceSN") == acc.primary_sn]
    except Exception as exc:
        account_data["status"] = "error"
        account_data["error"] = str(exc)
        return account_data

    # Enrich with plant metadata (exact DC kWp capacity, city, timezone, install date), logger modules, and API quota
    plant_details_by_id: dict[str, dict[str, Any]] = {}
    if acc.can_edit:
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

    # Every linked plant's key has its own daily allowance, so the owner and the people comparing can all see it.
    # Comparison keys are read less often so that looking never eats into someone else's allowance.
    try:
        quota_key = f"quota:{acc.id}"
        quota_resp = client.get_access_count() if force_refresh else _cached_foxess_read(quota_key, 600, client.get_access_count)
        if force_refresh and quota_resp is not None:
            _set_cached(quota_key, quota_resp)
        if isinstance(quota_resp, dict):
            account_data["apiQuota"] = quota_resp
    except Exception as exc:
        account_data["apiQuotaError"] = str(exc)[:160]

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
        if sn and client.allow_live("get_real_time_data", dev_status == 1):  # an offline inverter has nothing live to report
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
    dc_source = "configured" if acc.dc_capacity_kwp else "foxcloud" if plant_dc_kwp else "array-spec" if site_prof.get("specCapacityKwp") else None
    if site_prof.get("specCapacityKwp") and acc.dc_capacity_kwp is None:
        effective_dc_kwp = site_prof["specCapacityKwp"]
        dc_source = "array-spec"
    if effective_dc_kwp:
        account_data["dcCapacitySource"] = dc_source  # "foxcloud" means unverified: FoxCloud's own plant size
        account_data["dcCapacityKwp"] = effective_dc_kwp
        account_data["totals"]["dcCapacityKwp"] = effective_dc_kwp

    totals = account_data["totals"]
    if effective_dc_kwp and effective_dc_kwp > 0:
        for yield_key, generation_key in (("specificYieldToday", "todayGeneration"), ("specificYieldMonth", "monthGeneration")):
            if totals[generation_key] is not None:
                totals[yield_key] = round(totals[generation_key] / effective_dc_kwp, 2)

    devices = account_data["devices"]
    if devices and not acc.primary_sn:
        first_sn = devices[0].get("deviceSN")
        if first_sn:
            try:
                update_account_primary_sn(acc.id, first_sn)
                with _cache_lock:
                    _ACCOUNTS_CACHE.clear()
            except Exception:
                pass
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


_auth_attempts: OrderedDict[tuple[str, str], tuple[float, int]] = OrderedDict()
_auth_attempts_lock = Lock()


def _limit_auth(request: Request, action: str, limit: int) -> None:
    client = request.client.host if request.client else "unknown"
    key = (client, action)
    now = time.monotonic()
    with _auth_attempts_lock:
        since, count = _auth_attempts.get(key, (now, 0))
        if now - since >= 300:
            since, count = now, 0
        if count >= limit:
            raise HTTPException(status_code=429, detail="Too many attempts. Try again in a few minutes.")
        _auth_attempts[key] = (since, count + 1)
        _auth_attempts.move_to_end(key)
        if len(_auth_attempts) > 1024:
            _auth_attempts.popitem(last=False)


def _set_session_cookie(response: JSONResponse, request: Request, record, remember: bool) -> None:
    is_https = RUNNING_ON_RENDER or request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=_make_session_token(record),
        max_age=SESSION_MAX_AGE_SECONDS if remember else None,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )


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


def _overview_any_age() -> dict[str, Any]:
    """The plant list (names, devices, sizes, locations) of the last overview, however old.

    History, comparison and cleaning work only need that structure, not the live reading, so they must not make
    FoxESS calls just because the two-minute live reading expired.
    """
    with _cache_lock:
        entry = _cache.get((workspace_id.get(), "overview"))
    return entry[1] if entry is not None else get_overview(refresh=False)


def _live_ttl() -> int:
    """How long a live reading stays fresh: 2 minutes in daylight, 30 minutes after dark, when nothing is changing."""
    return LIVE_CACHE_SECONDS if _is_daytime() else 1800


@app.get("/api/overview")
def get_overview(refresh: bool = Query(False)) -> dict[str, Any]:
    if refresh:
        return _overview_compute(True)
    # A reading up to 10 minutes old is shown at once and refreshed behind the scenes; the page labels the reading time.
    # _overview_compute stores its own result, so the wrapper does not.
    return _swr("overview", _live_ttl(), max(600, _live_ttl() * 4), lambda: _overview_compute(False), cacheable=lambda r: False, warm=LIVE_CACHE_SECONDS - 10)


def _overview_compute(refresh: bool) -> dict[str, Any]:
    with _overview_lock():
        cached = _get_cached("overview", ttl=30 if refresh else _live_ttl())
        if cached is not None:
            return {**cached, "cached": True}

        # A restart empties memory, but the last overview is kept in the database: after dark (or while it is still
        # fresh) it is served from there with no FoxESS call at all.
        if not refresh:
            stored = get_weather_cache(f"overview-snapshot:{workspace_id.get()}")
            if stored is not None:
                snap, saved_at = stored
                age = time.time() - saved_at
                if age < _live_ttl() or (not _is_daytime() and age < 18 * 3600):
                    _update_site_center(snap.get("accounts", []))
                    return _set_cached("overview", {**snap, "cached": True, "fromStore": True})

        accounts = load_accounts()
        with ThreadPoolExecutor(max_workers=4) as executor:
            jobs = [executor.submit(copy_context().run, _fetch_account_snapshot, a, refresh) for a in accounts]
            snapshots = [job.result() for job in jobs]
        _update_site_center(snapshots)
        result = {
            "fetchedAt": datetime.now(SOLAR_TIMEZONE).isoformat(timespec="seconds"),
            "dayWindow": {"startHour": round(_day_window_hours()[0], 2), "endHour": round(_day_window_hours()[1], 2)},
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
        return _set_cached("overview", result)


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


# The working day follows the sun: from half an hour before sunrise (inverters log from about then) to an hour and a half after
# sunset, when every inverter has stopped and the day's data no longer changes. Sunrise and sunset come from the plants' own
# location by standard astronomy (the same figures a weather service gives), so the window shifts with the seasons.
_FALLBACK_DAY = (6.0, 19.5)
_site_center: tuple[float, float] | None = None


def _sun_times(lat: float, lon: float, on: date) -> tuple[float, float]:
    """Sunrise and sunset as IST hours (NOAA solar position approximation, within a couple of minutes)."""
    g = 2 * math.pi / 365 * (on.timetuple().tm_yday - 1)
    eqtime = 229.18 * (0.000075 + 0.001868 * math.cos(g) - 0.032077 * math.sin(g) - 0.014615 * math.cos(2 * g) - 0.040849 * math.sin(2 * g))
    decl = (0.006918 - 0.399912 * math.cos(g) + 0.070257 * math.sin(g) - 0.006758 * math.cos(2 * g)
            + 0.000907 * math.sin(2 * g) - 0.002697 * math.cos(3 * g) + 0.00148 * math.sin(3 * g))
    la = math.radians(lat)
    cos_ha = math.cos(math.radians(90.833)) / (math.cos(la) * math.cos(decl)) - math.tan(la) * math.tan(decl)
    ha = math.degrees(math.acos(max(-1.0, min(1.0, cos_ha))))
    rise_utc = 720 - 4 * (lon + ha) - eqtime
    set_utc = 720 - 4 * (lon - ha) - eqtime
    return (rise_utc + 330) / 60, (set_utc + 330) / 60


def _day_window_hours(on: date | None = None) -> tuple[float, float]:
    if _site_center is None:
        return _FALLBACK_DAY
    today = on or datetime.now(SOLAR_TIMEZONE).date()
    rise, sset = _sun_times(_site_center[0], _site_center[1], today)
    return max(0.0, rise - 0.5), min(23.9, sset + 1.5)


def _update_site_center(accounts: list[dict[str, Any]]) -> None:
    global _site_center
    pts = []
    for a in accounts:
        m = a.get("siteMeta") or {}
        try:
            pts.append((float(m["latitude"]), float(m["longitude"])))
        except (KeyError, TypeError, ValueError):
            continue
    if pts:
        _site_center = (sum(p[0] for p in pts) / len(pts), sum(p[1] for p in pts) / len(pts))


def _is_daytime() -> bool:
    now = datetime.now(SOLAR_TIMEZONE)
    start, end = _day_window_hours()
    return start <= now.hour + now.minute / 60 < end


def _solar_day_final(day_iso: str) -> float:
    """When a day's data stops changing: the end of that day's sun window (sunset plus 90 minutes), for today and for any past day.
    Anything fetched after that moment is the whole day and is kept for good; it is never fetched again."""
    d = datetime.strptime(day_iso, "%Y-%m-%d")
    start = d.replace(tzinfo=SOLAR_TIMEZONE).timestamp()
    return start + _day_window_hours(d.date())[1] * 3600


def _history_day_series(acc: AccountConfig, sn: str, day_iso: str, variables: list[str], prefetched: dict[str, Any] | None = None) -> dict[str, dict[str, Any]]:
    """variable -> series for one solar day. A finished day is read from the database; only what it lacks is fetched
    from FoxESS (and kept). Today is always fetched live, since it is still changing."""
    day_start = int(datetime.strptime(day_iso, "%Y-%m-%d").replace(tzinfo=SOLAR_TIMEZONE).timestamp())
    day_end = day_start + 86_400
    now = time.time()
    final_ts = _solar_day_final(day_iso)
    finished = now >= final_ts
    stored = (prefetched if prefetched is not None else get_history_day(sn, day_iso, variables)) if finished else {}
    out: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    live_key = None
    if not finished:
        # Today is still changing, but FoxESS only reports every 5 minutes. Every screen and every period (today, 3 days, 7 days)
        # shares one copy for four minutes instead of each asking FoxESS again.
        live_key = f"live-day:{sn}:{day_iso}:{','.join(variables)}"
        shared = _get_cached(live_key, ttl=240)
        if shared is not None:
            return shared
    for v in variables:
        hit = stored.get(v)
        # Kept only if fetched after the day's data stopped changing; otherwise fetch it once more and keep that.
        if hit and hit[1] >= final_ts:
            out[v] = hit[0]
        else:
            missing.append(v)
    if missing:
        client = foxess(acc)
        with foxess_purpose("past-day" if finished else "today-live"):
            res = client.get_history_data(sn=sn, variables=missing, begin_ms=day_start * 1000, end_ms=min(day_end * 1000 - 1000, int(now * 1000)))
        got = {s.get("variable"): s for item in (res if isinstance(res, list) else []) for s in item.get("datas", [])}
        fresh = {v: got.get(v) or {"variable": v, "unit": "", "name": v, "data": []} for v in missing}
        out.update(fresh)
        # A blank answer for the whole day is not kept (it may be a hiccup, and asking again is cheap); a day with
        # any data is, including variables that are quiet that day.
        # A day that is a few days old and still empty is genuinely empty (before the plant existed or was installed): keep that too,
        # or every longer view would ask FoxESS about those days again and again.
        long_gone = day_end <= now - 2 * 86_400
        if finished and (any(v.get("data") for v in fresh.values()) or long_gone):
            put_history_day(sn, day_iso, fresh)
    if live_key is not None:
        _set_cached(live_key, out)
    return out


def _local_ms(text: str) -> int | None:
    try:
        # fromisoformat is many times faster than strptime, and this runs once per reading (tens of thousands per page).
        return int(datetime.fromisoformat(str(text)[:19]).replace(tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)
    except ValueError:
        return None


def _days_series(acc: AccountConfig, sn: str, days: list[str], variables: list[str]) -> list[dict[str, dict[str, Any]]]:
    """_history_day_series for several days, with every finished day read from the database in ONE query (a trip to the
    database costs ~200 ms from Render, so one per day made a week-long page wait seconds)."""
    now = time.time()
    done = [d for d in days if now >= _solar_day_final(d)]
    stored_days = get_history_days(sn, done, variables) if done else {}
    return _run_in_pool(lambda d: _history_day_series(acc, sn, d, variables, stored_days.get(d, {}) if d in done else None), days, 3)


def _history_range(acc: AccountConfig, sn: str, begin_ms: int, end_ms: int, variables: list[str]) -> list[dict[str, Any]]:
    """The series for a window, built from whole days that come from the database (see _history_day_series)."""
    first = datetime.fromtimestamp(begin_ms / 1000, SOLAR_TIMEZONE).date()
    last = datetime.fromtimestamp(end_ms / 1000, SOLAR_TIMEZONE).date()
    days = [(first + timedelta(days=i)).isoformat() for i in range((last - first).days + 1)]
    merged: dict[str, dict[str, Any]] = {}
    for series_map in _days_series(acc, sn, days, variables):
        for v, series in series_map.items():
            slot = merged.setdefault(v, {**{k: val for k, val in series.items() if k != "data"}, "data": []})
            for pt in series.get("data", []):
                ms = _local_ms(pt.get("time", ""))
                if ms is not None and begin_ms <= ms <= end_ms:
                    slot["data"].append(pt)
    return [merged[v] for v in variables if v in merged]


def _period_end(dimension: str, year: int, month: int | None, day: int | None) -> float:
    if dimension == "day":
        start = datetime(year, month or 1, day or 1)
        end = start + timedelta(days=1)
    elif dimension == "month":
        end = datetime(year + (month == 12), (month or 1) % 12 + 1, 1)
    else:
        end = datetime(year + 1, 1, 1)
    return end.replace(tzinfo=SOLAR_TIMEZONE).timestamp()


def _report_raw(acc: AccountConfig, sn: str, dimension: str, year: int, month: int | None, day: int | None, variables: list[str] | None = None) -> Any:
    """An energy report (day, month or year). A finished period is read from the database for good; the running one briefly."""
    store_key = f"rep:{dimension}:{year}-{month or 0}-{day or 0}"
    var = ",".join(variables or ["default"])
    hit = get_history_day(sn, store_key, [var]).get(var)
    night = not _is_daytime()
    running_fresh = 6 * 3600 if night else (CACHE_TTL_SECONDS if dimension == "day" else 900)  # after dark nothing changes
    final = _solar_day_final(f"{year:04d}-{month or 1:02d}-{day or 1:02d}") if dimension == "day" else _period_end(dimension, year, month, day) + 3600
    if hit and (hit[1] >= final or time.time() - hit[1] < running_fresh):
        return hit[0]["res"]
    client = foxess(acc)
    with foxess_purpose("past-day" if time.time() >= final else "today-live"):
        res = client.get_report(sn=sn, dimension=dimension, year=year, month=month, day=day, variables=variables)
    put_history_day(sn, store_key, {var: {"variable": var, "res": res}})
    return res


def _fault_history_raw(acc: AccountConfig, sn: str, day_iso: str) -> Any:
    """Fault records for one day. A finished day is read from the database for good; today is always live."""
    final_ts = _solar_day_final(day_iso)
    finished = time.time() >= final_ts
    hit = get_history_day(sn, day_iso, ["faults"]).get("faults") if finished else None
    if hit and hit[1] >= final_ts:
        return hit[0]["raw"]
    with foxess_purpose("past-day" if finished else "today-live"):
        raw = foxess(acc).get_fault_history(sn, day_iso)
    if finished:
        put_history_day(sn, day_iso, {"faults": {"variable": "faults", "raw": raw}})
    return raw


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


def _fleet_weather_fallback(acc_list: list[dict[str, Any]]) -> tuple[dict[str, Any] | None, float | None, float | None, str | None]:
    """Plants are in different places, so a plant without its own location gets no sunlight data.

    It used to borrow the first pinned plant's coordinates, which gave other plants the wrong sky.
    """
    return None, None, None, None


def _latest_wash_before(account_id: str, cutoff: date) -> date | None:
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


def _plant_weather_calibration(acc, sn: str, cutoff: date, capacity: float, profile: dict):
    # Pinned to the first 14 days after the latest wash so the baseline is clean-panel efficiency and does not
    # drift down with the dust; with no wash logged it falls back to the 14 days before the viewed day.
    wash = _latest_wash_before(acc.id, cutoff)
    if wash:
        start = wash  # first clean day: the day after an evening wash, the wash day itself after a morning one
        last = min(cutoff - timedelta(days=1), start + timedelta(days=13))
    else:
        start = cutoff - timedelta(days=14)
        last = cutoff - timedelta(days=1)
    if last < start:
        return None, {"status": "insufficient-paired-data", "pairedDays": 0}
    key = repr(("plant-pr-v3", acc.id, sn, cutoff, capacity, profile, wash))
    cached = _get_cached(key, ttl=3600)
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
            generation.update(_fetch_monthly_daily_kwh(acc, sn, year, month, fail_on_error=True))
        except Exception:
            report_unavailable = True
    generation = {day: energy for day, energy in generation.items() if start.isoformat() <= day <= last.isoformat()}
    calibration, diagnostics = assess_plant_pr(weather, generation, capacity)
    if not calibration and report_unavailable:
        diagnostics["status"] = "generation-unavailable"
    if not report_unavailable or calibration:
        _set_cached(key, {"calibration": calibration, "diagnostics": diagnostics})
    return calibration, diagnostics


@app.get("/api/accounts/{account_id}/weather")
def get_account_weather(
    account_id: str,
    hours: int = Query(24, ge=1, le=72),
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    get_account_or_404(account_id)
    # Same sky and the same readings for a few minutes: an answer under 10 minutes old is shown at once and refreshed behind the scenes.
    key = repr(("account-weather-swr", account_id, hours, start_date, end_date))
    return _swr(
        key, 120, 600,
        lambda: _account_weather_compute(account_id, hours, start_date, end_date, refresh),
        force=refresh,
        cacheable=lambda r: bool(r.get("available")) and not r.get("stale"),
    )


def _account_weather_compute(account_id: str, hours: int, start_date: str | None, end_date: str | None, refresh: bool) -> dict[str, Any]:
    acc = get_account_or_404(account_id)
    # A finished day needs no live reading, so it must not trigger FoxESS calls; only a window that includes today does.
    includes_today = not start_date or (end_date or start_date) >= datetime.now(SOLAR_TIMEZONE).date().isoformat()
    overview = get_overview(refresh=False) if includes_today else _overview_any_age()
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
        var_list = ["generationPower"]
        h_key = f"weather-hist:{account_id}:{sn}:{begin_ms // 60_000}:{end_ms // 60_000}"
        history_series = _get_cached(h_key, force_refresh=refresh) or []
        if not history_series:
            try:
                history_series = _history_range(acc, sn, begin_ms, end_ms, var_list)
                _set_cached(h_key, history_series)
            except Exception:
                history_series = []

    dc_kwp = acc_snap.get("dcCapacityKwp") or acc_snap.get("totals", {}).get("dcCapacityKwp")
    calibration = None
    calibration_diagnostics = {"status": "site-setup-required"}
    if sn and dc_kwp and weather_data and weather_data.get("tiltedPlane") and profile.get("latitude") is not None and profile.get("longitude") is not None:
        try:
            calibration, calibration_diagnostics = _plant_weather_calibration(acc, sn, begin_dt.date(), dc_kwp, profile)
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

    overview = _overview_any_age()
    end_ms = int(time.time() * 1000)
    begin_ms = end_ms - hours * 3600 * 1000

    series_by_var: dict[str, dict[str, dict[str, Any]]] = {v: {} for v in var_list}
    account_meta: list[dict[str, Any]] = []
    unavailable: list[str] = []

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
        try:
            res = [{"datas": _history_range(acc_cfg, sn, begin_ms, end_ms, var_list)}]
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
        {"hours": hours, "accounts": account_meta, "series": formatted_series, "unavailable": unavailable},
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

    overview = _overview_any_age()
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
        try:
            res = _report_raw(acc_cfg, sn, dimension, now.year, now.month if dimension in ("day", "month") else None, now.day if dimension == "day" else None, ["generation"])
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

    overview = _overview_any_age()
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
        values: list[float] = [0.0] * 12
        data_available = False
        try:
            res = _report_raw(acc_cfg, sn, "year", y, None, None, ["generation"])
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

    return _set_cached(
        cache_key,
        {
            "year": y,
            "months": [months[i] for i in active_indices],
            "monthIndices": active_indices,
            "plants": plants_out,
        },
    )


def _fetch_monthly_daily_kwh(acc_cfg: AccountConfig, sn: str, year: int, month: int, refresh: bool = False, *, fail_on_error: bool = False, stored: dict[str, Any] | None = None) -> dict[str, float]:
    cache_key = f"daily-report:{acc_cfg.id}:{sn}:{year}:{month:02d}"
    cached = _get_cached(cache_key, force_refresh=refresh, ttl=1800)
    if cached is not None:
        return cached
    # A finished month is read from the database for good; the running month is kept for half an hour.
    store_key = f"report:{year:04d}-{month:02d}"
    if not refresh:
        hit = (stored if stored is not None else get_history_day(sn, store_key, ["generation"])).get("generation")
        if hit:
            month_end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=SOLAR_TIMEZONE).timestamp()
            if hit[1] >= month_end + 86_400 or time.time() - hit[1] < 1800:
                return _set_cached(cache_key, hit[0]["days"])
    client = foxess(acc_cfg)
    daily_map: dict[str, float] = {}
    try:
        res = client.get_report(sn=sn, dimension="month", year=year, month=month, variables=["generation"])
        if isinstance(res, list) and res:
            for idx, val in enumerate(res[0].get("values", [])[:calendar.monthrange(year, month)[1]], start=1):
                if isinstance(val, (int, float)) and val > 0:
                    daily_map[f"{year:04d}-{month:02d}-{idx:02d}"] = round(float(val), 3)
    except Exception:
        if fail_on_error:
            raise
        return {}
    put_history_day(sn, store_key, {"generation": {"variable": "generation", "days": daily_map}})
    return _set_cached(cache_key, daily_map)


_BENCH_DAY_CACHE: dict[tuple[str, str, str], list[tuple[int, float]]] = {}
_BENCH_CACHE: dict[tuple, tuple[float, dict[str, Any]]] = {}
_BENCH_LOCK = Lock()


def _day_power_points(acc: AccountConfig, sn: str, day_iso: str, prefetched: dict[str, Any] | None = None) -> list[tuple[int, float]]:
    """(minute of day, AC kW) for one past day. A finished day never changes, so it is kept."""
    key = (acc.id, sn, day_iso)
    with _BENCH_LOCK:
        if key in _BENCH_DAY_CACHE:
            return _BENCH_DAY_CACHE[key]
    got = _history_day_series(acc, sn, day_iso, ["generationPower"], prefetched)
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


@app.get("/api/accounts/{account_id}/devices/{sn}/clear-benchmark")
def get_clear_benchmark(account_id: str, sn: str, date: str = Query(..., description="YYYY-MM-DD, the day being viewed")) -> dict[str, Any]:
    """The plant's own typical output curve on its clear days, set by capacity utilisation factor."""
    acc = get_account_or_404(account_id, sn)
    try:
        viewed = datetime.strptime(date, "%Y-%m-%d").date()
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
        daily.update(_fetch_monthly_daily_kwh(acc, sn, year, month))
    cutoff = clear_day_cutoff_kwh(float(kwp), daily, today.isoformat())
    chosen = pick_clear_days(daily, cutoff, min(today, viewed).isoformat() if viewed <= today else today.isoformat(), exclude=None, limit=6)
    if len(chosen) < 3:
        out = {"available": False, "reason": "history", "cutoffKwh": cutoff, "message": f"Needs at least 3 clear days (above {cutoff} kWh) before this day; found {len(chosen)}."}
    else:
        try:
            pre = get_history_days(sn, [d for d in chosen if time.time() >= _solar_day_final(d)], ["generationPower"])
            day_pts = _run_in_pool(lambda d: _day_power_points(acc, sn, d, pre.get(d, {}) if d in pre or time.time() >= _solar_day_final(d) else None), chosen, 3)
        except FoxESSError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        bins = build_clear_benchmark(day_pts)
        out = {
            "available": bool(bins), "kwp": float(kwp), "cutoffKwh": cutoff, "cuf": CLEAR_CUF, "days": sorted(chosen),
            "kwhOfDays": {d: daily[d] for d in chosen}, "bins": bins,
        }
    with _BENCH_LOCK:
        if len(_BENCH_CACHE) > 100:
            _BENCH_CACHE.clear()
        _BENCH_CACHE[key] = (time.monotonic(), out)
    return out


@app.get("/api/sunlight-check")
def get_sunlight_check(days: int = Query(30, ge=7, le=60), refresh: bool = Query(False)) -> dict[str, Any]:
    """Open-Meteo daily sunlight against NASA POWER (free satellite series) per site, so the sunlight model can be checked."""
    return _swr(repr(("sunlight-check", days)), 3600, 21600, lambda: _sunlight_check_payload(days), force=refresh)


def _sunlight_check_payload(days: int) -> dict[str, Any]:
    from statistics import median as _med
    accounts = _overview_any_age().get("accounts", [])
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


@app.get("/api/cleaning")
def get_cleaning_tracker(
    account_ids: list[str] | None = Query(None),
    reference_id: str | None = Query(None),
    days: int = Query(45, ge=7, le=90),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    # Cleared whenever a wash is logged or a plant changes.
    # Daily figures move slowly: an answer under half an hour old is shown at once and refreshed behind the scenes.
    key = repr(("cleaning-response", tuple(sorted(account_ids or [])), reference_id, days))
    return _swr(key, 120, 1800, lambda: _cleaning_payload(account_ids, reference_id, days, refresh), force=refresh)


def _cleaning_payload(account_ids: list[str] | None, reference_id: str | None, days: int, refresh: bool) -> dict[str, Any]:
    overview = _overview_any_age()
    acc_list = overview.get("accounts", [])
    if account_ids:
        wanted = set(account_ids)
        acc_list = [a for a in acc_list if a["id"] in wanted]

    now = datetime.now(SOLAR_TIMEZONE)
    now_local = now.replace(tzinfo=None)
    today_date = now.date()
    # Every calendar month the requested window touches (a 90-day window spans up to four).
    months_needed = sorted({
        ((today_date - timedelta(days=offset)).year, (today_date - timedelta(days=offset)).month)
        for offset in range(0, days + 1)
    })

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

    # One database query per plant for all its months (the month reports are stored under report:YYYY-MM).
    stored_months = {
        sn_: get_history_days(sn_, [f"report:{y:04d}-{m:02d}" for y, m in months_needed], ["generation"])
        for sn_ in {j[2] for j in monthly_jobs}
    } if not refresh else {}

    def _month(job):
        job_label, job_cfg, job_sn, jy, jm = job
        pre = stored_months.get(job_sn, {}).get(f"report:{jy:04d}-{jm:02d}", {}) if stored_months else None
        return job_label, _fetch_monthly_daily_kwh(job_cfg, job_sn, jy, jm, refresh=refresh, stored=pre)

    for job_label, month_data in _run_in_pool(_month, monthly_jobs, 8):
        daily_by_plant[job_label].update(month_data)

    # Fetch Open-Meteo irradiance over the cleaning window so cloudy days aren't misread as dust/soiling
    all_dates = sorted({
        d
        for p_map in daily_by_plant.values()
        for d, kwh in p_map.items()
        if d <= today_date.isoformat() and kwh is not None and kwh > 0.05
    })
    if days > 0 and len(all_dates) > days:
        all_dates = all_dates[-days:]
    wx_begin = (
        datetime.strptime(all_dates[0], "%Y-%m-%d").date()
        if all_dates
        else (today_date - timedelta(days=min(days, 45)))
    )
    fb_plant, fb_lat, fb_lon, fb_label = _fleet_weather_fallback(acc_list)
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
                    plant_geo,
                    wx_begin,
                    today_date,
                    latitude=lat,
                    longitude=lon,
                    location_label=loc_label,
                    tilt_deg=tilt_deg,
                    compass_facing_deg=facing_deg,
                )
            except Exception:
                wx_memo[memo_key] = None
        plant_weather_map[label] = wx_memo[memo_key]

    # Inspect FoxESS fault history for any past low-output anomaly days (<65% of Open-Meteo sky expected or fleet ref)
    faults_by_plant_day: dict[str, dict[str, list[dict[str, Any]]]] = {}
    fault_jobs: list[tuple[Any, ...]] = []
    today_iso = today_date.isoformat()
    ref_label = next(iter(daily_by_plant.keys()), None)
    for label, (acc_cfg, acc_snap) in cfg_by_label.items():
        devs = acc_snap.get("devices") or []
        sn = devs[0].get("deviceSN") if devs else None
        if not sn:
            continue
        cap = plant_capacities.get(label)
        wx_obj = plant_weather_map.get(label)
        daily_irrad: dict[str, float] = {}
        if wx_obj and cap and cap > 0:
            use_tilted = bool(wx_obj.get("tiltedPlane"))
            for h in wx_obj.get("hours") or []:
                d_s = h.get("date")
                if not d_s or not (5 <= h.get("hour", -1) <= 19):
                    continue
                v = h.get("gtiWm2") if use_tilted else h.get("ghiWm2")
                if v is None:
                    v = h.get("ghiWm2")
                daily_irrad[d_s] = daily_irrad.get(d_s, 0.0) + max(0.0, float(v or 0.0)) / 1000.0
        flagged_days: list[str] = []
        for d_s in all_dates:
            if d_s >= today_iso:
                continue
            kwh = daily_by_plant[label].get(d_s)
            if kwh is None:
                continue
            exp_kwh = (daily_irrad.get(d_s, 0.0) * cap * 0.78) if (cap and cap > 0) else None
            ref_kwh = daily_by_plant.get(ref_label or "", {}).get(d_s)
            if (exp_kwh and exp_kwh >= 3.0 and kwh < exp_kwh * 0.65) or (ref_kwh and ref_kwh >= 5.0 and label != ref_label and kwh < ref_kwh * 0.55):
                flagged_days.append(d_s)
        fault_jobs.extend((label, acc_cfg, sn, d_s) for d_s in flagged_days[-4:])

    def _fault_day(job):
        job_label, job_cfg, job_sn, job_day = job
        fc_key = f"fault-hist-clean:{job_cfg.id}:{job_sn}:{job_day}"
        evs = _get_cached(fc_key, ttl=86400, force_refresh=refresh)
        if evs is None:
            try:
                raw_faults = _fault_history_raw(job_cfg, job_sn, job_day)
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
            _set_cached(fc_key, evs)
        return job_label, job_day, evs

    for job_label, job_day, evs in _run_in_pool(_fault_day, fault_jobs, 8):
        if evs:
            faults_by_plant_day.setdefault(job_label, {})[job_day] = evs

    ref_name = name_by_id.get(reference_id or "") or next(iter(name_by_id.values()), None)
    raw_logs = list_cleaning_logs()
    filtered_logs = [
        {**log, "plantName": name_by_id[log["accountId"]]}
        for log in raw_logs
        if log["accountId"] in name_by_id
    ]
    # Plants close enough to share a sky (within 2 km). Only these may vouch for, or against, each other.
    def _near(a_meta: dict[str, Any] | None, b_meta: dict[str, Any] | None) -> bool:
        try:
            la1, lo1 = float(a_meta["latitude"]), float(a_meta["longitude"])
            la2, lo2 = float(b_meta["latitude"]), float(b_meta["longitude"])
        except (TypeError, KeyError, ValueError):
            return False
        dlat, dlon = math.radians(la2 - la1), math.radians(lo2 - lo1)
        h = math.sin(dlat / 2) ** 2 + math.cos(math.radians(la1)) * math.cos(math.radians(la2)) * math.sin(dlon / 2) ** 2
        return 2 * 6371.0 * math.asin(math.sqrt(h)) <= NEIGHBOUR_KM

    def _similar_roof(a_meta: dict[str, Any] | None, b_meta: dict[str, Any] | None) -> bool:
        # A true twin shares the sky AND faces the same way at a similar slope, so a daily total can be compared directly.
        try:
            fa, fb = float(a_meta["facingDeg"]), float(b_meta["facingDeg"])
            ta, tb = float(a_meta.get("tiltDeg") if a_meta.get("tiltDeg") is not None else 15), float(b_meta.get("tiltDeg") if b_meta.get("tiltDeg") is not None else 15)
        except (TypeError, KeyError, ValueError, AttributeError):
            return False
        return abs((fa - fb + 180.0) % 360.0 - 180.0) <= 30.0 and abs(ta - tb) <= 10.0

    sky_by_plant = {
        a: {b for b, (cfg_b, _) in cfg_by_label.items() if b != a and _near(cfg_a.site_meta, cfg_b.site_meta)}
        for a, (cfg_a, _) in cfg_by_label.items()
    }
    nearby_by_plant = {
        a: {b for b in near if _similar_roof(cfg_by_label[a][0].site_meta, cfg_by_label[b][0].site_meta)}
        for a, near in sky_by_plant.items()
    }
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
        now_ist=now_local,
        faults_by_plant_day=faults_by_plant_day,
    )


@app.post("/api/cleaning")
def add_cleaning_entry(payload: CleaningLogPayload) -> dict[str, Any]:
    acc = get_account_or_404(payload.accountId)
    if not acc.can_edit:
        raise HTTPException(status_code=403, detail="Comparison plants are read-only. Only the plant owner can log washes.")
    today_str = datetime.now(SOLAR_TIMEZONE).date().isoformat()
    try:
        parsed_date = datetime.strptime(payload.cleanedDate.strip()[:10], "%Y-%m-%d").date().isoformat()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Enter a valid cleaning date (YYYY-MM-DD).") from exc
    if parsed_date > today_str:
        raise HTTPException(status_code=422, detail="Cleaning date cannot be in the future.")
    try:
        created = create_cleaning_log(payload.accountId, parsed_date, payload.note, payload.washTime)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    _clear_all_caches()
    return created


@app.delete("/api/cleaning/{log_id}")
def remove_cleaning_entry(log_id: str) -> dict[str, Any]:
    if not delete_cleaning_log(log_id):
        raise HTTPException(status_code=404, detail="Cleaning log entry not found or you do not have edit access.")
    _clear_all_caches()
    return {"deleted": True, "id": log_id}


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
    overview = _overview_any_age()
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
    history_jobs: list[tuple[Any, ...]] = []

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
            "dcCapacitySource": acc_snap.get("dcCapacitySource"),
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
        if history is not None:
            plant_histories[acc_name] = history
        else:
            history_jobs.append((acc_id, acc_name, sn, metric_map, history_key))

    # One FoxESS call per plant, run side by side instead of one after another.
    def _fetch_history(job):
        job_id, job_name, job_sn, job_metrics, job_key = job
        try:
            acc_cfg = get_account_or_404(job_id)
            data = _history_range(acc_cfg, job_sn, begin_ms, end_ms, list(diagnostic_variables(job_metrics)))
            _set_cached(job_key, data)
            return job_name, data, False
        except Exception:
            return job_name, [], True

    for job_name, data, failed in _run_in_pool(_fetch_history, history_jobs, 6):
        plant_histories[job_name] = data
        if failed:
            plant_meta[job_name]["historyUnavailable"] = True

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
