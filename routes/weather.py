"""Sunlight: the browser hands over what it fetched, and a plant's weather with expected output."""

from __future__ import annotations

from typing import Any

import logging
from datetime import datetime, timedelta
from fastapi import APIRouter, HTTPException, Query
from accounts_store import load_accounts
from cache import sunlight_arrived
from solar_model.site import resolve_site_profile
from solar_model.timeutil import SOLAR_TIMEZONE
from schemas import WeatherContribution
from weather_client import days_missing, fetch_hourly_solar_weather, store_contributed_weather
import orientation_service
import weather_service

router = APIRouter()
SUNLIGHT_DAYS = 45   # as far back as a plant's expected line looks


@router.get("/api/weather/missing")
def get_missing_sunlight() -> dict[str, Any]:
    """The server asks Open-Meteo for every plant's roof first. What it still has not got (its address is refused) is listed,
    for the browser to fetch with its own connection and hand over."""
    today = datetime.now(SOLAR_TIMEZONE).date()
    begin = today - timedelta(days=SUNLIGHT_DAYS)
    out, seen = [], set()
    for acc in load_accounts():
        p = resolve_site_profile(acc.site_meta, acc.array_spec)
        roof = (p.get("latitude"), p.get("longitude"), p.get("tiltDeg"), p.get("facingDeg"))
        if roof[0] is None or roof[1] is None or roof in seen:
            continue
        seen.add(roof)
        try:
            fetch_hourly_solar_weather(None, begin, today, latitude=roof[0], longitude=roof[1], location_label=p.get("locationLabel"),
                                       tilt_deg=roof[2], compass_facing_deg=roof[3])
        except Exception:  # noqa: BLE001 - then the browser is asked for all of it
            pass
        days = days_missing(*roof, begin, today)
        if days:
            out.append({"latitude": roof[0], "longitude": roof[1], "tiltDeg": roof[2], "facingDeg": roof[3], "start": days[0], "end": days[-1]})
    return {"sites": out}


@router.post("/api/weather/contribute")
def contribute_weather(payload: WeatherContribution) -> dict[str, Any]:
    """The browser asked Open-Meteo itself (the server's address is refused) and hands the answer over. Accepted only for a
    place one of this workspace's own plants is pinned at, and only plausible values are kept."""
    def pinned(a: Any) -> bool:
        m = a.site_meta or {}
        try:
            return abs(float(m["latitude"]) - payload.latitude) < 0.0006 and abs(float(m["longitude"]) - payload.longitude) < 0.0006
        except (KeyError, TypeError, ValueError):
            return False
    if not any(pinned(a) for a in load_accounts()):
        raise HTTPException(status_code=400, detail="Sunlight data is only accepted for a place one of your plants is pinned at.")
    kept = store_contributed_weather(payload.latitude, payload.longitude, payload.tiltDeg, payload.facingDeg, payload.hours, payload.minutely15, payload.tilted, satellite=payload.satellite)
    logging.getLogger("uvicorn.error").info("sunlight handed over by a browser: %d day(s) kept", kept)
    if kept:
        sunlight_arrived()
    return {"daysKept": kept}


@router.get("/api/accounts/{account_id}/weather")
def get_account_weather(
    account_id: str,
    hours: int = Query(24, ge=1, le=72),
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    return weather_service.get_account_weather_data(account_id, hours, start_date, end_date, refresh)


@router.get("/api/accounts/{account_id}/orientation-check")
def get_orientation_check(account_id: str, days: int = Query(14, ge=3, le=21), refresh: bool = Query(False)) -> dict[str, Any]:
    """Does the roof angle entered for this plant match its real output over the last finished days?"""
    return orientation_service.orientation_check_data(account_id, days, refresh)
