"""Unit and endpoint tests for FoxESS credential-based API key extraction/creation."""

import http.cookiejar
import json
import os
import socket
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener, urlopen

import uvicorn

import api_key
import server
import storage


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FoxessLoginIntegrationTest(unittest.TestCase):
    def test_retrieve_existing_active_key_without_creating(self):
        calls = []

        def fake_request(session, method, url, json=None, timeout=None, allow_redirects=False):
            endpoint = url.replace(api_key.BASE_URL, "")
            calls.append((method, endpoint, json))
            if endpoint == "/open-api-hub/auth/login/v2":
                return _FakeResponse(200, {"errno": 0, "result": {"token": "jwt-123", "username": "owner@site.test", "name": "Owner"}})
            if endpoint == "/open-api-hub/api-keys":
                return _FakeResponse(200, {"errno": 0, "result": {"list": [
                    {"keyId": "old", "maskedKey": "1111****2222", "status": "ACTIVE", "createdAt": 100},
                    {"keyId": "new", "maskedKey": "abcd****wxyz", "status": "ACTIVE", "createdAt": 200},
                ]}})
            if endpoint == "/open-api-hub/api-keys/new/reveal":
                return _FakeResponse(200, {"errno": 0, "result": "revealed-secret-key-9999"})
            raise AssertionError(f"Unexpected call: {method} {endpoint}")

        with patch.object(api_key.requests.Session, "request", autospec=True, side_effect=fake_request):
            res = api_key.retrieve_or_create_foxess_api_key("owner@site.test", "pass123")

        self.assertEqual(res["apiKey"], "revealed-secret-key-9999")
        self.assertEqual(res["action"], "revealed")
        self.assertEqual(res["keyId"], "new")
        self.assertFalse(any(m == "POST" and e == "/open-api-hub/api-keys" for m, e, _ in calls))

    def test_create_key_when_no_active_key_exists(self):
        def fake_request(session, method, url, json=None, timeout=None, allow_redirects=False):
            endpoint = url.replace(api_key.BASE_URL, "")
            if endpoint == "/open-api-hub/auth/login/v2":
                return _FakeResponse(200, {"errno": 0, "result": {"token": "jwt-456", "username": "new@site.test"}})
            if endpoint == "/open-api-hub/api-keys" and method == "GET":
                return _FakeResponse(200, {"errno": 0, "result": {"list": [
                    {"keyId": "revoked-1", "maskedKey": "0000****0000", "status": "REVOKED", "createdAt": 50},
                ]}})
            if endpoint == "/open-api-hub/api-keys" and method == "POST":
                self.assertEqual(json, {"riskAcknowledged": True})
                return _FakeResponse(200, {"errno": 0, "result": {"keyId": "created-1", "apiKey": "fresh-foxess-key-1234", "status": "ACTIVE"}})
            raise AssertionError(f"Unexpected call: {method} {endpoint}")

        with patch.object(api_key.requests.Session, "request", autospec=True, side_effect=fake_request):
            res = api_key.retrieve_or_create_foxess_api_key("new@site.test", "pass123", create_if_missing=True)

        self.assertEqual(res["apiKey"], "fresh-foxess-key-1234")
        self.assertEqual(res["action"], "created")
        self.assertEqual(res["keyId"], "created-1")

    def test_foxess_login_endpoint_and_add_account_never_store_password(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {}, clear=True):
            db_path = Path(root) / "solar.db"
            with (
                patch.object(storage, "SQLITE_PATH", db_path),
                patch.object(storage, "DATA_DIR", Path(root)),
                patch.object(storage, "_schema_ready", False),
                patch.object(storage, "load_project_env"),
                patch.object(server, "RUNNING_ON_RENDER", False),
                patch.object(server, "_cache", server.OrderedDict()),
                patch.object(
                    server,
                    "retrieve_or_create_foxess_api_key",
                    return_value={
                        "apiKey": "extracted-api-key-7788",
                        "action": "revealed",
                        "keyId": "k1",
                        "maskedKey": "extr****7788",
                        "foxessUsername": "pugal@site.test",
                    },
                ),
                patch.object(
                    server.FoxESSClient,
                    "list_devices",
                    return_value={"data": [{"deviceSN": "SN123", "deviceType": "ET", "stationName": "Home Roof"}]},
                ),
                patch.object(server.FoxESSClient, "get_plant_list", return_value={"data": []}),
                patch.object(server.FoxESSClient, "get_access_count", return_value={"total": 1440, "remaining": 1430}),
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
                    base = f"http://{host}:{port}"

                    req1 = Request(
                        f"{base}/api/accounts/foxess-login",
                        data=json.dumps({"username": "pugal@site.test", "password": "secret-fox-password"}).encode(),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(req1, timeout=10) as r1:
                        body = json.load(r1)
                    self.assertEqual(body["apiKey"], "extracted-api-key-7788")
                    self.assertEqual(body["action"], "revealed")
                    self.assertEqual(body["deviceCount"], 1)

                    req2 = Request(
                        f"{base}/api/accounts",
                        data=json.dumps({"name": "Pugal Home", "foxessUsername": "pugal@site.test", "foxessPassword": "secret-fox-password"}).encode(),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(req2, timeout=10) as r2:
                        created = json.load(r2)
                    self.assertEqual(created["name"], "Pugal Home")
                    stored_raw = db_path.read_bytes()
                    self.assertNotIn(b"secret-fox-password", stored_raw)
                finally:
                    api.should_exit = True
                    worker.join(timeout=5)
                    self.assertFalse(worker.is_alive())

    def test_hybrid_foxess_workspace_login_caches_in_db_and_checks_cleaning_api(self):
        env = {
            "SESSION_SECRET": "test-foxess-session-secret",
            "SOLAR_WEB_PASSWORD": "owner-gate-password",
        }
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, env, clear=True):
            db_path = Path(root) / "solar.db"
            extractor_calls = 0

            def fake_extract(username, password, base_url="https://www.foxesscloud.com", create_if_missing=True, **kwargs):
                nonlocal extractor_calls
                extractor_calls += 1
                if username != "solaruser@site.test" or password != "foxpass-123":
                    raise api_key.FoxESSAuthError("Invalid FoxESS username or password.", status_code=401)
                return {
                    "apiKey": "auto-fox-key-9001",
                    "action": "revealed",
                    "keyId": "key-1",
                    "maskedKey": "auto****9001",
                    "foxessUsername": username,
                    "foxessName": "Roof Alpha",
                }

            with (
                patch.object(storage, "SQLITE_PATH", db_path),
                patch.object(storage, "DATA_DIR", Path(root)),
                patch.object(storage, "_schema_ready", False),
                patch.object(storage, "load_project_env"),
                patch.object(server, "RUNNING_ON_RENDER", False),
                patch.object(server, "_auth_attempts", server.OrderedDict()),
                patch.object(server, "_cache", server.OrderedDict()),
                patch.object(server, "retrieve_or_create_foxess_api_key", side_effect=fake_extract),
                patch.object(
                    server.FoxESSClient,
                    "list_devices",
                    return_value={"data": [{"deviceSN": "SN-ALPHA", "deviceType": "ET", "stationName": "Roof Alpha"}]},
                ),
                patch.object(
                    server.FoxESSClient,
                    "get_plant_list",
                    return_value={"data": [{"stationID": "st-1", "stationName": "Roof Alpha", "capacity": 3.66}]},
                ),
                patch.object(server.FoxESSClient, "get_access_count", return_value={"total": 1440, "remaining": 1425}),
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
                    base = f"http://{host}:{port}"
                    client = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))

                    # 1st login hits FoxESS and provisions user + plant in DB
                    res1 = client.open(
                        Request(
                            f"{base}/api/auth/foxess",
                            data=json.dumps({"username": "solaruser@site.test", "password": "foxpass-123", "remember": True}).encode(),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        ),
                        timeout=10,
                    )
                    first_login = json.load(res1)
                    self.assertEqual(first_login["mode"], "foxess")
                    self.assertEqual(first_login["action"], "revealed")
                    self.assertEqual(extractor_calls, 1)

                    with client.open(f"{base}/api/accounts", timeout=10) as acc_resp:
                        accounts = json.load(acc_resp)["accounts"]
                    self.assertEqual(len(accounts), 1)
                    self.assertEqual(accounts[0]["name"], "Roof Alpha")
                    acc_id = accounts[0]["id"]

                    # Logout then login again: verifies via DB hash without hitting FoxCloud
                    client.open(Request(f"{base}/api/auth/logout", data=b"{}", headers={"Content-Type": "application/json"}, method="POST"), timeout=10)
                    res2 = client.open(
                        Request(
                            f"{base}/api/auth/foxess",
                            data=json.dumps({"username": "solaruser@site.test", "password": "foxpass-123"}).encode(),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        ),
                        timeout=10,
                    )
                    second_login = json.load(res2)
                    self.assertEqual(second_login["mode"], "db")
                    self.assertEqual(extractor_calls, 1)

                    # Wrong password fails 401
                    with self.assertRaises(HTTPError) as bad_ctx:
                        client.open(
                            Request(
                                f"{base}/api/auth/foxess",
                                data=json.dumps({"username": "solaruser@site.test", "password": "wrong-password"}).encode(),
                                headers={"Content-Type": "application/json"},
                                method="POST",
                            ),
                            timeout=10,
                        )
                    self.assertEqual(bad_ctx.exception.code, 401)

                    # Cleaning logs CRUD & post-wash gain calculation
                    today = datetime.now(server.SOLAR_TIMEZONE).date()
                    d_pre2 = (today - timedelta(days=2)).isoformat()
                    d_pre1 = (today - timedelta(days=1)).isoformat()
                    d_wash = today.isoformat()
                    fake_daily = {d_pre2: 8.2, d_pre1: 8.0, d_wash: 11.4}
                    fake_overview = {
                        "accounts": [{
                            "id": acc_id,
                            "name": "Roof Alpha",
                            "dcCapacityKwp": 3.66,
                            "devices": [{"deviceSN": "SN-ALPHA"}],
                        }]
                    }
                    clean_res = client.open(
                        Request(
                            f"{base}/api/cleaning",
                            data=json.dumps({"accountId": acc_id, "cleanedDate": d_wash, "note": "Water wash"}).encode(),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        ),
                        timeout=10,
                    )
                    created_log = json.load(clean_res)
                    self.assertEqual(created_log["cleanedDate"], d_wash)

                    with (
                        patch.object(server, "get_overview", return_value=fake_overview),
                        patch.object(server, "_fetch_monthly_daily_kwh", return_value=fake_daily),
                    ):
                        with client.open(f"{base}/api/cleaning?days=10", timeout=10) as cg:
                            cleaning_payload = json.load(cg)
                    summary = cleaning_payload["plantSummaries"]["Roof Alpha"]
                    self.assertEqual(summary["lastWashDate"], d_wash)
                    self.assertGreater(summary["washGainPct"], 20)

                    del_res = client.open(
                        Request(f"{base}/api/cleaning/{created_log['id']}", method="DELETE"),
                        timeout=10,
                    )
                    self.assertTrue(json.load(del_res)["deleted"])
                    self.assertNotIn(b"foxpass-123", db_path.read_bytes())
                finally:
                    api.should_exit = True
                    worker.join(timeout=5)
                    self.assertFalse(worker.is_alive())

    def test_cleaning_analytics_normalizes_for_open_meteo_clouds(self):
        # Cloudy days pre-wash (low sun = low kWh) vs sunny days post-wash (high sun = high kWh)
        # should show flat Weather PR (~80% PR both before & after), NOT a false wash gain.
        import analytics

        def make_day(day_str: str, irrad_wm2_per_hr: float, cloud: float):
            return [{"date": day_str, "hour": h, "isoHour": f"{day_str} {h:02d}:00", "ghiWm2": irrad_wm2_per_hr, "gtiWm2": irrad_wm2_per_hr, "cloudPct": cloud} for h in range(8, 16)]

        hours = (
            make_day("2026-11-30", 300.0, 75.0)
            + make_day("2026-12-01", 300.0, 80.0)
            + make_day("2026-12-02", 600.0, 15.0)
            + make_day("2026-12-03", 600.0, 10.0)
        )
        daily = {
            "Single Roof": {
                "2026-11-30": 6.4,
                "2026-12-01": 6.4,
                "2026-12-02": 12.8,
                "2026-12-03": 12.8,
            }
        }
        res = analytics.compute_cleaning_analytics(
            daily_by_plant=daily,
            plant_capacities={"Single Roof": 3.33},
            cleaning_logs=[{"id": "w1", "accountId": "a1", "plantName": "Single Roof", "cleanedDate": "2026-12-02", "note": ""}],
            today_date="2026-12-03",
            plant_weather_map={"Single Roof": {"tiltedPlane": True, "hours": hours, "minutely15": []}},
            now_ist=datetime(2026, 12, 3, 20, 0),
        )
        self.assertTrue(res["weatherAvailable"])
        ps = res["plantSummaries"]["Single Roof"]
        self.assertEqual(ps["metric"], "weatherPrPct")
        self.assertAlmostEqual(ps["washGainPct"], 0.0, places=1)

    def test_healthy_roof_with_outlier_peaks_does_not_trigger_clean_suggested(self):
        import analytics
        from datetime import date

        start = date(2026, 11, 1)
        hours = []
        daily = {"Healthy Roof": {}}
        # 20 days around ~77% PR with 3 outlier 88% PR days, ending at 74% PR (healthy, NOT dirty)
        for i in range(20):
            d_str = (start + timedelta(days=i)).isoformat()
            for h in range(8, 16):
                hours.append({"date": d_str, "hour": h, "isoHour": f"{d_str} {h:02d}:00", "ghiWm2": 500.0, "gtiWm2": 500.0, "cloudPct": 20.0})
            pr = 0.88 if i in (2, 7, 13) else (0.74 if i >= 17 else 0.77)
            daily["Healthy Roof"][d_str] = round(3.0 * 4.0 * pr, 2)

        res = analytics.compute_cleaning_analytics(
            daily_by_plant=daily,
            plant_capacities={"Healthy Roof": 3.0},
            cleaning_logs=[],
            today_date="2026-11-20",
            plant_weather_map={"Healthy Roof": {"tiltedPlane": True, "hours": hours, "minutely15": []}},
            now_ist=datetime(2026, 11, 20, 20, 0),
        )
        ps = res["plantSummaries"]["Healthy Roof"]
        self.assertFalse(ps["cleanRecommended"])
        self.assertGreater(ps["decayFromPeakPct"], -10.0)


if __name__ == "__main__":
    unittest.main()
