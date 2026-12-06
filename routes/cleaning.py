"""The cleaning tracker and the wash log."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from schemas import CleaningLogPayload
import cleaning_service

router = APIRouter()


@router.get("/api/cleaning")
def get_cleaning_tracker(
    account_ids: list[str] | None = Query(None),
    reference_id: str | None = Query(None),
    days: int = Query(45, ge=7, le=90),
    refresh: bool = Query(False),
) -> dict[str, Any]:
    return cleaning_service.get_cleaning_data(account_ids, reference_id, days, refresh)


@router.post("/api/cleaning")
def add_cleaning_entry(payload: CleaningLogPayload) -> dict[str, Any]:
    return cleaning_service.add_wash(payload.accountId, payload.cleanedDate, payload.note, payload.washTime)


@router.delete("/api/cleaning/{log_id}")
def remove_cleaning_entry(log_id: str) -> dict[str, Any]:
    return cleaning_service.remove_wash(log_id)
