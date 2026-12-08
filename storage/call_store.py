"""The FoxESS call log: one row per call.

Calls for a finished day are kept for good (a few a day, and without them an old day asked again would look new). Calls for today's
readings are the bulk, a couple of thousand a day, so those rows are kept for two weeks.
"""

from __future__ import annotations

import uuid
from contextlib import closing
from typing import Any

from call_log import why_again
from storage.engine import _connect, _engine_mode, _placeholder
from storage.schema import init_storage

COLUMNS = ("id", "at", "day", "plant", "op", "sn", "period", "vars", "past", "reason", "ok", "empty", "requests", "ms", "note", "why")


def add_calls(rows: list[dict[str, Any]]) -> None:
    """Save calls in the order they were made, each marked with why it was asked again (see call_log.why_again)."""
    if not rows:
        return
    try:
        init_storage()
        mode = _engine_mode()
        ph = _placeholder(mode)
        with closing(_connect()) as conn:
            cur = conn.cursor()
            for row in sorted(rows, key=lambda r: r["at"]):
                earlier: list[dict[str, Any]] = []
                if row["past"]:
                    cur.execute(
                        f"SELECT at, op, period, vars, ok, empty, note FROM foxess_calls "
                        f"WHERE plant = {ph} AND sn = {ph} AND past = 1 AND period LIKE {ph}",
                        (row["plant"], row["sn"], f"{row['period']}%"),
                    )
                    earlier = [dict(r) for r in cur.fetchall()]
                full = {**row, "id": uuid.uuid4().hex, "why": why_again(row, earlier)}
                cur.execute(
                    f"INSERT INTO foxess_calls ({', '.join(COLUMNS)}) VALUES ({', '.join([ph] * len(COLUMNS))})",
                    tuple(full[c] for c in COLUMNS),
                )
            if mode == "sqlite":
                conn.commit()
    except Exception:
        pass


def get_calls(day: str) -> list[dict[str, Any]]:
    """Every call made on that day (IST), newest first."""
    try:
        init_storage()
        ph = _placeholder(_engine_mode())
        with closing(_connect()) as conn:
            cur = conn.cursor()
            cur.execute(f"SELECT {', '.join(COLUMNS)} FROM foxess_calls WHERE day = {ph} ORDER BY at DESC", (day,))
            return [dict(r) for r in cur.fetchall()]
    except Exception:
        return []


def drop_live_calls_before(at: int) -> None:
    try:
        init_storage()
        mode = _engine_mode()
        with closing(_connect()) as conn:
            conn.cursor().execute(f"DELETE FROM foxess_calls WHERE past = 0 AND at < {_placeholder(mode)}", (at,))
            if mode == "sqlite":
                conn.commit()
    except Exception:
        pass
