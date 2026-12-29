"""Saved weather and history in the database: sunlight days, inverter readings per day."""

from __future__ import annotations

import json
import time
from contextlib import closing
from typing import Any

from storage.engine import _connect, _engine_mode, _placeholder
from storage.schema import init_storage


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
def drop_old_results(before: int) -> None:
    """Worked-out results (not readings or sunlight) older than `before` are only dead weight: they are cheap to make again."""
    try:
        init_storage()
        mode = _engine_mode()
        ph = _placeholder(mode)
        with closing(_connect()) as conn:
            # "v4:" are whole-window sunlight copies from an older version: unused now (sunlight is kept per day), and 100 kB each.
            conn.cursor().execute(f"DELETE FROM weather_cache WHERE ((cache_key LIKE {ph} OR cache_key LIKE {ph}) AND fetched_at < {ph}) OR cache_key LIKE {ph}",
                                  ("answer:%", "day:%", before, "v4:%"))
            if mode == "sqlite":
                conn.commit()
    except Exception:
        pass


def drop_answers(workspace: str) -> None:
    """Forget this workspace's saved answers (worked out from readings, so cheap to make again): they were made from fewer days than there are now."""
    try:
        init_storage()
        mode = _engine_mode()
        ph = _placeholder(mode)
        with closing(_connect()) as conn:
            conn.cursor().execute(f"DELETE FROM weather_cache WHERE cache_key LIKE {ph}", (f"answer:{workspace}:%",))
            if mode == "sqlite":
                conn.commit()
    except Exception:
        pass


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


def drop_history_day(device_sn: str, day: str, variables: list[str] | None = None) -> None:
    """Forget saved copies for a day (all of them, or just these), so the next read asks FoxESS again."""
    try:
        init_storage()
        mode = _engine_mode()
        ph = _placeholder(mode)
        sql = f"DELETE FROM device_history WHERE device_sn = {ph} AND day = {ph}"
        if variables:
            sql += f" AND variable IN ({','.join([ph] * len(variables))})"
        with closing(_connect()) as conn:
            conn.cursor().execute(sql, (device_sn, day, *(variables or [])))
            if mode == "sqlite":
                conn.commit()
    except Exception:
        pass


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
