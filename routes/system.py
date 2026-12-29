"""Server status: FoxESS and database usage reports, and the health check."""

from __future__ import annotations

from typing import Any
import logging
import os
import threading
import time

from fastapi import APIRouter, HTTPException, Query
from auth import auth_required as _auth_required
from config import RUNNING_ON_RENDER
from storage import check_storage
from storage import get_storage_mode
from storage import list_stored_accounts
import usage
from accounts_store import load_accounts

router = APIRouter()


@router.get("/api/usage")
def get_foxess_usage_report(days: int = Query(7, ge=1, le=60)) -> dict[str, Any]:
    """FoxESS calls made by this server, per day, split by why they were made and per plant."""
    return usage.build_report(days, {a.name for a in load_accounts()})


@router.get("/api/usage/calls")
def get_todays_calls(limit: int = Query(300, ge=1, le=1000)) -> dict[str, Any]:
    """Today's FoxESS calls one by one, newest first, for this person's plants."""
    rows = usage.todays_calls({a.name for a in load_accounts()})
    return {"total": len(rows), "calls": rows[:limit]}


@router.get("/api/usage/recent")
def get_recent_foxess_calls(limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    """The newest FoxESS calls and skipped calls of this server process, with who caused each (for debugging)."""
    return {"calls": usage.latest_calls({a.name for a in load_accounts()}, limit)}


def _storage_answers(wait: float = 1.5) -> bool:
    """Whether the database answers within `wait` seconds. A fresh disk is still copying the database down for a few seconds after a
    wake-up; the health check must not hang on that (a pinger or Render would time out), so it says "starting" instead."""
    done = threading.Event()
    failed: list[BaseException] = []

    def look() -> None:
        try:
            check_storage()
        except BaseException as exc:  # noqa: BLE001
            failed.append(exc)
        finally:
            done.set()

    threading.Thread(target=look, daemon=True, name="health-storage").start()
    if not done.wait(wait):
        return False
    if failed:
        raise failed[0]
    return True


@router.get("/api/health")
def health() -> dict[str, Any]:
    try:
        if RUNNING_ON_RENDER and (get_storage_mode() != "postgres" or not os.getenv("SESSION_SECRET", "").strip()):
            raise RuntimeError("Render requires DATABASE_URL and SESSION_SECRET.")
        if not _storage_answers():
            return {"status": "starting", "timestamp": int(time.time() * 1000), "storageMode": get_storage_mode()}
    except Exception as exc:
        logging.getLogger("uvicorn.error").error(
            "Health check failed: %s: %s (storage=%s, render=%s, session_secret_set=%s, database_url_set=%s)",
            type(exc).__name__, exc, get_storage_mode(), RUNNING_ON_RENDER,
            bool(os.getenv("SESSION_SECRET", "").strip()), bool(os.getenv("DATABASE_URL", "").strip()),
        )
        raise HTTPException(status_code=503, detail="Storage or deployment configuration is unavailable.") from None
    return {
        "status": "ok",
        "timestamp": int(time.time() * 1000),
        "storageMode": get_storage_mode(),
        **({} if _auth_required() else {"accountCount": len(list_stored_accounts())}),
    }
