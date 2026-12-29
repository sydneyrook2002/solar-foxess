"""Turning a plant's city or a typed place into coordinates: Open-Meteo geocoding, map links and plain latitude, longitude."""

from __future__ import annotations

import re
import time
import urllib.parse
import urllib.request
from typing import Any
from threading import Lock
import weather_http

_lock = Lock()
_lookup_lock = Lock()
MISS_TTL_SECONDS = 10 * 60   # a failed lookup is tried again after this, not after a month

_GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"

_geo_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}

GEO_TTL_SECONDS = 30 * 24 * 3600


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
    # One lookup at a time per place: screens that load together share its answer instead of each asking (it takes 2-3 s).
    with _lookup_lock:
        return _resolve_place(cache_key, candidates, country_code)


def _resolve_place(cache_key: str, candidates: list[str], country_code: str) -> dict[str, Any] | None:
    now = time.monotonic()
    with _lock:
        hit = _geo_cache.get(cache_key)
        if hit and now - hit[0] < (GEO_TTL_SECONDS if hit[1] else MISS_TTL_SECONDS):
            return hit[1]
    # A place does not move: the answer is kept in the database, so a wake-up or restart does not ask again.
    stored_key = f"geo:{cache_key}"
    try:
        from storage import get_weather_cache, put_weather_cache
        stored = get_weather_cache(stored_key)
    except Exception:  # noqa: BLE001
        stored = put_weather_cache = None
    if stored and stored[0].get("latitude") is not None:
        with _lock:
            _geo_cache[cache_key] = (now, stored[0])
        return stored[0]

    resolved: dict[str, Any] | None = None
    for query in candidates[:4]:
        try:
            params: dict[str, Any] = {"name": query, "count": 5, "language": "en", "format": "json"}
            if country_code:
                params["countryCode"] = country_code
            data = weather_http.get_json(_GEO_URL, params, timeout=5.0)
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
    if resolved and put_weather_cache:  # a failed lookup is only remembered for a few minutes, and never saved
        try:
            put_weather_cache(stored_key, resolved)
        except Exception:  # noqa: BLE001
            pass
    return resolved


_MAPS_HOSTS = {"maps.app.goo.gl", "goo.gl", "www.google.com", "google.com", "maps.google.com"}

_LAT_LON_RE = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)\s*$")


def _extract_coords_from_maps_url(url: str) -> tuple[float, float] | None:
    """Extract (lat, lon) from Google Maps URL path or query parameters."""
    for pat in (
        r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)",
        r"@(-?\d+\.\d+),(-?\d+\.\d+)",
        r"[?&](?:q|ll|destination|center)=(-?\d+\.\d+),(-?\d+\.\d+)",
    ):
        m = re.search(pat, url)
        if m:
            lat, lon = float(m.group(1)), float(m.group(2))
            if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                return round(lat, 6), round(lon, 6)
    return None


def resolve_location_query(query: str) -> dict[str, Any] | None:
    """Resolve coordinates, a Google Maps share link, or a city/town query to {latitude, longitude, label}."""
    text = str(query or "").strip()
    if not text:
        return None

    m = _LAT_LON_RE.match(text)
    if m:
        lat, lon = float(m.group(1)), float(m.group(2))
        if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            return {"latitude": round(lat, 6), "longitude": round(lon, 6), "label": f"Pinned ({lat:.4f}, {lon:.4f})"}

    parsed_url = urllib.parse.urlparse(text)
    if parsed_url.scheme in ("http", "https") and parsed_url.netloc.lower() in _MAPS_HOSTS:
        coords = _extract_coords_from_maps_url(text)
        if not coords:
            try:
                req = urllib.request.Request(text, headers={"User-Agent": "Mozilla/5.0"})
                with urllib.request.urlopen(req, timeout=8.0) as resp:
                    final_url = resp.geturl()
                final_parsed = urllib.parse.urlparse(final_url)
                if final_parsed.netloc.lower() in _MAPS_HOSTS or final_parsed.netloc.lower().endswith(".google.com"):
                    coords = _extract_coords_from_maps_url(final_url)
            except Exception:
                coords = None
        if coords:
            lat, lon = coords
            return {"latitude": lat, "longitude": lon, "label": f"Pinned ({lat:.4f}, {lon:.4f})"}
        return None

    try:
        data = weather_http.get_json(_GEO_URL, {"name": text, "count": 5, "language": "en", "format": "json"}, timeout=5.0)
        results = data.get("results") or []
        if results:
            top = results[0]
            label = ", ".join(p for p in (top.get("name"), top.get("admin1")) if p) or text
            return {
                "latitude": round(float(top["latitude"]), 6),
                "longitude": round(float(top["longitude"]), 6),
                "label": label,
            }
    except Exception:
        pass
    return None
