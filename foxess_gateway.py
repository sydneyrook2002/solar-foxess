"""The one place the app talks to FoxESS.

Everything above this module asks for a plant's connection with `foxess(account)` and calls methods on it
(`.list_devices()`, `.get_history_data(...)`, ...). Every call passes through `_observe`, which is the single
hook for logging, counting and, later, policy (for example "no live reads at night").

To log or react to anything, subscribe: `add_call_listener(fn)` where `fn` receives one dict per call:
    {"op", "plant", "purpose", "ms", "ok", "error", "at"}

HTTP signing, rate limiting and per-endpoint accounting stay in foxess_client.py; this layer adds the
"who asked, why, how long, did it work" view on top.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Any

from call_log import asked_for, came_empty
from foxess_client import (
    FoxESSClient,
    FoxESSError,
    REQUEST_TALLY,
    _KEY_LABELS,
    _PURPOSE,
    _fingerprint,
    foxess_purpose,
)

__all__ = ["foxess", "foxess_for_key", "foxess_purpose", "foxess_reason", "foxess_note", "current_reason", "add_call_listener", "recent_calls", "FoxESSError"]

_log = logging.getLogger("foxess")
if not _log.handlers:  # uvicorn only shows its own loggers; give this one a line per call in the console and in Render's logs
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(levelname)s:     %(message)s"))
    _log.addHandler(_handler)
    _log.setLevel(logging.INFO)
    _log.propagate = False
# WHO caused a call (the screen a person opened, the background warmer, a login...). Purpose says what the data is for;
# reason says what started it. It is a context variable, so it follows the request into worker threads.
_REASON: contextvars.ContextVar[str] = contextvars.ContextVar("foxess_reason", default="")


@contextlib.contextmanager
def foxess_reason(name: str):
    token = _REASON.set(name)
    try:
        yield
    finally:
        _REASON.reset(token)


_NOTE: contextvars.ContextVar[str] = contextvars.ContextVar("foxess_note", default="")


@contextlib.contextmanager
def foxess_note(text: str):
    """Why a call is being made again, when the caller knows ("late": readings may have reached FoxESS since)."""
    token = _NOTE.set(text)
    try:
        yield
    finally:
        _NOTE.reset(token)


def current_reason() -> str:
    return _REASON.get() or "unknown"


_listeners: list[Callable[[dict[str, Any]], None]] = []
_recent: deque[dict[str, Any]] = deque(maxlen=500)
_lock = threading.Lock()


def add_call_listener(fn: Callable[[dict[str, Any]], None]) -> None:
    """Receive one dict for every FoxESS call (made or failed). A listener that raises is ignored, never fatal."""
    _listeners.append(fn)


def recent_calls(limit: int = 100) -> list[dict[str, Any]]:
    """The newest calls first, for a debug view."""
    with _lock:
        return list(_recent)[-limit:][::-1]


def _observe(op: str, plant: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    started = time.perf_counter()
    purpose = _PURPOSE.get() or ""
    reason = current_reason()
    ok, error = True, None
    tally = [0]
    token = REQUEST_TALLY.set(tally)
    empty = False
    try:
        result = fn(*args, **kwargs)
        empty = came_empty(op, result)
        return result
    except Exception as exc:  # noqa: BLE001 - recorded, then raised again unchanged
        ok, error = False, f"{type(exc).__name__}: {exc}"[:200]
        raise
    finally:
        REQUEST_TALLY.reset(token)
        # A long chart range is sent as several requests; a call refused while paused sends none.
        requests_sent = tally[0] or (0 if error and "paused" in error else 1)
        event = {
            "requests": requests_sent,
            "op": op, "plant": plant, "purpose": purpose, "reason": reason, "ok": ok, "error": error, "skipped": False,
            "ms": int((time.perf_counter() - started) * 1000), "at": time.time(),
            "empty": empty, "note": _NOTE.get(),
        }
        event["sn"], event["period"], event["vars"] = asked_for(op, args, kwargs)
        _emit(event)


def _emit(event: dict[str, Any]) -> None:
    with _lock:
        _recent.append(event)
    ok, error = event["ok"], event["error"]
    line = "foxess op=%s plant=%s purpose=%s reason=%s ms=%d ok=%s%s%s"
    args = (event["op"], event["plant"], event["purpose"] or "-", event["reason"], event["ms"], ok,
            " skipped" if event.get("skipped") else "", f" error={error}" if error else "")
    (_log.info if ok else _log.warning)(line, *args)
    for listener in list(_listeners):
        try:
            listener(event)
        except Exception:  # noqa: BLE001
            _log.exception("foxess call listener failed")


class FoxessConnection:
    """A plant's FoxESS client with every call observed. Same methods as FoxESSClient."""

    def __init__(self, api_key: str, base_url: str, plant: str | None = None) -> None:
        self._client = FoxESSClient(api_key=api_key, base_url=base_url)
        self._plant = plant or _KEY_LABELS.get(_fingerprint(api_key), "unknown")

    def allow_live(self, op: str, online: bool) -> bool:
        """Policy for today's readings: ask FoxESS only while the inverter is online. Otherwise record a skip (no call, no quota)."""
        if online:
            return True
        _emit({"op": op, "plant": self._plant, "purpose": "today-live", "reason": current_reason(), "ok": True,
               "error": None, "skipped": True, "ms": 0, "at": time.time()})
        return False

    def __getattr__(self, name: str) -> Any:
        target = getattr(self._client, name)
        if name.startswith("_") or not callable(target):
            return target
        return lambda *a, **k: _observe(name, self._plant, target, *a, **k)


def foxess(account: Any) -> FoxessConnection:
    """The connection for a stored account (anything with .api_key, .base_url and optionally .name)."""
    return FoxessConnection(account.api_key, account.base_url, getattr(account, "name", None))


def foxess_for_key(api_key: str, base_url: str, plant: str | None = None) -> FoxessConnection:
    """A connection for a key that is not stored yet (testing a new plant, reading its device list)."""
    return FoxessConnection(api_key, base_url, plant)
