"""Independent daily sunlight series used to check the sunlight model: NASA POWER (satellite) and other weather models."""

from __future__ import annotations

import time
from datetime import date
from threading import Lock
import weather_http

_lock = Lock()

_NASA_URL = "https://power.larc.nasa.gov/api/temporal/daily/point"

_nasa_cache: dict[str, tuple[float, dict[str, float]]] = {}


def fetch_nasa_daily_ghi(latitude: float, longitude: float, begin_date: date, end_date: date) -> dict[str, float]:
    """Daily horizontal sunlight (kWh/m2) from NASA POWER, a free satellite-derived series. Lags the present by a few days.

    Returns {YYYY-MM-DD: kWh/m2}; days NASA has not published yet (value -999) are left out.
    """
    key = f"{latitude:.2f},{longitude:.2f}:{begin_date}:{end_date}"
    now = time.monotonic()
    with _lock:
        hit = _nasa_cache.get(key)
        if hit and now - hit[0] < 6 * 3600:
            return hit[1]
    params = {
        "parameters": "ALLSKY_SFC_SW_DWN", "community": "RE", "format": "JSON",
        "latitude": f"{latitude:.3f}", "longitude": f"{longitude:.3f}",
        "start": begin_date.strftime("%Y%m%d"), "end": end_date.strftime("%Y%m%d"),
    }
    data = weather_http.get_json(_NASA_URL, params, timeout=15.0)
    raw = (((data or {}).get("properties") or {}).get("parameter") or {}).get("ALLSKY_SFC_SW_DWN") or {}
    out: dict[str, float] = {}
    for k, v in raw.items():
        try:
            if v is not None and float(v) >= 0 and len(k) == 8:
                out[f"{k[:4]}-{k[4:6]}-{k[6:]}"] = float(v)
        except (TypeError, ValueError):
            continue
    with _lock:
        _nasa_cache[key] = (now, out)
    return out


_HIST_FORECAST_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"

_model_cache: dict[str, tuple[float, dict[str, dict[str, float]]]] = {}


def fetch_model_daily_ghi(latitude: float, longitude: float, begin_date: date, end_date: date, models: tuple[str, ...] = ("ecmwf_ifs025", "icon_global")) -> dict[str, dict[str, float]]:
    """Daily horizontal sunlight (kWh/m2) from independent weather models, {model: {date: kWh/m2}}. A failed model is left out."""
    key = f"{latitude:.2f},{longitude:.2f}:{begin_date}:{end_date}:{','.join(models)}"
    now = time.monotonic()
    with _lock:
        hit = _model_cache.get(key)
        if hit and now - hit[0] < 3 * 3600:
            return hit[1]
    out: dict[str, dict[str, float]] = {}
    for m in models:
        try:
            data = weather_http.get_json(_HIST_FORECAST_URL, {
                "latitude": f"{latitude:.3f}", "longitude": f"{longitude:.3f}", "hourly": "shortwave_radiation",
                "start_date": begin_date.isoformat(), "end_date": end_date.isoformat(), "models": m, "timezone": "Asia/Kolkata",
            }, timeout=15.0)
        except Exception:  # noqa: BLE001 - one model failing must not lose the others
            continue
        days: dict[str, float] = {}
        h = (data or {}).get("hourly") or {}
        for t, v in zip(h.get("time") or [], h.get("shortwave_radiation") or []):
            if v is not None:
                days[t[:10]] = days.get(t[:10], 0.0) + max(0.0, float(v)) / 1000.0
        if days:
            out[m] = days
    with _lock:
        _model_cache[key] = (now, out)
    return out
