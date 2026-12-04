"""Persistent storage for FoxESS accounts and app settings (SQLite local or Postgres via DATABASE_URL)."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import time
import uuid
from contextvars import ContextVar
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from typing import Any

from dotenv import load_dotenv

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None
    dict_row = None

PROJECT_ROOT = Path(__file__).resolve().parent
DATA_DIR = PROJECT_ROOT / "data"
SQLITE_PATH = DATA_DIR / "solar.db"
OWNER_WORKSPACE = "owner"
workspace_id: ContextVar[str] = ContextVar("workspace_id", default=OWNER_WORKSPACE)
_schema_lock = Lock()
_schema_ready = False


def load_project_env() -> None:
    """Keep process values first, then local overrides, then project defaults."""
    load_dotenv(PROJECT_ROOT / ".env.local", override=False)
    load_dotenv(PROJECT_ROOT / ".env", override=False)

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
    site_meta: dict[str, Any] | None = None

    @property
    def key_preview(self) -> str:
        if len(self.api_key) <= 6:
            return "****"
        return f"{self.api_key[:4]}...{self.api_key[-4:]}"


_SLOPE_DEGREES: dict[str, float] = {
    "flat": 0.0,
    "low": 6.0,
    "medium": 15.0,
    "steep": 25.0,
}

_CARDINAL_DEGREES: dict[str, float] = {
    "N": 0.0,
    "NE": 45.0,
    "E": 90.0,
    "SE": 135.0,
    "S": 180.0,
    "SW": 225.0,
    "W": 270.0,
    "NW": 315.0,
}


def _compass_cardinal(deg: float) -> str:
    dirs = ("N", "NE", "E", "SE", "S", "SW", "W", "NW")
    return dirs[int(((deg % 360) + 22.5) // 45) % 8]


def normalize_site_meta(raw: Any) -> dict[str, Any] | None:
    """Sanitize and normalize optional site/array metadata dict or JSON string."""
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    if not isinstance(raw, dict):
        return None

    clean: dict[str, Any] = {}
    lat, lon = raw.get("latitude"), raw.get("longitude")
    try:
        if lat is not None and lat != "" and lon is not None and lon != "":
            lat_f, lon_f = float(lat), float(lon)
            if -90.0 <= lat_f <= 90.0 and -180.0 <= lon_f <= 180.0:
                clean["latitude"] = round(lat_f, 6)
                clean["longitude"] = round(lon_f, 6)
    except (ValueError, TypeError):
        pass

    loc_label = str(raw.get("locationLabel") or "").strip()
    if loc_label:
        clean["locationLabel"] = loc_label[:120]

    try:
        cnt = int(raw["panelCount"]) if raw.get("panelCount") not in (None, "") else None
        watts = float(raw["panelWatts"]) if raw.get("panelWatts") not in (None, "") else None
        if cnt is not None and 1 <= cnt <= 500:
            clean["panelCount"] = cnt
        if watts is not None and 50 <= watts <= 1500:
            clean["panelWatts"] = round(watts, 1)
    except (ValueError, TypeError):
        pass

    cardinal = str(raw.get("facingCardinal") or "").strip().upper()
    if cardinal in _CARDINAL_DEGREES:
        clean["facingCardinal"] = cardinal

    try:
        if raw.get("facingDeg") not in (None, ""):
            deg = float(raw["facingDeg"]) % 360.0
            clean["facingDeg"] = round(deg, 1)
            if "facingCardinal" not in clean:
                clean["facingCardinal"] = _compass_cardinal(deg)
    except (ValueError, TypeError):
        pass

    if "facingCardinal" in clean and "facingDeg" not in clean:
        clean["facingDeg"] = _CARDINAL_DEGREES[clean["facingCardinal"]]

    preset = str(raw.get("slopePreset") or "").strip().lower()
    if preset in _SLOPE_DEGREES:
        clean["slopePreset"] = preset

    try:
        if raw.get("tiltDeg") not in (None, ""):
            tilt = float(raw["tiltDeg"])
            if 0.0 <= tilt <= 90.0:
                clean["tiltDeg"] = round(tilt, 1)
    except (ValueError, TypeError):
        pass

    if "slopePreset" in clean and "tiltDeg" not in clean:
        clean["tiltDeg"] = _SLOPE_DEGREES[clean["slopePreset"]]

    raw_inputs = raw.get("mappedInputs")
    if isinstance(raw_inputs, list):
        valid_inputs = sorted(
            {
                f"PV{int(str(item).upper().replace('PV', '').strip())}"
                for item in raw_inputs
                if str(item).upper().replace("PV", "").strip().isdigit()
            },
            key=lambda s: int(s[2:]),
        )
        if valid_inputs:
            clean["mappedInputs"] = valid_inputs

    note = str(raw.get("note") or "").strip()
    if note:
        clean["note"] = note[:160]

    return clean or None


def format_array_spec(site_meta: dict[str, Any] | None) -> str | None:
    """Build a concise human-readable array summary string from site metadata."""
    if not site_meta:
        return None
    parts: list[str] = []
    cnt, watts = site_meta.get("panelCount"), site_meta.get("panelWatts")
    if cnt and watts:
        w_str = str(int(watts)) if float(watts).is_integer() else str(watts)
        parts.append(f"{cnt}x{w_str}W")

    card = site_meta.get("facingCardinal")
    deg = site_meta.get("facingDeg")
    if card and deg is not None:
        deg_str = str(int(round(deg)))
        parts.append(f"{card} {deg_str}°")
    elif card:
        parts.append(card)

    preset = site_meta.get("slopePreset")
    tilt = site_meta.get("tiltDeg")
    if preset == "flat":
        parts.append("Flat")
    elif preset and tilt is not None:
        parts.append(f"{preset.title()} (~{int(round(tilt))}°)")
    elif tilt is not None:
        parts.append(f"{int(round(tilt))}° tilt")

    summary = " ".join(parts)
    inputs = site_meta.get("mappedInputs") or []
    if inputs:
        summary = f"{summary} - {'/'.join(inputs)}" if summary else "/".join(inputs)
    return summary or None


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
    if _normalized_db_url():
        if psycopg is None:
            raise RuntimeError("DATABASE_URL requires psycopg. Install requirements.txt.")
        return "postgres"
    return "sqlite"


def _connect():
    if get_storage_mode() == "postgres":
        for attempt in range(2):
            try:
                return psycopg.connect(
                    _normalized_db_url(),
                    autocommit=True,
                    row_factory=dict_row,
                    connect_timeout=10,
                    prepare_threshold=None,
                )
            except psycopg.OperationalError:
                if attempt == 1:
                    raise
                time.sleep(0.4)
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
    global _schema_ready
    if _schema_ready:
        return
    with _schema_lock:
        if not _schema_ready:
            _initialize_storage()
            _schema_ready = True


def _initialize_storage() -> None:
    """Create tables if missing and seed from .env/config env when empty."""
    load_project_env()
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
                array_spec TEXT,
                site_meta TEXT,
                workspace_id TEXT NOT NULL DEFAULT 'owner'
            )
            """
        )
        if mode == "postgres":
            cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS array_spec TEXT")
            cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS site_meta TEXT")
            cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS workspace_id TEXT NOT NULL DEFAULT 'owner'")
        else:
            cur.execute("PRAGMA table_info(accounts)")
            cols = {r["name"] for r in cur.fetchall()}
            if "array_spec" not in cols:
                cur.execute("ALTER TABLE accounts ADD COLUMN array_spec TEXT")
            if "site_meta" not in cols:
                cur.execute("ALTER TABLE accounts ADD COLUMN site_meta TEXT")
            if "workspace_id" not in cols:
                cur.execute("ALTER TABLE accounts ADD COLUMN workspace_id TEXT NOT NULL DEFAULT 'owner'")
        cur.execute("CREATE INDEX IF NOT EXISTS accounts_workspace_idx ON accounts (workspace_id)")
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
        cur.execute("""CREATE TABLE IF NOT EXISTS workspace_settings (
            workspace_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
            PRIMARY KEY (workspace_id, key)
        )""")
        cur.execute("""CREATE TABLE IF NOT EXISTS workspace_users (
            id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL
        )""")
        cur.execute("""CREATE TABLE IF NOT EXISTS workspace_email_tokens (
            digest TEXT PRIMARY KEY, purpose TEXT NOT NULL, email TEXT NOT NULL,
            expires_at BIGINT NOT NULL
        )""")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS cleaning_logs (
                id TEXT PRIMARY KEY,
                workspace_id TEXT NOT NULL DEFAULT 'owner',
                account_id TEXT NOT NULL,
                cleaned_date TEXT NOT NULL,
                note TEXT,
                created_at TEXT NOT NULL
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS cleaning_logs_ws_idx ON cleaning_logs (workspace_id, account_id, cleaned_date)")
        if mode == "sqlite":
            conn.commit()

        cur.execute("SELECT COUNT(*) AS cnt FROM accounts WHERE workspace_id = 'owner'")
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

        # One-time backfill of verified owner site metadata when upgrading existing accounts
        ph = _placeholder(mode)
        cur.execute(f"SELECT value FROM settings WHERE key = {ph}", ("seeded_known_site_meta_v1",))
        if not cur.fetchone():
            _seed_known_site_defaults(cur, mode)
            if mode == "postgres":
                cur.execute(
                    f"INSERT INTO settings (key, value) VALUES ({ph}, {ph}) ON CONFLICT (key) DO NOTHING",
                    ("seeded_known_site_meta_v1", "1"),
                )
            else:
                cur.execute(
                    f"INSERT OR IGNORE INTO settings (key, value) VALUES ({ph}, {ph})",
                    ("seeded_known_site_meta_v1", "1"),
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


def _seed_known_site_defaults(cur: Any, mode: str) -> None:
    """Populate initial owner-verified coordinates and facing directions only where array info is empty."""
    ph = _placeholder(mode)
    presets = {
        "pugal": {
            "latitude": 11.672828,
            "longitude": 78.052574,
            "locationLabel": "Maramangalathupatti, Salem",
            "panelCount": 6,
            "panelWatts": 610,
            "facingDeg": 38.0,
            "facingCardinal": "NE",
            "slopePreset": "low",
            "tiltDeg": 6.0,
            "mappedInputs": ["PV1"],
        },
        "thirumalaisamy": {
            "latitude": 11.672828,
            "longitude": 78.052574,
            "locationLabel": "Maramangalathupatti, Salem",
            "panelCount": 6,
            "panelWatts": 610,
            "facingDeg": 214.0,
            "facingCardinal": "SW",
            "slopePreset": "low",
            "tiltDeg": 5.0,
            "mappedInputs": ["PV1"],
        },
    }
    try:
        cur.execute("SELECT id, name, dc_capacity_kwp, array_spec, site_meta FROM accounts WHERE workspace_id = 'owner'")
        for row in cur.fetchall():
            if row["site_meta"] or row["array_spec"]:
                continue
            low_name = str(row["name"] or "").strip().lower()
            meta = presets.get(low_name)
            if meta is None and low_name.startswith("thirumalay"):
                meta = presets["thirumalaisamy"]
            if not meta:
                continue
            clean_meta = normalize_site_meta(meta)
            spec = format_array_spec(clean_meta)
            dc_kwp = row["dc_capacity_kwp"] or round((meta["panelCount"] * meta["panelWatts"]) / 1000.0, 2)
            cur.execute(
                f"UPDATE accounts SET dc_capacity_kwp = {ph}, array_spec = {ph}, site_meta = {ph} WHERE id = {ph}",
                (dc_kwp, spec, json.dumps(clean_meta, separators=(",", ":")), row["id"]),
            )
    except Exception:
        pass


def _seed_from_env(cur: Any, mode: str) -> None:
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
                    raw_site = normalize_site_meta(item.get("siteMeta") or item.get("site_meta"))
                    site_json = json.dumps(raw_site, separators=(",", ":")) if raw_site else None
                    raw_spec = item.get("arraySpec") or item.get("array_spec")
                    spec_val = (str(raw_spec).strip() if raw_spec else None) or format_array_spec(raw_site)
                    cur.execute(
                        f"""
                        INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at, array_spec, site_meta)
                        VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
                        """,
                        (f"account-{idx}", name, key, item_url, dc_kwp, idx, now_iso, spec_val, site_json),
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
    ph = _placeholder(get_storage_mode())
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT id, name, api_key, base_url, dc_capacity_kwp, sort_order, array_spec, site_meta FROM accounts WHERE workspace_id = {ph} ORDER BY sort_order ASC, created_at ASC",
            (workspace_id.get(),),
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
                site_meta=normalize_site_meta(r["site_meta"]),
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
    site_meta: dict[str, Any] | None = None,
) -> StoredAccount:
    init_storage()
    mode = get_storage_mode()
    ph = _placeholder(mode)
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(f"SELECT COALESCE(MAX(sort_order), 0) AS max_ord FROM accounts WHERE workspace_id = {ph}", (workspace_id.get(),))
        row = cur.fetchone()
        next_order = int((row["max_ord"] if isinstance(row, dict) else row[0]) or 0) + 1
        acc_id = f"plant-{uuid.uuid4().hex[:8]}"
        now_iso = datetime.now(timezone.utc).isoformat()
        clean_url = base_url.strip().rstrip("/") or "https://www.foxesscloud.com"
        clean_meta = normalize_site_meta(site_meta)
        site_json = json.dumps(clean_meta, separators=(",", ":")) if clean_meta else None
        clean_spec = (array_spec.strip() if array_spec and array_spec.strip() else None) or format_array_spec(clean_meta)
        eff_dc = dc_capacity_kwp
        if eff_dc is None and clean_meta and clean_meta.get("panelCount") and clean_meta.get("panelWatts"):
            eff_dc = round((clean_meta["panelCount"] * clean_meta["panelWatts"]) / 1000.0, 2)
        cur.execute(
            f"""
            INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at, array_spec, site_meta, workspace_id)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (acc_id, name.strip(), api_key.strip(), clean_url, eff_dc, next_order, now_iso, clean_spec, site_json, workspace_id.get()),
        )
        if mode == "sqlite":
            conn.commit()
        return StoredAccount(
            id=acc_id,
            name=name.strip(),
            api_key=api_key.strip(),
            base_url=clean_url,
            dc_capacity_kwp=eff_dc,
            sort_order=next_order,
            array_spec=clean_spec,
            site_meta=clean_meta,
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
    site_meta: dict[str, Any] | None = None,
    clear_site_meta: bool = False,
) -> StoredAccount | None:
    init_storage()
    mode = get_storage_mode()
    ph = _placeholder(mode)
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT id, name, api_key, base_url, dc_capacity_kwp, sort_order, array_spec, site_meta FROM accounts WHERE id = {ph} AND workspace_id = {ph}",
            (account_id, workspace_id.get()),
        )
        existing = cur.fetchone()
        if not existing:
            return None

        new_name = name.strip() if name and name.strip() else existing["name"]
        new_key = api_key.strip() if api_key and api_key.strip() else existing["api_key"]
        new_url = base_url.strip().rstrip("/") if base_url and base_url.strip() else existing["base_url"]
        new_dc = None if clear_dc_capacity else (dc_capacity_kwp if dc_capacity_kwp is not None else existing["dc_capacity_kwp"])

        existing_meta = normalize_site_meta(existing["site_meta"])
        if clear_site_meta:
            new_meta = None
        elif site_meta is not None:
            new_meta = normalize_site_meta(site_meta)
        else:
            new_meta = existing_meta

        if clear_array_spec:
            new_spec = None
        elif array_spec is not None and array_spec.strip():
            new_spec = array_spec.strip()
        elif site_meta is not None or clear_site_meta:
            new_spec = format_array_spec(new_meta)
        else:
            new_spec = existing["array_spec"]

        if not clear_dc_capacity and dc_capacity_kwp is None and site_meta is not None and new_meta and new_meta.get("panelCount") and new_meta.get("panelWatts"):
            new_dc = round((new_meta["panelCount"] * new_meta["panelWatts"]) / 1000.0, 2)

        site_json = json.dumps(new_meta, separators=(",", ":")) if new_meta else None
        cur.execute(
            f"""
            UPDATE accounts
            SET name = {ph}, api_key = {ph}, base_url = {ph}, dc_capacity_kwp = {ph}, array_spec = {ph}, site_meta = {ph}
            WHERE id = {ph} AND workspace_id = {ph}
            """,
            (new_name, new_key, new_url, new_dc, new_spec, site_json, account_id, workspace_id.get()),
        )
        if not cur.rowcount:
            return None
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
            site_meta=new_meta,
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
        cur.execute(f"DELETE FROM accounts WHERE id = {ph} AND workspace_id = {ph}", (account_id, workspace_id.get()))
        deleted = cur.rowcount > 0
        if deleted:
            cur.execute(f"DELETE FROM cleaning_logs WHERE account_id = {ph} AND workspace_id = {ph}", (account_id, workspace_id.get()))
        if mode == "sqlite":
            conn.commit()
        return deleted
    finally:
        conn.close()


def list_cleaning_logs(account_id: str | None = None) -> list[dict[str, Any]]:
    init_storage()
    mode = get_storage_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    with closing(_connect()) as conn:
        cur = conn.cursor()
        if account_id:
            cur.execute(
                f"""
                SELECT id, account_id, cleaned_date, note, created_at
                FROM cleaning_logs
                WHERE workspace_id = {ph} AND account_id = {ph}
                ORDER BY cleaned_date DESC, created_at DESC
                """,
                (scope, account_id),
            )
        else:
            cur.execute(
                f"""
                SELECT id, account_id, cleaned_date, note, created_at
                FROM cleaning_logs
                WHERE workspace_id = {ph}
                ORDER BY cleaned_date DESC, created_at DESC
                """,
                (scope,),
            )
        return [
            {
                "id": r["id"],
                "accountId": r["account_id"],
                "cleanedDate": r["cleaned_date"],
                "note": r["note"],
                "createdAt": r["created_at"],
            }
            for r in cur.fetchall()
        ]


def create_cleaning_log(account_id: str, cleaned_date: str, note: str | None = None) -> dict[str, Any]:
    init_storage()
    mode = get_storage_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    clean_date = cleaned_date.strip()[:10]
    datetime.strptime(clean_date, "%Y-%m-%d")
    clean_note = note.strip()[:160] if note and note.strip() else None
    log_id = f"clean-{uuid.uuid4().hex[:10]}"
    now_iso = datetime.now(timezone.utc).isoformat()
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT 1 FROM accounts WHERE id = {ph} AND workspace_id = {ph}", (account_id, scope))
        if not cur.fetchone():
            raise ValueError("Plant not found in this workspace.")
        cur.execute(
            f"""
            INSERT INTO cleaning_logs (id, workspace_id, account_id, cleaned_date, note, created_at)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (log_id, scope, account_id, clean_date, clean_note, now_iso),
        )
        if mode == "sqlite":
            conn.commit()
    return {
        "id": log_id,
        "accountId": account_id,
        "cleanedDate": clean_date,
        "note": clean_note,
        "createdAt": now_iso,
    }


def delete_cleaning_log(log_id: str) -> bool:
    init_storage()
    mode = get_storage_mode()
    ph = _placeholder(mode)
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(f"DELETE FROM cleaning_logs WHERE id = {ph} AND workspace_id = {ph}", (log_id, workspace_id.get()))
        deleted = cur.rowcount > 0
        if mode == "sqlite":
            conn.commit()
        return deleted


def get_settings() -> dict[str, Any]:
    init_storage()
    conn = _connect()
    try:
        cur = conn.cursor()
        scope = workspace_id.get()
        if scope == OWNER_WORKSPACE:
            cur.execute("SELECT key, value FROM settings")
        else:
            ph = _placeholder(get_storage_mode())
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
            cur.execute(f"DELETE FROM accounts WHERE workspace_id = {ph}", (workspace_id.get(),))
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
    """Validate the existing owner dashboard login."""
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

    return None


def get_login_record(username: str, scope: str | None = None):
    """Resolve a login and its workspace, optionally pinned to a signed session scope."""
    init_storage()
    ph = _placeholder(get_storage_mode())
    with closing(_connect()) as conn:
        cur = conn.cursor()
        if scope in (None, OWNER_WORKSPACE):
            cur.execute(
                f"SELECT username AS email, 'owner' AS id, password_hash FROM users WHERE LOWER(username) = {ph}",
                (username,),
            )
            owner = cur.fetchone()
            if owner or scope == OWNER_WORKSPACE:
                return owner
        cur.execute(f"SELECT id, email, password_hash FROM workspace_users WHERE email = {ph}", (username,))
        member = cur.fetchone()
        return member if member and scope in (None, member["id"]) else None


def workspace_account_count(scope: str) -> int:
    init_storage()
    ph = _placeholder(get_storage_mode())
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT COUNT(*) AS cnt FROM accounts WHERE workspace_id = {ph}", (scope,))
        row = cur.fetchone()
        return int(row["cnt"] if isinstance(row, dict) else row[0])


def upsert_foxess_workspace_login(
    username: str,
    password: str,
    *,
    foxess_api_key: str,
    plant_name: str | None = None,
    base_url: str = "https://www.foxesscloud.com",
    dc_capacity_kwp: float | None = None,
) -> dict[str, Any]:
    """Create or update a FoxESS-backed workspace login and store its plant key if not yet saved."""
    clean_user = (username or "").strip().lower()
    if len(clean_user) < 2 or not password:
        raise ValueError("FoxESS username and password are required.")

    init_storage()
    mode = get_storage_mode()
    ph = _placeholder(mode)
    pw_hash = _hash_password(password)

    with closing(_connect()) as conn, (conn.transaction() if mode == "postgres" else conn):
        cur = conn.cursor()
        cur.execute(
            f"SELECT username AS email, 'owner' AS id, password_hash FROM users WHERE LOWER(username) = {ph}",
            (clean_user,),
        )
        owner = cur.fetchone()
        if owner:
            if not _verify_password(password, owner["password_hash"]):
                raise ValueError("This username is reserved for the owner login. Use Owner / Classic login.")
            record = dict(owner)
        else:
            cur.execute(f"SELECT id, email, password_hash FROM workspace_users WHERE email = {ph}", (clean_user,))
            existing = cur.fetchone()
            if existing:
                cur.execute(
                    f"UPDATE workspace_users SET password_hash = {ph} WHERE id = {ph}",
                    (pw_hash, existing["id"]),
                )
                record = {"id": existing["id"], "email": existing["email"], "password_hash": pw_hash}
            else:
                ws_id = uuid.uuid4().hex
                cur.execute(
                    f"INSERT INTO workspace_users (id, email, password_hash) VALUES ({ph}, {ph}, {ph})",
                    (ws_id, clean_user, pw_hash),
                )
                record = {"id": ws_id, "email": clean_user, "password_hash": pw_hash}

    scope_token = workspace_id.set(record["id"])
    try:
        existing_accounts = list_stored_accounts()
        if foxess_api_key and not any(a.api_key == foxess_api_key.strip() for a in existing_accounts):
            label = (plant_name or "").strip() or clean_user.split("@")[0] or "My FoxESS Plant"
            create_stored_account(
                name=label[:80],
                api_key=foxess_api_key.strip(),
                base_url=base_url,
                dc_capacity_kwp=dc_capacity_kwp,
            )
    finally:
        workspace_id.reset(scope_token)

    return record


def set_workspace_password(scope: str, password: str) -> None:
    ph = _placeholder(get_storage_mode())
    with closing(_connect()) as conn:
        conn.cursor().execute(f"UPDATE workspace_users SET password_hash = {ph} WHERE id = {ph}",
                              (_hash_password(password), scope))
        if get_storage_mode() == "sqlite":
            conn.commit()


def create_email_token(purpose: str, email: str) -> str:
    init_storage()
    ph = _placeholder(get_storage_mode())
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(f"DELETE FROM workspace_email_tokens WHERE expires_at < {ph}", (now,))
        cur.execute(
            f"""INSERT INTO workspace_email_tokens (digest, purpose, email, expires_at)
                VALUES ({ph}, {ph}, {ph}, {ph})""",
            (hashlib.sha256(token.encode()).hexdigest(), purpose, email, now + 1800),
        )
        if get_storage_mode() == "sqlite":
            conn.commit()
    return token


def redeem_email_token(purpose: str, token: str, password: str):
    init_storage()
    mode = get_storage_mode()
    ph = _placeholder(mode)
    with closing(_connect()) as conn, (conn.transaction() if mode == "postgres" else conn):
        cur = conn.cursor()
        cur.execute(
            f"""DELETE FROM workspace_email_tokens WHERE digest = {ph} AND purpose = {ph} AND expires_at >= {ph}
                RETURNING email""",
            (hashlib.sha256(token.encode()).hexdigest(), purpose, int(time.time())),
        )
        row = cur.fetchone()
        if not row:
            return None
        email = row["email"]
        if purpose == "register":
            cur.execute(f"SELECT 1 FROM users WHERE LOWER(username) = {ph}", (email,))
            if cur.fetchone():
                return None
            cur.execute(
                f"""INSERT INTO workspace_users (id, email, password_hash) VALUES ({ph}, {ph}, {ph})
                    ON CONFLICT (email) DO NOTHING RETURNING id, email, password_hash""",
                (uuid.uuid4().hex, email, _hash_password(password)),
            )
        else:
            cur.execute(f"""UPDATE workspace_users SET password_hash = {ph} WHERE email = {ph}
                RETURNING id, email, password_hash""", (_hash_password(password), email))
        result = cur.fetchone()
        if result:
            cur.execute(f"DELETE FROM workspace_email_tokens WHERE purpose = {ph} AND email = {ph}", (purpose, email))
        return result


def upsert_user_credentials(username: str, password: str, *, first_owner: bool = False) -> str:
    """Set the owner login atomically, optionally requiring an uninitialized owner."""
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
    with closing(_connect()) as conn, (conn.transaction() if mode == "postgres" else conn):
        cur = conn.cursor()
        if mode == "postgres":
            cur.execute("LOCK TABLE users IN SHARE ROW EXCLUSIVE MODE")
        else:
            cur.execute("BEGIN IMMEDIATE")
        if first_owner:
            cur.execute("SELECT 1 FROM users LIMIT 1")
            if cur.fetchone():
                raise ValueError("The owner login is already configured.")
        cur.execute(f"SELECT 1 FROM workspace_users WHERE email = {ph}", (clean_user,))
        if cur.fetchone():
            raise ValueError("That username is in use.")
        cur.execute("DELETE FROM users")
        cur.execute(
            f"INSERT INTO users (username, password_hash, updated_at) VALUES ({ph}, {ph}, {ph})",
            (clean_user, pw_hash, now_iso),
        )
    return clean_user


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
