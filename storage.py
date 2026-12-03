"""Persistent storage for FoxESS accounts and app settings (SQLite local or Postgres via DATABASE_URL)."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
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
    array_spec: str | None = None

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


def _normalized_db_url() -> str:
    raw = os.getenv("DATABASE_URL", "").strip()
    if raw.startswith("postgres://"):
        return "postgresql://" + raw[len("postgres://") :]
    return raw


def get_storage_mode() -> str:
    if _normalized_db_url() and psycopg is not None:
        return "postgres"
    return "sqlite"


def _connect():
    db_url = _normalized_db_url()
    if db_url and psycopg is not None:
        last_exc: Exception | None = None
        for attempt in range(2):
            try:
                return psycopg.connect(db_url, autocommit=True, row_factory=dict_row, connect_timeout=10)
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(0.4)
        if last_exc:
            raise last_exc
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(SQLITE_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def _placeholder(mode: str) -> str:
    return "%s" if mode == "postgres" else "?"


def _hash_password(password: str, salt_hex: str | None = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else os.urandom(16)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${derived.hex()}"


def _verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, salt_hex, hash_hex = encoded.split("$", 2)
        if scheme != "scrypt":
            return False
        candidate = _hash_password(password, salt_hex)
        return hmac.compare_digest(candidate, encoded)
    except Exception:
        return False


def init_storage() -> None:
    """Create tables if missing and seed from .env/config env when empty."""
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
                created_at TEXT NOT NULL,
                array_spec TEXT
            )
            """
        )
        try:
            if mode == "postgres":
                cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS array_spec TEXT")
            else:
                cur.execute("PRAGMA table_info(accounts)")
                cols = {r["name"] for r in cur.fetchall()}
                if "array_spec" not in cols:
                    cur.execute("ALTER TABLE accounts ADD COLUMN array_spec TEXT")
        except Exception:
            pass
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                username TEXT PRIMARY KEY,
                password_hash TEXT NOT NULL,
                updated_at TEXT NOT NULL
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

        # Seed initial dashboard user if SOLAR_WEB_PASSWORD is configured and users table is empty
        env_pass = os.getenv("SOLAR_WEB_PASSWORD", "").strip()
        env_user = (os.getenv("SOLAR_WEB_USERNAME", "solar").strip() or "solar").lower()
        if env_pass:
            cur.execute("SELECT COUNT(*) AS cnt FROM users")
            u_row = cur.fetchone()
            u_count = u_row["cnt"] if isinstance(u_row, dict) else u_row[0]
            if u_count == 0:
                ph = _placeholder(mode)
                now_iso = datetime.now(timezone.utc).isoformat()
                cur.execute(
                    f"INSERT INTO users (username, password_hash, updated_at) VALUES ({ph}, {ph}, {ph})",
                    (env_user, _hash_password(env_pass), now_iso),
                )

        if mode == "sqlite":
            conn.commit()
    finally:
        conn.close()


