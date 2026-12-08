"""Plants: list, link, add, edit, remove, with per-workspace links to shared plants."""

from __future__ import annotations

import json
import uuid
from contextlib import closing
from datetime import datetime
from datetime import timezone
from typing import Any

from storage.community import _community_suggestion
from storage.engine import OWNER_WORKSPACE, _connect, _engine_mode, _placeholder, workspace_id
from storage.models import StoredAccount
from storage.schema import init_storage
from storage.site_meta import format_array_spec, normalize_site_meta


def _upsert_plant_link(
    cur,
    mode: str,
    scope: str,
    account_id: str,
    *,
    role: str,
    alias_name: str | None = None,
    is_primary: bool = False,
    sort_order: int = 0,
) -> None:
    ph = _placeholder(mode)
    now_iso = datetime.now(timezone.utc).isoformat()
    prim_int = 1 if is_primary else 0
    if mode == "postgres":
        cur.execute(
            f"""
            INSERT INTO user_plant_links (workspace_id, account_id, role, alias_name, is_primary, sort_order, created_at)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            ON CONFLICT (workspace_id, account_id) DO UPDATE SET
                role = CASE WHEN EXCLUDED.role = 'owner' THEN 'owner' ELSE user_plant_links.role END,
                alias_name = COALESCE(EXCLUDED.alias_name, user_plant_links.alias_name),
                is_primary = GREATEST(user_plant_links.is_primary, EXCLUDED.is_primary)
            """,
            (scope, account_id, role, alias_name, prim_int, sort_order, now_iso),
        )
    else:
        cur.execute(
            f"""
            INSERT OR IGNORE INTO user_plant_links (workspace_id, account_id, role, alias_name, is_primary, sort_order, created_at)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (scope, account_id, role, alias_name, prim_int, sort_order, now_iso),
        )
        if role == "owner" or is_primary or alias_name is not None:
            cur.execute(
                f"""
                UPDATE user_plant_links
                SET role = CASE WHEN {ph} = 'owner' THEN 'owner' ELSE role END,
                    alias_name = COALESCE({ph}, alias_name),
                    is_primary = CASE WHEN {ph} > 0 THEN 1 ELSE is_primary END  -- also replayed on Neon, which has no two-value MAX
                WHERE workspace_id = {ph} AND account_id = {ph}
                """,
                (role, alias_name, prim_int, scope, account_id),
            )


def _sync_missing_owner_links(cur, mode: str, scope: str) -> None:
    ph = _placeholder(mode)
    cur.execute(
        f"""
        SELECT id, sort_order, created_at
        FROM accounts
        WHERE workspace_id = {ph}
          AND NOT EXISTS (
              SELECT 1 FROM user_plant_links l WHERE l.workspace_id = {ph} AND l.account_id = accounts.id
          )
        ORDER BY sort_order ASC, created_at ASC
        """,
        (scope, scope),
    )
    missing = cur.fetchall()
    for idx, row in enumerate(missing):
        _upsert_plant_link(
            cur,
            mode,
            scope,
            row["id"],
            role="owner",
            is_primary=(idx == 0 and int(row["sort_order"] or 0) <= 1),
            sort_order=int(row["sort_order"] or idx + 1),
        )


def list_stored_accounts() -> list[StoredAccount]:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    conn = _connect()
    try:
        cur = conn.cursor()
        _sync_missing_owner_links(cur, mode, scope)
        cur.execute(
            f"""
            SELECT a.id, a.name, a.api_key, a.base_url, a.dc_capacity_kwp, a.sort_order,
                   a.array_spec, a.site_meta, a.workspace_id AS owner_workspace_id, a.primary_sn,
                   l.role AS link_role, l.alias_name, l.is_primary, l.sort_order AS link_order,
                   l.site_meta_override, l.dc_override,
                   a.community_site_meta, a.community_dc, a.community_at, a.community_reviewed_at
            FROM accounts a
            JOIN user_plant_links l ON l.account_id = a.id
            WHERE l.workspace_id = {ph}
            ORDER BY l.is_primary DESC, CASE WHEN a.workspace_id = {ph} THEN 0 ELSE 1 END,
                     l.sort_order ASC, a.sort_order ASC, a.created_at ASC
            """,
            (scope, scope),
        )
        rows = cur.fetchall()
        if mode == "sqlite":
            conn.commit()
        def _details(r):
            """Effective (site meta, kWp, site source, kWp source): this user's own > the owner's > other users'."""
            owner_meta = normalize_site_meta(r["site_meta"])
            shared_meta = normalize_site_meta(r["community_site_meta"])
            meta = {**(shared_meta or {}), **(owner_meta or {})} or None
            site_src = "owner" if owner_meta else "community" if shared_meta else None
            dc = r["dc_capacity_kwp"] or r["community_dc"] or None
            dc_src = "owner" if r["dc_capacity_kwp"] else "community" if r["community_dc"] else None
            if r["owner_workspace_id"] != scope:
                mine = normalize_site_meta(r["site_meta_override"])
                if mine:
                    meta, site_src = {**(meta or {}), **mine}, "mine"
                if r["dc_override"]:
                    dc, dc_src = r["dc_override"], "mine"
            return meta, dc, site_src, dc_src

        details = {r["id"]: _details(r) for r in rows}
        suggestions = {r["id"]: _community_suggestion(r) if r["owner_workspace_id"] == scope else None for r in rows}
        return [
            StoredAccount(
                id=r["id"],
                name=(r["alias_name"] or r["name"]) if r["owner_workspace_id"] != scope else r["name"],
                api_key=r["api_key"],
                base_url=r["base_url"],
                dc_capacity_kwp=details[r["id"]][1],
                sort_order=int(r["link_order"] or r["sort_order"] or 0),
                array_spec=r["array_spec"],
                site_meta=details[r["id"]][0],
                site_source=details[r["id"]][2],
                dc_source=details[r["id"]][3],
                suggestion=suggestions[r["id"]],
                owner_workspace_id=r["owner_workspace_id"],
                primary_sn=r["primary_sn"],
                access_role="owner" if r["owner_workspace_id"] == scope else (r["link_role"] or "viewer"),
                is_primary=bool(r["is_primary"]),
            )
            for r in rows
        ]
    finally:
        conn.close()


def set_link_overrides(account_id: str, *, site_meta: dict[str, Any] | None, dc_capacity_kwp: float | None) -> bool:
    """Save this user's own details for a plant they only view. Passing None clears that override."""
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    meta = normalize_site_meta(site_meta)
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(
            f"UPDATE user_plant_links SET site_meta_override = {ph}, dc_override = {ph} WHERE workspace_id = {ph} AND account_id = {ph}",
            (json.dumps(meta) if meta else None, dc_capacity_kwp, workspace_id.get(), account_id),
        )
        changed = cur.rowcount > 0
        conn.commit()
        return changed


def update_account_primary_sn(account_id: str, primary_sn: str | None) -> None:
    clean_sn = (primary_sn or "").strip()
    if not clean_sn:
        return
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(
            f"UPDATE accounts SET primary_sn = {ph} WHERE id = {ph} AND (primary_sn IS NULL OR primary_sn = '')",
            (clean_sn, account_id),
        )
        if mode == "sqlite":
            conn.commit()


def create_or_link_stored_account(
    name: str,
    api_key: str,
    base_url: str = "https://www.foxesscloud.com",
    dc_capacity_kwp: float | None = None,
    array_spec: str | None = None,
    site_meta: dict[str, Any] | None = None,
    *,
    primary_sn: str | None = None,
    for_comparison: bool = False,
    is_primary: bool = False,
    claim_by_sn: bool = False,
) -> StoredAccount:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    clean_name = name.strip()
    clean_key = api_key.strip()
    clean_url = base_url.strip().rstrip("/") or "https://www.foxesscloud.com"
    clean_sn = (primary_sn or "").strip() or None
    now_iso = datetime.now(timezone.utc).isoformat()

    conn = _connect()
    try:
        if mode == "postgres":
            conn.autocommit = False
        cur = conn.cursor()
        if mode == "postgres" and clean_sn:
            cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (clean_sn,))
        existing = None
        if clean_sn and (for_comparison or claim_by_sn):
            cur.execute(
                f"SELECT * FROM accounts WHERE primary_sn = {ph} ORDER BY created_at ASC LIMIT 1",
                (clean_sn,),
            )
            existing = cur.fetchone()
        if not existing:
            cur.execute(
                f"SELECT * FROM accounts WHERE api_key = {ph} ORDER BY created_at ASC LIMIT 1",
                (clean_key,),
            )
            existing = cur.fetchone()

        if existing:
            acc_id = existing["id"]
            owner_ws = existing["workspace_id"]
            should_claim = claim_by_sn and (owner_ws == OWNER_WORKSPACE or owner_ws.startswith("unclaimed:") or owner_ws == scope)
            if should_claim and owner_ws != scope:
                if owner_ws == OWNER_WORKSPACE:
                    _upsert_plant_link(
                        cur,
                        mode,
                        OWNER_WORKSPACE,
                        acc_id,
                        role="viewer",
                        is_primary=False,
                        sort_order=int(existing["sort_order"] or 0),
                    )
                    cur.execute(
                        f"UPDATE user_plant_links SET role = 'viewer', is_primary = 0 WHERE workspace_id = {ph} AND account_id = {ph}",
                        (OWNER_WORKSPACE, acc_id),
                    )
                cur.execute(
                    f"UPDATE accounts SET workspace_id = {ph}, api_key = {ph} WHERE id = {ph}",
                    (scope, clean_key, acc_id),
                )
                owner_ws = scope
            elif owner_ws == scope and clean_key and existing["api_key"] != clean_key:
                cur.execute(f"UPDATE accounts SET api_key = {ph} WHERE id = {ph}", (clean_key, acc_id))

            if clean_sn and not existing["primary_sn"]:
                cur.execute(f"UPDATE accounts SET primary_sn = {ph} WHERE id = {ph}", (clean_sn, acc_id))

            cur.execute(f"SELECT COALESCE(MAX(sort_order), 0) AS max_ord FROM user_plant_links WHERE workspace_id = {ph}", (scope,))
            ord_row = cur.fetchone()
            next_link_ord = int((ord_row["max_ord"] if isinstance(ord_row, dict) else ord_row[0]) or 0) + 1
            role = "owner" if owner_ws == scope else "viewer"
            alias = clean_name if (role == "viewer" and clean_name and clean_name != existing["name"]) else None
            _upsert_plant_link(
                cur,
                mode,
                scope,
                acc_id,
                role=role,
                alias_name=alias,
                is_primary=is_primary and role == "owner",
                sort_order=next_link_ord,
            )
            conn.commit()
            return StoredAccount(
                id=acc_id,
                name=alias or existing["name"],
                api_key=existing["api_key"],
                base_url=existing["base_url"],
                dc_capacity_kwp=existing["dc_capacity_kwp"],
                sort_order=next_link_ord,
                array_spec=existing["array_spec"],
                site_meta=normalize_site_meta(existing["site_meta"]),
                owner_workspace_id=owner_ws,
                primary_sn=clean_sn or existing["primary_sn"],
                access_role=role,
                is_primary=is_primary and role == "owner",
            )

        cur.execute("SELECT COALESCE(MAX(sort_order), 0) AS max_ord FROM accounts")
        row = cur.fetchone()
        next_order = int((row["max_ord"] if isinstance(row, dict) else row[0]) or 0) + 1
        acc_id = f"plant-{uuid.uuid4().hex[:8]}"
        clean_meta = normalize_site_meta(site_meta) if not for_comparison else None
        site_json = json.dumps(clean_meta, separators=(",", ":")) if clean_meta else None
        clean_spec = None if for_comparison else ((array_spec.strip() if array_spec and array_spec.strip() else None) or format_array_spec(clean_meta))
        eff_dc = dc_capacity_kwp
        if eff_dc is None and clean_meta and clean_meta.get("panelCount") and clean_meta.get("panelWatts"):
            eff_dc = round((clean_meta["panelCount"] * clean_meta["panelWatts"]) / 1000.0, 2)
        owner_ws = (
            f"unclaimed:{clean_sn or uuid.uuid4().hex[:8]}"
            if for_comparison
            else scope
        )
        link_role = "viewer" if for_comparison else "owner"

        cur.execute(
            f"""
            INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at, array_spec, site_meta, workspace_id, primary_sn)
            VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph}, {ph})
            """,
            (acc_id, clean_name, clean_key, clean_url, eff_dc, next_order, now_iso, clean_spec, site_json, owner_ws, clean_sn),
        )
        cur.execute(f"SELECT COALESCE(MAX(sort_order), 0) AS max_ord FROM user_plant_links WHERE workspace_id = {ph}", (scope,))
        ord_row = cur.fetchone()
        link_ord = int((ord_row["max_ord"] if isinstance(ord_row, dict) else ord_row[0]) or 0) + 1
        _upsert_plant_link(
            cur,
            mode,
            scope,
            acc_id,
            role=link_role,
            is_primary=is_primary and link_role == "owner",
            sort_order=link_ord,
        )
        conn.commit()
        return StoredAccount(
            id=acc_id,
            name=clean_name,
            api_key=clean_key,
            base_url=clean_url,
            dc_capacity_kwp=eff_dc,
            sort_order=link_ord,
            array_spec=clean_spec,
            site_meta=clean_meta,
            owner_workspace_id=owner_ws,
            primary_sn=clean_sn,
            access_role=link_role,
            is_primary=is_primary and link_role == "owner",
        )
    finally:
        conn.close()


