"""Free, zero-key solar irradiance & weather fetcher backed by Open-Meteo."""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from threading import Lock
from typing import Any

SOLAR_TIMEZONE = timezone(timedelta(hours=5, minutes=30))

_GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"

_geo_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}
_wx_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}
_lock = Lock()

GEO_TTL_SECONDS = 30 * 24 * 3600
WEATHER_TTL_SECONDS = 30 * 60


def _http_get_json(base_url: str, params: dict[str, Any], timeout: float = 6.0) -> dict[str, Any]:
    url = f"{base_url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": "FoxESS-Solar-Monitor/1.1"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _extract_location_candidates(plant: dict[str, Any] | None) -> list[str]:
    """Build ordered city/locality search queries from FoxESS plant metadata."""
    if not isinstance(plant, dict):
        return []
    candidates: list[str] = []
    city = str(plant.get("city") or "").strip()
    address = str(plant.get("address") or "").strip()
    if city:
        candidates.append(city)
    # Extract larger town/city tokens from Indian/regional street addresses (e.g., '... Salem 30, ... Tamil Nadu ...')
    for part in [p.strip() for p in address.replace("+", " ").split(",") if p.strip()]:
        cleaned = " ".join(w for w in part.split() if not w.isdigit())
        if len(cleaned) >= 3 and cleaned not in candidates and not any(ch.isdigit() for ch in cleaned):
            candidates.append(cleaned)
    return candidates


def geocode_plant_location(plant: dict[str, Any] | None) -> dict[str, Any] | None:
    """Resolve plant city/address to coordinates via Open-Meteo Geocoding."""
    candidates = _extract_location_candidates(plant)
    country_code = str((plant or {}).get("country") or "").strip().upper()
    if len(country_code) != 2:
        country_code = ""
    if not candidates:
        return None

    cache_key = f"{country_code}|{'|'.join(candidates[:4])}"
    now = time.monotonic()
    with _lock:
        hit = _geo_cache.get(cache_key)
        if hit and now - hit[0] < GEO_TTL_SECONDS:
            return hit[1]

    resolved: dict[str, Any] | None = None
    for query in candidates[:4]:
        try:
            params: dict[str, Any] = {"name": query, "count": 5, "language": "en", "format": "json"}
            if country_code:
                params["countryCode"] = country_code
            data = _http_get_json(_GEO_URL, params, timeout=5.0)
            results = data.get("results") or []
            if results:
                top = results[0]
                resolved = {
                    "name": top.get("name") or query,
                    "admin1": top.get("admin1"),
                    "country": top.get("country") or country_code,
                    "latitude": float(top["latitude"]),
                    "longitude": float(top["longitude"]),
                }
                break
        except Exception:
            continue

    with _lock:
        _geo_cache[cache_key] = (now, resolved)
    return resolved


def fetch_hourly_solar_weather(
    plant: dict[str, Any] | None,
    begin_date: date,
    end_date: date,
) -> dict[str, Any] | None:
    """Fetch hourly GHI, direct/diffuse radiation, cloud cover, and temp (IST) for a date range."""
    geo = geocode_plant_location(plant)
    if not geo:
        return None

    today_ist = datetime.now(SOLAR_TIMEZONE).date()
    clamped_end = min(end_date, today_ist)
    if clamped_end < begin_date:
        return None

    b_str = begin_date.isoformat()
    e_str = clamped_end.isoformat()
    cache_key = f"{geo['latitude']:.3f},{geo['longitude']:.3f}:{b_str}:{e_str}"
    now = time.monotonic()
    with _lock:
        hit = _wx_cache.get(cache_key)
        if hit and now - hit[0] < WEATHER_TTL_SECONDS:
            return hit[1]

    # Use forecast API for recent ~60 days (includes near-real-time hourly radiation), archive for older dates
    use_archive = (today_ist - begin_date).days > 60
    endpoint = _ARCHIVE_URL if use_archive else _FORECAST_URL
    params = {
        "latitude": geo["latitude"],
        "longitude": geo["longitude"],
        "hourly": "shortwave_radiation,direct_radiation,diffuse_radiation,cloud_cover,temperature_2m",
        "start_date": b_str,
        "end_date": e_str,
        "timezone": "Asia/Kolkata",
    }

    payload: dict[str, Any] | None = None
    try:
        raw = _http_get_json(endpoint, params, timeout=6.0)
        hourly = raw.get("hourly") or {}
        times = hourly.get("time") or []
        ghi = hourly.get("shortwave_radiation") or []
        direct = hourly.get("direct_radiation") or []
        diffuse = hourly.get("diffuse_radiation") or []
        clouds = hourly.get("cloud_cover") or []
        temps = hourly.get("temperature_2m") or []

        hours: list[dict[str, Any]] = []
        for idx, t_str in enumerate(times):
            # Format: YYYY-MM-DDTHH:MM
            if not isinstance(t_str, str) or len(t_str) < 16:
                continue
            hours.append({
                "isoHour": t_str.replace("T", " "),
                "date": t_str[:10],
                "hour": int(t_str[11:13]),
                "ghiWm2": float(ghi[idx]) if idx < len(ghi) and ghi[idx] is not None else None,
                "directWm2": float(direct[idx]) if idx < len(direct) and direct[idx] is not None else None,
                "diffuseWm2": float(diffuse[idx]) if idx < len(diffuse) and diffuse[idx] is not None else None,
                "cloudPct": float(clouds[idx]) if idx < len(clouds) and clouds[idx] is not None else None,
                "tempC": float(temps[idx]) if idx < len(temps) and temps[idx] is not None else None,
            })

        payload = {
            "source": "Open-Meteo",
            "location": geo,
            "startDate": b_str,
            "endDate": e_str,
            "hours": hours,
        }
    except Exception:
        payload = None

    with _lock:
        _wx_cache[cache_key] = (now, payload)
    return payload
