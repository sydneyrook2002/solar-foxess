"""Settings and the configuration backup (export, import, vault)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from auth import decrypt_vault as _decrypt_vault
from auth import encrypt_vault as _encrypt_vault
from cache import clear_cache as _clear_cache
from fastapi.responses import JSONResponse
from schemas import ConfigImportPayload, SettingsPayload, VaultRestorePayload
from storage import export_config_snapshot
from storage import export_vault_snapshot
from storage import get_settings
from storage import import_config_snapshot
from storage import restore_vault_snapshot
from storage import update_settings

router = APIRouter()


@router.get("/api/settings")
def read_settings() -> dict[str, Any]:
    return get_settings()


@router.put("/api/settings")
def write_settings(payload: SettingsPayload) -> dict[str, Any]:
    updated = update_settings(
        currency_symbol=payload.currencySymbol,
        currency_code=payload.currencyCode,
        tariff_per_kwh=payload.tariffPerKwh,
        co2_kg_per_kwh=payload.co2KgPerKwh,
    )
    _clear_cache()
    return updated


@router.get("/api/config/export")
def export_config() -> JSONResponse:
    return JSONResponse(
        content=export_config_snapshot(),
        headers={"Content-Disposition": "attachment; filename=foxess_solar_backup.json"},
    )


@router.post("/api/config/import")
def import_config(payload: ConfigImportPayload) -> dict[str, Any]:
    res = import_config_snapshot(payload.model_dump(), replace=payload.replace)
    _clear_cache()
    return res


@router.get("/api/config/vault")
def get_config_vault() -> dict[str, str]:
    return {"vault": _encrypt_vault(export_vault_snapshot())}


@router.post("/api/config/restore-vault")
def post_restore_vault(payload: VaultRestorePayload) -> dict[str, Any]:
    decoded = _decrypt_vault(payload.vault)
    if not decoded:
        raise HTTPException(status_code=400, detail="Saved device vault could not be verified.")
    res = restore_vault_snapshot(decoded)
    _clear_cache()
    return res
