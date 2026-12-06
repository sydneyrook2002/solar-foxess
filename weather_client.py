"""Free, zero-key solar irradiance & weather fetcher backed by Open-Meteo."""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from threading import Lock
from typing import Any

SOLAR_TIMEZONE = timezone(timedelta(hours=5, minutes=30))

_GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
_SATELLITE_URL = "https://satellite-api.open-meteo.com/v1/archive"

_geo_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}
_wx_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}
_lock = Lock()
_last_wx_error: str | None = None
_backoff_until: float = 0.0

GEO_TTL_SECONDS = 30 * 24 * 3600
WEATHER_TTL_SECONDS = 30 * 60


def get_last_weather_error() -> str | None:
    return _last_wx_error


_WX_CALLS: list[tuple[float, str, str]] = []
_WX_CALLS_LOCK = Lock()


def drain_weather_calls() -> list[tuple[float, str, str]]:
    """Requests sent to the weather providers since the last call: (time, endpoint, provider)."""
    with _WX_CALLS_LOCK:
        out = list(_WX_CALLS)
        _WX_CALLS.clear()
    return out


def _http_get_json(base_url: str, params: dict[str, Any], timeout: float = 9.0) -> dict[str, Any]:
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
        data = _http_get_json(_GEO_URL, {"name": text, "count": 5, "language": "en", "format": "json"}, timeout=5.0)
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


def compass_to_open_meteo_azimuth(compass_deg: float) -> float:
    """Convert clockwise compass facing (0=N, 90=E, 180=S, 270=W) to Open-Meteo azimuth (0=S, +90=W, -90=E)."""
    om = (float(compass_deg) - 180.0) % 360.0
    if om > 180.0:
        om -= 360.0
    return round(om, 1)


# ---- Per-day copies. Requests for different windows (today, yesterday, both, 45 days) overlap, so each day is kept on its
# own: a finished day with satellite data is fetched from Open-Meteo once for everyone, and only today is refreshed. ----
def _day_cache_get_many(keys: list[str]) -> dict[str, Any]:
    try:
        from storage import get_weather_cache_many
    except Exception:  # pragma: no cover
        return {}
    return get_weather_cache_many(keys)


def _day_cache_put_many(entries: dict[str, dict[str, Any]]) -> None:
    try:
        from storage import put_weather_cache_many
        put_weather_cache_many(entries)
    except Exception:  # pragma: no cover
        pass


def _assemble_from_days(base: str, begin_date: date, end_date: date, today_ist: date, geo: dict[str, Any], *, allow_stale: bool) -> dict[str, Any] | None:
    """Build the range from per-day copies. Without allow_stale every day must be final or recent; with it, any copy will do."""
    days = [begin_date + timedelta(days=i) for i in range((end_date - begin_date).days + 1)]
    entries = []
    found = _day_cache_get_many([f"v4d:{base}:{d.isoformat()}" for d in days])  # one round trip for every day
    for d in days:
        got = found.get(f"v4d:{base}:{d.isoformat()}")
        if not got:
            return None
        entry, fetched = got
        fresh = bool(entry.get("final")) or time.time() - fetched < WEATHER_TTL_SECONDS
        if not fresh and not allow_stale:
            return None
        entries.append((entry, fetched, fresh))
    meta = entries[-1][0].get("meta") or {}
    payload = {
        **meta,
        "location": geo,
        "startDate": begin_date.isoformat(),
        "endDate": end_date.isoformat(),
        "hours": [h for e, _, _ in entries for h in e.get("hours", [])],
        "minutely15": [m for e, _, _ in entries for m in e.get("minutely15", [])],
        "tiltedPlane": any((e.get("meta") or {}).get("tiltedPlane") for e, _, _ in entries),
    }
    if allow_stale and not all(f for _, _, f in entries):
        payload["stale"] = True
        payload["asOf"] = int(min(t for _, t, _ in entries))
    return payload


def _store_days(base: str, payload: dict[str, Any], today_ist: date) -> None:
    """Write each day of a freshly fetched range under its own key."""
    meta = {k: v for k, v in payload.items() if k not in ("hours", "minutely15", "location", "startDate", "endDate")}
    satellite = str(payload.get("source", "")).startswith("Open-Meteo Satellite")
    by_day: dict[str, dict[str, list]] = {}
    for h in payload.get("hours", []):
        by_day.setdefault(h["date"], {"hours": [], "minutely15": []})["hours"].append(h)
    for m in payload.get("minutely15", []):
        by_day.setdefault(m["date"], {"hours": [], "minutely15": []})["minutely15"].append(m)
    batch: dict[str, dict[str, Any]] = {}
    for day_iso, parts in by_day.items():
        if len(parts["hours"]) < 20:  # a clipped day is not a day
            continue
        try:
            is_past = date.fromisoformat(day_iso) < today_ist
        except ValueError:
            continue
        batch[f"v4d:{base}:{day_iso}"] = {"final": bool(is_past and satellite), "meta": meta, **parts}
    _day_cache_put_many(batch)  # one connection for every day


