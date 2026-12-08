"""Saved predictions and how each turned out."""

from __future__ import annotations

import json
import time
from contextlib import closing
from typing import Any

from storage.engine import _connect, _engine_mode, _placeholder, workspace_id
from storage.schema import init_storage

KEY = ("workspace_id", "account_id", "day", "kind", "slot")


def log_prediction(account_id: str, day: str, kind: str, slot: int, said: dict[str, Any], *, replace: bool = False) -> bool:
    """Keep one prediction. The first one for its slot stays, unless `replace` (a verdict that grows through the day): then the
    words change but made_at stays. False if it could not be saved."""
    try:
        init_storage()
        mode = _engine_mode()
        ph = _placeholder(mode)
        then = "DO UPDATE SET said = excluded.said" if replace else "DO NOTHING"
        with closing(_connect()) as conn:
            conn.cursor().execute(
                f"INSERT INTO prediction_log ({', '.join(KEY)}, made_at, said) VALUES ({', '.join([ph] * 7)}) "
                f"ON CONFLICT ({', '.join(KEY)}) {then}",
                (workspace_id.get(), account_id, day, kind, slot, int(time.time()), json.dumps(said, separators=(",", ":"))),
            )
            if mode == "sqlite":
                conn.commit()
        return True
    except Exception:
        return False


def get_predictions(since_day: str) -> list[dict[str, Any]]:
    """This workspace's predictions from that day on, newest first."""
    try:
        init_storage()
        ph = _placeholder(_engine_mode())
        with closing(_connect()) as conn:
            cur = conn.cursor()
            cur.execute(
                f"SELECT account_id, day, kind, slot, made_at, said, outcome FROM prediction_log WHERE workspace_id = {ph} AND day >= {ph} "
                "ORDER BY day DESC, account_id, kind, slot",
                (workspace_id.get(), since_day),
            )
            rows = [dict(r) for r in cur.fetchall()]
        return [{**r, "said": json.loads(r["said"]), "outcome": json.loads(r["outcome"]) if r["outcome"] else None} for r in rows]
    except Exception:
        return []


def save_outcome(row: dict[str, Any], outcome: dict[str, Any]) -> None:
    try:
        init_storage()
        mode = _engine_mode()
        ph = _placeholder(mode)
        with closing(_connect()) as conn:
            conn.cursor().execute(
                f"UPDATE prediction_log SET outcome = {ph} WHERE {' AND '.join(f'{k} = {ph}' for k in KEY)}",
                (json.dumps(outcome, separators=(",", ":")), workspace_id.get(), row["account_id"], row["day"], row["kind"], row["slot"]),
            )
            if mode == "sqlite":
                conn.commit()
    except Exception:
        pass
