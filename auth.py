"""Sign-in plumbing: session tokens, the per-IP attempt limiter, the session cookie and the encrypted config backup ("vault").

No routes and no FoxESS here. The routes in server.py call these. Sessions are signed with a secret (SESSION_SECRET, or derived from the
database URL), and a session can be revoked because its stored login record is checked at most once a minute.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from collections import OrderedDict
from threading import Lock
from typing import Any

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from config import RUNNING_ON_RENDER, SESSION_COOKIE_NAME, SESSION_MAX_AGE_SECONDS
from storage import get_login_record


def session_secret() -> bytes:
    seed = (
        os.getenv("SESSION_SECRET", "").strip()
        or os.getenv("DATABASE_URL", "").strip()
        or "foxess-solar-monitor-session-key"
    )
    return hashlib.sha256(seed.encode("utf-8")).digest()


def credential_version(record) -> str:
    return hashlib.sha256(record["password_hash"].encode()).hexdigest()


def make_session_token(record, ttl_seconds: int = SESSION_MAX_AGE_SECONDS) -> str:
    payload = json.dumps({
        "u": record["email"], "w": record["id"], "v": credential_version(record),
        "exp": int(time.time()) + ttl_seconds,
    }, separators=(",", ":")).encode("utf-8")
    b64 = base64.urlsafe_b64encode(payload).rstrip(b"=").decode("ascii")
    sig = hmac.new(session_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
    return f"{b64}.{sig}"


def header_safe(text: str) -> str:
    """HTTP header values must be printable ASCII with no space at either end, or the server refuses to send the response."""
    return "".join(c for c in text if " " <= c <= "~").strip()


_SESSION_CACHE: dict[str, tuple[float, Any]] = {}


def verify_session_token(token: str | None):
    if not token or "." not in token:
        return None
    try:
        b64, sig = token.split(".", 1)
        expected = hmac.new(session_secret(), b64.encode("ascii"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            return None
        padded = b64 + "=" * (-len(b64) % 4)
        data = json.loads(base64.urlsafe_b64decode(padded).decode("utf-8"))
        if int(data.get("exp", 0)) < int(time.time()):
            return None
        user = str(data.get("u") or "").strip()
        scope = data.get("w")
        if not user or not isinstance(scope, str):
            return None
        # The signature and expiry are checked above; the stored record (which can revoke a session) is looked up at most
        # once a minute per session instead of on every request, which cost a database round trip each time.
        hit = _SESSION_CACHE.get(token)
        if hit and time.monotonic() - hit[0] < 60:
            return hit[1]
        record = get_login_record(user, scope)
        result = record if record and data.get("v") == credential_version(record) else None
        if result is not None:
            if len(_SESSION_CACHE) > 200:
                _SESSION_CACHE.clear()
            _SESSION_CACHE[token] = (time.monotonic(), result)
        return result
    except Exception:
        return None


def auth_required() -> bool:
    return True


def current_session_user(request: Request):
    cookie_user = verify_session_token(request.cookies.get(SESSION_COOKIE_NAME))
    if cookie_user and cookie_user["auth_source"] == "foxess":
        return cookie_user
    return None


def vault_keys() -> tuple[bytes, bytes]:
    base = session_secret()
    enc_key = hashlib.sha256(base + b":vault-enc").digest()
    mac_key = hashlib.sha256(base + b":vault-mac").digest()
    return enc_key, mac_key


def xor_keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    blocks = []
    counter = 0
    total = 0
    while total < length:
        blocks.append(hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest())
        counter += 1
        total += 32
    return b"".join(blocks)[:length]


def encrypt_vault(data: dict[str, Any]) -> str:
    enc_key, mac_key = vault_keys()
    nonce = os.urandom(16)
    plaintext = json.dumps(data, separators=(",", ":")).encode("utf-8")
    stream = xor_keystream(enc_key, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    blob = nonce + ciphertext
    mac = hmac.new(mac_key, blob, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(blob + mac).decode("ascii")


def decrypt_vault(token: str) -> dict[str, Any] | None:
    try:
        raw = base64.urlsafe_b64decode(token.encode("ascii"))
        if len(raw) < 16 + 32 + 2:
            return None
        enc_key, mac_key = vault_keys()
        blob, mac = raw[:-32], raw[-32:]
        expected = hmac.new(mac_key, blob, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected):
            return None
        nonce, ciphertext = blob[:16], blob[16:]
        stream = xor_keystream(enc_key, nonce, len(ciphertext))
        plaintext = bytes(a ^ b for a, b in zip(ciphertext, stream))
        parsed = json.loads(plaintext.decode("utf-8"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


_auth_attempts: OrderedDict[tuple[str, str], tuple[float, int]] = OrderedDict()
_auth_attempts_lock = Lock()


def limit_auth(request: Request, action: str, limit: int) -> None:
    client = request.client.host if request.client else "unknown"
    key = (client, action)
    now = time.monotonic()
    with _auth_attempts_lock:
        since, count = _auth_attempts.get(key, (now, 0))
        if now - since >= 300:
            since, count = now, 0
        if count >= limit:
            raise HTTPException(status_code=429, detail="Too many attempts. Try again in a few minutes.")
        _auth_attempts[key] = (since, count + 1)
        _auth_attempts.move_to_end(key)
        if len(_auth_attempts) > 1024:
            _auth_attempts.popitem(last=False)


def set_session_cookie(response: JSONResponse, request: Request, record, remember: bool) -> None:
    is_https = RUNNING_ON_RENDER or request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=make_session_token(record),
        max_age=SESSION_MAX_AGE_SECONDS if remember else None,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
