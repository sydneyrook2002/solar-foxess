"""Local-first storage: every read and write hits the local SQLite file; Neon (Postgres) is the durable copy.

    request -> SQLite (about 1 ms)  --writes also go to an outbox-->  background worker  -->  Neon (batched, one transaction)
    fresh start (empty disk, new deploy) -> bulk pull of every table from Neon, then serve from SQLite

Why: each Neon round trip from Render costs about 200 ms, so a page that needs 30 queries was taking seconds.
Neon stays the source of truth for durability because Render's disk is wiped on every deploy.

Switched on when DATABASE_URL is set (turn it off with SOLAR_LOCAL_FIRST=0). Without DATABASE_URL the app is plain SQLite as before.

Moving parts (all in this file):
    enabled()          is local-first active
    wrap(conn)         wraps the SQLite connection: write statements are recorded and queued on commit, reads are timed
    flush()            replays queued writes to Neon in order, in one transaction (a poisoned batch is retried one by one)
    hydrate()          replaces the local tables with Neon's rows (only when nothing is waiting to be sent)
    start()/stop()     bootstrap (Neon schema, flush, hydrate) and the sync worker; only a disk with no copy waits for it
    status()           what is waiting, last error, last sync (shown in Settings)
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import sqlite3
import threading
import time
from decimal import Decimal
from typing import Any

_log = logging.getLogger("local_first")
if not _log.handlers:
    _h = logging.StreamHandler()
    _h.setFormatter(logging.Formatter("%(levelname)s:     %(message)s"))
    _log.addHandler(_h)
    _log.setLevel(logging.INFO)
    _log.propagate = False

# Tables copied from Neon on a fresh start, parents first.
SYNC_TABLES = [
    "accounts", "plant_details_history", "plant_share_invites", "user_plant_links", "settings", "users",
    "workspace_settings", "workspace_users", "workspace_email_tokens", "cleaning_logs", "weather_cache",
    "device_history", "foxess_usage", "usage_log", "prediction_log", "foxess_calls",
]
_WRITE_WORDS = {"INSERT", "UPDATE", "DELETE", "REPLACE"}
SYNC_INTERVAL_SECONDS = 3.0

_flush_lock = threading.Lock()
_state_lock = threading.Lock()
_state: dict[str, Any] = {"hydrated": False, "last_sync": None, "last_error": None, "sent": 0, "dead": 0}
_worker: threading.Thread | None = None
_stop = threading.Event()


def enabled() -> bool:
    from storage import engine

    return bool(engine._normalized_db_url()) and os.getenv("SOLAR_LOCAL_FIRST", "1").strip() != "0"


# ---- the wrapper around the local connection ---------------------------------------------------------------------

def _is_write(sql: str) -> bool:
    head = sql.lstrip().split(None, 1)
    return bool(head) and head[0].upper() in _WRITE_WORDS


def _json_default(value: Any) -> Any:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"__b64__": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(f"cannot queue {type(value).__name__}")


def _from_json(value: Any) -> Any:
    if isinstance(value, dict) and "__b64__" in value:
        return base64.b64decode(value["__b64__"])
    return value


class _Cursor:
    def __init__(self, owner: "LocalConnection", cur: sqlite3.Cursor) -> None:
        self._owner = owner
        self._cur = cur

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cur, name)

    def __iter__(self) -> Any:
        return iter(self._cur)

    def __enter__(self) -> "_Cursor":
        return self

    def __exit__(self, *exc: Any) -> None:
        self._cur.close()

    def execute(self, sql: str, params: Any = ()) -> "_Cursor":
        self._owner._run(self._cur.execute, sql, params, many=False)
        return self

    def executemany(self, sql: str, seq: Any) -> "_Cursor":
        rows = [tuple(p) for p in seq]
        self._owner._run(self._cur.executemany, sql, rows, many=True)
        return self


class LocalConnection:
    """sqlite3 connection that queues its committed writes for Neon and feeds the per-request database counters."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self._c = conn
        self._pending: list[tuple[str, Any, bool]] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._c, name)

    def _run(self, fn: Any, sql: str, params: Any, many: bool) -> None:
        from storage import engine

        stats = engine.DB_STATS.get()
        started = time.perf_counter()
        try:
            fn(sql, params)
        finally:
            if stats is not None:
                with engine._stats_lock:
                    stats[0] += 1
                    stats[1] += (time.perf_counter() - started) * 1000
                    if len(stats) > 2:
                        key = " ".join(sql.split())[:48]
                        stats[2][key] = stats[2].get(key, 0) + 1
        if _is_write(sql):
            self._pending.append((sql, params, many))

    def cursor(self) -> _Cursor:
        return _Cursor(self, self._c.cursor())

    def execute(self, sql: str, params: Any = ()) -> _Cursor:
        return self.cursor().execute(sql, params)

    def executemany(self, sql: str, seq: Any) -> _Cursor:
        return self.cursor().executemany(sql, seq)

    def commit(self) -> None:
        if self._pending:
            tx = time.time_ns()
            self._c.executemany(
                "INSERT INTO _outbox (tx, sql, params, many) VALUES (?, ?, ?, ?)",
                [(tx, sql, json.dumps(params, default=_json_default), 1 if many else 0) for sql, params, many in self._pending],
            )
            self._pending = []
        self._c.commit()

    def rollback(self) -> None:
        self._pending = []
        self._c.rollback()

    def close(self) -> None:
        self._pending = []
        self._c.close()

    def __enter__(self) -> "LocalConnection":
        return self

    def __exit__(self, exc_type: Any, *_: Any) -> None:
        if exc_type is None:
            self.commit()
        else:
            self.rollback()


