"""Memory cache, stale-while-revalidate, and the background warmer.

Layers, fastest first: this memory cache (`get_cached`/`set_cached`/`swr`), then the database copy (`cached_foxess_read`), then FoxESS.
`swr` serves a slightly old answer at once and refreshes it behind the scenes; every `swr` call is registered so the warmer can keep it
fresh while someone is actually using the app (`warm_once`), and stays silent when nobody is.

Single owner of this state: `_cache`, `_swr_registry`, `_swr_inflight`, `_workspace_activity`. Lock order is overview_lock, then _cache_lock.
Nothing here knows about routes or payloads.
"""

from __future__ import annotations

import hashlib
import json
import logging
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from datetime import datetime
from threading import Lock, Thread
from typing import Any

from fastapi import HTTPException

from accounts_store import invalidate_accounts_cache
from config import CACHE_TTL_SECONDS
from foxess_gateway import _REASON
from solar_model.timeutil import SOLAR_TIMEZONE
from storage import DB_STATS, drop_old_results, get_weather_cache, list_cleaning_logs, put_weather_cache, workspace_id
from sun import is_daytime
from usage import note_saved, record_db_work

# When a signed-in person last used the app, per workspace. Health pings and rejected requests do not count.
_workspace_activity: dict[str, float] = {}
WARM_WHILE_ACTIVE_SECONDS = 15 * 60


def touch_activity(ws: str) -> None:
    _workspace_activity[ws] = time.monotonic()


_cache: OrderedDict[tuple[str, str], tuple[float, Any]] = OrderedDict()
_cache_lock = Lock()
# Six plants need a few hundred entries (readings, weather by day, plant details). Too few, and today's readings are pushed out and
# asked of FoxESS again on every pass.
MAX_ENTRIES = 2000
_overview_locks = tuple(Lock() for _ in range(16))


def overview_lock():
    return _overview_locks[hash(workspace_id.get()) % len(_overview_locks)]


def get_cached(key: str, force_refresh: bool = False, ttl: int = CACHE_TTL_SECONDS) -> Any | None:
    if force_refresh:
        return None
    scoped_key = (workspace_id.get(), key)
    with _cache_lock:
        entry = _cache.get(scoped_key)
        if entry is None or time.monotonic() - entry[0] >= ttl:
            return None
        _cache.move_to_end(scoped_key)
        return entry[1]


def set_cached(key: str, data: Any, age: float = 0) -> Any:
    scoped_key = (workspace_id.get(), key)
    with _cache_lock:
        _cache[scoped_key] = (time.monotonic() - age, data)
        _cache.move_to_end(scoped_key)
        while len(_cache) > MAX_ENTRIES:
            _cache.popitem(last=False)
    return data


_swr_inflight: set[tuple[Any, str]] = set()
NEVER_WARM = 10**9   # for answers that are only worth working out when somebody asks
# Everything asked for recently, so a background warmer can keep it fresh and the next visitor never waits on FoxESS or Open-Meteo.
_swr_registry: dict[tuple[Any, str], dict[str, Any]] = {}


def swr(key: str, fresh: int, stale: int, compute, *, force: bool = False, cacheable=lambda r: True, warm: int | None = None):
    """Stale-while-revalidate: an answer younger than `fresh` seconds is served as is; one up to `stale` seconds old
    is served at once while a background refresh runs; anything older (or a forced refresh) is computed now."""
    scoped_key = (workspace_id.get(), key)
    with _cache_lock:
        _swr_registry[scoped_key] = {
            "ws": scoped_key[0], "key": key, "compute": compute, "cacheable": cacheable,
            "warm": warm or int(stale * 0.8), "seen": time.monotonic(),
        }
        while len(_swr_registry) > 200:
            _swr_registry.pop(next(iter(_swr_registry)))
    if not force:
        with _cache_lock:
            entry = _cache.get(scoped_key)
        age = time.monotonic() - entry[0] if entry else None
        if entry is not None and age < fresh:
            return entry[1]
        if entry is not None and age < stale:
            with _cache_lock:
                if scoped_key in _swr_inflight:
                    return entry[1]
                _swr_inflight.add(scoped_key)

            def refresh() -> None:
                try:
                    result = compute()
                    if cacheable(result):
                        set_cached(key, result)
                except Exception:
                    logging.getLogger("uvicorn.error").exception("background refresh failed for %s", key)
                finally:
                    with _cache_lock:
                        _swr_inflight.discard(scoped_key)

            Thread(target=copy_context().run, args=(refresh,), daemon=True).start()
            return entry[1]
    result = compute()
    if cacheable(result):
        set_cached(key, result)
    return result