def _seed_from_env(cur: Any, mode: str) -> None:
    load_dotenv(override=False)
    base_url = os.getenv("FOXESS_BASE_URL", "https://www.foxesscloud.com").strip() or "https://www.foxesscloud.com"
    now_iso = datetime.now(timezone.utc).isoformat()
    ph = _placeholder(mode)

    # 1. Optional single-env JSON snapshot (FOXESS_CONFIG_JSON) for zero-DB Render persistence
    raw_json = os.getenv("FOXESS_CONFIG_JSON", "").strip()
    if raw_json:
        try:
            snap = json.loads(raw_json)
            if isinstance(snap, dict):
                s = snap.get("settings")
                if isinstance(s, dict):
                    mapping = {
                        "currency_symbol": s.get("currencySymbol"),
                        "currency_code": s.get("currencyCode"),
                        "tariff_per_kwh": s.get("tariffPerKwh"),
                        "co2_kg_per_kwh": s.get("co2KgPerKwh"),
                    }
                    for k, v in mapping.items():
                        if v is None or v == "":
                            continue
                        if mode == "postgres":
                            cur.execute(
                                f"INSERT INTO settings (key, value) VALUES ({ph}, {ph}) ON CONFLICT (key) DO NOTHING",
                                (k, str(v)),
                            )
                        else:
                            cur.execute(
                                f"INSERT OR IGNORE INTO settings (key, value) VALUES ({ph}, {ph})",
                                (k, str(v)),
                            )
                seeded_json = 0
                for idx, item in enumerate(snap.get("accounts") or [], start=1):
                    if not isinstance(item, dict):
                        continue
                    key = str(item.get("apiKey") or item.get("api_key") or "").strip()
                    if not key:
                        continue
                    name = str(item.get("name") or f"Plant {idx}").strip() or f"Plant {idx}"
                    item_url = str(item.get("baseUrl") or item.get("base_url") or base_url).strip() or base_url
                    dc_kwp = _parse_optional_float(item.get("dcCapacityKwp") or item.get("dc_capacity_kwp"))
                    cur.execute(
                        f"""
                        INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at)
                        VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                        """,
                        (f"account-{idx}", name, key, item_url, dc_kwp, idx, now_iso),
                    )
                    seeded_json += 1
                if seeded_json > 0:
                    return
        except (ValueError, TypeError):
            pass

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
            "SELECT id, name, api_key, base_url, dc_capacity_kwp, sort_order, array_spec FROM accounts ORDER BY sort_order ASC, created_at ASC"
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
                array_spec=r["array_spec"],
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
    array_spec: str | None = None,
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
        clean_spec = array_spec.strip() if array_spec and array_spec.strip() else None
        cur.execute(
            f"""
            INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at, array_spec)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (acc_id, name.strip(), api_key.strip(), clean_url, dc_capacity_kwp, next_order, now_iso, clean_spec),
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
            array_spec=clean_spec,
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
    array_spec: str | None = None,
    clear_array_spec: bool = False,
) -> StoredAccount | None:
    init_storage()
    mode = get_storage_mode()
    ph = _placeholder(mode)
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT id, name, api_key, base_url, dc_capacity_kwp, sort_order, array_spec FROM accounts WHERE id = {ph}",
            (account_id,),
        )
        existing = cur.fetchone()
        if not existing:
            return None

        new_name = name.strip() if name and name.strip() else existing["name"]
        new_key = api_key.strip() if api_key and api_key.strip() else existing["api_key"]
        new_url = base_url.strip().rstrip("/") if base_url and base_url.strip() else existing["base_url"]
        new_dc = None if clear_dc_capacity else (dc_capacity_kwp if dc_capacity_kwp is not None else existing["dc_capacity_kwp"])
        new_spec = (
            None
            if clear_array_spec
            else (array_spec.strip() if array_spec is not None and array_spec.strip() else existing["array_spec"])
        )

        cur.execute(
            f"""
            UPDATE accounts
            SET name = {ph}, api_key = {ph}, base_url = {ph}, dc_capacity_kwp = {ph}, array_spec = {ph}
            WHERE id = {ph}
            """,
            (new_name, new_key, new_url, new_dc, new_spec, account_id),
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
            array_spec=new_spec,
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
                "arraySpec": a.array_spec,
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
        raw_spec = item.get("arraySpec") or item.get("array_spec")
        array_spec = str(raw_spec).strip() if raw_spec else None
        if not key or (not replace and key in existing_keys):
            continue
        create_stored_account(name=name, api_key=key, base_url=base_url, dc_capacity_kwp=dc_kwp, array_spec=array_spec)
        existing_keys.add(key)
        added += 1

    return {"added": added, "totalAccounts": len(list_stored_accounts())}


def get_auth_user_count() -> int:
    init_storage()
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) AS cnt FROM users")
        row = cur.fetchone()
        return int(row["cnt"] if isinstance(row, dict) else row[0])
    finally:
        conn.close()


def verify_user_credentials(username: str, password: str) -> str | None:
    """Validate dashboard login against stored DB users or env fallback, returning canonical username."""
    clean_user = (username or "").strip().lower()
    if not clean_user or not password:
        return None
    init_storage()
    conn = _connect()
    try:
        cur = conn.cursor()
        ph = _placeholder(get_storage_mode())
        cur.execute(f"SELECT username, password_hash FROM users WHERE LOWER(username) = {ph}", (clean_user,))
        row = cur.fetchone()
        if row and _verify_password(password, row["password_hash"]):
            return str(row["username"])
    finally:
        conn.close()

    env_pass = os.getenv("SOLAR_WEB_PASSWORD", "").strip()
    env_user = (os.getenv("SOLAR_WEB_USERNAME", "solar").strip() or "solar").lower()
    if env_pass and hmac.compare_digest(clean_user, env_user) and hmac.compare_digest(password, env_pass):
        return env_user
    return None


def upsert_user_credentials(username: str, password: str, replace_existing: bool = True) -> str:
    """Create or replace dashboard sign-in user credentials in persistent storage."""
    clean_user = (username or "").strip().lower()
    if len(clean_user) < 2:
        raise ValueError("Username must be at least 2 characters.")
    if len(password or "") < 4:
        raise ValueError("Password must be at least 4 characters.")

    init_storage()
    mode = get_storage_mode()
    ph = _placeholder(mode)
    now_iso = datetime.now(timezone.utc).isoformat()
    pw_hash = _hash_password(password)
    conn = _connect()
    try:
        cur = conn.cursor()
        if replace_existing:
            cur.execute("DELETE FROM users")
        if mode == "postgres":
            cur.execute(
                f"""
                INSERT INTO users (username, password_hash, updated_at)
                VALUES ({ph}, {ph}, {ph})
                ON CONFLICT (username) DO UPDATE SET password_hash = EXCLUDED.password_hash, updated_at = EXCLUDED.updated_at
                """,
                (clean_user, pw_hash, now_iso),
            )
        else:
            cur.execute(
                f"INSERT OR REPLACE INTO users (username, password_hash, updated_at) VALUES ({ph}, {ph}, {ph})",
                (clean_user, pw_hash, now_iso),
            )
        if mode == "sqlite":
            conn.commit()
        return clean_user
    finally:
        conn.close()


def export_vault_snapshot() -> dict[str, Any]:
    """Export full snapshot (accounts, settings, hashed login users) for authenticated server-encrypted vault."""
    snap = export_config_snapshot()
    init_storage()
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT username, password_hash, updated_at FROM users")
        snap["users"] = [
            {"username": r["username"], "passwordHash": r["password_hash"], "updatedAt": r["updated_at"]}
            for r in cur.fetchall()
        ]
    finally:
        conn.close()
    return snap


def restore_vault_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    """Restore accounts, settings, and hashed login users from a decrypted vault when storage was wiped."""
    res = import_config_snapshot(payload, replace=False)
    users = payload.get("users") or []
    if isinstance(users, list) and users:
        init_storage()
        mode = get_storage_mode()
        ph = _placeholder(mode)
        conn = _connect()
        try:
            cur = conn.cursor()
            for u in users:
                if not isinstance(u, dict):
                    continue
                uname = str(u.get("username") or "").strip().lower()
                pw_hash = str(u.get("passwordHash") or "").strip()
                updated_at = str(u.get("updatedAt") or datetime.now(timezone.utc).isoformat())
                if not uname or not pw_hash.startswith("scrypt$"):
                    continue
                if mode == "postgres":
                    cur.execute(
                        f"INSERT INTO users (username, password_hash, updated_at) VALUES ({ph}, {ph}, {ph}) ON CONFLICT (username) DO NOTHING",
                        (uname, pw_hash, updated_at),
                    )
                else:
                    cur.execute(
                        f"INSERT OR IGNORE INTO users (username, password_hash, updated_at) VALUES ({ph}, {ph}, {ph})",
                        (uname, pw_hash, updated_at),
                    )
            if mode == "sqlite":
                conn.commit()
        finally:
            conn.close()
    return res