def wrap(conn: sqlite3.Connection) -> LocalConnection:
    return LocalConnection(conn)


def ensure_local_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS _outbox (id INTEGER PRIMARY KEY AUTOINCREMENT, tx INTEGER NOT NULL, sql TEXT NOT NULL, "
        "params TEXT NOT NULL, many INTEGER NOT NULL DEFAULT 0, dead INTEGER NOT NULL DEFAULT 0, error TEXT)"
    )
    conn.commit()


# ---- SQLite SQL -> Postgres SQL ----------------------------------------------------------------------------------

_INSERT_OR = re.compile(r"^\s*INSERT\s+OR\s+(IGNORE|REPLACE)\s+INTO\s+(\w+)\s*\(([^)]*)\)", re.IGNORECASE)
_PRIMARY_KEYS = {"settings": ["key"], "users": ["username"]}


def to_postgres(sql: str) -> str:
    out = sql.replace("%", "%%")
    m = _INSERT_OR.match(out)
    if m:
        kind, table, cols = m.group(1).upper(), m.group(2), [c.strip() for c in m.group(3).split(",")]
        out = re.sub(r"^\s*INSERT\s+OR\s+(IGNORE|REPLACE)\s+INTO", "INSERT INTO", out, count=1, flags=re.IGNORECASE).rstrip().rstrip(";")
        if kind == "IGNORE":
            out += " ON CONFLICT DO NOTHING"
        else:
            keys = _PRIMARY_KEYS.get(table.lower())
            if not keys:
                raise ValueError(f"INSERT OR REPLACE on {table} has no known primary key")
            sets = ", ".join(f"{c} = excluded.{c}" for c in cols if c not in keys)
            out += f" ON CONFLICT ({', '.join(keys)}) DO UPDATE SET {sets}"
    return out.replace("?", "%s")


# ---- sending to Neon ---------------------------------------------------------------------------------------------

def _local() -> sqlite3.Connection:
    from storage import engine

    engine.DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(engine.SQLITE_PATH), timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def outbox_mark() -> int:
    """The newest outbox id right now (0 if empty), so rows created after this point can be told apart from older ones."""
    conn = _local()
    try:
        ensure_local_tables(conn)
        return int(conn.execute("SELECT COALESCE(MAX(id), 0) FROM _outbox").fetchone()[0])
    finally:
        conn.close()


def discard_after(mark: int) -> None:
    """Forget writes queued after `mark`. Used for the local schema set-up and env seeding: Neon prepares and seeds itself,
    and replaying a seed made against an empty local file could duplicate or clash with what Neon already holds."""
    conn = _local()
    try:
        conn.execute("DELETE FROM _outbox WHERE id > ?", (mark,))
        conn.commit()
    finally:
        conn.close()


def pending_count() -> int:
    conn = _local()
    try:
        ensure_local_tables(conn)
        return int(conn.execute("SELECT COUNT(*) FROM _outbox WHERE dead = 0").fetchone()[0])
    finally:
        conn.close()


def _apply(remote: Any, sql: str, params_json: str, many: bool) -> None:
    pg = to_postgres(sql)
    params = json.loads(params_json)
    cur = remote.cursor()
    if many:
        cur.executemany(pg, [tuple(_from_json(v) for v in row) for row in params])
    else:
        cur.execute(pg, tuple(_from_json(v) for v in params))


