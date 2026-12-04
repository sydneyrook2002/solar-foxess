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

import server
import storage


OWNER_PASSWORD = "test-owner-password"
MEMBER_PASSWORD = "test-member-password"


class WorkspaceAccessTest(unittest.TestCase):
    def test_verified_registration_and_workspace_isolation(self):
        emails = {}
        env = {
            "SESSION_SECRET": "test-only-session-secret",
            "SOLAR_WEB_PASSWORD": OWNER_PASSWORD,
            "SOLAR_REGISTRATION": "true",
            "SOLAR_PUBLIC_URL": "https://solar.example.test",
            "RESEND_API_KEY": "fake-mail-key",
            "SOLAR_EMAIL_FROM": "solar@example.test",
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
                patch.object(storage, "SQLITE_PATH", database),
                patch.object(storage, "DATA_DIR", Path(root)),
                patch.object(storage, "_schema_ready", False),
                patch.object(storage, "load_project_env"),
                patch.object(server, "RUNNING_ON_RENDER", False),
                patch.object(server, "_auth_attempts", server.OrderedDict()),
                patch.object(server, "_cache", server.OrderedDict()),
                patch.object(server, "send_account_link",
                             side_effect=lambda email, purpose, token: emails.update({(email, purpose): token})),
                patch.object(server.FoxESSClient, "list_devices", autospec=True,
                             side_effect=lambda client: {"data": [] if client.api_key == "empty-key" else [{"deviceSN": "test-inverter"}]}),
                patch.object(server.FoxESSClient, "get_plant_list", return_value={"data": []}),
                patch.object(server.FoxESSClient, "get_access_count", return_value=None),
                patch.object(server, "_fetch_account_snapshot",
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
                    self._exercise(emails)
                finally:
                    api.should_exit = True
                    worker.join(timeout=5)
                    self.assertFalse(worker.is_alive())

    def _exercise(self, emails):
        owner, member, signed_out = [build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar())) for _ in range(3)]
        self.call(signed_out, "/api/accounts", status=401)
        self.call(owner, "/api/auth/login", "POST", {"username": "solar", "password": OWNER_PASSWORD})
        self.assertEqual(self.call(owner, "/api/overview")["accounts"][0]["id"], "owner-plant")
        self.assertEqual(self.call(owner, "/api/settings")["tariffPerKwh"], 9)

        email = "member@example.test"
        self.assertTrue(self.call(member, "/api/auth/session")["registrationEnabled"])
        self.call(member, "/api/auth/register", "POST", {"email": email})
        verification = emails[(email, "register")]
        self.call(member, "/api/auth/login", "POST", {"username": email, "password": MEMBER_PASSWORD}, 401)
        registration = {"token": verification, "password": MEMBER_PASSWORD}
        self.call(member, "/api/auth/register/complete", "POST", registration)
        self.call(member, "/api/auth/register/complete", "POST", registration, 400)
        self.assertFalse(self.call(member, "/api/auth/session")["owner"])
        self.assertEqual(self.call(member, "/api/overview")["accounts"], [])
        self.assertEqual(self.call(member, "/api/compare/history")["accounts"], [])
        self.assertEqual(self.call(member, "/api/config/export")["accounts"], [])
        self.call(member, "/api/config/vault", status=403)
        self.call(member, "/api/accounts/owner-plant", "PUT", {"name": "Changed"}, 404)
        self.call(member, "/api/accounts/owner-plant", "DELETE", status=404)
        self.call(member, "/api/accounts/owner-plant/devices/test-inverter/faults?day=2026-12-01", status=404)

        self.assertEqual(self.call(member, "/api/accounts/test", "POST", {"apiKey": "empty-key"})["deviceCount"], 0)
        self.call(member, "/api/accounts", "POST", {"apiKey": "empty-key", "name": "Empty"}, 422)
        self.assertEqual(self.call(member, "/api/accounts/test", "POST", {"apiKey": "member-test-key"})["deviceCount"], 1)
        plant = self.call(member, "/api/accounts", "POST", {"apiKey": "member-test-key", "name": "Member Plant"})
        self.assertEqual(self.call(member, "/api/overview")["accounts"][0]["id"], plant["id"])
        self.call(owner, f"/api/accounts/{plant['id']}", "DELETE", status=404)
        self.call(member, "/api/settings", "PUT", {"tariffPerKwh": 12})
        self.assertEqual(self.call(member, "/api/settings")["tariffPerKwh"], 12)
        self.assertEqual(self.call(owner, "/api/settings")["tariffPerKwh"], 9)
        self.call(member, "/api/config/import", "POST", {"accounts": [], "replace": True})
        self.assertEqual(self.call(member, "/api/accounts")["accounts"], [])
        self.assertEqual(self.call(owner, "/api/accounts")["accounts"][0]["id"], "owner-plant")

        self.call(signed_out, "/api/auth/recover", "POST", {"email": email})
        recovery = emails[(email, "recover")]
        self.call(signed_out, "/api/auth/recover/complete", "POST", {"token": recovery, "password": "test-replacement-password"})
        self.call(member, "/api/accounts", status=401)
        self.call(member, "/api/auth/login", "POST", {"username": email, "password": MEMBER_PASSWORD}, 401)
        self.call(member, "/api/auth/login", "POST", {"username": email, "password": "test-replacement-password"})
        self.assertEqual(self.call(owner, "/api/overview")["accounts"][0]["id"], "owner-plant")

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
