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
from foxess_gateway import add_call_listener, current_reason, recent_calls
from storage import add_foxess_usage, add_usage_log, get_foxess_usage, get_usage_log
from storage.call_store import add_calls, drop_live_calls_before, get_calls
from weather_http import drain_weather_calls

# FoxESS calls and database work are added up in memory by (day, source, plant, reason, detail) and written once a minute.
FOXESS_DAILY_LIMIT = 1440  # FoxESS allows this many calls per interface per API key per day
_usage_pending: dict[tuple[str, str, str, str, str], dict[str, int]] = {}
_usage_pending_lock = Lock()
LIVE_CALL_DAYS = 14
_calls_pending: list[dict[str, Any]] = []   # one row per FoxESS call, written with the counters
_flush_lock = Lock()
_pruned_on = ""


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


def note_saved(kind: str, plant: str, op: str) -> None:
    """A FoxESS request that was not needed: "database" (answered from what we stored) or "asleep" (inverter off or day done)."""
    day = datetime.now(SOLAR_TIMEZONE).date().isoformat()
    usage_add((day, kind, str(plant), current_reason(), op), skipped=1)


def record_foxess_event(event: dict[str, Any]) -> None:
    day = datetime.fromtimestamp(event["at"], SOLAR_TIMEZONE).date().isoformat()
    key = (day, "foxess", event["plant"], event["reason"], event["op"])
    if event.get("skipped"):
        usage_add(key, skipped=1)
    else:
        sent = event.get("requests", 1)
        if sent:
            row = {"at": int(event["at"]), "day": day, "plant": str(event["plant"]), "op": event["op"], "reason": event["reason"],
                   "past": int(event.get("purpose") == "past-day"), "ok": int(event.get("ok", True)), "empty": int(event.get("empty", False)),
                   "requests": sent, "ms": event["ms"], **{k: event.get(k, "") for k in ("sn", "period", "vars", "note")}}
            with _usage_pending_lock:
                _calls_pending.append(row)
        usage_add(key, n=sent, ms=event["ms"])
        hour = datetime.fromtimestamp(event["at"], SOLAR_TIMEZONE).hour
        usage_add((day, "hour", event["plant"], f"{hour:02d}", "calls"), n=sent)  # shows that FoxESS is left alone once the day is done


add_call_listener(record_foxess_event)


def record_db_work(reason: str, stats: list[Any], total_ms: float) -> None:
    """One request (or one warmer job): how many database queries it cost and how long it took in total."""
    if not stats[0]:
        return
    day = datetime.now(SOLAR_TIMEZONE).date().isoformat()
    usage_add((day, "db", "", reason, "request"), n=1, queries=int(stats[0]), ms=int(total_ms))


def flush_calls() -> None:
    global _pruned_on
    with _flush_lock:
        with _usage_pending_lock:
            calls = list(_calls_pending)
            _calls_pending.clear()
        add_calls(calls)
        today = datetime.now(SOLAR_TIMEZONE).date().isoformat()
        if calls and _pruned_on != today:
            drop_live_calls_before(int(time.time()) - LIVE_CALL_DAYS * 86_400)
            _pruned_on = today


def todays_calls(plants: set[str] | None) -> list[dict[str, Any]]:
    """Today's calls (IST), newest first, only for the plants named."""
    flush_calls()
    rows = get_calls(datetime.now(SOLAR_TIMEZONE).date().isoformat())
    return [{k: v for k, v in r.items() if k not in ("id", "sn", "vars")} for r in rows if plants is None or r["plant"] in plants]


