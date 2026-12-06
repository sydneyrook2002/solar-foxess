"""Exercise authentication and workspace isolation through the real HTTP API."""

import http.cookiejar
import json
import os
import socket
import sqlite3
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

import uvicorn

import api_key
import auth as auth_mod
import cache as cache_mod
import overview_service
import server
from routes import accounts as accounts_routes
__import__("os").environ.pop("DATABASE_URL", None)  # importing server loads .env; tests must never touch the real database
from collections import OrderedDict
import foxess_client
import storage
from storage import engine


USERS = {"owner@site.test": "owner-pass", "member@site.test": "member-pass"}


def fake_extract(username, password, **kwargs):
    if USERS.get(username.lower()) != password:
        raise api_key.FoxESSAuthError("FoxESS rejected your username or password.", status_code=401)
    return {"apiKey": f"key-{username.split('@')[0]}-0000", "action": "revealed", "keyId": "k",
            "maskedKey": "key-****0000", "foxessUsername": username, "foxessName": username.split("@")[0]}


class WorkspaceAccessTest(unittest.TestCase):
    def test_foxcloud_login_workspace_isolation_and_removed_routes(self):
        env = {
            "SESSION_SECRET": "test-only-session-secret",
        }
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, env, clear=True):
            database = Path(root) / "legacy.db"
            with closing(sqlite3.connect(database)) as conn:
                conn.executescript("""
                    CREATE TABLE accounts (
                        id TEXT PRIMARY KEY, name TEXT NOT NULL, api_key TEXT NOT NULL,
                        base_url TEXT NOT NULL, dc_capacity_kwp DOUBLE PRECISION,
                        sort_order INTEGER NOT NULL, created_at TEXT NOT NULL
                    );
                    INSERT INTO accounts VALUES ('owner-plant', 'Owner Plant', 'owner-test-key',
                        'https://www.foxesscloud.com', 3.66, 1, '2026-12-01');
                    CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                    INSERT INTO settings VALUES ('tariff_per_kwh', '9');
                """)
            with (
                patch.object(engine, "SQLITE_PATH", database),
                patch.object(engine, "DATA_DIR", Path(root)),
                patch.object(engine, "_schema_ready", False),
                patch.object(engine, "load_project_env"),
                patch.object(server, "RUNNING_ON_RENDER", False),
                patch.object(auth_mod, "RUNNING_ON_RENDER", False),
                patch.object(auth_mod, "_auth_attempts", OrderedDict()),
                patch.object(cache_mod, "_cache", OrderedDict()),
                patch.object(accounts_routes, "retrieve_or_create_foxess_api_key", side_effect=fake_extract),
                patch.object(foxess_client.FoxESSClient, "list_devices", autospec=True,
                             side_effect=lambda client: {"data": [] if client.api_key == "empty-key" else [{"deviceSN": "sn-" + client.api_key}]}),
                patch.object(foxess_client.FoxESSClient, "get_plant_list", return_value={"data": []}),
                patch.object(foxess_client.FoxESSClient, "get_access_count", return_value=None),
                patch.object(overview_service, "fetch_account_snapshot",
                             side_effect=lambda account, refresh: {"id": account.id, "name": account.name, "devices": []}),
                socket.socket() as listener,
            ):
                listener.bind(("127.0.0.1", 0))
                host, port = listener.getsockname()
                api = uvicorn.Server(uvicorn.Config(server.app, log_level="error"))
                worker = threading.Thread(target=api.run, kwargs={"sockets": [listener]}, daemon=True)
                worker.start()
                try:
                    for _ in range(200):
                        if api.started:
                            break
                        time.sleep(0.025)
                    self.assertTrue(api.started)
                    self.base_url = f"http://{host}:{port}"
                    self._exercise()
                finally:
                    api.should_exit = True
                    worker.join(timeout=5)
                    self.assertFalse(worker.is_alive())

    def _exercise(self):
        owner, member, signed_out = [build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar())) for _ in range(3)]
        self.call(signed_out, "/api/accounts", status=401)
        for path in ("/api/auth/login", "/api/auth/register", "/api/auth/recover", "/api/auth/setup", "/api/auth/credentials"):
            self.call(signed_out, path, "GET", status=404)
        self.call(owner, "/api/auth/foxess", "POST", {"username": "owner@site.test", "password": "wrong"}, 401)
        self.call(owner, "/api/auth/foxess", "POST", {"username": "owner@site.test", "password": "owner-pass"})
        self.call(member, "/api/auth/foxess", "POST", {"username": "member@site.test", "password": "member-pass"})
        owner_accounts = self.call(owner, "/api/accounts")["accounts"]
        member_accounts = self.call(member, "/api/accounts")["accounts"]
        self.assertEqual(len(owner_accounts), 1)
        self.assertEqual(len(member_accounts), 1)
        self.assertNotEqual(owner_accounts[0]["id"], member_accounts[0]["id"])
        self.assertTrue(owner_accounts[0]["canEdit"])
        owner_id = owner_accounts[0]["id"]
        self.call(member, f"/api/accounts/{owner_id}", "PUT", {"name": "Changed"}, 404)
        self.call(member, f"/api/accounts/{owner_id}", "DELETE", status=404)
        self.call(member, "/api/config/vault", status=403)
        self.assertEqual(self.call(member, "/api/accounts/test", "POST", {"apiKey": "empty-key"})["deviceCount"], 0)
        self.call(member, "/api/accounts", "POST", {"apiKey": "empty-key", "name": "Empty"}, 422)
        self.call(member, "/api/settings", "PUT", {"tariffPerKwh": 12})
        self.assertEqual(self.call(member, "/api/settings")["tariffPerKwh"], 12)
        self.assertNotEqual(self.call(owner, "/api/settings")["tariffPerKwh"], 12)

    def call(self, client, path, method="GET", body=None, status=200):
        request = Request(self.base_url + path, method=method,
                          data=json.dumps(body).encode() if body is not None else None,
                          headers={"Content-Type": "application/json"} if body is not None else {})
        try:
            response = client.open(request, timeout=10)
        except HTTPError as exc:
            response = exc
        with response:
            payload = json.load(response)
            self.assertEqual(response.status, status, (method, path, payload))
            return payload


if __name__ == "__main__":
    unittest.main()