def create_stored_account(
    name: str,
    api_key: str,
    base_url: str = "https://www.foxesscloud.com",
    dc_capacity_kwp: float | None = None,
    array_spec: str | None = None,
    site_meta: dict[str, Any] | None = None,
) -> StoredAccount:
    return create_or_link_stored_account(
        name=name,
        api_key=api_key,
        base_url=base_url,
        dc_capacity_kwp=dc_capacity_kwp,
        array_spec=array_spec,
        site_meta=site_meta,
    )


def update_stored_account(
    account_id: str,
    *,
    name: str | None = None,
    api_key: str | None = None,
    base_url: str | None = None,
    dc_capacity_kwp: float | None = None,
    clear_dc_capacity: bool = False,
    array_spec: str | None = None,
    clear_array_spec: bool = False,
    site_meta: dict[str, Any] | None = None,
    clear_site_meta: bool = False,
) -> StoredAccount | None:
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute(
            f"SELECT id, name, api_key, base_url, dc_capacity_kwp, sort_order, array_spec, site_meta FROM accounts WHERE id = {ph} AND workspace_id = {ph}",
            (account_id, workspace_id.get()),
        )
        existing = cur.fetchone()
        if not existing:
            return None

        new_name = name.strip() if name and name.strip() else existing["name"]
        new_key = api_key.strip() if api_key and api_key.strip() else existing["api_key"]
        new_url = base_url.strip().rstrip("/") if base_url and base_url.strip() else existing["base_url"]
        new_dc = None if clear_dc_capacity else (dc_capacity_kwp if dc_capacity_kwp is not None else existing["dc_capacity_kwp"])

        existing_meta = normalize_site_meta(existing["site_meta"])
        if clear_site_meta:
            new_meta = None
        elif site_meta is not None:
            new_meta = normalize_site_meta(site_meta)
        else:
            new_meta = existing_meta

        if clear_array_spec:
            new_spec = None
        elif array_spec is not None and array_spec.strip():
            new_spec = array_spec.strip()
        elif site_meta is not None or clear_site_meta:
            new_spec = format_array_spec(new_meta)
        else:
            new_spec = existing["array_spec"]

        if not clear_dc_capacity and dc_capacity_kwp is None and site_meta is not None and new_meta and new_meta.get("panelCount") and new_meta.get("panelWatts"):
            new_dc = round((new_meta["panelCount"] * new_meta["panelWatts"]) / 1000.0, 2)

        site_json = json.dumps(new_meta, separators=(",", ":")) if new_meta else None
        cur.execute(
            f"""
            UPDATE accounts
            SET name = {ph}, api_key = {ph}, base_url = {ph}, dc_capacity_kwp = {ph}, array_spec = {ph}, site_meta = {ph}
            WHERE id = {ph} AND workspace_id = {ph}
            """,
            (new_name, new_key, new_url, new_dc, new_spec, site_json, account_id, workspace_id.get()),
        )
        if not cur.rowcount:
            return None
        if mode == "sqlite":
            conn.commit()
        return StoredAccount(
            id=account_id,
            name=new_name,
            api_key=new_key,
            base_url=new_url,
            dc_capacity_kwp=new_dc,
            sort_order=existing["sort_order"],
            array_spec=new_spec,
            site_meta=new_meta,
            owner_workspace_id=workspace_id.get(),
            access_role="owner",
        )
    finally:
        conn.close()


def delete_or_unlink_stored_account(account_id: str) -> str | None:
    """Owner deletes canonical plant + links/logs; comparison viewer only unlinks their view."""
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    conn = _connect()
    try:
        if mode == "postgres":
            conn.autocommit = False
        cur = conn.cursor()
        cur.execute(f"DELETE FROM accounts WHERE id = {ph} AND workspace_id = {ph}", (account_id, scope))
        if cur.rowcount > 0:
            cur.execute(f"DELETE FROM user_plant_links WHERE account_id = {ph}", (account_id,))
            cur.execute(f"DELETE FROM cleaning_logs WHERE account_id = {ph}", (account_id,))
            conn.commit()
            return "deleted"
        cur.execute(f"DELETE FROM user_plant_links WHERE workspace_id = {ph} AND account_id = {ph}", (scope, account_id))
        unlinked = cur.rowcount > 0
        conn.commit()
        return "unlinked" if unlinked else None
    finally:
        conn.close()


def delete_stored_account(account_id: str) -> bool:
    return delete_or_unlink_stored_account(account_id) is not None