def sunlight_arrived() -> None:
    put_weather_cache(f"sunmark:{workspace_id.get()}", {"at": int(time.time())})


def settings_mark(accounts: list[Any]) -> str:
    """Changes when a plant's size, roof or wash log does."""
    facts = [(a.id, a.dc_capacity_kwp, a.site_meta) for a in accounts] + [list_cleaning_logs()]
    sunlight = get_weather_cache(f"sunmark:{workspace_id.get()}")   # sunlight a browser handed over: earlier blanks are worked out again
    if sunlight is not None:
        facts.append(sunlight[0])
    return hashlib.md5(json.dumps(facts, sort_keys=True, default=str).encode()).hexdigest()[:10]


_tidied: list[Any] = [None]   # the day old results were last cleared out


def _keep(key: str, value: Any) -> None:
    today = datetime.now(SOLAR_TIMEZONE).date()
    if _tidied[0] != today:
        _tidied[0] = today
        drop_old_results(int(time.time()) - 14 * 86_400)
    put_weather_cache(key, value)


def held_answer(parts: tuple, last_day, work, settings: str, complete=lambda r: True):
    """An answer about whole days, kept in memory and in the database, so it appears at once even on a restarted server and is renewed
    behind the screen. One that includes today is renewed after four minutes; one about finished days after an hour. `settings` is a
    mark of the plant details it was worked out with: new details, new answer. One that `complete` rejects (a figure could not be had)
    is shown but never saved, so it is worked out again next time."""
    over = last_day < datetime.now(SOLAR_TIMEZONE).date()
    fresh, stale = (3600, 21600) if over else (240, 900)
    key = repr((*parts, settings))
    stored_key = f"answer:{workspace_id.get()}:{key}"   # the table is shared, the answer is not

    def compute():
        result = work()
        if complete(result):
            _keep(stored_key, result)
        return result

    if peek_cached(key) is None:
        stored = get_weather_cache(stored_key)
        if stored is not None and time.time() - stored[1] < stale and complete(stored[0]):
            set_cached(key, stored[0], age=time.time() - stored[1])
    return swr(key, fresh, stale, compute, warm=NEVER_WARM, cacheable=complete)


def past_result(key: str, day, work):
    """Something worked out from one finished day, so it is worked out once: kept in memory and in the database. Readings can still
    arrive late in the first week, so those are redone after six hours; older ones after a week."""
    good_for = 7 * 86_400 if (datetime.now(SOLAR_TIMEZONE).date() - day).days > 7 else 6 * 3600
    held = get_cached(key, ttl=min(good_for, 43200))
    if held is not None:
        return held
    stored = get_weather_cache(f"day:{key}")
    if stored is not None and time.time() - stored[1] < good_for:
        return set_cached(key, stored[0]["v"])
    value = work()
    _keep(f"day:{key}", {"v": value})
    return set_cached(key, value)


