"""Side-by-side comparison of plants: history, report and month-by-month totals."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
import compare_service
import model_compare_service
import prediction_service
import stops_service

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


@router.get("/api/compare/model")
def compare_model(
    start_date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end_date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    account_ids: list[str] = Query(...),
) -> dict[str, Any]:
    """Expected (each plant's own solar model) against generated, day by day, and where the difference went."""
    return model_compare_service.model_compare_data(account_ids[:12], start_date, end_date)


@router.get("/api/compare/stops")
def compare_stops(
    start_date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    end_date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
    account_ids: list[str] = Query(...),
) -> dict[str, Any]:
    """Every time output fell to nothing or readings stopped, with what each inverter recorded about it."""
    return stops_service.stops_data(account_ids[:12], start_date, end_date)


@router.get("/api/accounts/{account_id}/day-forecast")
def day_forecast(account_id: str, date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")) -> dict[str, Any]:
    """This plant's expected output through a day and, for today, how much it is likely still to make."""
    return stops_service.day_forecast_data(account_id, date)


@router.get("/api/predictions")
def predictions(days: int = Query(7, ge=1, le=60)) -> dict[str, Any]:
    """What the app predicted and, for days that are over, how it turned out."""
    return prediction_service.predictions_data(days)
