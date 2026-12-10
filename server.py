"""FastAPI backend for the FoxESS Solar Dashboard: builds the app, sign-in and timing middleware, start-up hooks, then mounts one router per area (see routes/)."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from pathlib import Path
from threading import Thread
from typing import Any
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from analytics import SOLAR_TIMEZONE
from foxess_gateway import _REASON as _REASON_VAR
from storage import DB_STATS, OWNER_WORKSPACE, init_storage, load_project_env, workspace_id

load_project_env()  # before the modules below read the environment

from config import RUNNING_ON_RENDER
from auth import current_session_user as _current_session_user, header_safe as _header_safe
from auth import auth_required as _auth_required
from cache import WARM_WHILE_ACTIVE_SECONDS, _swr_registry, _workspace_activity, cached_foxess_read as _cached_foxess_read, clear_all_caches as _clear_all_caches, clear_cache as _clear_cache, touch_activity as _touch_activity, warm_once as _warm_once, warmer_loop as _warmer_loop
from history_service import fault_history_raw as _fault_history_raw, fetch_monthly_daily_kwh as _fetch_monthly_daily_kwh, history_day_series as _history_day_series, history_range as _history_range, report_raw as _report_raw
from overview_service import overview_compute as _overview_compute
from usage import _usage_pending, flush_usage as _flush_usage, record_db_work as _record_db_work, record_foxess_event as _record_foxess_event, route_reason as _route_reason, usage_add as _usage_add, usage_flush_loop as _usage_flush_loop
# Routers: one module per area of the API.
from routes import accounts as accounts_routes, auth as auth_routes, benchmark, cleaning, compare, diagnostics, history, overview, settings, system, weather
from sun import day_window_hours as _day_window_hours, solar_day_final as _solar_day_final, sun_times as _sun_times


# The interactive API pages are for local work only; the live site does not advertise its routes.
app = FastAPI(title="FoxESS Solar Monitor API", version="1.1.0", **({"docs_url": None, "redoc_url": None, "openapi_url": None} if RUNNING_ON_RENDER else {}))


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


@app.middleware("http")
async def log_each_request(request: Request, call_next):
    """Every API request with how long it took, and a line while one is still waiting, so a stuck request shows in the log.
    Paths only: no query strings, bodies or cookies."""
    path = request.url.path
    if not path.startswith("/api/"):
        return await call_next(request)
    log = logging.getLogger("uvicorn.error")
    started = time.perf_counter()
    slow = asyncio.get_running_loop().call_later(10, log.warning, "still waiting after 10 s: %s %s", request.method, path)
    try:
        response = await call_next(request)
    except Exception:
        log.warning("failed after %d ms: %s %s", (time.perf_counter() - started) * 1000, request.method, path)
        raise
    finally:
        slow.cancel()
    if path != "/api/health":
        log.info("%s %s -> %d in %d ms", request.method, path, response.status_code, (time.perf_counter() - started) * 1000)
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


for _router in (
    system.router, auth_routes.router, accounts_routes.router, settings.router, overview.router,
    history.router, weather.router, compare.router, benchmark.router, cleaning.router, diagnostics.router,
):
    app.include_router(_router)


@app.on_event("shutdown")
def _flush_local_first_on_exit() -> None:
    """A deploy stops the server: save the counted calls, then send whatever is still queued for Neon so nothing is lost."""
    import local_first

    try:
        _flush_usage()
    except Exception:  # noqa: BLE001
        pass
    local_first.stop()


@app.on_event("startup")
def _start_warmer() -> None:
    # On Render (it sets RENDER) or when asked for with SOLAR_WARMER=1; never inside tests, which start the app with a cleared environment.
    if os.environ.get("SOLAR_WARMER") == "1" or (os.environ.get("RENDER") and os.environ.get("SOLAR_WARMER") != "0"):
        Thread(target=_warmer_loop, daemon=True, name="cache-warmer").start()
        # Copy the database down as the server starts, not when the first visitor is waiting for it.
        Thread(target=init_storage, daemon=True, name="storage-start").start()
    # Calls are counted in memory and saved once a minute, everywhere the server runs: otherwise a restart loses them.
    Thread(target=_usage_flush_loop, daemon=True, name="usage-flush").start()


class _HashedFiles(StaticFiles):
    """Built files carry a hash of their content in the name, so a browser may keep each one for good."""

    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        if response.status_code in (200, 304):
            response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return response


FRONTEND_DIST_DIR = Path(__file__).resolve().parent / "frontend" / "dist"
if FRONTEND_DIST_DIR.is_dir():
    assets_dir = FRONTEND_DIST_DIR / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", _HashedFiles(directory=str(assets_dir)), name="assets")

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
