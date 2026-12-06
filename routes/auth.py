"""Sign-in with FoxCloud, the current session, and sign-out."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request
from auth import auth_required as _auth_required
from auth import current_session_user as _current_session_user
from auth import limit_auth as _limit_auth
from auth import set_session_cookie as _set_session_cookie
from cache import clear_all_caches as _clear_all_caches
from config import SESSION_COOKIE_NAME
from fastapi.responses import JSONResponse
from routes.accounts import _extract_foxess_key_from_login, _inspect_foxess_connection
from schemas import FoxessWorkspaceAuthPayload
from storage import _verify_password
from storage import get_login_record
from storage import get_storage_mode
from storage import upsert_foxess_workspace_login
from storage import workspace_account_count

router = APIRouter()


@router.get("/api/auth/session")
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


@router.post("/api/auth/foxess")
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


@router.post("/api/auth/logout")
def logout_dashboard() -> JSONResponse:
    resp = JSONResponse({"authenticated": False})
    resp.delete_cookie(SESSION_COOKIE_NAME, path="/")
    return resp