def waste_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """From today's calls: how many requests were wasted, per plant, and what was asked more than once."""
    by_plant: dict[str, int] = {}
    wasted: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in rows:  # newest first, so the first wasted row of a thing is its latest
        if r["why"] == "wasted":
            by_plant[r["plant"]] = by_plant.get(r["plant"], 0) + r["requests"]
            wasted.setdefault((r["plant"], r["op"], r["period"]), {"plant": r["plant"], "op": r["op"], "period": r["period"],
                                                                 "reason": r["reason"], "at": r["at"], "times": 0})
    for r in rows:
        item = wasted.get((r["plant"], r["op"], r["period"]))
        if item and r["past"]:
            item["times"] += 1
    return {"wasted": sum(by_plant.values()), "byPlant": by_plant, "items": list(wasted.values()),
            "since": rows[-1]["at"] if rows else None, "calls": len(rows)}


def flush_usage() -> None:
    flush_calls()
    rows: dict[tuple[str, str, str, str], int] = {}
    for ts, host, label in drain_weather_calls():
        day = datetime.fromtimestamp(ts, SOLAR_TIMEZONE).date().isoformat()
        rows[(day, label, "weather", host)] = rows.get((day, label, "weather", host), 0) + 1
    for ts, path, purpose, plant in drain_pending_calls():
        day = datetime.fromtimestamp(ts, SOLAR_TIMEZONE).date().isoformat()
        key = (day, plant, purpose, "/".join(path.split("/")[-2:]))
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


def latest_calls(plants: set[str] | None, limit: int) -> list[dict[str, Any]]:
    """The newest calls with who caused each, only for the plants named (a person sees their own list, not everyone's)."""
    return [c for c in recent_calls(500) if plants is None or c["plant"] in plants][:limit]


def build_report(days: int, plants: set[str] | None = None) -> dict[str, Any]:
    """FoxESS calls made by this server, per day, split by why they were made and per plant, limited to `plants`."""
    flush_usage()
    since = (datetime.now(SOLAR_TIMEZONE).date() - timedelta(days=days - 1)).isoformat()
    rows = [r for r in get_foxess_usage(since) if plants is None or r["purpose"] == "weather" or r["plant"] in plants]
    per_day: dict[str, dict[str, Any]] = {}
    for r in rows:
        d = per_day.setdefault(r["day"], {"day": r["day"], "total": 0, "byPurpose": {}, "byPlant": {}, "weather": {}, "calls": {}})
        if r["purpose"] == "weather":  # sunlight-provider requests are counted apart from FoxESS calls
            d["weather"][r["plant"]] = d["weather"].get(r["plant"], 0) + r["n"]
            continue
        d["total"] += r["n"]
        call = f"{r['purpose']}|{r['endpoint']}"
        d["calls"][call] = d["calls"].get(call, 0) + r["n"]
        d["byPurpose"][r["purpose"]] = d["byPurpose"].get(r["purpose"], 0) + r["n"]
        d["byPlant"][r["plant"]] = d["byPlant"].get(r["plant"], 0) + r["n"]
    # Why: FoxESS calls by the reason that started them, per day, and the database cost per screen or job.
    log = [r for r in get_usage_log(since) if plants is None or r["source"] == "db" or r["plant"] in plants]
    today = datetime.now(SOLAR_TIMEZONE).date().isoformat()
    by_reason: dict[str, dict[str, Any]] = {}
    db_by_reason: dict[str, dict[str, Any]] = {}
    today_by_plant_op: dict[tuple[str, str], int] = {}
    saved = {"database": 0, "asleep": 0}
    saved_by_plant: dict[str, int] = {}
    by_hour = [0] * 24
    for r in log:
        if r["day"] == today:
            if r["source"] == "hour":
                by_hour[int(r["reason"])] += r["n"]
            elif r["source"] in ("foxess", "database", "asleep") and r["skipped"]:
                saved["database" if r["source"] == "database" else "asleep"] += r["skipped"]
                saved_by_plant[r["plant"]] = saved_by_plant.get(r["plant"], 0) + r["skipped"]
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
        "log": waste_summary(todays_calls(plants)),
        "sync": local_first.status(),
        "saved": {**saved, "byPlant": saved_by_plant},
        "byHour": by_hour,
        "recent": latest_calls(plants, 12),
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
