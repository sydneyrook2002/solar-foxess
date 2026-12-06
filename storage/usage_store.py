"""Saved usage counters: FoxESS calls and the per-reason usage log."""

from __future__ import annotations

from contextlib import closing
from typing import Any

from storage.engine import _connect, _engine_mode, _placeholder
from storage.schema import init_storage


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