def warm_once() -> None:
    now = time.monotonic()
    night = not is_daytime()  # nothing changes overnight, so keep quiet and spare the free API limits
    for scoped_key, e in list(_swr_registry.items()):
        if now - e["seen"] > 6 * 3600:
            _swr_registry.pop(scoped_key, None)
            continue
        with _cache_lock:
            entry = _cache.get(scoped_key)
            busy = scoped_key in _swr_inflight
        age = now - entry[0] if entry else None
        if e["warm"] >= NEVER_WARM:
            continue
        # Nobody is looking: spend no FoxESS or Open-Meteo calls at all.
        if now - _workspace_activity.get(e["ws"], -1e9) > WARM_WHILE_ACTIVE_SECONDS:
            continue
        if busy or (age is not None and age < e["warm"] * (6 if night else 1)) or now < e.get("fail_until", 0):
            continue
        with _cache_lock:
            _swr_inflight.add(scoped_key)
        token = workspace_id.set(e["ws"])
        reason_token = _REASON.set("warmer")
        warm_stats: list[Any] = [0, 0.0, {}]
        DB_STATS.set(warm_stats)
        warm_started = time.perf_counter()
        try:
            result = e["compute"]()
            if e["cacheable"](result):
                set_cached(e["key"], result)
        except HTTPException:
            _swr_registry.pop(scoped_key, None)  # a request that is simply invalid (e.g. a future date) is never worth retrying
        except Exception:  # noqa: BLE001
            e["fail_until"] = time.monotonic() + 600  # back off instead of retrying every 30 seconds
            logging.getLogger("uvicorn.error").exception("warmer failed for %s", e["key"])
        finally:
            workspace_id.reset(token)
            _REASON.reset(reason_token)
            record_db_work("warmer", warm_stats, (time.perf_counter() - warm_started) * 1000)
            with _cache_lock:
                _swr_inflight.discard(scoped_key)


def warmer_loop() -> None:
    time.sleep(3)
    while True:
        try:
            warm_once()
        except Exception:  # noqa: BLE001
            logging.getLogger("uvicorn.error").exception("warmer loop error")
        time.sleep(30)


def clear_cache() -> None:
    with overview_lock(), _cache_lock:
        invalidate_accounts_cache()
        for key in list(_cache):
            if key[0] == workspace_id.get():
                del _cache[key]


def run_in_pool(fn, items, workers: int) -> list[Any]:
    """Run fn over items side by side. Each task gets a copy of the request context, so it still sees the signed-in workspace."""
    import contextvars

    items = list(items)
    if not items:
        return []
    with ThreadPoolExecutor(max_workers=max(1, min(workers, len(items)))) as pool:
        futures = [pool.submit(contextvars.copy_context().run, fn, item) for item in items]
        return [f.result() for f in futures]


def clear_all_caches() -> None:
    with _cache_lock:
        _cache.clear()
        invalidate_accounts_cache(all_workspaces=True)


_refreshing: set[str] = set()


def _refresh_behind(store_key: str, key: str, fetch) -> None:
    """Renew one stored FoxESS answer on a background thread, once at a time; a failure leaves the stored copy as it was."""
    token = (workspace_id.get(), store_key)
    with _cache_lock:
        if token in _refreshing:
            return
        _refreshing.add(token)

    def work() -> None:
        try:
            result = fetch()
            put_weather_cache(store_key, result)
            set_cached(key, result)
        except Exception:
            pass
        finally:
            with _cache_lock:
                _refreshing.discard(token)

    Thread(target=copy_context().run, args=(work,), daemon=True, name="foxess-refresh").start()


def cached_foxess_read(key: str, ttl: int, fetch, plant: str = "unknown", keep: int = 0):
    """Memory first, then the database, and only then FoxESS. After dark nothing changes, so a stored copy stays good for hours;
    a restart therefore costs no metadata calls. `keep` is for details that hardly ever change (modules, plant, device
    settings): a stored copy up to that many seconds old is shown at once, and renewed behind the scenes once it is past `ttl`."""
    cached = get_cached(key, ttl=ttl)
    if cached is not None:
        return cached
    store_key = f"fx:{key}"
    stored = get_weather_cache(store_key)
    if stored is not None:
        payload, saved_at = stored
        age = time.time() - saved_at
        if age < (ttl if is_daytime() else max(ttl, 6 * 3600)):
            note_saved("database", plant, key.split(":")[0])
            return set_cached(key, payload)
        if age < keep:
            note_saved("database", plant, key.split(":")[0])
            _refresh_behind(store_key, key, fetch)
            return set_cached(key, payload)
    result = fetch()
    try:
        put_weather_cache(store_key, result)
    except Exception:
        pass
    return set_cached(key, result)


def peek_cached(key: str) -> Any | None:
    """Whatever is stored under `key` for this workspace, however old, or None. Does not refresh anything."""
    with _cache_lock:
        entry = _cache.get((workspace_id.get(), key))
    return entry[1] if entry is not None else None
