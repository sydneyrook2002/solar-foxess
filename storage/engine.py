"""The database connection: where it lives (local SQLite, Neon Postgres), the connection pool, per-request query counting, and the project environment."""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from contextvars import ContextVar
from contextvars import ContextVar as _ContextVar
from contextvars import ContextVar as _ContextVarEarly
from dotenv import load_dotenv
from pathlib import Path
from threading import Lock
from typing import Any

try:
    import psycopg
    from psycopg.rows import dict_row
except ImportError:  # pragma: no cover
    psycopg = None
    dict_row = None


PROJECT_ROOT = Path(__file__).resolve().parent.parent  # the project folder (this file is in storage/)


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