def store_contributed_weather(
    latitude: float, longitude: float, tilt_deg: float | None, compass_facing_deg: float | None,
    hours: list[dict[str, Any]], minutely15: list[dict[str, Any]], tilted: bool,
) -> int:
    """Keep sunlight data a browser fetched from Open-Meteo, for when the server's own address is refused.
    Stored per day under the same key the server's own fetch uses, so every page and plant picks it up. Returns days kept."""
    use_tilted = bool(tilted and tilt_deg is not None and compass_facing_deg is not None and tilt_deg >= 0)
    om_az = compass_to_open_meteo_azimuth(compass_facing_deg) if use_tilted else 0.0
    tilt_val = round(float(tilt_deg), 1) if use_tilted else 0.0
    day_base = f"{float(latitude):.4f},{float(longitude):.4f}:{use_tilted}:{tilt_val}:{om_az}"
    clean_hours = []
    for h in hours:
        iso = str(h.get("isoHour", ""))
        if len(iso) < 16 or not iso[:4].isdigit():
            continue
        def num(key, lo, hi):
            v = h.get(key)
            return float(v) if isinstance(v, (int, float)) and lo <= v <= hi else None
        clean_hours.append({
            "isoHour": iso[:13].replace("T", " ") + ":00", "date": iso[:10], "hour": int(iso[11:13]),
            "ghiWm2": num("ghiWm2", 0, 1500), "gtiWm2": num("gtiWm2", 0, 1500) if use_tilted else None,
            "tilted": bool(use_tilted and num("gtiWm2", 0, 1500) is not None),
            "directWm2": num("directWm2", 0, 1500), "diffuseWm2": num("diffuseWm2", 0, 1500),
            "cloudPct": num("cloudPct", 0, 100), "tempC": num("tempC", -60, 70),
        })
    clean_m15 = []
    for m in minutely15:
        iso = str(m.get("isoTime", ""))
        if len(iso) < 16 or not iso[:4].isdigit():
            continue
        g = m.get("ghiWm2"); t = m.get("gtiWm2")
        clean_m15.append({
            "isoTime": iso.replace("T", " "), "date": iso[:10], "hour": int(iso[11:13]),
            "ghiWm2": float(g) if isinstance(g, (int, float)) and 0 <= g <= 1500 else None,
            "gtiWm2": float(t) if use_tilted and isinstance(t, (int, float)) and 0 <= t <= 1500 else None,
        })
    if not clean_hours:
        return 0
    payload = {
        "source": "Open-Meteo (via browser)", "tiltedPlane": any(h["tilted"] for h in clean_hours),
        "tiltDeg": tilt_val if use_tilted else None, "compassFacingDeg": compass_facing_deg if use_tilted else None,
        "hours": clean_hours, "minutely15": clean_m15,
    }
    before = len({h["date"] for h in clean_hours})
    _store_days(day_base, payload, datetime.now(SOLAR_TIMEZONE).date())
    return before


