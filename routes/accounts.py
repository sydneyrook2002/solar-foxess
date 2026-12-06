"""Plants: list, test a key, sign in to FoxCloud to fetch a key, add, edit, answer a suggestion, remove."""

from __future__ import annotations

from typing import Any
import hashlib

from fastapi import APIRouter, HTTPException, Request
from accounts_store import get_account_or_404
from accounts_store import load_accounts
from api_key import FoxESSAuthError
from api_key import retrieve_or_create_foxess_api_key
from auth import auth_required as _auth_required
from auth import limit_auth as _limit_auth
from cache import cached_foxess_read as _cached_foxess_read
from cache import clear_all_caches as _clear_all_caches
from cache import clear_cache as _clear_cache
from foxess_client import FoxESSError
from foxess_gateway import FoxessConnection
from foxess_gateway import foxess_for_key
from schemas import AccountPayload, AccountTestPayload, AccountUpdatePayload, FoxESSLoginPayload, LocationResolvePayload, SuggestionPayload
from storage import StoredAccount as AccountConfig
from storage import contribute_plant_details
from storage import create_or_link_stored_account
from storage import delete_or_unlink_stored_account
from storage import resolve_community_suggestion
from storage import update_account_primary_sn
from storage import update_stored_account
from weather_client import resolve_location_query

router = APIRouter()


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


@router.get("/api/accounts")
def list_accounts() -> dict[str, Any]:
    return {"accounts": [_serialize_account_summary(a) for a in load_accounts()]}


@router.post("/api/location/resolve")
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


@router.post("/api/accounts/test")
def test_account_connection(payload: AccountTestPayload) -> dict[str, Any]:
    try:
        return _inspect_foxess_connection(payload.apiKey, payload.baseUrl)
    except FoxESSError as exc:
        detail = str(exc) if exc.status_code == 401 else "Could not read from FoxESS. Check the key and region, then try again."
        raise HTTPException(status_code=400, detail=detail) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail="Could not read from FoxESS. Check the key and region, then try again.") from exc


@router.post("/api/accounts/foxess-login")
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


@router.post("/api/accounts")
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


@router.put("/api/accounts/{account_id}")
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


@router.post("/api/accounts/{account_id}/suggestion")
def answer_suggestion(account_id: str, payload: SuggestionPayload) -> dict[str, Any]:
    acc = get_account_or_404(account_id)
    if not acc.can_edit:
        raise HTTPException(status_code=403, detail="Only the plant owner can answer suggestions.")
    if not resolve_community_suggestion(account_id, payload.action):
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")
    _clear_all_caches()
    return _serialize_account_summary(get_account_or_404(account_id))


@router.delete("/api/accounts/{account_id}")
def remove_account(account_id: str) -> dict[str, Any]:
    outcome = delete_or_unlink_stored_account(account_id)
    if not outcome:
        raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")
    if outcome == "deleted":
        _clear_all_caches()
    else:
        _clear_cache()
    return {"deleted": outcome == "deleted", "unlinked": outcome == "unlinked", "id": account_id}
