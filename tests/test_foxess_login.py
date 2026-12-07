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
import auth as auth_mod
import cache as cache_mod
import cleaning_service
import overview_service
import server
from routes import accounts as accounts_routes
__import__("os").environ.pop("DATABASE_URL", None)  # importing server loads .env; tests must never touch the real database
from collections import OrderedDict
import foxess_client
import storage
from storage import engine


class _FakeResponse:
    def __init__(self, status_code: int, payload: dict):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        return self._payload


class FoxessLoginIntegrationTest(unittest.TestCase):
    def test_weather_baseline_requires_complete_prior_days(self):
        from analytics import assess_plant_pr, estimate_plant_pr

        dates = [f"2026-11-{i:02d}" for i in range(1, 8)]
        hours = [
            {"date": day, "hour": hour, "gtiWm2": 400}
            for day in dates
            for hour in range(5, 20)
        ]
        weather = {"tiltedPlane": True, "hours": hours}
        generation = {day: 14.4 for day in dates}
        generation[dates[-1]] = 6.3
        self.assertEqual(estimate_plant_pr(weather, generation, 3), (0.8, 6))
        self.assertIsNone(estimate_plant_pr({**weather, "hours": hours[45:]}, generation, 3))
        horizontal = {**weather, "hours": [{**hour, "tilted": False} for hour in hours]}
        fit, diagnostics = assess_plant_pr(horizontal, generation, 3)
        self.assertIsNone(fit)
        self.assertEqual(diagnostics["completeIrradianceDays"], 0)
        self.assertEqual(diagnostics["generationDays"], 7)

    def test_output_is_paired_with_the_sunlight_twenty_minutes_earlier(self):
        from analytics import summarize_single_plant_weather

        readings = [{"variable": "generationPower", "data": [
            {"time": f"2026-11-10 09:{minute:02d}:00", "value": 1.2} for minute in (0, 10, 20)
        ]}]
        # 09:00-09:20 output is the sunlight of 08:40-09:00, the hour labelled 09:00; the climbing hour after it must not count.
        hours = [{"isoHour": f"2026-11-10 {hour:02d}:00", "date": "2026-11-10", "hour": hour, "ghiWm2": 100 * hour, "gtiWm2": 100 * hour}
                 for hour in range(6, 19)]
        result = summarize_single_plant_weather(readings, {"tiltedPlane": True, "hours": hours}, 3)
        self.assertEqual(result["actualAcKwh"], 0.4)
        self.assertEqual(result["performanceRatioPct"], round(100 * 0.4 / (3 * 0.9 / 3), 1))

    def test_weather_comparison_uses_same_measured_intervals(self):
        from analytics import SOLAR_TIMEZONE, summarize_single_plant_weather

        def ts(hour, minute=0):
            return int(datetime(2026, 11, 10, hour, minute, tzinfo=SOLAR_TIMEZONE).timestamp() * 1000)

        # Output trails the sunlight by 20 minutes, so readings from 10:20 belong to the 10:00-11:00 sunlight.
        readings = [{"variable": "generationPower", "data": [
            {"time": f"2026-11-10 {clock}:00", "value": 1.2}
            for clock in ("10:20", "10:27", "10:30", "11:00", "11:05")
        ]}]
        hours = [{
            "isoHour": f"2026-11-10 {hour:02d}:00", "date": "2026-11-10", "hour": hour,
            "ghiWm2": 600, "gtiWm2": None if hour == 11 else 500,
        } for hour in range(6, 19)]
        result = summarize_single_plant_weather(
            readings, {"tiltedPlane": True, "hours": hours}, 3, begin_ms=ts(10), end_ms=ts(11, 5),
        )
        self.assertEqual(result["actualAcKwh"], 0.3)
        self.assertIsNone(result["expectedAcKwh"])
        self.assertIsNone(result["actualVsExpectedPct"])
        hours[5]["gtiWm2"] = 500
        result = summarize_single_plant_weather(
            readings, {"tiltedPlane": True, "hours": hours}, 3, begin_ms=ts(10), end_ms=ts(11, 5),
        )
        self.assertEqual(result["weatherMatchedIntervals"], 3)
        self.assertEqual(result["expectedAcKwh"], 0.29)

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

    def test_missing_key_is_not_created_unless_allowed(self):
        calls = []

        def fake_request(session, method, url, json=None, timeout=None, allow_redirects=False):
            endpoint = url.replace(api_key.BASE_URL, "")
            calls.append((method, endpoint))
            if endpoint == "/open-api-hub/auth/login/v2":
                return _FakeResponse(200, {"errno": 0, "result": {"token": "jwt-789", "username": "none@site.test"}})
            if endpoint == "/open-api-hub/api-keys" and method == "GET":
                return _FakeResponse(200, {"errno": 0, "result": []})
            raise AssertionError(f"Unexpected call: {method} {endpoint}")

        with patch.object(api_key.requests.Session, "request", autospec=True, side_effect=fake_request):
            with self.assertRaises(api_key.FoxESSAuthError) as ctx:
                api_key.retrieve_or_create_foxess_api_key("none@site.test", "pass123")
        self.assertEqual(ctx.exception.status_code, 404)
        self.assertNotIn(("POST", "/open-api-hub/api-keys"), calls)

    def test_foxess_login_endpoint_and_add_account_never_store_password(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {}, clear=True):
            db_path = Path(root) / "solar.db"
            with (
                patch.object(engine, "SQLITE_PATH", db_path),
                patch.object(engine, "DATA_DIR", Path(root)),
                patch.object(engine, "_schema_ready", False),
                patch.object(engine, "load_project_env"),
                patch.object(server, "RUNNING_ON_RENDER", False),
                patch.object(auth_mod, "RUNNING_ON_RENDER", False),
                patch.object(cache_mod, "_cache", OrderedDict()),
                patch.object(
                    accounts_routes,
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
                    foxess_client.FoxESSClient,
                    "list_devices",
                    return_value={"data": [{"deviceSN": "SN123", "deviceType": "ET", "stationName": "Home Roof"}]},
                ),
                patch.object(foxess_client.FoxESSClient, "get_plant_list", return_value={"data": []}),
                patch.object(foxess_client.FoxESSClient, "get_access_count", return_value={"total": 1440, "remaining": 1430}),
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

                    login = Request(
                        f"{base}/api/auth/foxess",
                        data=json.dumps({"username": "pugal@site.test", "password": "secret-fox-password"}).encode(),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(login, timeout=10) as lr:
                        cookie = lr.headers.get("Set-Cookie", "").split(";")[0]
                    self.assertTrue(cookie)
                    auth = {"Content-Type": "application/json", "Cookie": cookie}

                    req1 = Request(
                        f"{base}/api/accounts/foxess-login",
                        data=json.dumps({"username": "pugal@site.test", "password": "secret-fox-password"}).encode(),
                        headers=auth,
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
                        headers=auth,
                        method="POST",
                    )
                    with urlopen(req2, timeout=10) as r2:
                        created = json.load(r2)
                    self.assertTrue(created["name"])  # the sign-in already created this plant, so its existing name is kept
                    stored_raw = db_path.read_bytes()
                    self.assertNotIn(b"secret-fox-password", stored_raw)
                finally:
                    api.should_exit = True
                    worker.join(timeout=5)
                    self.assertFalse(worker.is_alive())

    def test_hybrid_foxess_workspace_login_caches_in_db_and_checks_cleaning_api(self):
        env = {
            "SESSION_SECRET": "test-foxess-session-secret",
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
                patch.object(engine, "SQLITE_PATH", db_path),
                patch.object(engine, "DATA_DIR", Path(root)),
                patch.object(engine, "_schema_ready", False),
                patch.object(engine, "load_project_env"),
                patch.object(server, "RUNNING_ON_RENDER", False),
                patch.object(auth_mod, "RUNNING_ON_RENDER", False),
                patch.object(auth_mod, "_auth_attempts", OrderedDict()),
                patch.object(cache_mod, "_cache", OrderedDict()),
                patch.object(accounts_routes, "retrieve_or_create_foxess_api_key", side_effect=fake_extract),
                patch.object(
                    foxess_client.FoxESSClient,
                    "list_devices",
                    return_value={"data": [{"deviceSN": "SN-ALPHA", "deviceType": "ET", "stationName": "Roof Alpha"}]},
                ),
                patch.object(
                    foxess_client.FoxESSClient,
                    "get_plant_list",
                    return_value={"data": [{"stationID": "st-1", "stationName": "Roof Alpha", "capacity": 3.66}]},
                ),
                patch.object(foxess_client.FoxESSClient, "get_access_count", return_value={"total": 1440, "remaining": 1425}),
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
                    d_wash = d_pre1  # washed after sunset yesterday: today is the first clean day
                    fake_daily = {d_pre2: 8.2, d_pre1: 8.0, today.isoformat(): 11.4}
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
                        patch.object(overview_service, "get_overview_data", return_value=fake_overview),
                        patch.object(cleaning_service, "fetch_monthly_daily_kwh", return_value=fake_daily),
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
            return [{"date": day_str, "hour": h, "isoHour": f"{day_str} {h:02d}:00", "ghiWm2": irrad_wm2_per_hr if 8 <= h < 16 else 0.0, "gtiWm2": irrad_wm2_per_hr if 8 <= h < 16 else 0.0, "cloudPct": cloud} for h in range(5, 20)]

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
            for h in range(5, 20):
                level = 500.0 if 8 <= h < 16 else 0.0
                hours.append({"date": d_str, "hour": h, "isoHour": f"{d_str} {h:02d}:00", "ghiWm2": level, "gtiWm2": level, "cloudPct": 20.0})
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

    def test_5min_time_of_day_alignment_and_cleaning_fault_metadata(self):
        import analytics

        # Verify 5-minute Open-Meteo interpolation produces Morning, Midday & Afternoon averages
        wx = {
            "tiltedPlane": True,
            "hours": [],
            "minutely15": [
                {"isoTime": f"2026-12-03 {h:02d}:{m:02d}", "date": "2026-12-03", "hour": h, "ghiWm2": 500.0, "gtiWm2": 500.0}
                for h in range(7, 17)
                for m in (0, 15, 30, 45)
            ],
        }
        pts = []
        for h, m in [(8, 5), (8, 10), (12, 5), (12, 10), (15, 5), (15, 10)]:
            ts = int(datetime(2026, 12, 3, h, m, tzinfo=analytics.SOLAR_TIMEZONE).timestamp() * 1000)
            # 500 W/m2 * 4.0 kWp * 0.78 = 1.56 kW expected
            pts.append((ts, 1.56))
        tod = analytics._compute_time_of_day_alignment(wx, pts, dc_capacity_kwp=4.0, use_tilted=True)
        self.assertEqual([r["key"] for r in tod["timeOfDay"]], ["morning", "midday", "afternoon"])
        for row in tod["timeOfDay"]:
            self.assertAlmostEqual(row["expectedAvgKw"], 1.56, places=2)
            self.assertAlmostEqual(row["actualAvgKw"], 1.56, places=2)
            self.assertAlmostEqual(row["vsExpectedPct"], 100.0, places=1)

        # Verify _correlate_weather handles daytime_rows['ts'] cleanly
        daytime_rows = [
            {
                "ts": ts,
                "isoTime": datetime.fromtimestamp(ts / 1000.0, tz=analytics.SOLAR_TIMEZONE).strftime("%Y-%m-%d %H:%M"),
                "shortTime": datetime.fromtimestamp(ts / 1000.0, tz=analytics.SOLAR_TIMEZONE).strftime("%m-%d %H:%M"),
                "plants": {"Pugal": {"generationPower": kw, "totalPvPower": kw}},
            }
            for ts, kw in pts
        ]
        corr = analytics._correlate_weather(
            daytime_rows=daytime_rows,
            hourly_profile=[{"hour": h} for h in range(6, 19)],
            plant_names=["Pugal"],
            plant_stats={"Pugal": {"dcCapacityKwp": 4.0, "matchedAcKwh": 10.0}},
            reference_plant="Pugal",
            weather_data={
                "location": {"name": "Salem", "admin1": "Tamil Nadu"},
                "tiltedPlane": True,
                "hours": [
                    {"isoHour": f"2026-12-03 {h:02d}:00", "date": "2026-12-03", "hour": h, "ghiWm2": 500.0, "gtiWm2": 500.0, "cloudPct": 20.0, "tempC": 28.0}
                    for h in range(6, 19)
                ],
                "minutely15": wx["minutely15"],
            },
        )
        self.assertIsNotNone(corr)
        self.assertEqual(len(corr["plants"]["Pugal"]["timeOfDay"]), 3)

        # Verify fault day stays in series with anomaly metadata and does not trigger false soiling alarm
        fault_hours = [{"date": f"2026-11-{d:02d}", "hour": h, "isoHour": f"2026-11-{d:02d} {h:02d}:00", "ghiWm2": 500.0 if 8 <= h < 16 else 0.0, "gtiWm2": 500.0 if 8 <= h < 16 else 0.0, "cloudPct": 20.0} for d in range(1, 21) for h in range(5, 20)]
        fault_daily = {"Pugal": {f"2026-11-{d:02d}": (5.7 if d == 19 else 12.2) for d in range(1, 21)}}
        faults_map = {"Pugal": {"2026-11-19": [{"code": "3009", "message": "No utility"}]}}
        clean_res = analytics.compute_cleaning_analytics(
            daily_by_plant=fault_daily,
            plant_capacities={"Pugal": 3.9},
            cleaning_logs=[],
            today_date="2026-11-20",
            plant_weather_map={"Pugal": {"tiltedPlane": True, "hours": fault_hours, "minutely15": []}},
            now_ist=datetime(2026, 11, 20, 20, 0),
            faults_by_plant_day=faults_map,
        )
        day19 = next(r for r in clean_res["series"] if r["date"] == "2026-11-19")["plants"]["Pugal"]
        self.assertEqual(day19["kwh"], 5.7)
        self.assertIn("3009", day19["anomalyNote"])
        self.assertFalse(clean_res["plantSummaries"]["Pugal"]["cleanRecommended"])

    def test_canonical_plant_sharing_rbac_and_viewer_sync(self):
        env = {
            "SESSION_SECRET": "test-rbac-session-secret",
        }
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, env, clear=True):
            db_path = Path(root) / "solar.db"

            def fake_extract(username, password, base_url="https://www.foxesscloud.com", create_if_missing=True, **kwargs):
                if username.lower().startswith("pugal") and password == "pugal-pass":
                    return {"apiKey": "key-pugal-1111", "action": "revealed", "keyId": "kp", "maskedKey": "key-****1111", "foxessUsername": username, "foxessName": "Pugal Roof"}
                if username.lower().startswith("thiru") and password == "thiru-pass":
                    return {"apiKey": "key-thiru-2222", "action": "revealed", "keyId": "kt", "maskedKey": "key-****2222", "foxessUsername": username, "foxessName": "Thiru Roof"}
                raise api_key.FoxESSAuthError("Invalid FoxESS credentials", status_code=401)

            def fake_list_devices(client):
                if client.api_key == "key-pugal-1111":
                    return {"data": [{"deviceSN": "SN-PUGAL", "deviceType": "G3", "stationName": "Pugal Roof"}]}
                if client.api_key == "key-thiru-2222":
                    return {"data": [{"deviceSN": "SN-THIRU", "deviceType": "G3", "stationName": "Thiru Roof"}]}
                return {"data": []}

            with (
                patch.object(engine, "SQLITE_PATH", db_path),
                patch.object(engine, "DATA_DIR", Path(root)),
                patch.object(engine, "_schema_ready", False),
                patch.object(engine, "load_project_env"),
                patch.object(server, "RUNNING_ON_RENDER", False),
                patch.object(auth_mod, "RUNNING_ON_RENDER", False),
                patch.object(auth_mod, "_auth_attempts", OrderedDict()),
                patch.object(cache_mod, "_cache", OrderedDict()),
                patch.object(accounts_routes, "retrieve_or_create_foxess_api_key", side_effect=fake_extract),
                patch.object(foxess_client.FoxESSClient, "list_devices", autospec=True, side_effect=fake_list_devices),
                patch.object(foxess_client.FoxESSClient, "get_plant_list", return_value={"data": []}),
                patch.object(foxess_client.FoxESSClient, "get_access_count", return_value=None),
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

                    pugal_client = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
                    thiru_client = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))

                    pugal_client.open(Request(f"{base}/api/auth/foxess", data=json.dumps({"username": "pugal@site.test", "password": "pugal-pass"}).encode(), headers={"Content-Type": "application/json"}, method="POST"), timeout=10)
                    pugal_accs = json.load(pugal_client.open(f"{base}/api/accounts", timeout=10))["accounts"]
                    self.assertEqual(len(pugal_accs), 1)
                    self.assertTrue(pugal_accs[0]["canEdit"])
                    pugal_id = pugal_accs[0]["id"]

                    thiru_client.open(Request(f"{base}/api/auth/foxess", data=json.dumps({"username": "thiru@site.test", "password": "thiru-pass"}).encode(), headers={"Content-Type": "application/json"}, method="POST"), timeout=10)
                    # Link Pugal for comparison (read-only) using only credentials + optional label
                    link_res = json.load(thiru_client.open(
                        Request(
                            f"{base}/api/accounts",
                            data=json.dumps({"name": "Pugal Roof", "foxessUsername": "pugal@site.test", "foxessPassword": "pugal-pass", "forComparison": True, "dcCapacityKwp": 9.9}).encode(),
                            headers={"Content-Type": "application/json"},
                            method="POST",
                        ),
                        timeout=10,
                    ))
                    self.assertEqual(link_res["id"], pugal_id)
                    self.assertFalse(link_res["canEdit"])
                    self.assertEqual(link_res["accessRole"], "viewer")
                    self.assertEqual(link_res["keyPreview"], "Shared (read-only)")

                    # Default overview ordering puts Thiru's own plant first, Pugal second
                    thiru_accs = json.load(thiru_client.open(f"{base}/api/accounts", timeout=10))["accounts"]
                    self.assertEqual([a["name"] for a in thiru_accs], ["Thiru Roof", "Pugal Roof"])

                    # Viewer cannot change Pugal's key or log a wash on Pugal (403 Forbidden)
                    with self.assertRaises(HTTPError) as e_put:
                        thiru_client.open(Request(f"{base}/api/accounts/{pugal_id}", data=json.dumps({"apiKey": "attacker-key-123"}).encode(), headers={"Content-Type": "application/json"}, method="PUT"), timeout=10)
                    self.assertEqual(e_put.exception.code, 403)

                    # The owner has not entered a kWp, so a viewer's value is shared as unverified community data;
                    # the owner's own record (the real field) is untouched and would override it.
                    mine = json.load(thiru_client.open(Request(f"{base}/api/accounts/{pugal_id}", data=json.dumps({"dcCapacityKwp": 9.9}).encode(), headers={"Content-Type": "application/json"}, method="PUT"), timeout=10))
                    self.assertEqual(mine["dcCapacityKwp"], 9.9)
                    self.assertEqual(mine["detailsSaved"], "shared")
                    owner_view = next(a for a in json.load(pugal_client.open(f"{base}/api/accounts", timeout=10))["accounts"] if a["id"] == pugal_id)
                    self.assertEqual(owner_view["dcCapacityKwp"], 9.9)
                    self.assertEqual(owner_view["dcSource"], "community")
                    thiru_client.open(Request(f"{base}/api/accounts/{pugal_id}", data=json.dumps({"clearDcCapacity": True}).encode(), headers={"Content-Type": "application/json"}, method="PUT"), timeout=10)

                    today_s = datetime.now(server.SOLAR_TIMEZONE).date().isoformat()
                    with self.assertRaises(HTTPError) as e_clean:
                        thiru_client.open(Request(f"{base}/api/cleaning", data=json.dumps({"accountId": pugal_id, "cleanedDate": today_s}).encode(), headers={"Content-Type": "application/json"}, method="POST"), timeout=10)
                    self.assertEqual(e_clean.exception.code, 403)

                    # Owner (Pugal) updates DC capacity -> automatically reflects in Thiru's read-only view!
                    pugal_client.open(Request(f"{base}/api/accounts/{pugal_id}", data=json.dumps({"dcCapacityKwp": 4.25}).encode(), headers={"Content-Type": "application/json"}, method="PUT"), timeout=10)
                    thiru_accs_after = json.load(thiru_client.open(f"{base}/api/accounts", timeout=10))["accounts"]
                    pugal_in_thiru = next(a for a in thiru_accs_after if a["id"] == pugal_id)
                    self.assertEqual(pugal_in_thiru["dcCapacityKwp"], 4.25)

                    # Viewer unlinks Pugal -> removes ONLY link, Pugal still owns plant
                    unlink_res = json.load(thiru_client.open(Request(f"{base}/api/accounts/{pugal_id}", method="DELETE"), timeout=10))
                    self.assertTrue(unlink_res["unlinked"])
                    self.assertFalse(unlink_res["deleted"])
                    pugal_still_here = json.load(pugal_client.open(f"{base}/api/accounts", timeout=10))["accounts"]
                    self.assertEqual(len(pugal_still_here), 1)

                    with self.assertRaises(HTTPError) as other_device:
                        thiru_client.open(f"{base}/api/accounts/{pugal_id}/devices/other-inverter/faults?day={today_s}", timeout=10)
                    self.assertEqual(other_device.exception.code, 404)
                finally:
                    api.should_exit = True
                    worker.join(timeout=5)
                    self.assertFalse(worker.is_alive())


if __name__ == "__main__":
    unittest.main()
