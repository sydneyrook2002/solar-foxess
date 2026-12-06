"""App settings and the configuration backup (export and import)."""

from __future__ import annotations

from datetime import datetime
from datetime import timezone
from typing import Any

from storage.accounts import create_stored_account, list_stored_accounts
from storage.engine import OWNER_WORKSPACE, _connect, _engine_mode, _placeholder, get_storage_mode, workspace_id
from storage.models import _parse_optional_float
from storage.schema import init_storage
from storage.site_meta import normalize_site_meta


def get_settings() -> dict[str, Any]:
    init_storage()
    conn = _connect()
    try:
        cur = conn.cursor()
        scope = workspace_id.get()
        if scope == OWNER_WORKSPACE:
            cur.execute("SELECT key, value FROM settings")
        else:
            ph = _placeholder(_engine_mode())
            cur.execute(f"SELECT key, value FROM workspace_settings WHERE workspace_id = {ph}", (scope,))
        raw = {r["key"]: r["value"] for r in cur.fetchall()}
        return {
            "currencySymbol": raw.get("currency_symbol", "₹"),
            "currencyCode": raw.get("currency_code", "INR"),
            "tariffPerKwh": float(raw.get("tariff_per_kwh", "8.0")),
            "co2KgPerKwh": float(raw.get("co2_kg_per_kwh", "0.82")),
            "storageMode": get_storage_mode(),
        }
    finally:
        conn.close()


def update_settings(
    *,
    currency_symbol: str | None = None,
    currency_code: str | None = None,
    tariff_per_kwh: float | None = None,
    co2_kg_per_kwh: float | None = None,
) -> dict[str, Any]:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    updates: dict[str, str] = {}
    if currency_symbol is not None and currency_symbol.strip():
        updates["currency_symbol"] = currency_symbol.strip()[:4]
    if currency_code is not None and currency_code.strip():
        updates["currency_code"] = currency_code.strip().upper()[:6]
    if tariff_per_kwh is not None and tariff_per_kwh >= 0:
        updates["tariff_per_kwh"] = str(round(float(tariff_per_kwh), 3))
    if co2_kg_per_kwh is not None and co2_kg_per_kwh >= 0:
        updates["co2_kg_per_kwh"] = str(round(float(co2_kg_per_kwh), 3))

    if updates:
        conn = _connect()
        try:
            cur = conn.cursor()
            for k, v in updates.items():
                if workspace_id.get() != OWNER_WORKSPACE:
                    cur.execute(
                        f"""INSERT INTO workspace_settings (workspace_id, key, value) VALUES ({ph}, {ph}, {ph})
                        ON CONFLICT (workspace_id, key) DO UPDATE SET value = EXCLUDED.value""",
                        (workspace_id.get(), k, v),
                    )
                elif mode == "postgres":
                    cur.execute(
                        f"""
                        INSERT INTO settings (key, value) VALUES ({ph}, {ph})
                        ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value
                        """,
                        (k, v),
                    )
                else:
                    cur.execute(
                        f"INSERT OR REPLACE INTO settings (key, value) VALUES ({ph}, {ph})",
                        (k, v),
                    )
            if mode == "sqlite":
                conn.commit()
        finally:
            conn.close()
    return get_settings()


def export_config_snapshot() -> dict[str, Any]:
    accounts = list_stored_accounts()
    settings = get_settings()
    return {
        "version": 1,
        "exportedAt": datetime.now(timezone.utc).isoformat(),
        "settings": settings,
        "accounts": [
            {
                "name": a.name,
                "apiKey": a.api_key,
                "baseUrl": a.base_url,
                "dcCapacityKwp": a.dc_capacity_kwp,
                "arraySpec": a.array_spec,
                "siteMeta": a.site_meta,
            }
            for a in accounts
            if a.can_edit
        ],
    }


def import_config_snapshot(payload: dict[str, Any], replace: bool = False) -> dict[str, Any]:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)

    s = payload.get("settings") or {}
    if isinstance(s, dict):
        update_settings(
            currency_symbol=s.get("currencySymbol"),
            currency_code=s.get("currencyCode"),
            tariff_per_kwh=_parse_optional_float(s.get("tariffPerKwh")),
            co2_kg_per_kwh=_parse_optional_float(s.get("co2KgPerKwh")),
        )

    incoming = payload.get("accounts") or []
    if replace:
        conn = _connect()
        try:
            cur = conn.cursor()
            scope = workspace_id.get()
            cur.execute(
                f"DELETE FROM user_plant_links WHERE account_id IN (SELECT id FROM accounts WHERE workspace_id = {ph}) OR workspace_id = {ph}",
                (scope, scope),
            )
            cur.execute(
                f"DELETE FROM cleaning_logs WHERE account_id IN (SELECT id FROM accounts WHERE workspace_id = {ph})",
                (scope,),
            )
            cur.execute(f"DELETE FROM accounts WHERE workspace_id = {ph}", (scope,))
            if mode == "sqlite":
                conn.commit()
        finally:
            conn.close()

    existing_keys = {a.api_key for a in list_stored_accounts()}
    added = 0
    for item in incoming:
        if not isinstance(item, dict):
            continue
        key = str(item.get("apiKey") or item.get("api_key") or "").strip()
        name = str(item.get("name") or "Plant").strip() or "Plant"
        base_url = str(item.get("baseUrl") or item.get("base_url") or "https://www.foxesscloud.com").strip()
        dc_kwp = _parse_optional_float(item.get("dcCapacityKwp") or item.get("dc_capacity_kwp"))
        raw_spec = item.get("arraySpec") or item.get("array_spec")
        array_spec = str(raw_spec).strip() if raw_spec else None
        raw_site = normalize_site_meta(item.get("siteMeta") or item.get("site_meta"))
        if not key or (not replace and key in existing_keys):
            continue
        create_stored_account(name=name, api_key=key, base_url=base_url, dc_capacity_kwp=dc_kwp, array_spec=array_spec, site_meta=raw_site)
        existing_keys.add(key)
        added += 1

    return {"added": added, "totalAccounts": len(list_stored_accounts())}
