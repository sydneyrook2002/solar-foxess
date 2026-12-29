"""Past days a plant has no saved copy of are fetched from FoxESS behind the screen, one at a time, newest first.

A screen that needs a long window (compare, cleaning, the verdicts) waits only for the few newest days it lacks (see
history_service.days_series); everything older is queued here. Each day goes through history_day_series, so it is saved like any other
finished day and is never fetched twice. When the queue empties (and every ten days on the way) the saved answers worked out from
partial data are dropped, so the next look is made from the whole window.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Any

from analytics import SOLAR_TIMEZONE
from cache import clear_cache
from foxess_gateway import _REASON
from storage import StoredAccount, drop_answers, workspace_id

_log = logging.getLogger("uvicorn.error")

PAUSE_SECONDS = 1.0        # between two calls: the filler is never in a hurry
MAX_TRIES = 3
RETRY_AFTER = 60.0
REFRESH_EVERY = 10         # saved answers are dropped after this many days arrive
SEED_DAYS = 46             # how far back a plant is filled on sign-in

_lock = threading.Lock()
_queue: dict[tuple[str, str, str], dict[str, Any]] = {}   # (workspace, plant id, day) -> entry
_done: dict[tuple[str, str], int] = {}                    # (workspace, plant id) -> days filled in this round
_seeded: set[tuple[str, str, str]] = set()
_worker: threading.Thread | None = None


def enqueue(acc: StoredAccount, sn: str, days: list[str]) -> int:
    """Queue these days of one inverter (those already queued are left alone). Returns how many were new."""
    ws = workspace_id.get()
    added = 0
    with _lock:
        for day in days:
            key = (ws, acc.id, day)
            if key not in _queue:
                _queue[key] = {"acc": acc, "sn": sn, "day": day, "tries": 0, "due": 0.0}
                added += 1
        _start_worker()
    return added


def seed(acc: StoredAccount, sn: str) -> None:
    """Once per process and inverter: queue the last weeks that are not saved yet. A plant that was just added fills in without a screen asking."""
    ws = workspace_id.get()
    mark = (ws, acc.id, sn)
    with _lock:
        if mark in _seeded:
            return
        _seeded.add(mark)
    from history_service import missing_days  # late: history_service imports this module
    today = datetime.now(SOLAR_TIMEZONE).date()
    days = [(today - timedelta(days=i)).isoformat() for i in range(1, SEED_DAYS + 1)]
    try:
        late = missing_days(acc, sn, days, ["generationPower"])
    except Exception:  # noqa: BLE001
        with _lock:
            _seeded.discard(mark)
        return
    if late:
        enqueue(acc, sn, late)


def progress() -> dict[str, Any]:
    """What the screen shows: days still to come for this workspace, in total and per plant."""
    ws = workspace_id.get()
    with _lock:
        left: dict[str, int] = {}
        for (w, plant, _day) in _queue:
            if w == ws:
                left[plant] = left.get(plant, 0) + 1
        done = sum(n for (w, _), n in _done.items() if w == ws)
    return {"left": sum(left.values()), "done": done, "plants": left}


def _start_worker() -> None:
    global _worker
    if _worker is None or not _worker.is_alive():
        _worker = threading.Thread(target=_run, daemon=True, name="history-fill")
        _worker.start()


def _next() -> dict[str, Any] | None:
    """The newest due day, or None when nothing is due (a day that failed waits a minute)."""
    now = time.time()
    with _lock:
        due = [(k, e) for k, e in _queue.items() if e["due"] <= now]
        if not due:
            return None
        key, entry = max(due, key=lambda ke: ke[0][2])
        entry["key"] = key
        return entry


def _run() -> None:
    global _worker
    from diagnostics.variables import HISTORY_VARIABLES
    from history_service import history_day_series
    since_refresh = 0
    while True:
        entry = _next()
        if entry is None:
            with _lock:
                waiting = bool(_queue)
                finished: set[str] = set()
                if not waiting:
                    finished = {k[0] for k in _done}
                    _done.clear()
                    _worker = None
            if not waiting:
                for ws in finished:
                    _drop_partial_answers(ws)
                return
            time.sleep(5)
            continue
        ws = entry["key"][0]
        token, reason = workspace_id.set(ws), _REASON.set("backfill")
        try:
            history_day_series(entry["acc"], entry["sn"], entry["day"], HISTORY_VARIABLES)
            with _lock:
                _queue.pop(entry["key"], None)
                _done[(ws, entry["acc"].id)] = _done.get((ws, entry["acc"].id), 0) + 1
            since_refresh += 1
        except Exception as exc:  # noqa: BLE001
            with _lock:
                entry["tries"] += 1
                if entry["tries"] >= MAX_TRIES:
                    _queue.pop(entry["key"], None)
                    _log.warning("history fill: gave up on %s %s: %s", entry["acc"].id, entry["day"], type(exc).__name__)
                else:
                    entry["due"] = time.time() + RETRY_AFTER * entry["tries"]
        finally:
            workspace_id.reset(token)
            _REASON.reset(reason)
        if since_refresh >= REFRESH_EVERY:
            since_refresh = 0
            _drop_partial_answers(ws)
        time.sleep(PAUSE_SECONDS)


def _drop_partial_answers(ws: str) -> None:
    """Answers worked out while days were missing cover fewer days than they will: drop them so the next look uses everything."""
    token = workspace_id.set(ws)
    try:
        drop_answers(ws)
        clear_cache()
    except Exception:  # noqa: BLE001
        pass
    finally:
        workspace_id.reset(token)
