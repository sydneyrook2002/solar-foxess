"""FoxCloud portal sign-in and Open API key retrieval.

Flow (mirrors what the FoxCloud web portal does):
  1. POST /open-api-hub/auth/login/v2   -> bearer token
  2. GET  /open-api-hub/api-keys        -> existing keys
  3. POST /open-api-hub/api-keys/{id}/reveal  -> reuse the newest ACTIVE key
     or, only when explicitly allowed and none exists,
     POST /open-api-hub/api-keys        -> create one

An existing key is always reused; a key is never rotated or replaced.
The password is only hashed (MD5, as the portal requires) for the request and is never stored here.
"""

from __future__ import annotations

import hashlib
from typing import Any

import requests

BASE_URL = "https://developer-eu.foxesscloud.com"
TIMEOUT = 30


class FoxESSAuthError(RuntimeError):
    def __init__(self, message: str, status_code: int = 400) -> None:
        super().__init__(message)
        self.status_code = status_code


def _mask(key: str) -> str:
    return f"{key[:4]}...{key[-4:]}" if len(key) > 8 else "****"


class FoxESSPortalClient:
    def __init__(self, username: str, password: str, *, base_url: str = BASE_URL) -> None:
        self.username = username.strip()
        self.base_url = (base_url or BASE_URL).rstrip("/")
        self.password_hash = hashlib.md5(password.encode("utf-8")).hexdigest()
        self.token: str | None = None
        self.session = requests.Session()
        self.session.headers.update({
            "Accept": "application/json, text/plain, */*",
            "Content-Type": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
            "Origin": self.base_url,
            "Referer": f"{self.base_url}/",
            "User-Agent": "Mozilla/5.0",
        })

    def request(self, method: str, endpoint: str, payload: dict[str, Any] | None = None) -> Any:
        response = self.session.request(
            method=method,
            url=f"{self.base_url}{endpoint}",
            json=payload,
            timeout=TIMEOUT,
            allow_redirects=False,
        )
        if response.status_code in (401, 403):
            raise FoxESSAuthError("FoxESS rejected your username or password.", status_code=401)
        if not 200 <= response.status_code < 300:
            raise FoxESSAuthError(f"FoxESS OpenPlatform returned HTTP {response.status_code}.", status_code=502)
        try:
            data = response.json()
        except ValueError:
            raise FoxESSAuthError("FoxESS returned an invalid JSON response.", status_code=502) from None
        if not isinstance(data, dict):
            raise FoxESSAuthError("Unexpected response format.", status_code=502)
        errno = data.get("errno")
        if errno != 0:
            auth_err = endpoint.startswith("/open-api-hub/auth/") or "reveal" in endpoint
            raise FoxESSAuthError(
                f"FoxESS error {errno}: {data.get('msg') or 'Authentication failed'}",
                status_code=401 if auth_err else 400,
            )
        return data.get("result")

    def login(self) -> dict[str, Any]:
        result = self.request(
            "POST",
            "/open-api-hub/auth/login/v2",
            {"account": self.username, "password": self.password_hash},
        )
        if not isinstance(result, dict):
            raise FoxESSAuthError("Invalid login response.", status_code=502)
        self.token = result.get("token")
        if not self.token:
            raise FoxESSAuthError("Authorization token missing from FoxESS login.", status_code=401)
        self.session.headers.update({"Authorization": f"Bearer {self.token}"})
        return result

    def list_api_keys(self) -> list[dict[str, Any]]:
        result = self.request("GET", "/open-api-hub/api-keys")
        keys = None
        if isinstance(result, list):
            keys = result
        elif isinstance(result, dict):
            for field in ("list", "records", "items", "rows", "data", "apiKeys", "content", "keys"):
                if isinstance(result.get(field), list):
                    keys = result[field]
                    break
        if keys is None:
            raise FoxESSAuthError("Unknown API key list response structure.", status_code=502)
        if not all(isinstance(key, dict) for key in keys):
            raise FoxESSAuthError("Invalid API key records.", status_code=502)
        return keys

    def reveal_api_key(self, key_id: Any) -> str:
        if not key_id:
            raise FoxESSAuthError("API key ID is missing.")
        result = self.request(
            "POST",
            f"/open-api-hub/api-keys/{key_id}/reveal",
            {"password": self.password_hash},
        )
        if not isinstance(result, str) or not result:
            raise FoxESSAuthError("Invalid API key reveal response.", status_code=502)
        return result

    def create_api_key(self) -> dict[str, Any]:
        result = self.request("POST", "/open-api-hub/api-keys", {"riskAcknowledged": True})
        if not isinstance(result, dict):
            raise FoxESSAuthError("Invalid creation response.", status_code=502)
        if not result.get("apiKey"):
            raise FoxESSAuthError("API key missing from response.", status_code=502)
        return result

    def close(self) -> None:
        self.session.close()


def select_api_key(keys: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Newest ACTIVE key, or None when the account has no active key."""
    active = [key for key in keys if str(key.get("status", "")).upper() == "ACTIVE"]
    if not active:
        return None
    active.sort(key=lambda key: int(key.get("createdAt") or 0), reverse=True)
    return active[0]


def retrieve_or_create_foxess_api_key(
    username: str,
    password: str,
    *,
    create_if_missing: bool = False,
    base_url: str = BASE_URL,
    quiet: bool = True,  # kept for call-site compatibility; this module no longer prints
) -> dict[str, Any]:
    """Sign in to FoxCloud and reuse the account's active API key, creating one only if allowed and missing."""
    clean_user = (username or "").strip()
    if not clean_user or not password:
        raise FoxESSAuthError("FoxESS username and password are required.", status_code=422)

    client = FoxESSPortalClient(clean_user, password, base_url=base_url)
    try:
        login_info = client.login()
        identity = {
            "foxessUsername": login_info.get("username") or clean_user,
            "foxessName": login_info.get("name"),
        }
        selected = select_api_key(client.list_api_keys())
        if selected:
            key_id = selected.get("keyId")
            api_key = client.reveal_api_key(key_id)
            return {
                "apiKey": api_key,
                "action": "revealed",
                "keyId": key_id,
                "maskedKey": selected.get("maskedKey") or _mask(api_key),
                **identity,
            }
        if not create_if_missing:
            raise FoxESSAuthError("No active FoxESS API key was found on this account.", status_code=404)
        created = client.create_api_key()
        api_key = created["apiKey"]
        return {
            "apiKey": api_key,
            "action": "created",
            "keyId": created.get("keyId"),
            "maskedKey": _mask(api_key),
            **identity,
        }
    except requests.exceptions.Timeout as exc:
        raise FoxESSAuthError("FoxESS OpenPlatform login timed out. Try again.", status_code=504) from exc
    except requests.exceptions.ConnectionError as exc:
        raise FoxESSAuthError("Could not connect to FoxESS OpenPlatform.", status_code=502) from exc
    finally:
        client.close()
