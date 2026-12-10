"""The one place that sends requests to the weather providers: a browser-like GET that returns JSON, and the log of every request (for the usage page)."""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from threading import Lock
from typing import Any

_WX_CALLS: list[tuple[float, str, str]] = []

_WX_CALLS_LOCK = Lock()


def drain_weather_calls() -> list[tuple[float, str, str]]:
    """Requests sent to the weather providers since the last call: (time, endpoint, provider)."""
    with _WX_CALLS_LOCK:
        out = list(_WX_CALLS)
        _WX_CALLS.clear()
    return out


def get_json(base_url: str, params: dict[str, Any], timeout: float = 9.0) -> dict[str, Any]:
    host = urllib.parse.urlparse(base_url)
    with _WX_CALLS_LOCK:
        _WX_CALLS.append((time.time(), host.path.strip("/").split("/")[-1] or host.netloc, "NASA POWER" if "nasa" in host.netloc else "Open-Meteo"))
        del _WX_CALLS[:-2000]
    url = f"{base_url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; FoxESS-Solar-Monitor/1.1)",
            "Accept": "application/json",
        },
    )
    # one log line per request: which provider, what dates, how long, how it went (no place or coordinates)
    what = f"weather call {host.netloc.split('.')[0]}/{host.path.strip('/').split('/')[-1]} {params.get('start_date') or params.get('start', '')}..{params.get('end_date') or params.get('end', '')}"
    started = time.perf_counter()
    result = "failed"
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            out = json.loads(resp.read().decode("utf-8"))
        result = "ok"
        return out
    except urllib.error.HTTPError as exc:
        result = f"HTTP {exc.code}"
        raise
    except Exception as exc:
        result = type(exc).__name__
        raise
    finally:
        logging.getLogger("uvicorn.error").info("%s %s in %d ms", what, result, (time.perf_counter() - started) * 1000)
