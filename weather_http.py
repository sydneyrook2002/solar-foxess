"""The one place that sends requests to the weather providers: a browser-like GET that returns JSON, and the log of every request (for the usage page)."""

from __future__ import annotations

import json
import time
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
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))
