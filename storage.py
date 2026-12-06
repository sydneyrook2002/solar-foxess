"""Persistent storage for FoxESS accounts and app settings (SQLite local or Postgres via DATABASE_URL)."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
from contextvars import ContextVar as _ContextVarEarly
import time
import uuid
from contextvars import ContextVar
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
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
    owner_workspace_id: str = OWNER_WORKSPACE
    primary_sn: str | None = None
    access_role: str = "owner"
    is_primary: bool = False
    # Where the shown details came from: 'owner', 'community' (another user), 'mine' (private to this user) or None.
    site_source: str | None = None
    dc_source: str | None = None
    # For the owner only: details other users suggested that differ from the owner's own and are not yet reviewed.
    suggestion: dict[str, Any] | None = None

    @property
    def can_edit(self) -> bool:
        return self.access_role == "owner"

    @property
    def key_preview(self) -> str:
        if not self.can_edit:
            return "Shared (read-only)"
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

    # 'flush': laid on the roof sheets, so it follows the roof's own (low) slope; 'frame': on a structure with its own angle.
    mounting = str(raw.get("mounting") or "").strip().lower()
    if mounting in ("flush", "frame"):
        clean["mounting"] = mounting

    # Owner's statement that nothing tall shades this roof: the shade tracker uses such plants as its clean reference.
    if raw.get("openRoof") is True:
        clean["openRoof"] = True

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
    """Where the data durably lives: "postgres" when DATABASE_URL is set, else "sqlite"."""
    if _normalized_db_url():
        if psycopg is None:
            raise RuntimeError("DATABASE_URL requires psycopg. Install requirements.txt.")
        return "postgres"
    return "sqlite"


# Set while preparing Neon itself: SQL then targets Postgres even though normal work goes to the local file.
_FORCE_REMOTE: "_ContextVarEarly[bool]" = _ContextVarEarly("force_remote", default=False)


def _engine_mode() -> str:
    """The SQL dialect and database that queries run against right now.

    With local-first storage (DATABASE_URL set) every query runs on the local SQLite file and local_first.py copies writes to
    Neon, so this is "sqlite" even though get_storage_mode() (where data durably lives) is "postgres"."""
    mode = get_storage_mode()
    if mode == "postgres" and not _FORCE_REMOTE.get():
        import local_first

        if local_first.enabled():
            return "sqlite"
    return mode


_pool: list[tuple[Any, float]] = []
_pool_lock = threading.Lock()
_POOL_MAX_IDLE = 8
_POOL_TRUST_SECONDS = 20.0  # an idle connection older than this is tested before use (the server may have dropped it)


# Per-request database cost: [queries, milliseconds]. server.py starts one per request and reports it in response headers, so a slow
# page can be traced to "too many round trips" (each one is ~200 ms from Render to a database in another region).
from contextvars import ContextVar as _ContextVar
DB_STATS: "_ContextVar[list[float] | None]" = _ContextVar("db_stats", default=None)
_stats_lock = threading.Lock()


class _CountingCursor:
    def __init__(self, cur: Any, stats: list[float]) -> None:
        self._cur = cur
        self._stats = stats

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cur, name)

    def __enter__(self) -> "_CountingCursor":
        self._cur.__enter__()
        return self

    def __exit__(self, *exc: Any) -> Any:
        return self._cur.__exit__(*exc)

    def __iter__(self) -> Any:
        return iter(self._cur)

    def _timed(self, fn: Any, *a: Any, **k: Any) -> Any:
        started = time.perf_counter()
        try:
            return fn(*a, **k)
        finally:
            with _stats_lock:
                self._stats[0] += 1
                self._stats[1] += (time.perf_counter() - started) * 1000
                if len(self._stats) > 2 and a:
                    sql = " ".join(str(a[0]).split())[:48]
                    self._stats[2][sql] = self._stats[2].get(sql, 0) + 1

    def execute(self, *a: Any, **k: Any) -> Any:
        self._timed(self._cur.execute, *a, **k)
        return self

    def executemany(self, *a: Any, **k: Any) -> Any:
        self._timed(self._cur.executemany, *a, **k)
        return self


class _PooledConnection:
    """A Postgres connection that goes back to the pool on close() instead of being torn down.

    Opening a connection to a hosted database costs a full network and TLS handshake, which was most of every request's time.
    """

    def __init__(self, conn: Any) -> None:
        object.__setattr__(self, "_conn", conn)
        object.__setattr__(self, "_released", False)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._conn, name)

    def __setattr__(self, name: str, value: Any) -> None:
        setattr(self._conn, name, value)

    def cursor(self, *a: Any, **k: Any) -> Any:
        cur = self._conn.cursor(*a, **k)
        stats = DB_STATS.get()
        return _CountingCursor(cur, stats) if stats is not None else cur

    def __enter__(self) -> Any:
        return self._conn.__enter__()

    def __exit__(self, *exc: Any) -> Any:
        return self._conn.__exit__(*exc)

    def close(self) -> None:
        if self._released:
            return
        object.__setattr__(self, "_released", True)
        conn = self._conn
        try:
            if conn.closed or conn.broken:
                return
            if conn.info.transaction_status != psycopg.pq.TransactionStatus.IDLE:
                conn.rollback()
            conn.autocommit = True
            with _pool_lock:
                if len(_pool) < _POOL_MAX_IDLE:
                    _pool.append((conn, time.monotonic()))
                    return
            conn.close()
        except Exception:  # noqa: BLE001
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


def _open_postgres() -> Any:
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


_outbox_ready: set[str] = set()


def _connect():
    if _engine_mode() == "postgres":
        while True:
            with _pool_lock:
                item = _pool.pop() if _pool else None
            if item is None:
                return _PooledConnection(_open_postgres())
            conn, since = item
            try:
                if conn.closed or conn.broken:
                    continue
                if time.monotonic() - since > _POOL_TRUST_SECONDS:
                    conn.execute("SELECT 1")
                return _PooledConnection(conn)
            except Exception:  # noqa: BLE001 - dropped by the server: discard and try the next one
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(SQLITE_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    if get_storage_mode() == "postgres":  # local-first: queue committed writes for Neon
        import local_first

        if str(SQLITE_PATH) not in _outbox_ready:
            local_first.ensure_local_tables(conn)
            _outbox_ready.add(str(SQLITE_PATH))
        return local_first.wrap(conn)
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
            if get_storage_mode() == "postgres":  # local-first: prepare Neon and pull before anyone is served from the local copy
                import local_first

                if local_first.enabled():
                    mark = local_first.outbox_mark()
                    _initialize_storage()
                    local_first.discard_after(mark)  # set-up and seeding of the local file are not data to send to Neon
                    local_first.start()
                else:
                    _initialize_storage()
            else:
                _initialize_storage()
            _schema_ready = True


def check_storage() -> None:
    init_storage()
    with closing(_connect()) as conn:
        conn.execute("SELECT 1").fetchone()


def _initialize_storage() -> None:
    """Create tables if missing and seed from .env/config env when empty."""
    load_project_env()
    mode = _engine_mode()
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
            cur.execute("ALTER TABLE accounts ADD COLUMN IF NOT EXISTS primary_sn TEXT")
        else:
            cur.execute("PRAGMA table_info(accounts)")
            cols = {r["name"] for r in cur.fetchall()}
            if "array_spec" not in cols:
                cur.execute("ALTER TABLE accounts ADD COLUMN array_spec TEXT")
            if "site_meta" not in cols:
                cur.execute("ALTER TABLE accounts ADD COLUMN site_meta TEXT")
            if "workspace_id" not in cols:
                cur.execute("ALTER TABLE accounts ADD COLUMN workspace_id TEXT NOT NULL DEFAULT 'owner'")
            if "primary_sn" not in cols:
                cur.execute("ALTER TABLE accounts ADD COLUMN primary_sn TEXT")
        # Details any linked user may contribute for a plant nobody (or not the owner) has described. The owner's own
        # fields always win; these only fill gaps and are labelled as unverified.
        for col, typ in (("community_site_meta", "TEXT"), ("community_dc", "DOUBLE PRECISION" if mode == "postgres" else "REAL"),
                         ("community_by", "TEXT"), ("community_at", "TEXT"), ("community_reviewed_at", "TEXT")):
            if mode == "postgres":
                cur.execute(f"ALTER TABLE accounts ADD COLUMN IF NOT EXISTS {col} {typ}")
            else:
                cur.execute("PRAGMA table_info(accounts)")
                if col not in {r["name"] for r in cur.fetchall()}:
                    cur.execute(f"ALTER TABLE accounts ADD COLUMN {col} {typ}")
        cur.execute("""CREATE TABLE IF NOT EXISTS plant_details_history (
            id TEXT PRIMARY KEY, account_id TEXT NOT NULL, workspace_id TEXT NOT NULL,
            site_meta TEXT, dc_kwp DOUBLE PRECISION, created_at TEXT NOT NULL
        )""")
        cur.execute("CREATE INDEX IF NOT EXISTS accounts_workspace_idx ON accounts (workspace_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS accounts_primary_sn_idx ON accounts (primary_sn)")
        cur.execute("""CREATE TABLE IF NOT EXISTS plant_share_invites (
            digest TEXT PRIMARY KEY, account_id TEXT NOT NULL, owner_scope TEXT NOT NULL,
            expires_at BIGINT NOT NULL
        )""")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS user_plant_links (
                workspace_id TEXT NOT NULL,
                account_id TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'viewer',
                alias_name TEXT,
                is_primary INTEGER NOT NULL DEFAULT 0,
                sort_order INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                PRIMARY KEY (workspace_id, account_id)
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS user_plant_links_acc_idx ON user_plant_links (account_id)")
        # A viewer's own notes about a comparison plant (location, tilt, facing, kWp). They never change the owner's record.
        if mode == "postgres":
            cur.execute("ALTER TABLE user_plant_links ADD COLUMN IF NOT EXISTS site_meta_override TEXT")
            cur.execute("ALTER TABLE user_plant_links ADD COLUMN IF NOT EXISTS dc_override DOUBLE PRECISION")
        else:
            cur.execute("PRAGMA table_info(user_plant_links)")
            lcols = {r["name"] for r in cur.fetchall()}
            if "site_meta_override" not in lcols:
                cur.execute("ALTER TABLE user_plant_links ADD COLUMN site_meta_override TEXT")
            if "dc_override" not in lcols:
                cur.execute("ALTER TABLE user_plant_links ADD COLUMN dc_override REAL")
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
            id TEXT PRIMARY KEY, email TEXT UNIQUE NOT NULL, password_hash TEXT NOT NULL,
            auth_source TEXT NOT NULL DEFAULT 'local'
        )""")
        if mode == "postgres":
            cur.execute("ALTER TABLE workspace_users ADD COLUMN IF NOT EXISTS auth_source TEXT NOT NULL DEFAULT 'local'")
        else:
            cur.execute("PRAGMA table_info(workspace_users)")
            if "auth_source" not in {row["name"] for row in cur.fetchall()}:
                cur.execute("ALTER TABLE workspace_users ADD COLUMN auth_source TEXT NOT NULL DEFAULT 'local'")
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
        # Washes are assumed to happen after sunset (clean panels from the next day); a morning wash counts from that day.
        if mode == "postgres":
            cur.execute("ALTER TABLE cleaning_logs ADD COLUMN IF NOT EXISTS wash_time TEXT")
        else:
            cur.execute("PRAGMA table_info(cleaning_logs)")
            if "wash_time" not in {r["name"] for r in cur.fetchall()}:
                cur.execute("ALTER TABLE cleaning_logs ADD COLUMN wash_time TEXT")
        cur.execute("CREATE INDEX IF NOT EXISTS cleaning_logs_ws_idx ON cleaning_logs (workspace_id, account_id, cleaned_date)")
        cur.execute("""
            CREATE TABLE IF NOT EXISTS weather_cache (
                cache_key TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                fetched_at BIGINT NOT NULL
            )
        """)
        # Finished days of inverter readings, kept as they came from FoxESS so a day is only ever fetched once.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS device_history (
                device_sn TEXT NOT NULL,
                day TEXT NOT NULL,
                variable TEXT NOT NULL,
                payload TEXT NOT NULL,
                fetched_at BIGINT NOT NULL,
                PRIMARY KEY (device_sn, day, variable)
            )
        """)
        # How many FoxESS calls were made, per day, plant, purpose and endpoint, so the real spend can be followed over time.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS foxess_usage (
                day TEXT NOT NULL,
                plant TEXT NOT NULL,
                purpose TEXT NOT NULL,
                endpoint TEXT NOT NULL,
                n INTEGER NOT NULL,
                PRIMARY KEY (day, plant, purpose, endpoint)
            )
        """)
        # Why requests happen: one row per day, source (foxess or db), plant, reason and detail (FoxESS operation, or "request").
        # n = requests made, skipped = FoxESS calls avoided, queries and ms = database round trips and time.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS usage_log (
                day TEXT NOT NULL,
                source TEXT NOT NULL,
                plant TEXT NOT NULL,
                reason TEXT NOT NULL,
                detail TEXT NOT NULL,
                n INTEGER NOT NULL DEFAULT 0,
                skipped INTEGER NOT NULL DEFAULT 0,
                queries INTEGER NOT NULL DEFAULT 0,
                ms INTEGER NOT NULL DEFAULT 0,
                slowest_ms INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (day, source, plant, reason, detail)
            )
        """)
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


def _upsert_plant_link(
    cur,
    mode: str,
    scope: str,
    account_id: str,
    *,
    role: str,
    alias_name: str | None = None,
    is_primary: bool = False,
    sort_order: int = 0,
) -> None:
    ph = _placeholder(mode)
    now_iso = datetime.now(timezone.utc).isoformat()
    prim_int = 1 if is_primary else 0
    if mode == "postgres":
        cur.execute(
            f"""
            INSERT INTO user_plant_links (workspace_id, account_id, role, alias_name, is_primary, sort_order, created_at)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            ON CONFLICT (workspace_id, account_id) DO UPDATE SET
                role = CASE WHEN EXCLUDED.role = 'owner' THEN 'owner' ELSE user_plant_links.role END,
                alias_name = COALESCE(EXCLUDED.alias_name, user_plant_links.alias_name),
                is_primary = GREATEST(user_plant_links.is_primary, EXCLUDED.is_primary)
            """,
            (scope, account_id, role, alias_name, prim_int, sort_order, now_iso),
        )
    else:
        cur.execute(
            f"""
            INSERT OR IGNORE INTO user_plant_links (workspace_id, account_id, role, alias_name, is_primary, sort_order, created_at)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (scope, account_id, role, alias_name, prim_int, sort_order, now_iso),
        )
        if role == "owner" or is_primary or alias_name is not None:
            cur.execute(
                f"""
                UPDATE user_plant_links
                SET role = CASE WHEN {ph} = 'owner' THEN 'owner' ELSE role END,
                    alias_name = COALESCE({ph}, alias_name),
                    is_primary = MAX(is_primary, {ph})
                WHERE workspace_id = {ph} AND account_id = {ph}
                """,
                (role, alias_name, prim_int, scope, account_id),
            )


