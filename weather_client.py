"""Hourly sunlight and weather for a plant, from Open-Meteo, with a per-day database cache and a back-off after rate limits.

The pieces around it: weather_http (requests and their log), weather_places (place to coordinates), weather_satellite (NASA POWER and model checks).
"""

from __future__ import annotations

import time
import urllib.error
from datetime import date, datetime, timedelta, timezone
import threading
from contextvars import copy_context
from threading import Lock
from typing import Any
import weather_http
from weather_places import geocode_plant_location

SOLAR_TIMEZONE = timezone(timedelta(hours=5, minutes=30))

_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

_ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"

_SATELLITE_URL = "https://satellite-api.open-meteo.com/v1/archive"

_wx_cache: dict[str, tuple[float, dict[str, Any] | None]] = {}

_lock = Lock()

_last_wx_error: str | None = None

_backoff_until: float = 0.0

WEATHER_TTL_SECONDS = 30 * 60
# Today's hours ahead are the average of four forecasts. Replayed on 156 plant-days it cut the morning miss on bad days from
# 2.2 kWh (one forecast) to 1.4 kWh, and on all days from 1.6 to 1.35.
FORECAST_MODELS = ("best_match", "ecmwf_ifs025", "gfs_seamless", "icon_seamless")


SHORT_BACKOFF_SECONDS = 600


def backoff_seconds(error: str, now: datetime | None = None) -> float:
    """How long to stop asking after a refusal. A used-up DAILY limit only resets at 00:00 UTC, so wait until then (asking every
    10 minutes cannot help and only burns requests); an hourly or per-minute limit clears sooner, so the short wait stays."""
    if "daily" not in error.lower():
        return SHORT_BACKOFF_SECONDS
    now = now or datetime.now(timezone.utc)
    midnight = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    # A little past midnight, never less than the short wait.
    return max(SHORT_BACKOFF_SECONDS, (midnight - now).total_seconds() + 60)


def get_last_weather_error() -> str | None:
    return _last_wx_error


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
        # Flat-ground sunlight saved under a tilted roof's key (a failed request once fell back to it) cannot answer for that roof.
        if ":True:" in base and not (entry.get("meta") or {}).get("tiltedPlane"):
            return None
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
        # Copies saved before the satellite rule still carry the forecast model's 15-minute series; it is not offered beside measured hours.
        "minutely15": [] if any(str((e.get("meta") or {}).get("source", "")).startswith("Open-Meteo Satellite") for e, _, _ in entries)
        else [m for e, _, _ in entries for m in e.get("minutely15", [])],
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


def days_missing(latitude: float, longitude: float, tilt_deg: float | None, compass_facing_deg: float | None, begin: date, end: date) -> list[str]:
    """The days of this roof with no stored sunlight, plus today when its copy is over an hour old."""
    use_tilted = tilt_deg is not None and compass_facing_deg is not None and tilt_deg >= 0
    om_az = compass_to_open_meteo_azimuth(compass_facing_deg) if use_tilted else 0.0
    tilt_val = round(float(tilt_deg), 1) if use_tilted else 0.0
    base = f"{float(latitude):.4f},{float(longitude):.4f}:{use_tilted}:{tilt_val}:{om_az}"
    days = [(begin + timedelta(days=i)).isoformat() for i in range((end - begin).days + 1)]
    found = _day_cache_get_many([f"v4d:{base}:{d}" for d in days])
    today = datetime.now(SOLAR_TIMEZONE).date().isoformat()
    out = []
    for d in days:
        got = found.get(f"v4d:{base}:{d}")
        flat = got and use_tilted and not (got[0].get("meta") or {}).get("tiltedPlane")
        if not got or flat or (d == today and time.time() - got[1] > 3600):
            out.append(d)
    return out


def store_contributed_weather(
    latitude: float, longitude: float, tilt_deg: float | None, compass_facing_deg: float | None,
    hours: list[dict[str, Any]], minutely15: list[dict[str, Any]], tilted: bool, satellite: bool = False,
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
        "source": "Open-Meteo Satellite (via browser)" if satellite else "Open-Meteo (via browser)", "tiltedPlane": any(h["tilted"] for h in clean_hours),
        "tiltDeg": tilt_val if use_tilted else None, "compassFacingDeg": compass_facing_deg if use_tilted else None,
        "hours": clean_hours, "minutely15": [] if satellite else clean_m15,
    }
    before = len({h["date"] for h in clean_hours})
    _store_days(day_base, payload, datetime.now(SOLAR_TIMEZONE).date())
    return before


