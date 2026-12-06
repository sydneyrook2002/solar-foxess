"""The plants a signed-in person can see, kept briefly in memory per workspace.

Who owns or follows which plant changes only on an edit, so the list is cached for a few seconds and dropped on every edit
(`invalidate_accounts_cache`). Loading also teaches the FoxESS client which plant each API key belongs to, so calls can be counted per plant.
"""

from __future__ import annotations

import time
from threading import Lock

from fastapi import HTTPException

from foxess_client import register_key_label
from storage import StoredAccount, list_stored_accounts, workspace_id

_accounts_lock = Lock()

_ACCOUNTS_CACHE: dict[str, tuple[float, list]] = {}
ACCOUNTS_CACHE_SECONDS = 20


def load_accounts() -> list[StoredAccount]:
    """Load configured FoxESS accounts from persistent storage (seeded from .env on first run)."""
    # Who owns or follows which plant changes only on an edit, so it is kept briefly per user and dropped on every edit.
    scope = workspace_id.get()
    with _accounts_lock:
        hit = _ACCOUNTS_CACHE.get(scope)
        if hit and time.monotonic() - hit[0] < ACCOUNTS_CACHE_SECONDS:
            return list(hit[1])
    accounts = list_stored_accounts()
    for acc in accounts:
        register_key_label(acc.api_key, acc.name)
    with _accounts_lock:
        _ACCOUNTS_CACHE[scope] = (time.monotonic(), accounts)
    return list(accounts)


def get_account_or_404(account_id: str, device_sn: str | None = None) -> StoredAccount:
    for acc in load_accounts():
        if acc.id == account_id and (device_sn is None or acc.can_edit or acc.primary_sn == device_sn):
            return acc
    raise HTTPException(status_code=404, detail=f"Account '{account_id}' not found.")


def invalidate_accounts_cache(all_workspaces: bool = False) -> None:
    """Forget the cached plant list (this workspace's, or everyone's) so the next read comes from the database."""
    with _accounts_lock:
        if all_workspaces:
            _ACCOUNTS_CACHE.clear()
        else:
            _ACCOUNTS_CACHE.pop(workspace_id.get(), None)