def _is_data_error(exc: Exception) -> bool:
    import psycopg

    return isinstance(exc, (psycopg.errors.DataError, psycopg.errors.IntegrityError, psycopg.errors.ProgrammingError, ValueError, TypeError))


def flush() -> int:
    """Send queued writes to Neon, oldest first. Returns how many statements were delivered."""
    from storage import engine

    if not enabled():
        return 0
    with _flush_lock:
        local = _local()
        try:
            ensure_local_tables(local)
            rows = local.execute("SELECT id, tx, sql, params, many FROM _outbox WHERE dead = 0 ORDER BY id LIMIT 3000").fetchall()
            if not rows:
                with _state_lock:
                    _state["last_error"] = None
                return 0
            remote = engine._open_postgres()
            try:
                delivered_ids: list[int] = []
                try:
                    with remote.transaction():
                        for r in rows:
                            _apply(remote, r["sql"], r["params"], bool(r["many"]))
                    delivered_ids = [r["id"] for r in rows]
                except Exception as exc:  # noqa: BLE001
                    if not _is_data_error(exc):
                        raise
                    # One bad statement must not block the rest: retry the batch one transaction at a time.
                    by_tx: dict[int, list[Any]] = {}
                    for r in rows:
                        by_tx.setdefault(r["tx"], []).append(r)
                    for tx_rows in by_tx.values():
                        try:
                            with remote.transaction():
                                for r in tx_rows:
                                    _apply(remote, r["sql"], r["params"], bool(r["many"]))
                            delivered_ids += [r["id"] for r in tx_rows]
                        except Exception as inner:  # noqa: BLE001
                            if not _is_data_error(inner):
                                raise
                            _log.error("local_first: dropping a write Neon rejects: %s", inner)
                            local.executemany("UPDATE _outbox SET dead = 1, error = ? WHERE id = ?", [(str(inner)[:300], r["id"]) for r in tx_rows])
                            with _state_lock:
                                _state["dead"] += len(tx_rows)
            finally:
                try:
                    remote.close()
                except Exception:  # noqa: BLE001
                    pass
            if delivered_ids:
                local.executemany("DELETE FROM _outbox WHERE id = ?", [(i,) for i in delivered_ids])
            local.commit()
            with _state_lock:
                _state["sent"] += len(delivered_ids)
                _state["last_sync"] = time.time()
                _state["last_error"] = None
            if delivered_ids:
                _log.info("local_first: sent %d write(s) to Neon", len(delivered_ids))
            return len(delivered_ids)
        except Exception as exc:  # noqa: BLE001 - Neon unreachable: keep everything queued and try again later
            with _state_lock:
                _state["last_error"] = f"{type(exc).__name__}: {exc}"[:200]
            _log.warning("local_first: Neon not reachable, %s", _state["last_error"])
            return 0
        finally:
            local.close()


# ---- pulling from Neon -------------------------------------------------------------------------------------------

def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, bool):
        return int(value)
    return value


def _replay_unsent(local: sqlite3.Connection) -> None:
    """Writes made while the pull was downloading are not in Neon's rows: apply them again on top."""
    for r in local.execute("SELECT sql, params, many FROM _outbox WHERE dead = 0 ORDER BY id").fetchall():
        params = json.loads(r["params"])
        try:
            if r["many"]:
                local.executemany(r["sql"], [tuple(_from_json(v) for v in row) for row in params])
            else:
                local.execute(r["sql"], tuple(_from_json(v) for v in params))
        except sqlite3.IntegrityError:
            pass  # already there


def _has_copy() -> bool:
    """Whether this disk holds a full pull from before, good enough to serve while the next one downloads."""
    conn = _local()
    try:
        return conn.execute("SELECT 1 FROM _hydrated").fetchone() is not None
    except sqlite3.OperationalError:
        return False
    finally:
        conn.close()