def fetch_hourly_solar_weather(
    plant: dict[str, Any] | None,
    begin_date: date,
    end_date: date,
    *,
    latitude: float | None = None,
    longitude: float | None = None,
    location_label: str | None = None,
    tilt_deg: float | None = None,
    compass_facing_deg: float | None = None,
) -> dict[str, Any] | None:
    """Fetch hourly GHI, optional tilted GTI, direct/diffuse radiation, cloud cover, and temp (IST)."""
    global _last_wx_error, _backoff_until
    if latitude is not None and longitude is not None:
        geo = {
            "name": location_label or "Pinned Roof",
            "admin1": None,
            "country": "",
            "latitude": float(latitude),
            "longitude": float(longitude),
        }
    else:
        geo = geocode_plant_location(plant)
    if not geo:
        return None

    today_ist = datetime.now(SOLAR_TIMEZONE).date()
    clamped_end = min(end_date, today_ist)
    if clamped_end < begin_date:
        return None

    use_tilted = tilt_deg is not None and compass_facing_deg is not None and tilt_deg >= 0
    om_az = compass_to_open_meteo_azimuth(compass_facing_deg) if use_tilted else 0.0
    tilt_val = round(float(tilt_deg), 1) if use_tilted else 0.0

    b_str = begin_date.isoformat()
    e_str = clamped_end.isoformat()
    cache_key = f"v4:{geo['latitude']:.4f},{geo['longitude']:.4f}:{use_tilted}:{tilt_val}:{om_az}:{b_str}:{e_str}"
    day_base = f"{geo['latitude']:.4f},{geo['longitude']:.4f}:{use_tilted}:{tilt_val}:{om_az}"
    now = time.monotonic()
    with _lock:
        hit = _wx_cache.get(cache_key)
        if hit and now - hit[0] < WEATHER_TTL_SECONDS:
            return hit[1]
    assembled = _assemble_from_days(day_base, begin_date, clamped_end, today_ist, geo, allow_stale=False)
    if assembled:
        with _lock:
            _wx_cache[cache_key] = (now, assembled)
        return assembled
    # Shared persistent cache: finished days never change, so they are fetched once for everyone.
    try:
        from storage import get_weather_cache, put_weather_cache
    except Exception:  # pragma: no cover
        get_weather_cache = put_weather_cache = None
    stored = get_weather_cache(cache_key) if get_weather_cache else None
    immutable = clamped_end < today_ist
    if stored and (immutable or time.time() - stored[1] < WEATHER_TTL_SECONDS):
        with _lock:
            _wx_cache[cache_key] = (now, stored[0])
        return stored[0]
    if now < _backoff_until:
        # The provider just refused us: do not hammer it, serve what we have (even if old).
        if stored:
            return {**stored[0], "stale": True, "asOf": stored[1]}
        return _assemble_from_days(day_base, begin_date, clamped_end, today_ist, geo, allow_stale=True)

    # Use forecast API for recent ~60 days (includes near-real-time hourly & 15-min radiation), archive for older dates
    use_archive = (today_ist - begin_date).days > 60
    endpoint = _ARCHIVE_URL if use_archive else _FORECAST_URL
    hourly_fields = "shortwave_radiation,direct_radiation,diffuse_radiation,cloud_cover,temperature_2m"
    params: dict[str, Any] = {
        "latitude": geo["latitude"],
        "longitude": geo["longitude"],
        "hourly": hourly_fields,
        "start_date": b_str,
        "end_date": e_str,
        "timezone": "Asia/Kolkata",
    }
    if not use_archive:
        params["minutely_15"] = "shortwave_radiation,global_tilted_irradiance" if use_tilted else "shortwave_radiation"
    if use_tilted:
        params["hourly"] = f"{hourly_fields},global_tilted_irradiance"
        params["tilt"] = tilt_val
        params["azimuth"] = om_az

    payload: dict[str, Any] | None = None
    attempts: list[tuple[dict[str, Any], bool]] = [(params, use_tilted)]
    if use_tilted:
        fallback_params = {
            "latitude": geo["latitude"],
            "longitude": geo["longitude"],
            "hourly": hourly_fields,
            "start_date": b_str,
            "end_date": e_str,
            "timezone": "Asia/Kolkata",
        }
        if not use_archive:
            fallback_params["minutely_15"] = "shortwave_radiation"
        attempts.append((fallback_params, False))
    else:
        attempts.append((params, False))

    for req_params, req_tilted in attempts:
        try:
            raw = _http_get_json(endpoint, req_params, timeout=9.0)
            hourly = raw.get("hourly") or {}
            times = hourly.get("time") or []
            ghi = hourly.get("shortwave_radiation") or []
            gti = hourly.get("global_tilted_irradiance") or []
            direct = hourly.get("direct_radiation") or []
            diffuse = hourly.get("diffuse_radiation") or []
            clouds = hourly.get("cloud_cover") or []
            temps = hourly.get("temperature_2m") or []

            hours: list[dict[str, Any]] = []
            for idx, t_str in enumerate(times):
                if not isinstance(t_str, str) or len(t_str) < 16:
                    continue
                ghi_v = float(ghi[idx]) if idx < len(ghi) and ghi[idx] is not None else None
                gti_v = float(gti[idx]) if req_tilted and idx < len(gti) and gti[idx] is not None else None
                hours.append({
                    "isoHour": t_str.replace("T", " "),
                    "date": t_str[:10],
                    "hour": int(t_str[11:13]),
                    "ghiWm2": ghi_v,
                    "gtiWm2": gti_v,
                    "tilted": bool(req_tilted and gti_v is not None),
                    "directWm2": float(direct[idx]) if idx < len(direct) and direct[idx] is not None else None,
                    "diffuseWm2": float(diffuse[idx]) if idx < len(diffuse) and diffuse[idx] is not None else None,
                    "cloudPct": float(clouds[idx]) if idx < len(clouds) and clouds[idx] is not None else None,
                    "tempC": float(temps[idx]) if idx < len(temps) and temps[idx] is not None else None,
                })

            m15_raw = raw.get("minutely_15") or {}
            m15_times = m15_raw.get("time") or []
            m15_ghi = m15_raw.get("shortwave_radiation") or []
            m15_gti = m15_raw.get("global_tilted_irradiance") or []
            minutely15: list[dict[str, Any]] = []
            for idx, t_str in enumerate(m15_times):
                if not isinstance(t_str, str) or len(t_str) < 16:
                    continue
                ghi_v = float(m15_ghi[idx]) if idx < len(m15_ghi) and m15_ghi[idx] is not None else None
                gti_v = float(m15_gti[idx]) if req_tilted and idx < len(m15_gti) and m15_gti[idx] is not None else None
                minutely15.append({
                    "isoTime": t_str.replace("T", " "),
                    "date": t_str[:10],
                    "hour": int(t_str[11:13]),
                    "ghiWm2": ghi_v,
                    "gtiWm2": gti_v,
                })

            if hours:
                _last_wx_error = None
                source_name = "Open-Meteo"
                sat_end = min(clamped_end, today_ist - timedelta(days=1))
                if sat_end >= begin_date:
                    try:
                        sat_params: dict[str, Any] = {
                            "latitude": geo["latitude"],
                            "longitude": geo["longitude"],
                            "hourly": "global_tilted_irradiance,shortwave_radiation" if req_tilted else "shortwave_radiation",
                            "start_date": b_str,
                            "end_date": sat_end.isoformat(),
                            "timezone": "Asia/Kolkata",
                            "models": "satellite_radiation_seamless",
                        }
                        if req_tilted:
                            sat_params["tilt"] = tilt_val
                            sat_params["azimuth"] = om_az
                        sat_raw = _http_get_json(_SATELLITE_URL, sat_params, timeout=9.0)
                        sat_h = sat_raw.get("hourly") or {}
                        sat_times = sat_h.get("time") or []
                        sat_ghi = sat_h.get("shortwave_radiation") or []
                        sat_gti = sat_h.get("global_tilted_irradiance") or []
                        sat_by_iso: dict[str, tuple[float | None, float | None]] = {}
                        for idx, t_str in enumerate(sat_times):
                            if not isinstance(t_str, str) or len(t_str) < 16:
                                continue
                            s_ghi = float(sat_ghi[idx]) if idx < len(sat_ghi) and sat_ghi[idx] is not None else None
                            s_gti = float(sat_gti[idx]) if req_tilted and idx < len(sat_gti) and sat_gti[idx] is not None else None
                            if s_ghi is not None or s_gti is not None:
                                sat_by_iso[t_str.replace("T", " ")] = (s_ghi, s_gti)
                        merged_count = 0
                        for h_row in hours:
                            hit_sat = sat_by_iso.get(h_row["isoHour"])
                            if not hit_sat:
                                continue
                            s_ghi, s_gti = hit_sat
                            if s_ghi is not None:
                                h_row["ghiWm2"] = s_ghi
                            if s_gti is not None:
                                h_row["gtiWm2"] = s_gti
                                h_row["tilted"] = True
                            if s_ghi is not None or s_gti is not None:
                                merged_count += 1
                        if merged_count > 0:
                            source_name = (
                                "Open-Meteo Satellite"
                                if clamped_end <= sat_end
                                else "Open-Meteo Satellite + Forecast"
                            )
                    except Exception:
                        pass

                payload = {
                    "source": source_name,
                    "location": geo,
                    "tiltedPlane": req_tilted and any(row["gtiWm2"] is not None for row in hours),
                    "tiltDeg": tilt_val if req_tilted else None,
                    "compassFacingDeg": compass_facing_deg if req_tilted else None,
                    "gridLatitude": raw.get("latitude"),
                    "gridLongitude": raw.get("longitude"),
                    "elevationM": raw.get("elevation"),
                    "startDate": b_str,
                    "endDate": e_str,
                    "hours": hours,
                    "minutely15": minutely15,
                }
                break
        except urllib.error.HTTPError as exc:
            body_snip = ""
            try:
                body_snip = exc.read().decode("utf-8", "ignore")[:180]
            except Exception:
                pass
            _last_wx_error = f"Open-Meteo HTTP {exc.code}: {body_snip or exc.reason}"
            print(f"[weather] {_last_wx_error}", flush=True)
            payload = None
        except Exception as exc:
            _last_wx_error = f"Open-Meteo {type(exc).__name__}: {exc}"
            print(f"[weather] {_last_wx_error}", flush=True)
            payload = None

    if payload is not None:
        with _lock:
            _wx_cache[cache_key] = (now, payload)
        # Saved per day (below), not per window: windows overlap, so a copy per window only piles up.
        _store_days(day_base, payload, today_ist)
        return payload
    if _last_wx_error and ("429" in _last_wx_error or "limit" in _last_wx_error.lower()):
        _backoff_until = time.monotonic() + 600
    if stored:
        return {**stored[0], "stale": True, "asOf": stored[1]}
    return _assemble_from_days(day_base, begin_date, clamped_end, today_ist, geo, allow_stale=True)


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
    data = _http_get_json(_NASA_URL, params, timeout=15.0)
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
            data = _http_get_json(_HIST_FORECAST_URL, {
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
