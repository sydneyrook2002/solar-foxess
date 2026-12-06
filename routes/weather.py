"""Sunlight: the browser hands over what it fetched, and a plant's weather with expected output."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from accounts_store import load_accounts
from schemas import WeatherContribution
from weather_client import store_contributed_weather
import orientation_service
import weather_service

router = APIRouter()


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