def hydrate() -> bool:
    """Replace the local tables with Neon's rows. Never runs while writes are still waiting (they would be wiped)."""
    from storage import engine

    if not enabled():
        return False
    for _ in range(3):
        flush()
        if not pending_count():
            break
    if pending_count():
        _log.warning("local_first: not pulling from Neon yet, writes are still queued")
        return False
    try:
        remote = engine._open_postgres()
    except Exception as exc:  # noqa: BLE001
        with _state_lock:
            _state["last_error"] = f"{type(exc).__name__}: {exc}"[:200]
        return False
    local = _local()
    try:
        started = time.time()
        total = 0
        pulled: dict[str, list[Any]] = {}
        for table in SYNC_TABLES:   # download first, with no lock held: the app keeps reading and writing meanwhile
            cur = remote.cursor()
            cur.execute(f"SELECT * FROM {table}")
            pulled[table] = cur.fetchall()
        sizes = {t: sum(len(v) for row in rows for v in row.values() if isinstance(v, (str, bytes))) for t, rows in pulled.items()}
        local.execute("BEGIN IMMEDIATE")
        for table in SYNC_TABLES:
            rows = pulled[table]
            local_cols = {r["name"] for r in local.execute(f"PRAGMA table_info({table})").fetchall()}
            local.execute(f"DELETE FROM {table}")
            if not rows:
                continue
            cols = [c for c in rows[0].keys() if c in local_cols]
            marks = ",".join("?" for _ in cols)
            local.executemany(
                f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES ({marks})",
                [tuple(_plain(row[c]) for c in cols) for row in rows],
            )
            total += len(rows)
        _replay_unsent(local)
        local.execute("CREATE TABLE IF NOT EXISTS _hydrated (at REAL)")
        local.execute("DELETE FROM _hydrated")
        local.execute("INSERT INTO _hydrated (at) VALUES (?)", (time.time(),))
        local.commit()
        with _state_lock:
            _state["hydrated"] = True
            _state["last_error"] = None
        biggest = ", ".join(f"{t} {n / 1e6:.2f} MB" for t, n in sorted(sizes.items(), key=lambda x: -x[1])[:3] if n)
        _log.info("local_first: pulled %d rows (%.2f MB) from Neon in %.1fs; biggest: %s", total, sum(sizes.values()) / 1e6, time.time() - started, biggest or "none")
        return True
    except Exception as exc:  # noqa: BLE001
        try:
            local.rollback()
        except Exception:  # noqa: BLE001
            pass
        with _state_lock:
            _state["last_error"] = f"hydrate: {type(exc).__name__}: {exc}"[:200]
        _log.warning("local_first: pull from Neon failed, %s", _state["last_error"])
        return False
    finally:
        local.close()
        try:
            remote.close()
        except Exception:  # noqa: BLE001
            pass


# ---- lifecycle ---------------------------------------------------------------------------------------------------

def _bootstrap() -> bool:
    """Neon schema (once), then send anything queued, then pull. False if Neon was not reachable."""
    from storage import engine, schema

    token = engine._FORCE_REMOTE.set(True)
    try:
        schema._initialize_storage()
    except Exception as exc:  # noqa: BLE001
        with _state_lock:
            _state["last_error"] = f"neon schema: {type(exc).__name__}: {exc}"[:200]
        _log.warning("local_first: could not prepare Neon, %s", _state["last_error"])
        return False
    finally:
        engine._FORCE_REMOTE.reset(token)
    return hydrate()


def _worker_loop() -> None:
    hydrated = _state["hydrated"]
    wait = SYNC_INTERVAL_SECONDS if hydrated else 0.0
    while not _stop.wait(wait):
        wait = SYNC_INTERVAL_SECONDS if hydrated else 10.0
        try:
            if not hydrated:
                hydrated = _bootstrap()
            else:
                flush()
        except Exception:  # noqa: BLE001
            _log.exception("local_first: sync loop error")


def start() -> None:
    """Called once after the local schema exists: prepare Neon, pull, and start the sync thread."""
    global _worker
    if not enabled() or (_worker is not None and _worker.is_alive()):
        return
    _stop.clear()
    _state["hydrated"] = False
    if not _has_copy():
        _bootstrap()  # an empty disk (new deploy) has nothing to serve until the pull is done
    # otherwise the worker pulls behind the app, which answers from the local copy meanwhile
    _worker = threading.Thread(target=_worker_loop, daemon=True, name="local-first-sync")
    _worker.start()


def stop() -> None:
    """On shutdown: send what is still queued so a deploy does not lose it."""
    _stop.set()
    flush()


def status() -> dict[str, Any]:
    with _state_lock:
        info = dict(_state)
    try:
        info["pending"] = pending_count() if enabled() else 0
    except Exception:  # noqa: BLE001
        info["pending"] = None
    info["enabled"] = enabled()
    return info