def _sync_missing_owner_links(cur, mode: str, scope: str) -> None:
    ph = _placeholder(mode)
    cur.execute(
        f"""
        SELECT id, sort_order, created_at
        FROM accounts
        WHERE workspace_id = {ph}
          AND NOT EXISTS (
              SELECT 1 FROM user_plant_links l WHERE l.workspace_id = {ph} AND l.account_id = accounts.id
          )
        ORDER BY sort_order ASC, created_at ASC
        """,
        (scope, scope),
    )
    missing = cur.fetchall()
    for idx, row in enumerate(missing):
        _upsert_plant_link(
            cur,
            mode,
            scope,
            row["id"],
            role="owner",
            is_primary=(idx == 0 and int(row["sort_order"] or 0) <= 1),
            sort_order=int(row["sort_order"] or idx + 1),
        )


def _same_value(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return abs(float(a) - float(b)) < 1e-4
    return a == b


def _community_suggestion(r: Any) -> dict[str, Any] | None:
    """What other users described for a plant this user owns, where it differs from the owner's own record.

    Nothing is shown once the owner has reviewed it (accepted, edited to match, or dismissed) unless someone newer changes it."""
    c_meta = normalize_site_meta(r["community_site_meta"]) or {}
    c_dc = r["community_dc"]
    if not c_meta and not c_dc:
        return None
    at, reviewed = r["community_at"], r["community_reviewed_at"]
    if reviewed and (not at or at <= reviewed):
        return None
    own = normalize_site_meta(r["site_meta"]) or {}
    fields: list[dict[str, Any]] = []
    for key, value in c_meta.items():
        if not _same_value(own.get(key), value):
            fields.append({"key": key, "mine": own.get(key), "suggested": value})
    if c_dc and not (r["dc_capacity_kwp"] and _same_value(float(r["dc_capacity_kwp"]), float(c_dc))):
        fields.append({"key": "dcCapacityKwp", "mine": r["dc_capacity_kwp"] or None, "suggested": c_dc})
    return {"at": at, "fields": fields} if fields else None


def resolve_community_suggestion(account_id: str, action: str) -> bool:
    """The owner answers what others suggested. 'accept' makes the suggestion the owner's own record (so everyone who
    compares this plant now follows it); 'dismiss' throws the suggestion away. Returns False if the plant is not this user's."""
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    now_iso = datetime.now(timezone.utc).isoformat()
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(
            f"SELECT site_meta, dc_capacity_kwp, community_site_meta, community_dc FROM accounts WHERE id = {ph} AND workspace_id = {ph}",
            (account_id, scope),
        )
        row = cur.fetchone()
        if not row:
            return False
        if action == "accept":
            own = normalize_site_meta(row["site_meta"]) or {}
            merged = {**own, **(normalize_site_meta(row["community_site_meta"]) or {})}
            dc = row["community_dc"] or row["dc_capacity_kwp"]
            cur.execute(
                f"UPDATE accounts SET site_meta = {ph}, dc_capacity_kwp = {ph}, community_reviewed_at = {ph} WHERE id = {ph}",
                (json.dumps(merged, separators=(",", ":")) if merged else None, dc, now_iso, account_id),
            )
        else:
            cur.execute(
                f"UPDATE accounts SET community_site_meta = NULL, community_dc = NULL, community_by = NULL, community_reviewed_at = {ph} WHERE id = {ph}",
                (now_iso, account_id),
            )
        conn.commit()
    return True


def list_stored_accounts() -> list[StoredAccount]:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    conn = _connect()
    try:
        cur = conn.cursor()
        _sync_missing_owner_links(cur, mode, scope)
        cur.execute(
            f"""
            SELECT a.id, a.name, a.api_key, a.base_url, a.dc_capacity_kwp, a.sort_order,
                   a.array_spec, a.site_meta, a.workspace_id AS owner_workspace_id, a.primary_sn,
                   l.role AS link_role, l.alias_name, l.is_primary, l.sort_order AS link_order,
                   l.site_meta_override, l.dc_override,
                   a.community_site_meta, a.community_dc, a.community_at, a.community_reviewed_at
            FROM accounts a
            JOIN user_plant_links l ON l.account_id = a.id
            WHERE l.workspace_id = {ph}
            ORDER BY l.is_primary DESC, CASE WHEN a.workspace_id = {ph} THEN 0 ELSE 1 END,
                     l.sort_order ASC, a.sort_order ASC, a.created_at ASC
            """,
            (scope, scope),
        )
        rows = cur.fetchall()
        if mode == "sqlite":
            conn.commit()
        def _details(r):
            """Effective (site meta, kWp, site source, kWp source): this user's own > the owner's > other users'."""
            owner_meta = normalize_site_meta(r["site_meta"])
            shared_meta = normalize_site_meta(r["community_site_meta"])
            meta = {**(shared_meta or {}), **(owner_meta or {})} or None
            site_src = "owner" if owner_meta else "community" if shared_meta else None
            dc = r["dc_capacity_kwp"] or r["community_dc"] or None
            dc_src = "owner" if r["dc_capacity_kwp"] else "community" if r["community_dc"] else None
            if r["owner_workspace_id"] != scope:
                mine = normalize_site_meta(r["site_meta_override"])
                if mine:
                    meta, site_src = {**(meta or {}), **mine}, "mine"
                if r["dc_override"]:
                    dc, dc_src = r["dc_override"], "mine"
            return meta, dc, site_src, dc_src

        details = {r["id"]: _details(r) for r in rows}
        suggestions = {r["id"]: _community_suggestion(r) if r["owner_workspace_id"] == scope else None for r in rows}
        return [
            StoredAccount(
                id=r["id"],
                name=(r["alias_name"] or r["name"]) if r["owner_workspace_id"] != scope else r["name"],
                api_key=r["api_key"],
                base_url=r["base_url"],
                dc_capacity_kwp=details[r["id"]][1],
                sort_order=int(r["link_order"] or r["sort_order"] or 0),
                array_spec=r["array_spec"],
                site_meta=details[r["id"]][0],
                site_source=details[r["id"]][2],
                dc_source=details[r["id"]][3],
                suggestion=suggestions[r["id"]],
                owner_workspace_id=r["owner_workspace_id"],
                primary_sn=r["primary_sn"],
                access_role="owner" if r["owner_workspace_id"] == scope else (r["link_role"] or "viewer"),
                is_primary=bool(r["is_primary"]),
            )
            for r in rows
        ]
    finally:
        conn.close()


def set_link_overrides(account_id: str, *, site_meta: dict[str, Any] | None, dc_capacity_kwp: float | None) -> bool:
    """Save this user's own details for a plant they only view. Passing None clears that override."""
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    meta = normalize_site_meta(site_meta)
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(
            f"UPDATE user_plant_links SET site_meta_override = {ph}, dc_override = {ph} WHERE workspace_id = {ph} AND account_id = {ph}",
            (json.dumps(meta) if meta else None, dc_capacity_kwp, workspace_id.get(), account_id),
        )
        changed = cur.rowcount > 0
        conn.commit()
        return changed


COMMUNITY_LOCK_HOURS = 24


def contribute_plant_details(
    account_id: str,
    *,
    site_meta: dict[str, Any] | None,
    dc_capacity_kwp: float | None,
    clear_site_meta: bool = False,
    clear_dc: bool = False,
) -> str | None:
    """A linked (non-owner) user describes a plant.

    A field the owner has not filled in goes to the shared record, so every user comparing that inverter benefits,
    labelled as coming from another user. A field the owner already filled in, or one edited by someone else in the
    last day, is saved as this user's private override instead. Returns 'shared', 'private', 'locked' (private
    because of the daily limit) or None when the plant is not linked to this user.
    """
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    new_meta = None if clear_site_meta else normalize_site_meta(site_meta)
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(
            f"""SELECT a.site_meta, a.dc_capacity_kwp, a.community_site_meta, a.community_dc, a.community_by, a.community_at,
                       a.workspace_id AS owner_ws, l.site_meta_override, l.dc_override
                FROM accounts a JOIN user_plant_links l ON l.account_id = a.id
                WHERE a.id = {ph} AND l.workspace_id = {ph}""",
            (account_id, scope),
        )
        row = cur.fetchone()
        if not row or row["owner_ws"] == scope:
            return None
        locked = False
        if row["community_by"] and row["community_by"] != scope and row["community_at"]:
            try:
                age = datetime.now(timezone.utc) - datetime.fromisoformat(row["community_at"])
                locked = age < timedelta(hours=COMMUNITY_LOCK_HOURS)
            except ValueError:
                locked = False
        owner_has_site = bool(normalize_site_meta(row["site_meta"]))
        owner_has_dc = bool(row["dc_capacity_kwp"])
        share_site = not owner_has_site and not locked
        share_dc = not owner_has_dc and not locked

        c_meta, c_dc = row["community_site_meta"], row["community_dc"]
        o_meta, o_dc = row["site_meta_override"], row["dc_override"]
        wrote_shared = False
        if clear_site_meta:
            o_meta = None
            if row["community_by"] == scope:
                c_meta, wrote_shared = None, True
        elif new_meta is not None:
            if share_site:
                c_meta, o_meta, wrote_shared = json.dumps(new_meta, separators=(",", ":")), None, True
            else:
                # Keep only what differs from the owner's record, so later changes by the owner still show through.
                owner_meta = normalize_site_meta(row["site_meta"]) or {}
                diff = {k: v for k, v in new_meta.items() if owner_meta.get(k) != v}
                o_meta = json.dumps(diff, separators=(",", ":")) if diff else None
        if clear_dc:
            o_dc = None
            if row["community_by"] == scope:
                c_dc, wrote_shared = None, True
        elif dc_capacity_kwp is not None:
            if share_dc:
                c_dc, o_dc, wrote_shared = dc_capacity_kwp, None, True
            else:
                o_dc = None if owner_has_dc and abs(dc_capacity_kwp - float(row["dc_capacity_kwp"])) < 1e-9 else dc_capacity_kwp

        now_iso = datetime.now(timezone.utc).isoformat()
        if wrote_shared:
            cur.execute(
                f"UPDATE accounts SET community_site_meta = {ph}, community_dc = {ph}, community_by = {ph}, community_at = {ph} WHERE id = {ph}",
                (c_meta, c_dc, scope, now_iso, account_id),
            )
            cur.execute(
                f"INSERT INTO plant_details_history (id, account_id, workspace_id, site_meta, dc_kwp, created_at) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph})",
                (f"pdh-{uuid.uuid4().hex[:10]}", account_id, scope, c_meta, c_dc, now_iso),
            )
        cur.execute(
            f"UPDATE user_plant_links SET site_meta_override = {ph}, dc_override = {ph} WHERE workspace_id = {ph} AND account_id = {ph}",
            (o_meta, o_dc, scope, account_id),
        )
        conn.commit()
    return "shared" if wrote_shared else "locked" if locked else "private"


def update_account_primary_sn(account_id: str, primary_sn: str | None) -> None:
    clean_sn = (primary_sn or "").strip()
    if not clean_sn:
        return
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(
            f"UPDATE accounts SET primary_sn = {ph} WHERE id = {ph} AND (primary_sn IS NULL OR primary_sn = '')",
            (clean_sn, account_id),
        )
        if mode == "sqlite":
            conn.commit()


def create_or_link_stored_account(
    name: str,
    api_key: str,
    base_url: str = "https://www.foxesscloud.com",
    dc_capacity_kwp: float | None = None,
    array_spec: str | None = None,
    site_meta: dict[str, Any] | None = None,
    *,
    primary_sn: str | None = None,
    for_comparison: bool = False,
    is_primary: bool = False,
    claim_by_sn: bool = False,
) -> StoredAccount:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    clean_name = name.strip()
    clean_key = api_key.strip()
    clean_url = base_url.strip().rstrip("/") or "https://www.foxesscloud.com"
    clean_sn = (primary_sn or "").strip() or None
    now_iso = datetime.now(timezone.utc).isoformat()

    conn = _connect()
    try:
        if mode == "postgres":
            conn.autocommit = False
        cur = conn.cursor()
        if mode == "postgres" and clean_sn:
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (clean_sn,))
        existing = None
        if clean_sn and (for_comparison or claim_by_sn):
            cur.execute(
                f"SELECT * FROM accounts WHERE primary_sn = {ph} ORDER BY created_at ASC LIMIT 1",
                (clean_sn,),
            )
            existing = cur.fetchone()
        if not existing:
            cur.execute(
                f"SELECT * FROM accounts WHERE api_key = {ph} ORDER BY created_at ASC LIMIT 1",
                (clean_key,),
            )
            existing = cur.fetchone()

        if existing:
            acc_id = existing["id"]
            owner_ws = existing["workspace_id"]
            should_claim = claim_by_sn and (owner_ws == OWNER_WORKSPACE or owner_ws.startswith("unclaimed:") or owner_ws == scope)
            if should_claim and owner_ws != scope:
                if owner_ws == OWNER_WORKSPACE:
                    _upsert_plant_link(
                        cur,
                        mode,
                        OWNER_WORKSPACE,
                        acc_id,
                        role="viewer",
                        is_primary=False,
                        sort_order=int(existing["sort_order"] or 0),
                    )
                    cur.execute(
                        f"UPDATE user_plant_links SET role = 'viewer', is_primary = 0 WHERE workspace_id = {ph} AND account_id = {ph}",
                        (OWNER_WORKSPACE, acc_id),
                    )
                cur.execute(
                    f"UPDATE accounts SET workspace_id = {ph}, api_key = {ph} WHERE id = {ph}",
                    (scope, clean_key, acc_id),
                )
                owner_ws = scope
            elif owner_ws == scope and clean_key and existing["api_key"] != clean_key:
                cur.execute(f"UPDATE accounts SET api_key = {ph} WHERE id = {ph}", (clean_key, acc_id))

            if clean_sn and not existing["primary_sn"]:
                cur.execute(f"UPDATE accounts SET primary_sn = {ph} WHERE id = {ph}", (clean_sn, acc_id))

            cur.execute(f"SELECT COALESCE(MAX(sort_order), 0) AS max_ord FROM user_plant_links WHERE workspace_id = {ph}", (scope,))
            ord_row = cur.fetchone()
            next_link_ord = int((ord_row["max_ord"] if isinstance(ord_row, dict) else ord_row[0]) or 0) + 1
            role = "owner" if owner_ws == scope else "viewer"
            alias = clean_name if (role == "viewer" and clean_name and clean_name != existing["name"]) else None
            _upsert_plant_link(
                cur,
                mode,
                scope,
                acc_id,
                role=role,
                alias_name=alias,
                is_primary=is_primary and role == "owner",
                sort_order=next_link_ord,
            )
            conn.commit()
            return StoredAccount(
                id=acc_id,
                name=alias or existing["name"],
                api_key=existing["api_key"],
                base_url=existing["base_url"],
                dc_capacity_kwp=existing["dc_capacity_kwp"],
                sort_order=next_link_ord,
                array_spec=existing["array_spec"],
                site_meta=normalize_site_meta(existing["site_meta"]),
                owner_workspace_id=owner_ws,
                primary_sn=clean_sn or existing["primary_sn"],
                access_role=role,
                is_primary=is_primary and role == "owner",
            )

        cur.execute("SELECT COALESCE(MAX(sort_order), 0) AS max_ord FROM accounts")
        row = cur.fetchone()
        next_order = int((row["max_ord"] if isinstance(row, dict) else row[0]) or 0) + 1
        acc_id = f"plant-{uuid.uuid4().hex[:8]}"
        clean_meta = normalize_site_meta(site_meta) if not for_comparison else None
        site_json = json.dumps(clean_meta, separators=(",", ":")) if clean_meta else None
        clean_spec = None if for_comparison else ((array_spec.strip() if array_spec and array_spec.strip() else None) or format_array_spec(clean_meta))
        eff_dc = dc_capacity_kwp
        if eff_dc is None and clean_meta and clean_meta.get("panelCount") and clean_meta.get("panelWatts"):
            eff_dc = round((clean_meta["panelCount"] * clean_meta["panelWatts"]) / 1000.0, 2)
        owner_ws = (
            f"unclaimed:{clean_sn or uuid.uuid4().hex[:8]}"
            if for_comparison
            else scope
        )
        link_role = "viewer" if for_comparison else "owner"

        cur.execute(
            f"""
            INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at, array_spec, site_meta, workspace_id, primary_sn)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (acc_id, clean_name, clean_key, clean_url, eff_dc, next_order, now_iso, clean_spec, site_json, owner_ws, clean_sn),
        )
        cur.execute(f"SELECT COALESCE(MAX(sort_order), 0) AS max_ord FROM user_plant_links WHERE workspace_id = {ph}", (scope,))
        ord_row = cur.fetchone()
        link_ord = int((ord_row["max_ord"] if isinstance(ord_row, dict) else ord_row[0]) or 0) + 1
        _upsert_plant_link(
            cur,
            mode,
            scope,
            acc_id,
            role=link_role,
            is_primary=is_primary and link_role == "owner",
            sort_order=link_ord,
        )
        conn.commit()
        return StoredAccount(
            id=acc_id,
            name=clean_name,
            api_key=clean_key,
            base_url=clean_url,
            dc_capacity_kwp=eff_dc,
            sort_order=link_ord,
            array_spec=clean_spec,
            site_meta=clean_meta,
            owner_workspace_id=owner_ws,
            primary_sn=clean_sn,
            access_role=link_role,
            is_primary=is_primary and link_role == "owner",
        )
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
    return create_or_link_stored_account(
        name=name,
        api_key=api_key,
        base_url=base_url,
        dc_capacity_kwp=dc_capacity_kwp,
        array_spec=array_spec,
        site_meta=site_meta,
    )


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
    mode = _engine_mode()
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
            owner_workspace_id=workspace_id.get(),
            access_role="owner",
        )
    finally:
        conn.close()


def delete_or_unlink_stored_account(account_id: str) -> str | None:
    """Owner deletes canonical plant + links/logs; comparison viewer only unlinks their view."""
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    conn = _connect()
    try:
        if mode == "postgres":
            conn.autocommit = False
        cur = conn.cursor()
        cur.execute(f"DELETE FROM accounts WHERE id = {ph} AND workspace_id = {ph}", (account_id, scope))
        if cur.rowcount > 0:
            cur.execute(f"DELETE FROM user_plant_links WHERE account_id = {ph}", (account_id,))
            cur.execute(f"DELETE FROM cleaning_logs WHERE account_id = {ph}", (account_id,))
            conn.commit()
            return "deleted"
        cur.execute(f"DELETE FROM user_plant_links WHERE workspace_id = {ph} AND account_id = {ph}", (scope, account_id))
        unlinked = cur.rowcount > 0
        conn.commit()
        return "unlinked" if unlinked else None
    finally:
        conn.close()


def delete_stored_account(account_id: str) -> bool:
    return delete_or_unlink_stored_account(account_id) is not None


def list_cleaning_logs(account_id: str | None = None) -> list[dict[str, Any]]:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    with closing(_connect()) as conn:
        cur = conn.cursor()
        _sync_missing_owner_links(cur, mode, scope)
        if account_id:
            cur.execute(
                f"""
                SELECT c.id, c.account_id, c.cleaned_date, c.note, c.wash_time, c.created_at
                FROM cleaning_logs c
                JOIN user_plant_links l ON l.account_id = c.account_id AND l.workspace_id = {ph}
                WHERE c.account_id = {ph}
                ORDER BY c.cleaned_date DESC, c.created_at DESC
                """,
                (scope, account_id),
            )
        else:
            cur.execute(
                f"""
                SELECT c.id, c.account_id, c.cleaned_date, c.note, c.wash_time, c.created_at
                FROM cleaning_logs c
                JOIN user_plant_links l ON l.account_id = c.account_id AND l.workspace_id = {ph}
                ORDER BY c.cleaned_date DESC, c.created_at DESC
                """,
                (scope,),
            )
        rows = cur.fetchall()
        if mode == "sqlite":
            conn.commit()
        return [
            {
                "id": r["id"],
                "accountId": r["account_id"],
                "cleanedDate": r["cleaned_date"],
                "note": r["note"],
                "washTime": r["wash_time"] if r["wash_time"] == "morning" else "evening",
                "createdAt": r["created_at"],
            }
            for r in rows
        ]


def create_cleaning_log(account_id: str, cleaned_date: str, note: str | None = None, wash_time: str = "evening") -> dict[str, Any]:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    clean_date = cleaned_date.strip()[:10]
    datetime.strptime(clean_date, "%Y-%m-%d")
    clean_note = note.strip()[:160] if note and note.strip() else None
    wash_time = "morning" if wash_time == "morning" else "evening"
    log_id = f"clean-{uuid.uuid4().hex[:10]}"
    now_iso = datetime.now(timezone.utc).isoformat()
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT 1 FROM accounts WHERE id = {ph} AND workspace_id = {ph}", (account_id, scope))
        if not cur.fetchone():
            raise ValueError("Plant not found in this workspace.")
        cur.execute(
            f"""
            INSERT INTO cleaning_logs (id, workspace_id, account_id, cleaned_date, note, wash_time, created_at)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (log_id, scope, account_id, clean_date, clean_note, wash_time, now_iso),
        )
        if mode == "sqlite":
            conn.commit()
    return {
        "id": log_id,
        "accountId": account_id,
        "cleanedDate": clean_date,
        "note": clean_note,
        "washTime": wash_time,
        "createdAt": now_iso,
    }