def _average_forecasts(hours: list[dict[str, Any]], params: dict[str, Any], day: str) -> bool:
    """Put the average of the forecast models in place of one model's sunlight for this day. False, rows untouched, if it cannot be had."""
    fields = [f for f in ("shortwave_radiation", "global_tilted_irradiance") if f in params["hourly"].split(",")]
    ask = {**params, "hourly": ",".join(fields), "start_date": day, "end_date": day, "models": ",".join(FORECAST_MODELS)}
    ask.pop("minutely_15", None)
    try:
        got = weather_http.get_json(_FORECAST_URL, ask, timeout=9.0).get("hourly") or {}
    except Exception:
        return False
    at = {str(t).replace("T", " "): i for i, t in enumerate(got.get("time") or [])}
    changed = False
    for row in hours:
        i = at.get(row["isoHour"])
        if row["date"] != day or i is None:
            continue
        for field, key in (("shortwave_radiation", "ghiWm2"), ("global_tilted_irradiance", "gtiWm2")):
            values = [got[f"{field}_{m}"][i] for m in FORECAST_MODELS if i < len(got.get(f"{field}_{m}") or [])]
            values = [float(v) for v in values if v is not None]
            if values and row.get(key) is not None:
                row[key] = round(sum(values) / len(values), 1)
                changed = True
    return changed


_renewing: set[str] = set()


def _renew_behind(key: str, ask: dict[str, Any]) -> None:
    """Fetch the range again on a background thread, one at a time per range; the answer lands in the stored copies."""
    with _lock:
        if key in _renewing:
            return
        _renewing.add(key)

    def work() -> None:
        try:
            fetch_hourly_solar_weather(**ask, _renew=True)
        except Exception:
            pass
        finally:
            with _lock:
                _renewing.discard(key)

    threading.Thread(target=copy_context().run, args=(work,), daemon=True, name="weather-renew").start()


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
    _renew: bool = False,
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
    if not _renew:
        # Today's sunlight changes, but a copy kept earlier today is still the best answer at once: show it and renew it behind the scenes.
        held = _assemble_from_days(day_base, begin_date, clamped_end, today_ist, geo, allow_stale=True)
        if held and now >= _backoff_until and time.time() - held.get("asOf", time.time()) < 8 * 3600:
            _renew_behind(cache_key, dict(plant=plant, begin_date=begin_date, end_date=end_date, latitude=latitude, longitude=longitude,
                                          location_label=location_label, tilt_deg=tilt_deg, compass_facing_deg=compass_facing_deg))
            return {k: v for k, v in held.items() if k not in ("stale", "asOf")}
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
            raw = weather_http.get_json(endpoint, req_params, timeout=9.0)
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
                if clamped_end == today_ist and _average_forecasts(hours, req_params, today_ist.isoformat()):
                    minutely15 = [m for m in minutely15 if m["date"] != today_ist.isoformat()]  # one model's quarter hours would disagree
                sat_end = clamped_end  # today too: the satellite feed holds every hour already past, the rest of today stays forecast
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
                        sat_raw = weather_http.get_json(_SATELLITE_URL, sat_params, timeout=9.0)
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
                            source_name = "Open-Meteo Satellite" if clamped_end < today_ist else "Open-Meteo Satellite + Forecast"
                            # The 15-minute series comes from the forecast model, whose sunlight disagrees with the satellite's (it put
                            # the morning 30-60% too low and the afternoon too high against real output). Once measured hours exist, the
                            # hourly rows are the sunlight, so the 15-minute series is not offered beside them.
                            minutely15 = []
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

    if payload is not None and use_tilted and not payload["tiltedPlane"]:
        # The roof-angle request failed and only flat-ground sunlight came back: prefer an older proper copy, and keep nothing of this,
        # so the next look asks again.
        return _assemble_from_days(day_base, begin_date, clamped_end, today_ist, geo, allow_stale=True) or payload
    if payload is not None:
        with _lock:
            _wx_cache[cache_key] = (now, payload)
        # Saved per day (below), not per window: windows overlap, so a copy per window only piles up.
        _store_days(day_base, payload, today_ist)
        return payload
    if _last_wx_error and ("429" in _last_wx_error or "limit" in _last_wx_error.lower()):
        _backoff_until = time.monotonic() + backoff_seconds(_last_wx_error)
    if stored:
        return {**stored[0], "stale": True, "asOf": stored[1]}
    return _assemble_from_days(day_base, begin_date, clamped_end, today_ist, geo, allow_stale=True)
