"""Persistent storage for FoxESS accounts and app settings (SQLite local or Postgres via DATABASE_URL)."""

from __future__ import annotations

import os
import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None
    dict_row = None

DATA_DIR = Path(__file__).resolve().parent / "data"
SQLITE_PATH = DATA_DIR / "solar.db"

DEFAULT_SETTINGS: dict[str, str] = {
    "currency_symbol": "₹",
    "currency_code": "INR",
    "tariff_per_kwh": "8.0",
    "co2_kg_per_kwh": "0.82",
}


@dataclass
class StoredAccount:
    id: str
    name: str
    api_key: str
    base_url: str
    dc_capacity_kwp: float | None
    sort_order: int = 0

    @property
    def key_preview(self) -> str:
        if len(self.api_key) <= 6:
            return "****"
        return f"{self.api_key[:4]}...{self.api_key[-4:]}"


def _parse_optional_float(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        val = float(str(raw).strip())
        return val if val > 0 else None
    except ValueError:
        return None


def get_storage_mode() -> str:
    db_url = os.getenv("DATABASE_URL", "").strip()
    if db_url and psycopg is not None:
        return "postgres"
    return "sqlite"


def _connect():
    db_url = os.getenv("DATABASE_URL", "").strip()
    if db_url and psycopg is not None:
        return psycopg.connect(db_url, autocommit=True, row_factory=dict_row)
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(SQLITE_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def _placeholder(mode: str) -> str:
    return "%s" if mode == "postgres" else "?"


def init_storage() -> None:
    """Create tables if missing and seed from .env when the accounts table is empty."""
    load_dotenv(override=False)
    mode = get_storage_mode()
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS accounts (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                api_key TEXT NOT NULL,
                base_url TEXT NOT NULL,
                dc_capacity_kwp DOUBLE PRECISION,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        if mode == "sqlite":
            conn.commit()

        cur.execute("SELECT COUNT(*) AS cnt FROM accounts")
        row = cur.fetchone()
        count = row["cnt"] if isinstance(row, dict) else row[0]
        if count == 0:
            _seed_from_env(cur, mode)

        for k, v in DEFAULT_SETTINGS.items():
            ph = _placeholder(mode)
            if mode == "postgres":
                cur.execute(
                    f"INSERT INTO settings (key, value) VALUES ({ph}, {ph}) ON CONFLICT (key) DO NOTHING",
                    (k, v),
                )
            else:
                cur.execute(
                    f"INSERT OR IGNORE INTO settings (key, value) VALUES ({ph}, {ph})",
                    (k, v),
                )
        if mode == "sqlite":
            conn.commit()
    finally:
        conn.close()


def _seed_from_env(cur: Any, mode: str) -> None:
    load_dotenv(override=True)
    base_url = os.getenv("FOXESS_BASE_URL", "https://www.foxesscloud.com").strip() or "https://www.foxesscloud.com"
    now_iso = datetime.now(timezone.utc).isoformat()
    ph = _placeholder(mode)

    numbered_indices: list[int] = []
    for env_key in os.environ:
        match = re.match(r"^FOXESS_ACCOUNT_(\d+)_KEY$", env_key)
        if match:
            numbered_indices.append(int(match.group(1)))

    seeded = 0
    for idx in sorted(set(numbered_indices)):
        key = os.getenv(f"FOXESS_ACCOUNT_{idx}_KEY", "").strip()
        if not key or key.startswith("your_api_key"):
            continue
        name = os.getenv(f"FOXESS_ACCOUNT_{idx}_NAME", f"Account {idx}").strip() or f"Account {idx}"
        dc_kwp = _parse_optional_float(os.getenv(f"FOXESS_ACCOUNT_{idx}_DC_KWP"))
        cur.execute(
            f"""
            INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (f"account-{idx}", name, key, base_url, dc_kwp, idx, now_iso),
        )
        seeded += 1

    if seeded == 0:
        fallback_key = os.getenv("FOXESS_API_KEY", "").strip()
        if fallback_key and not fallback_key.startswith("your_api_key"):
            dc_kwp = _parse_optional_float(
                os.getenv("FOXESS_DC_KWP") or os.getenv("FOXESS_ACCOUNT_1_DC_KWP")
            )
            name = os.getenv("FOXESS_ACCOUNT_1_NAME", "Primary Account").strip() or "Primary Account"
            cur.execute(
                f"""
                INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at)
                VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                """,
                ("account-1", name, fallback_key, base_url, dc_kwp, 1, now_iso),
            )


def list_stored_accounts() -> list[StoredAccount]:
    init_storage()
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT id, name, api_key, base_url, dc_capacity_kwp, sort_order FROM accounts ORDER BY sort_order ASC, created_at ASC"
        )
        rows = cur.fetchall()
        return [
            StoredAccount(
                id=r["id"],
                name=r["name"],
                api_key=r["api_key"],
                base_url=r["base_url"],
                dc_capacity_kwp=r["dc_capacity_kwp"],
                sort_order=r["sort_order"],
            )
            for r in rows
        ]
    finally:
        conn.close()


def create_stored_account(
    name: str,
    api_key: str,
    base_url: str = "https://www.foxesscloud.com",
    dc_capacity_kwp: float | None = None,
) -> StoredAccount:
    init_storage()
    mode = get_storage_mode()
    ph = _placeholder(mode)
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT COALESCE(MAX(sort_order), 0) AS max_ord FROM accounts")
        row = cur.fetchone()
        next_order = int((row["max_ord"] if isinstance(row, dict) else row[0]) or 0) + 1
        acc_id = f"plant-{uuid.uuid4().hex[:8]}"
        now_iso = datetime.now(timezone.utc).isoformat()
        clean_url = base_url.strip().rstrip("/") or "https://www.foxesscloud.com"
        cur.execute(
            f"""
            INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (acc_id, name.strip(), api_key.strip(), clean_url, dc_capacity_kwp, next_order, now_iso),
        )
        if mode == "sqlite":
            conn.commit()
        return StoredAccount(
            id=acc_id,
            name=name.strip(),
            api_key=api_key.strip(),
            base_url=clean_url,
            dc_capacity_kwp=dc_capacity_kwp,
            sort_order=next_order,
        )
    finally:
        conn.close()


def update_stored_account(
    account_id: str,
    *,
    name: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    dc_capacity_kwp: float | None = None,
    clear_dc_capacity: bool = False,
) -> StoredAccount | None:
    init_storage()
    mode = get_storage_mode()
    ph = _placeholder(mode)
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT id, name, api_key, base_url, dc_capacity_kwp, sort_order FROM accounts WHERE id = {ph}",
            (account_id,),
        )
        existing = cur.fetchone()
        if not existing:
            return None

        new_name = name.strip() if name and name.strip() else existing["name"]
        new_key = api_key.strip() if api_key and api_key.strip() else existing["api_key"]
        new_url = base_url.strip().rstrip("/") if base_url and base_url.strip() else existing["base_url"]
        new_dc = None if clear_dc_capacity else (dc_capacity_kwp if dc_capacity_kwp is not None else existing["dc_capacity_kwp"])

        cur.execute(
            f"""
            UPDATE accounts
            SET name = {ph}, api_key = {ph}, base_url = {ph}, dc_capacity_kwp = {ph}
            WHERE id = {ph}
            """,
            (new_name, new_key, new_url, new_dc, account_id),
        )
        if mode == "sqlite":
            conn.commit()
        return StoredAccount(
            id=account_id,
            name=new_name,
            api_key=new_key,
            base_url=new_url,
            dc_capacity_kwp=new_dc,
            sort_order=existing["sort_order"],
        )
    finally:
        conn.close()


def delete_stored_account(account_id: str) -> bool:
    init_storage()
    mode = get_storage_mode()
    ph = _placeholder(mode)
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(f"DELETE FROM accounts WHERE id = {ph}", (account_id,))
        deleted = cur.rowcount > 0
        if mode == "sqlite":
            conn.commit()
        return deleted
    finally:
        conn.close()


def get_settings() -> dict[str, Any]:
    init_storage()
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT key, value FROM settings")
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
    mode = get_storage_mode()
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
                if mode == "postgres":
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
            }
            for a in accounts
        ],
    }


def import_config_snapshot(payload: dict[str, Any], replace: bool = False) -> dict[str, Any]:
    init_storage()
    mode = get_storage_mode()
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
            cur.execute("DELETE FROM accounts")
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
        if not key or (not replace and key in existing_keys):
            continue
        create_stored_account(name=name, api_key=key, base_url=base_url, dc_capacity_kwp=dc_kwp)
        existing_keys.add(key)
        added += 1

    return {"added": added, "totalAccounts": len(list_stored_accounts())}
