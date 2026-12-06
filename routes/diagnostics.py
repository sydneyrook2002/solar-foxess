"""Side-by-side diagnostics and their exports."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from analytics import export_timeline_csv
from fastapi.responses import JSONResponse
from fastapi.responses import Response
import diagnostics_service

router = APIRouter()


@router.get("/api/diagnostics")
def get_diagnostics(
    start_date: str | None = Query(None, description="YYYY-MM-DD or YYYY-MM-DDTHH:MM"),
    end_date: str | None = Query(None, description="YYYY-MM-DD or YYYY-MM-DDTHH:MM"),
    days: int = Query(2, ge=1, le=7),
    reference: str | None = Query(None),
    volt_threshold: float = Query(245.0, ge=100.0, le=500.0),
    bin_width: float = Query(0.5, ge=0.25, le=1.0),
    refresh: bool = Query(False),
    account_ids: list[str] | None = Query(None),
    reference_id: str | None = Query(None),
) -> dict[str, Any]:
    return diagnostics_service.build_diagnostics_payload(start_date, end_date, days, reference, volt_threshold, bin_width, refresh, account_ids, reference_id)


@router.get("/api/export/telemetry.csv")
def export_telemetry_csv(
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    days: int = Query(2, ge=1, le=7),
    reference: str | None = Query(None),
    volt_threshold: float = Query(245.0, ge=100.0, le=500.0),
    bin_width: float = Query(0.5, ge=0.25, le=1.0),
    account_ids: list[str] | None = Query(None),
    reference_id: str | None = Query(None),
) -> Response:
    diag = diagnostics_service.build_diagnostics_payload(start_date, end_date, days, reference, volt_threshold, bin_width, False, account_ids, reference_id)
    csv_text = export_timeline_csv(diag)
    return Response(
        content=csv_text,
        media_type="text/csv",
        headers={"Content-Disposition": "attachment; filename=foxess_aligned_telemetry.csv"},
    )


@router.get("/api/export/diagnostics.json")
def export_diagnostics_json(
    start_date: str | None = Query(None),
    end_date: str | None = Query(None),
    days: int = Query(2, ge=1, le=7),
    reference: str | None = Query(None),
    volt_threshold: float = Query(245.0, ge=100.0, le=500.0),
    bin_width: float = Query(0.5, ge=0.25, le=1.0),
    account_ids: list[str] | None = Query(None),
    reference_id: str | None = Query(None),
) -> JSONResponse:
    diag = diagnostics_service.build_diagnostics_payload(start_date, end_date, days, reference, volt_threshold, bin_width, False, account_ids, reference_id)
    return JSONResponse(
        content=diag,
        headers={"Content-Disposition": "attachment; filename=foxess_diagnostics.json"},
    )
