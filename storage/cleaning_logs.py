"""The wash log: when each plant's panels were cleaned."""

from __future__ import annotations

import uuid
from contextlib import closing
from datetime import datetime
from datetime import timezone
from typing import Any

from storage.accounts import _sync_missing_owner_links
from storage.engine import _connect, _engine_mode, _placeholder, workspace_id
from storage.schema import init_storage


def list_cleaning_logs(account_id: str | None = None) -> list[dict[str, Any]]:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    with closing(_connect()) as conn:
        cur = conn.cursor()
        _sync_missing_owner_links(cur, mode, scope)
        if account_id:
            cur.execute(
                f"""
                SELECT c.id, c.account_id, c.cleaned_date, c.note, c.wash_time, c.created_at
                FROM cleaning_logs c
                JOIN user_plant_links l ON l.account_id = c.account_id AND l.workspace_id = {ph}
                WHERE c.account_id = {ph}
                ORDER BY c.cleaned_date DESC, c.created_at DESC
                """,
                (scope, account_id),
            )
        else:
            cur.execute(
                f"""
                SELECT c.id, c.account_id, c.cleaned_date, c.note, c.wash_time, c.created_at
                FROM cleaning_logs c
                JOIN user_plant_links l ON l.account_id = c.account_id AND l.workspace_id = {ph}
                ORDER BY c.cleaned_date DESC, c.created_at DESC
                """,
                (scope,),
            )
        rows = cur.fetchall()
        if mode == "sqlite":
            conn.commit()
        return [
            {
                "id": r["id"],
                "accountId": r["account_id"],
                "cleanedDate": r["cleaned_date"],
                "note": r["note"],
                "washTime": r["wash_time"] if r["wash_time"] == "morning" else "evening",
                "createdAt": r["created_at"],
            }
            for r in rows
        ]


def create_cleaning_log(account_id: str, cleaned_date: str, note: str | None = None, wash_time: str = "evening") -> dict[str, Any]:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    clean_date = cleaned_date.strip()[:10]
    datetime.strptime(clean_date, "%Y-%m-%d")
    clean_note = note.strip()[:160] if note and note.strip() else None
    wash_time = "morning" if wash_time == "morning" else "evening"
    log_id = f"clean-{uuid.uuid4().hex[:10]}"
    now_iso = datetime.now(timezone.utc).isoformat()
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT 1 FROM accounts WHERE id = {ph} AND workspace_id = {ph}", (account_id, scope))
        if not cur.fetchone():
            raise ValueError("Plant not found in this workspace.")
        cur.execute(
            f"""
            INSERT INTO cleaning_logs (id, workspace_id, account_id, cleaned_date, note, wash_time, created_at)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (log_id, scope, account_id, clean_date, clean_note, wash_time, now_iso),
        )
        if mode == "sqlite":
            conn.commit()
    return {
        "id": log_id,
        "accountId": account_id,
        "cleanedDate": clean_date,
        "note": clean_note,
        "washTime": wash_time,
        "createdAt": now_iso,
    }


def delete_cleaning_log(log_id: str) -> bool:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(
            f"""
            DELETE FROM cleaning_logs
            WHERE id = {ph}
              AND (
                account_id IN (SELECT id FROM accounts WHERE workspace_id = {ph})
                OR account_id IN (SELECT account_id FROM user_plant_links WHERE workspace_id = {ph} AND role = 'owner')
                OR workspace_id = {ph}
              )
            """,
            (log_id, scope, scope, scope),
        )
        deleted = cur.rowcount > 0
        if mode == "sqlite":
            conn.commit()
        return deleted
