"""Usage records: who caused each FoxESS call and each database-heavy request, added up in memory and saved once a minute.

Rows are keyed by (day, source, plant, reason, detail) and stored in `usage_log` (see storage.py). `build_report` turns the stored rows
into what Settings shows: calls by reason, database cost per screen or job, quota per plant, and warnings. Nothing here serves HTTP.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from threading import Lock
from typing import Any

from analytics import SOLAR_TIMEZONE
from foxess_client import drain_pending_calls
from foxess_gateway import add_call_listener
from storage import add_foxess_usage, add_usage_log, get_foxess_usage, get_usage_log
from weather_client import drain_weather_calls

# FoxESS calls and database work are added up in memory by (day, source, plant, reason, detail) and written once a minute.
FOXESS_DAILY_LIMIT = 1440  # FoxESS allows this many calls per interface per API key per day
_usage_pending: dict[tuple[str, str, str, str, str], dict[str, int]] = {}
_usage_pending_lock = Lock()


def usage_add(key: tuple[str, str, str, str, str], *, n: int = 0, skipped: int = 0, queries: int = 0, ms: int = 0) -> None:
    with _usage_pending_lock:
        row = _usage_pending.setdefault(key, {"n": 0, "skipped": 0, "queries": 0, "ms": 0, "slowest_ms": 0})
        row["n"] += n
        row["skipped"] += skipped
        row["queries"] += queries
        row["ms"] += ms
        row["slowest_ms"] = max(row["slowest_ms"], ms)


def route_reason(path: str) -> str:
    """"user:accounts/{id}/overview": ids collapsed so the same screen always lands in the same row."""
    parts = ["{id}" if any(c.isdigit() for c in seg) else seg for seg in path.removeprefix("/api/").split("/") if seg]
    return "user:" + "/".join(parts)


def record_foxess_event(event: dict[str, Any]) -> None:
    day = datetime.fromtimestamp(event["at"], SOLAR_TIMEZONE).date().isoformat()
    key = (day, "foxess", event["plant"], event["reason"], event["op"])
    if event.get("skipped"):
        usage_add(key, skipped=1)
    else:
        usage_add(key, n=1, ms=event["ms"])


add_call_listener(record_foxess_event)


def record_db_work(reason: str, stats: list[Any], total_ms: float) -> None:
    """One request (or one warmer job): how many database queries it cost and how long it took in total."""
    if not stats[0]:
        return
    day = datetime.now(SOLAR_TIMEZONE).date().isoformat()
    usage_add((day, "db", "", reason, "request"), n=1, queries=int(stats[0]), ms=int(total_ms))


def flush_usage() -> None:
    rows: dict[tuple[str, str, str, str], int] = {}
    for ts, host, label in drain_weather_calls():
        day = datetime.fromtimestamp(ts, SOLAR_TIMEZONE).date().isoformat()
        rows[(day, label, "weather", host)] = rows.get((day, label, "weather", host), 0) + 1
    for ts, path, purpose, plant in drain_pending_calls():
        day = datetime.fromtimestamp(ts, SOLAR_TIMEZONE).date().isoformat()
        key = (day, plant, purpose, path.rsplit("/", 1)[-1])
        rows[key] = rows.get(key, 0) + 1
    add_foxess_usage(rows)
    with _usage_pending_lock:
        pending = dict(_usage_pending)
        _usage_pending.clear()
    add_usage_log(pending)


def usage_flush_loop() -> None:
    while True:
        time.sleep(60)
        try:
            flush_usage()
        except Exception:  # noqa: BLE001
            logging.getLogger("uvicorn.error").exception("usage flush failed")


def build_report(days: int) -> dict[str, Any]:
    """FoxESS calls made by this server, per day, split by why they were made and per plant."""
    flush_usage()
    since = (datetime.now(SOLAR_TIMEZONE).date() - timedelta(days=days - 1)).isoformat()
    rows = get_foxess_usage(since)
    per_day: dict[str, dict[str, Any]] = {}
    for r in rows:
        d = per_day.setdefault(r["day"], {"day": r["day"], "total": 0, "byPurpose": {}, "byPlant": {}, "weather": {}})
        if r["purpose"] == "weather":  # sunlight-provider requests are counted apart from FoxESS calls
            d["weather"][r["plant"]] = d["weather"].get(r["plant"], 0) + r["n"]
            continue
        d["total"] += r["n"]
        d["byPurpose"][r["purpose"]] = d["byPurpose"].get(r["purpose"], 0) + r["n"]
        d["byPlant"][r["plant"]] = d["byPlant"].get(r["plant"], 0) + r["n"]
    # Why: FoxESS calls by the reason that started them, per day, and the database cost per screen or job.
    log = get_usage_log(since)
    today = datetime.now(SOLAR_TIMEZONE).date().isoformat()
    by_reason: dict[str, dict[str, Any]] = {}
    db_by_reason: dict[str, dict[str, Any]] = {}
    today_by_plant_op: dict[tuple[str, str], int] = {}
    for r in log:
        if r["source"] == "foxess":
            row = by_reason.setdefault(r["reason"], {"reason": r["reason"], "calls": 0, "skipped": 0, "ms": 0, "today": 0})
            row["calls"] += r["n"]
            row["skipped"] += r["skipped"]
            row["ms"] += r["ms"]
            if r["day"] == today:
                row["today"] += r["n"]
                today_by_plant_op[(r["plant"], r["detail"])] = today_by_plant_op.get((r["plant"], r["detail"]), 0) + r["n"]
        elif r["source"] == "db":
            row = db_by_reason.setdefault(r["reason"], {"reason": r["reason"], "requests": 0, "queries": 0, "ms": 0, "slowestMs": 0})
            row["requests"] += r["n"]
            row["queries"] += r["queries"]
            row["ms"] += r["ms"]
            row["slowestMs"] = max(row["slowestMs"], r["slowest_ms"])
    # FoxESS limits each interface per key per day: the busiest one decides how close a plant is to its limit.
    quota: dict[str, dict[str, Any]] = {}
    for (plant, op), n in today_by_plant_op.items():
        q = quota.setdefault(plant, {"plant": plant, "busiestCalls": 0, "busiestOp": "", "limit": FOXESS_DAILY_LIMIT})
        if n > q["busiestCalls"]:
            q["busiestCalls"], q["busiestOp"] = n, op
    warnings: list[str] = []
    for q in quota.values():
        q["usedPct"] = round(100 * q["busiestCalls"] / FOXESS_DAILY_LIMIT, 1)
        if q["usedPct"] >= 60:
            warnings.append(f"{q['plant']} has used {q['usedPct']}% of today's FoxESS allowance on '{q['busiestOp']}'.")
    total_today = sum(r["today"] for r in by_reason.values())
    for r in by_reason.values():
        if total_today >= 50 and r["today"] / total_today >= 0.7:
            warnings.append(f"'{r['reason']}' caused {round(100 * r['today'] / total_today)}% of today's FoxESS calls.")
    import local_first

    return {
        "sync": local_first.status(),
        "byReason": sorted(by_reason.values(), key=lambda x: -x["calls"]),
        "db": sorted(db_by_reason.values(), key=lambda x: -x["ms"]),
        "quota": sorted(quota.values(), key=lambda x: -x["usedPct"]),
        "warnings": warnings,
        "days": sorted(per_day.values(), key=lambda x: x["day"], reverse=True),
        "meaning": {
            "reasons": "Who started a request: user:<screen> is a person opening or refreshing a screen, warmer is the background refresher.",
            "today-live": "Today's readings. These change until the day ends, so they are the calls that should keep happening.",
            "past-day": "A finished day or report fetched once and then stored. Should fall to zero once the data is stored.",
            "metadata": "Device list, plant details and quota. Kept in memory for up to an hour.",
        },
    }