def delete_cleaning_log(log_id: str) -> bool:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            DELETE FROM cleaning_logs
            WHERE id = {ph}
              AND (
                account_id IN (SELECT id FROM accounts WHERE workspace_id = {ph})
                OR account_id IN (SELECT account_id FROM user_plant_links WHERE workspace_id = {ph} AND role = 'owner')
                OR workspace_id = {ph}
              )
            """,
            (log_id, scope, scope, scope),
        )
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


def get_login_record(username: str, scope: str | None = None):
    """Resolve a login and its workspace, optionally pinned to a signed session scope."""
    init_storage()
    ph = _placeholder(_engine_mode())
    with closing(_connect()) as conn:
        cur = conn.cursor()
        if scope in (None, OWNER_WORKSPACE):
            cur.execute(
                f"SELECT username AS email, 'owner' AS id, password_hash, 'local' AS auth_source FROM users WHERE LOWER(username) = {ph}",
                (username,),
            )
            owner = cur.fetchone()
            if owner or scope == OWNER_WORKSPACE:
                return owner
        cur.execute(f"SELECT id, email, password_hash, auth_source FROM workspace_users WHERE email = {ph}", (username,))
        member = cur.fetchone()
        return member if member and scope in (None, member["id"]) else None


def workspace_account_count(scope: str) -> int:
    init_storage()
    ph = _placeholder(_engine_mode())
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
    primary_sn: str | None = None,
) -> dict[str, Any]:
    """Create or update a FoxESS-backed workspace login and claim/link its canonical plant."""
    clean_user = (username or "").strip().lower()
    if len(clean_user) < 2 or not password:
        raise ValueError("FoxESS username and password are required.")

    init_storage()
    mode = _engine_mode()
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
                raise ValueError("This username belongs to the existing deployment owner. Sign in with the FoxCloud password you used before.")
            record = dict(owner)
        else:
            cur.execute(f"SELECT id, email, password_hash FROM workspace_users WHERE email = {ph}", (clean_user,))
            existing = cur.fetchone()
            if existing:
                cur.execute(
                    f"UPDATE workspace_users SET password_hash = {ph}, auth_source = 'foxess' WHERE id = {ph}",
                    (pw_hash, existing["id"]),
                )
                record = {"id": existing["id"], "email": existing["email"], "password_hash": pw_hash}
            else:
                ws_id = uuid.uuid4().hex
                cur.execute(
                    f"INSERT INTO workspace_users (id, email, password_hash, auth_source) VALUES ({ph}, {ph}, {ph}, 'foxess')",
                    (ws_id, clean_user, pw_hash),
                )
                record = {"id": ws_id, "email": clean_user, "password_hash": pw_hash}

    scope_token = workspace_id.set(record["id"])
    try:
        if foxess_api_key:
            label = (plant_name or "").strip() or clean_user.split("@")[0] or "My FoxESS Plant"
            create_or_link_stored_account(
                name=label[:80],
                api_key=foxess_api_key.strip(),
                base_url=base_url,
                dc_capacity_kwp=dc_capacity_kwp,
                primary_sn=primary_sn,
                for_comparison=False,
                is_primary=True,
                claim_by_sn=True,
            )
    finally:
        workspace_id.reset(scope_token)

    return record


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
        mode = _engine_mode()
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


# ---- Sunlight data cache shared by every plant, so a rate-limited weather API never blanks the dashboard ----
def get_weather_cache(cache_key: str) -> tuple[dict[str, Any], int] | None:
    try:
        init_storage()
        ph = _placeholder(_engine_mode())
        with closing(_connect()) as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT payload, fetched_at FROM weather_cache WHERE cache_key = {ph}", (cache_key,))
            row = cur.fetchone()
        if not row:
            return None
        payload = row["payload"] if isinstance(row, dict) or hasattr(row, "keys") else row[0]
        fetched = row["fetched_at"] if isinstance(row, dict) or hasattr(row, "keys") else row[1]
        return json.loads(payload), int(fetched)
    except Exception:
        return None


def put_weather_cache(cache_key: str, payload: dict[str, Any]) -> None:
    try:
        init_storage()
        mode = _engine_mode()
        ph = _placeholder(mode)
        with closing(_connect()) as conn:
            cur = conn.cursor()
            # One statement (cache_key is the primary key) instead of a delete and an insert: half the round trips.
            cur.execute(
                f"INSERT INTO weather_cache (cache_key, payload, fetched_at) VALUES ({ph}, {ph}, {ph}) "
                "ON CONFLICT (cache_key) DO UPDATE SET payload = excluded.payload, fetched_at = excluded.fetched_at",
                (cache_key, json.dumps(payload), int(time.time())),
            )
            if mode == "sqlite":
                conn.commit()
    except Exception:
        pass


# ---- Finished days of inverter readings, so each past day is fetched from FoxESS once and then read from here ----
def _pack_series(series: dict[str, Any]) -> str:
    import base64
    import zlib
    return base64.b64encode(zlib.compress(json.dumps(series, separators=(",", ":")).encode("utf8"), 6)).decode("ascii")


def _unpack_series(text: str) -> dict[str, Any]:
    import base64
    import zlib
    return json.loads(zlib.decompress(base64.b64decode(text)).decode("utf8"))


def get_history_day(device_sn: str, day: str, variables: list[str]) -> dict[str, tuple[dict[str, Any], int]]:
    """variable -> (series, fetched_at epoch seconds) for the variables stored for this device and day."""
    if not variables:
        return {}
    try:
        init_storage()
        ph = _placeholder(_engine_mode())
        marks = ",".join([ph] * len(variables))
        with closing(_connect()) as conn:
            cur = conn.cursor()
            cur.execute(
                f"SELECT variable, payload, fetched_at FROM device_history WHERE device_sn = {ph} AND day = {ph} AND variable IN ({marks})",
                (device_sn, day, *variables),
            )
            rows = cur.fetchall()
        return {r["variable"]: (_unpack_series(r["payload"]), int(r["fetched_at"])) for r in rows}
    except Exception:
        return {}


def get_history_days(device_sn: str, days: list[str], variables: list[str]) -> dict[str, dict[str, tuple[dict[str, Any], int]]]:
    """day -> variable -> (series, fetched_at) for several days of one device in a single round trip."""
    if not variables or not days:
        return {}
    try:
        init_storage()
        ph = _placeholder(_engine_mode())
        vmarks = ",".join([ph] * len(variables))
        dmarks = ",".join([ph] * len(days))
        with closing(_connect()) as conn:
            cur = conn.cursor()
            cur.execute(
                f"SELECT day, variable, payload, fetched_at FROM device_history WHERE device_sn = {ph} AND day IN ({dmarks}) AND variable IN ({vmarks})",
                (device_sn, *days, *variables),
            )
            rows = cur.fetchall()
        out: dict[str, dict[str, tuple[dict[str, Any], int]]] = {}
        for r in rows:
            out.setdefault(r["day"], {})[r["variable"]] = (_unpack_series(r["payload"]), int(r["fetched_at"]))
        return out
    except Exception:
        return {}


def put_history_day(device_sn: str, day: str, series_by_variable: dict[str, dict[str, Any]]) -> None:
    """Keep every variable FoxESS returned for this day (an empty series too, so a quiet variable is not asked for again)."""
    if not series_by_variable:
        return
    try:
        init_storage()
        mode = _engine_mode()
        ph = _placeholder(mode)
        now = int(time.time())
        with closing(_connect()) as conn:
            cur = conn.cursor()
            variables = list(series_by_variable)
            marks = ",".join([ph] * len(variables))
            # Two round trips however many variables: one delete, one batched insert (a trip to the database costs ~200 ms from Render).
            cur.execute(f"DELETE FROM device_history WHERE device_sn = {ph} AND day = {ph} AND variable IN ({marks})", (device_sn, day, *variables))
            cur.executemany(
                f"INSERT INTO device_history (device_sn, day, variable, payload, fetched_at) VALUES ({ph}, {ph}, {ph}, {ph}, {ph})",
                [(device_sn, day, v, _pack_series(series_by_variable[v]), now) for v in variables],
            )
            if mode == "sqlite":
                conn.commit()
    except Exception:
        pass


def get_weather_cache_many(keys: list[str]) -> dict[str, tuple[dict[str, Any], int]]:
    """Several saved sunlight copies in one round trip."""
    if not keys:
        return {}
    try:
        init_storage()
        ph = _placeholder(_engine_mode())
        marks = ",".join([ph] * len(keys))
        with closing(_connect()) as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT cache_key, payload, fetched_at FROM weather_cache WHERE cache_key IN ({marks})", tuple(keys))
            rows = cur.fetchall()
        return {r["cache_key"]: (json.loads(r["payload"]), int(r["fetched_at"])) for r in rows}
    except Exception:
        return {}


def put_weather_cache_many(items: dict[str, dict[str, Any]]) -> None:
    """Save several sunlight copies over one connection (one delete, one insert batch)."""
    if not items:
        return
    try:
        init_storage()
        mode = _engine_mode()
        ph = _placeholder(mode)
        now = int(time.time())
        keys = list(items)
        marks = ",".join([ph] * len(keys))
        with closing(_connect()) as conn:
            cur = conn.cursor()
            cur.execute(f"DELETE FROM weather_cache WHERE cache_key IN ({marks})", tuple(keys))
            cur.executemany(
                f"INSERT INTO weather_cache (cache_key, payload, fetched_at) VALUES ({ph}, {ph}, {ph})",
                [(k, json.dumps(v), now) for k, v in items.items()],
            )
            if mode == "sqlite":
                conn.commit()
    except Exception:
        pass


def list_workspace_ids() -> list[str]:
    """Every workspace that has plants, so background work can warm each one."""
    try:
        init_storage()
        with closing(_connect()) as conn:
            cur = conn.cursor()
            cur.execute("SELECT DISTINCT workspace_id FROM accounts")
            return [r["workspace_id"] if isinstance(r, dict) or hasattr(r, "keys") else r[0] for r in cur.fetchall()]
    except Exception:
        return []


def add_foxess_usage(rows: dict[tuple[str, str, str, str], int]) -> None:
    """Add counts to the day, plant, purpose and endpoint they belong to."""
    if not rows:
        return
    try:
        init_storage()
        mode = _engine_mode()
        ph = _placeholder(mode)
        with closing(_connect()) as conn:
            cur = conn.cursor()
            for (day, plant, purpose, endpoint), n in rows.items():
                cur.execute(
                    f"INSERT INTO foxess_usage (day, plant, purpose, endpoint, n) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}) "
                    f"ON CONFLICT (day, plant, purpose, endpoint) DO UPDATE SET n = foxess_usage.n + excluded.n",
                    (day, plant, purpose, endpoint, n),
                )
            if mode == "sqlite":
                conn.commit()
    except Exception:
        pass


def get_foxess_usage(since_day: str) -> list[dict[str, Any]]:
    try:
        init_storage()
        ph = _placeholder(_engine_mode())
        with closing(_connect()) as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT day, plant, purpose, endpoint, n FROM foxess_usage WHERE day >= {ph} ORDER BY day DESC", (since_day,))
            return [dict(r) if not isinstance(r, dict) else r for r in cur.fetchall()]
    except Exception:
        return []


def add_usage_log(rows: dict[tuple[str, str, str, str, str], dict[str, int]]) -> None:
    """Add counts keyed by (day, source, plant, reason, detail); each value has n, skipped, queries, ms, slowest_ms."""
    if not rows:
        return
    try:
        init_storage()
        mode = _engine_mode()
        ph = _placeholder(mode)
        with closing(_connect()) as conn:
            cur = conn.cursor()
            for key, v in rows.items():
                cur.execute(
                    f"INSERT INTO usage_log (day, source, plant, reason, detail, n, skipped, queries, ms, slowest_ms) "
                    f"VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}) "
                    f"ON CONFLICT (day, source, plant, reason, detail) DO UPDATE SET n = usage_log.n + excluded.n, "
                    f"skipped = usage_log.skipped + excluded.skipped, queries = usage_log.queries + excluded.queries, "
                    f"ms = usage_log.ms + excluded.ms, "
                    f"slowest_ms = CASE WHEN excluded.slowest_ms > usage_log.slowest_ms THEN excluded.slowest_ms ELSE usage_log.slowest_ms END",
                    (*key, v.get("n", 0), v.get("skipped", 0), v.get("queries", 0), v.get("ms", 0), v.get("slowest_ms", 0)),
                )
            if mode == "sqlite":
                conn.commit()
    except Exception:
        pass


def get_usage_log(since_day: str) -> list[dict[str, Any]]:
    try:
        init_storage()
        ph = _placeholder(_engine_mode())
        with closing(_connect()) as conn:
            cur = conn.cursor()
            cur.execute(
                f"SELECT day, source, plant, reason, detail, n, skipped, queries, ms, slowest_ms FROM usage_log WHERE day >= {ph} ORDER BY day DESC",
                (since_day,),
            )
            return [dict(r) if not isinstance(r, dict) else r for r in cur.fetchall()]
    except Exception:
        return []
