"""Plant details that several workspaces share (site, tilt, capacity) and the suggestions between them."""

from __future__ import annotations

import json
import uuid
from contextlib import closing
from datetime import datetime
from datetime import timedelta
from datetime import timezone
from typing import Any

from storage.engine import _connect, _engine_mode, _placeholder, workspace_id
from storage.schema import init_storage
from storage.site_meta import normalize_site_meta


def _same_value(a: Any, b: Any) -> bool:
    if isinstance(a, (int, float)) and isinstance(b, (int, float)) and not isinstance(a, bool) and not isinstance(b, bool):
        return abs(float(a) - float(b)) < 1e-4
    return a == b


def _community_suggestion(r: Any) -> dict[str, Any] | None:
    """What other users described for a plant this user owns, where it differs from the owner's own record.

    Nothing is shown once the owner has reviewed it (accepted, edited to match, or dismissed) unless someone newer changes it."""
    c_meta = normalize_site_meta(r["community_site_meta"]) or {}
    c_dc = r["community_dc"]
    if not c_meta and not c_dc:
        return None
    at, reviewed = r["community_at"], r["community_reviewed_at"]
    if reviewed and (not at or at <= reviewed):
        return None
    own = normalize_site_meta(r["site_meta"]) or {}
    fields: list[dict[str, Any]] = []
    for key, value in c_meta.items():
        if not _same_value(own.get(key), value):
            fields.append({"key": key, "mine": own.get(key), "suggested": value})
    if c_dc and not (r["dc_capacity_kwp"] and _same_value(float(r["dc_capacity_kwp"]), float(c_dc))):
        fields.append({"key": "dcCapacityKwp", "mine": r["dc_capacity_kwp"] or None, "suggested": c_dc})
    return {"at": at, "fields": fields} if fields else None


def resolve_community_suggestion(account_id: str, action: str) -> bool:
    """The owner answers what others suggested. 'accept' makes the suggestion the owner's own record (so everyone who
    compares this plant now follows it); 'dismiss' throws the suggestion away. Returns False if the plant is not this user's."""
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    now_iso = datetime.now(timezone.utc).isoformat()
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(
            f"SELECT site_meta, dc_capacity_kwp, community_site_meta, community_dc FROM accounts WHERE id = {ph} AND workspace_id = {ph}",
            (account_id, scope),
        )
        row = cur.fetchone()
        if not row:
            return False
        if action == "accept":
            own = normalize_site_meta(row["site_meta"]) or {}
            merged = {**own, **(normalize_site_meta(row["community_site_meta"]) or {})}
            dc = row["community_dc"] or row["dc_capacity_kwp"]
            cur.execute(
                f"UPDATE accounts SET site_meta = {ph}, dc_capacity_kwp = {ph}, community_reviewed_at = {ph} WHERE id = {ph}",
                (json.dumps(merged, separators=(",", ":")) if merged else None, dc, now_iso, account_id),
            )
        else:
            cur.execute(
                f"UPDATE accounts SET community_site_meta = NULL, community_dc = NULL, community_by = NULL, community_reviewed_at = {ph} WHERE id = {ph}",
                (now_iso, account_id),
            )
        conn.commit()
    return True


COMMUNITY_LOCK_HOURS = 24


def contribute_plant_details(
    account_id: str,
    *,
    site_meta: dict[str, Any] | None,
    dc_capacity_kwp: float | None,
    clear_site_meta: bool = False,
    clear_dc: bool = False,
) -> str | None:
    """A linked (non-owner) user describes a plant.

    A field the owner has not filled in goes to the shared record, so every user comparing that inverter benefits,
    labelled as coming from another user. A field the owner already filled in, or one edited by someone else in the
    last day, is saved as this user's private override instead. Returns 'shared', 'private', 'locked' (private
    because of the daily limit) or None when the plant is not linked to this user.
    """
    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    scope = workspace_id.get()
    new_meta = None if clear_site_meta else normalize_site_meta(site_meta)
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(
            f"""SELECT a.site_meta, a.dc_capacity_kwp, a.community_site_meta, a.community_dc, a.community_by, a.community_at,
                       a.workspace_id AS owner_ws, l.site_meta_override, l.dc_override
                FROM accounts a JOIN user_plant_links l ON l.account_id = a.id
                WHERE a.id = {ph} AND l.workspace_id = {ph}""",
            (account_id, scope),
        )
        row = cur.fetchone()
        if not row or row["owner_ws"] == scope:
            return None
        locked = False
        if row["community_by"] and row["community_by"] != scope and row["community_at"]:
            try:
                age = datetime.now(timezone.utc) - datetime.fromisoformat(row["community_at"])
                locked = age < timedelta(hours=COMMUNITY_LOCK_HOURS)
            except ValueError:
                locked = False
        owner_has_site = bool(normalize_site_meta(row["site_meta"]))
        owner_has_dc = bool(row["dc_capacity_kwp"])
        share_site = not owner_has_site and not locked
        share_dc = not owner_has_dc and not locked

        c_meta, c_dc = row["community_site_meta"], row["community_dc"]
        o_meta, o_dc = row["site_meta_override"], row["dc_override"]
        wrote_shared = False
        if clear_site_meta:
            o_meta = None
            if row["community_by"] == scope:
                c_meta, wrote_shared = None, True
        elif new_meta is not None:
            if share_site:
                c_meta, o_meta, wrote_shared = json.dumps(new_meta, separators=(",", ":")), None, True
            else:
                # Keep only what differs from the owner's record, so later changes by the owner still show through.
                owner_meta = normalize_site_meta(row["site_meta"]) or {}
                diff = {k: v for k, v in new_meta.items() if owner_meta.get(k) != v}
                o_meta = json.dumps(diff, separators=(",", ":")) if diff else None
        if clear_dc:
            o_dc = None
            if row["community_by"] == scope:
                c_dc, wrote_shared = None, True
        elif dc_capacity_kwp is not None:
            if share_dc:
                c_dc, o_dc, wrote_shared = dc_capacity_kwp, None, True
            else:
                o_dc = None if owner_has_dc and abs(dc_capacity_kwp - float(row["dc_capacity_kwp"])) < 1e-9 else dc_capacity_kwp

        now_iso = datetime.now(timezone.utc).isoformat()
        if wrote_shared:
            cur.execute(
                f"UPDATE accounts SET community_site_meta = {ph}, community_dc = {ph}, community_by = {ph}, community_at = {ph} WHERE id = {ph}",
                (c_meta, c_dc, scope, now_iso, account_id),
            )
            cur.execute(
                f"INSERT INTO plant_details_history (id, account_id, workspace_id, site_meta, dc_kwp, created_at) VALUES ({ph}, {ph}, {ph}, {ph}, {ph}, {ph})",
                (f"pdh-{uuid.uuid4().hex[:10]}", account_id, scope, c_meta, c_dc, now_iso),
            )
        cur.execute(
            f"UPDATE user_plant_links SET site_meta_override = {ph}, dc_override = {ph} WHERE workspace_id = {ph} AND account_id = {ph}",
            (o_meta, o_dc, scope, account_id),
        )
        conn.commit()
    return "shared" if wrote_shared else "locked" if locked else "private"
