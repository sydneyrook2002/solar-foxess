"""The clear-day benchmark and the sunlight check."""

from __future__ import annotations

from datetime import date
from typing import Any

from fastapi import APIRouter, Query
import benchmark_service

router = APIRouter()


@router.get("/api/accounts/{account_id}/devices/{sn}/clear-benchmark")
def get_clear_benchmark(account_id: str, sn: str, date: str = Query(..., description="YYYY-MM-DD, the day being viewed")) -> dict[str, Any]:
    """The plant's own typical output curve on its clear days, set by capacity utilisation factor."""
    return benchmark_service.clear_benchmark_data(account_id, sn, date)


@router.get("/api/sunlight-check")
def get_sunlight_check(days: int = Query(30, ge=7, le=60), refresh: bool = Query(False)) -> dict[str, Any]:
    """Open-Meteo daily sunlight against NASA POWER (free satellite series) per site, so the sunlight model can be checked."""
    return benchmark_service.sunlight_check_data(days, refresh)
