"""Side-by-side comparison of plants: history, report and month-by-month totals."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
import compare_service

router = APIRouter()


@router.get("/api/compare/history")
def compare_history(
    hours: int = Query(24, ge=1, le=72),
    variables: str = Query("pv1Power,pv1Volt,pv1Current,generationPower,RVolt,invTemperation"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    return compare_service.compare_history_data(hours, variables, refresh)


@router.get("/api/compare/report")
def compare_report(
    dimension: str = Query("month", pattern="^(day|month|year)$"),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    return compare_service.compare_report_data(dimension, refresh)


@router.get("/api/compare/monthly")
def compare_monthly_drift(
    year: int | None = Query(None),
    account_ids: list[str] | None = Query(None),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    """Compare month-by-month energy totals across N selected plants since commissioning."""
    return compare_service.compare_monthly_data(year, account_ids, refresh)
