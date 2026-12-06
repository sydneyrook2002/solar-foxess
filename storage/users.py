"""Dashboard users: password hashing, FoxCloud sign-in records, workspaces, and the encrypted vault backup."""

from __future__ import annotations

import hashlib
import hmac
import os
import uuid
from contextlib import closing
from datetime import datetime
from datetime import timezone
from typing import Any

from storage.accounts import create_or_link_stored_account
from storage.engine import OWNER_WORKSPACE, _connect, _engine_mode, _placeholder, workspace_id
from storage.schema import init_storage
from storage.settings import export_config_snapshot, import_config_snapshot


def _hash_password(password: str, salt_hex: str | None = None) -> str:
    salt = bytes.fromhex(salt_hex) if salt_hex else os.urandom(16)
    derived = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${derived.hex()}"


def _verify_password(password: str, encoded: str) -> bool:
    try:
        scheme, salt_hex, hash_hex = encoded.split("$", 2)
        if scheme != "scrypt":
            return False
        candidate = _hash_password(password, salt_hex)
        return hmac.compare_digest(candidate, encoded)
    except Exception:
        return False


def get_login_record(username: str, scope: str | None = None):
    """Resolve a login and its workspace, optionally pinned to a signed session scope."""
    init_storage()
    ph = _placeholder(_engine_mode())
    with closing(_connect()) as conn:
        cur = conn.cursor()
        if scope in (None, OWNER_WORKSPACE):
            cur.execute(
                f"SELECT username AS email, 'owner' AS id, password_hash, 'local' AS auth_source FROM users WHERE LOWER(username) = {ph}",
                (username,),
            )
            owner = cur.fetchone()
            if owner or scope == OWNER_WORKSPACE:
                return owner
        cur.execute(f"SELECT id, email, password_hash, auth_source FROM workspace_users WHERE email = {ph}", (username,))
        member = cur.fetchone()
        return member if member and scope in (None, member["id"]) else None


def workspace_account_count(scope: str) -> int:
    init_storage()
    ph = _placeholder(_engine_mode())
    with closing(_connect()) as conn:
        cur = conn.cursor()
        cur.execute(f"SELECT COUNT(*) AS cnt FROM accounts WHERE workspace_id = {ph}", (scope,))
        row = cur.fetchone()
        return int(row["cnt"] if isinstance(row, dict) else row[0])


def upsert_foxess_workspace_login(
    username: str,
    password: str,
    *,
    foxess_api_key: str,
    plant_name: str | None = None,
    base_url: str = "https://www.foxesscloud.com",
    dc_capacity_kwp: float | None = None,
    primary_sn: str | None = None,
) -> dict[str, Any]:
    """Create or update a FoxESS-backed workspace login and claim/link its canonical plant."""
    clean_user = (username or "").strip().lower()
    if len(clean_user) < 2 or not password:
        raise ValueError("FoxESS username and password are required.")

    init_storage()
    mode = _engine_mode()
    ph = _placeholder(mode)
    pw_hash = _hash_password(password)

    with closing(_connect()) as conn, (conn.transaction() if mode == "postgres" else conn):
        cur = conn.cursor()
        cur.execute(
            f"SELECT username AS email, 'owner' AS id, password_hash FROM users WHERE LOWER(username) = {ph}",
            (clean_user,),
        )
        owner = cur.fetchone()
        if owner:
            if not _verify_password(password, owner["password_hash"]):
                raise ValueError("This username belongs to the existing deployment owner. Sign in with the FoxCloud password you used before.")
            record = dict(owner)
        else:
            cur.execute(f"SELECT id, email, password_hash FROM workspace_users WHERE email = {ph}", (clean_user,))
            existing = cur.fetchone()
            if existing:
                cur.execute(
                    f"UPDATE workspace_users SET password_hash = {ph}, auth_source = 'foxess' WHERE id = {ph}",
                    (pw_hash, existing["id"]),
                )
                record = {"id": existing["id"], "email": existing["email"], "password_hash": pw_hash}
            else:
                ws_id = uuid.uuid4().hex
                cur.execute(
                    f"INSERT INTO workspace_users (id, email, password_hash, auth_source) VALUES ({ph}, {ph}, {ph}, 'foxess')",
                    (ws_id, clean_user, pw_hash),
                )
                record = {"id": ws_id, "email": clean_user, "password_hash": pw_hash}

    scope_token = workspace_id.set(record["id"])
    try:
        if foxess_api_key:
            label = (plant_name or "").strip() or clean_user.split("@")[0] or "My FoxESS Plant"
            create_or_link_stored_account(
                name=label[:80],
                api_key=foxess_api_key.strip(),
                base_url=base_url,
                dc_capacity_kwp=dc_capacity_kwp,
                primary_sn=primary_sn,
                for_comparison=False,
                is_primary=True,
                claim_by_sn=True,
            )
    finally:
        workspace_id.reset(scope_token)

    return record


def export_vault_snapshot() -> dict[str, Any]:
    """Export full snapshot (accounts, settings, hashed login users) for authenticated server-encrypted vault."""
    snap = export_config_snapshot()
    init_storage()
    conn = _connect()
    try:
        cur = conn.cursor()
        cur.execute("SELECT username, password_hash, updated_at FROM users")
        snap["users"] = [
            {"username": r["username"], "passwordHash": r["password_hash"], "updatedAt": r["updated_at"]}
            for r in cur.fetchall()
        ]
    finally:
        conn.close()
    return snap


def restore_vault_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
    """Restore accounts, settings, and hashed login users from a decrypted vault when storage was wiped."""
    res = import_config_snapshot(payload, replace=False)
    users = payload.get("users") or []
    if isinstance(users, list) and users:
        init_storage()
        mode = _engine_mode()
        ph = _placeholder(mode)
        conn = _connect()
        try:
            cur = conn.cursor()
            for u in users:
                if not isinstance(u, dict):
                    continue
                uname = str(u.get("username") or "").strip().lower()
                pw_hash = str(u.get("passwordHash") or "").strip()
                updated_at = str(u.get("updatedAt") or datetime.now(timezone.utc).isoformat())
                if not uname or not pw_hash.startswith("scrypt$"):
                    continue
                if mode == "postgres":
                    cur.execute(
                        f"INSERT INTO users (username, password_hash, updated_at) VALUES ({ph}, {ph}, {ph}) ON CONFLICT (username) DO NOTHING",
                        (uname, pw_hash, updated_at),
                    )
                else:
                    cur.execute(
                        f"INSERT OR IGNORE INTO users (username, password_hash, updated_at) VALUES ({ph}, {ph}, {ph})",
                        (uname, pw_hash, updated_at),
                    )
            if mode == "sqlite":
                conn.commit()
        finally:
            conn.close()
    return res


def list_workspace_ids() -> list[str]:
    """Every workspace that has plants, so background work can warm each one."""
    try:
        init_storage()
        with closing(_connect()) as conn:
            cur = conn.cursor()
            cur.execute("SELECT DISTINCT workspace_id FROM accounts")
            return [r["workspace_id"] if isinstance(r, dict) or hasattr(r, "keys") else r[0] for r in cur.fetchall()]
    except Exception:
        return []
