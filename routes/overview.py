"""The overview of every plant and the FoxESS variable catalog."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Query
from accounts_store import load_accounts
from cache import get_cached as _get_cached
from cache import set_cached as _set_cached
from foxess_client import FoxESSError
from foxess_gateway import foxess
import overview_service
from stops_service import log_predictions_for_all_plants

router = APIRouter()


@router.get("/api/overview")
def get_overview(refresh: bool = Query(False)) -> dict[str, Any]:
    data = overview_service.get_overview_data(refresh)
    log_predictions_for_all_plants()  # each visit notes every plant's forecast for this hour in the prediction log
    return data


@router.get("/api/variables")
def get_variable_catalog(refresh: bool = Query(False)) -> dict[str, Any]:
    cached = _get_cached("variables", force_refresh=refresh)
    if cached is not None:
        return cached

    accounts = load_accounts()
    if not accounts:
        raise HTTPException(status_code=400, detail="No FoxESS accounts configured in .env.")

    client = foxess(accounts[0])
    try:
        catalog = client.get_variables()
    except FoxESSError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    return _set_cached("variables", {"variables": catalog})
