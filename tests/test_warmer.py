import threading
import time
import unittest
from unittest.mock import patch

import foxess_gateway
import cache as cache_mod
import history_service
import overview_service
import server
__import__("os").environ.pop("DATABASE_URL", None)  # importing server loads .env; tests must never touch the real database
import sun

_isolation = None


def setUpModule():
    # Every test here runs against a throwaway database: the warmer and the usage counters save to storage, and importing server
    # loaded .env, so without this a run would write into the real data/solar.db.
    import contextlib, os, tempfile
    from pathlib import Path
    from storage import engine
    global _isolation
    _isolation = contextlib.ExitStack()
    root = _isolation.enter_context(tempfile.TemporaryDirectory())
    _isolation.enter_context(patch.dict(os.environ, {}, clear=True))
    _isolation.enter_context(patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"))
    _isolation.enter_context(patch.object(engine, "DATA_DIR", Path(root)))
    _isolation.enter_context(patch.object(engine, "_schema_ready", False))
    _isolation.enter_context(patch.object(engine, "load_project_env"))


def tearDownModule():
    _isolation.close()


class WarmerOnlyWorksWhileSomeoneIsUsingTheApp(unittest.TestCase):
    def setUp(self):
        server._swr_registry.clear()
        server._workspace_activity.clear()
        self.calls = 0

        def compute():
            self.calls += 1
            return {"ok": True}

        self.key = f"warm-test-{time.monotonic()}"
        server._swr_registry[("ws1", self.key)] = {
            "ws": "ws1", "key": self.key, "compute": compute, "cacheable": lambda r: False, "warm": 1, "seen": time.monotonic(),
        }

    def tearDown(self):
        server._swr_registry.clear()
        server._workspace_activity.clear()

    def test_idle_workspace_costs_no_calls(self):
        server._warm_once()
        self.assertEqual(self.calls, 0)

    def test_recently_active_workspace_is_refreshed(self):
        server._touch_activity("ws1")
        server._warm_once()
        self.assertEqual(self.calls, 1)

    def test_activity_older_than_the_window_stops_refreshing(self):
        server._workspace_activity["ws1"] = time.monotonic() - server.WARM_WHILE_ACTIVE_SECONDS - 5
        server._warm_once()
        self.assertEqual(self.calls, 0)


if __name__ == "__main__":
    unittest.main()


class WorkingDayFollowsTheSun(unittest.TestCase):
    def test_sunrise_and_sunset_match_the_app_for_salem(self):
        from datetime import date
        rise, sset = server._sun_times(11.67, 78.05, date(2026, 12, 5))
        self.assertAlmostEqual(rise, 6 + 25 / 60, delta=0.1)   # the plant page shows sunrise 06:25
        self.assertAlmostEqual(sset, 17 + 53 / 60, delta=0.1)  # and sunset 17:53

    def test_window_widens_in_summer_and_is_wider_than_the_daylight(self):
        from datetime import date
        sun._site_center = (11.67, 78.05)
        try:
            ws, we = server._day_window_hours(date(2026, 12, 5))
            ss, se = server._day_window_hours(date(2026, 6, 21))
            self.assertLess(ws, 6.0)
            self.assertGreater(we, 19.0)
            self.assertLess(ss, ws)      # earlier start in June
            self.assertGreater(se, we)   # later end in June
        finally:
            sun._site_center = None


class UsageIsCountedByPurpose(unittest.TestCase):
    def test_calls_are_labelled_by_why_they_were_made(self):
        import foxess_client as fc
        fc.drain_pending_calls()
        fc.register_key_label("KEY-A", "Pugal")
        fc._record_call("/op/v0/device/real/query", "KEY-A")
        fc._record_call("/op/v0/device/list", "KEY-A")
        with fc.foxess_purpose("past-day"):
            fc._record_call("/op/v0/device/history/query", "KEY-A")
        rows = fc.drain_pending_calls()
        got = {(path.rsplit("/", 1)[-1], purpose, plant) for _ts, path, purpose, plant in rows}
        self.assertEqual(got, {("query", "today-live", "Pugal"), ("list", "metadata", "Pugal"), ("query", "past-day", "Pugal")})

    def test_a_finished_day_read_twice_is_counted_once_as_past_day(self):
        # Only the first read of a finished day goes to FoxESS; the second comes from storage and adds nothing.
        import foxess_client as fc
        fc.drain_pending_calls()
        fc._record_call("/op/v0/device/history/query", "unregistered-key")
        self.assertEqual(len(fc.drain_pending_calls()), 1)
        self.assertEqual(fc.drain_pending_calls(), [])


class RestartAtNightMakesNoFoxessCalls(unittest.TestCase):
    def test_stored_overview_is_served_after_dark_without_fetching(self):
        import server
        snap = {"fetchedAt": "x", "accounts": [{"name": "Pugal", "siteMeta": {}}], "settings": {}}
        calls = []
        with patch.object(overview_service, "get_weather_cache", return_value=(snap, int(__import__("time").time()) - 3 * 3600)), \
             patch.object(overview_service, "is_daytime", return_value=False), \
             patch.object(overview_service, "fetch_account_snapshot", side_effect=lambda *a, **k: calls.append(1)), \
             patch.object(overview_service, "load_accounts", side_effect=lambda: calls.append(1) or []):
            server._clear_cache()
            res = server._overview_compute(False)
        self.assertTrue(res.get("fromStore"))
        self.assertEqual(calls, [])


class DaySavedAfterSunsetIsFinal(unittest.TestCase):
    def test_past_day_saved_that_evening_is_not_fetched_again(self):
        from datetime import datetime
        day = "2026-12-03"
        evening = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=server.SOLAR_TIMEZONE).timestamp() + 20.5 * 3600
        self.assertLess(server._solar_day_final(day), evening)
        series = {"variable": "pvPower", "data": [{"time": f"{day} 12:00:00", "value": 1}]}
        with patch.object(history_service, "get_history_day", return_value={"pvPower": (series, int(evening))}), \
             patch.object(foxess_gateway, "FoxESSClient", side_effect=AssertionError("must not call FoxESS")):
            acc = type("A", (), {"api_key": "k", "base_url": "u"})()
            out = server._history_day_series(acc, "SN", day, ["pvPower"])
        self.assertEqual(out["pvPower"]["data"][0]["value"], 1)


class MetadataComesFromDatabaseFirst(unittest.TestCase):
    def test_stored_metadata_is_used_without_calling_foxess(self):
        server._clear_cache()
        stored = ({"data": [1]}, int(time.time()) - 600)
        with patch.object(cache_mod, "get_weather_cache", return_value=stored), patch.object(cache_mod, "is_daytime", return_value=True):
            got = server._cached_foxess_read("devices:test-x", 900, lambda: (_ for _ in ()).throw(AssertionError("called FoxESS")))
        self.assertEqual(got, {"data": [1]})

    def test_an_old_copy_is_refetched_and_stored(self):
        server._clear_cache()
        saved = []
        with patch.object(cache_mod, "get_weather_cache", return_value=({"data": [1]}, int(time.time()) - 5000)), \
             patch.object(cache_mod, "is_daytime", return_value=True), \
             patch.object(cache_mod, "put_weather_cache", side_effect=lambda k, v: saved.append(k)):
            got = server._cached_foxess_read("devices:test-y", 900, lambda: {"data": [2]})
        self.assertEqual(got, {"data": [2]})
        self.assertEqual(saved, ["fx:devices:test-y"])

    def test_a_kept_detail_is_shown_at_once_and_renewed_behind(self):
        server._clear_cache()
        saved, done = [], threading.Event()
        def put(k, v):
            saved.append((k, v)); done.set()
        with patch.object(cache_mod, "get_weather_cache", return_value=({"data": [1]}, int(time.time()) - 5000)),              patch.object(cache_mod, "is_daytime", return_value=True),              patch.object(cache_mod, "put_weather_cache", side_effect=put):
            got = server._cached_foxess_read("modules:test-k", 900, lambda: {"data": [2]}, keep=86400)
            self.assertEqual(got, {"data": [1]})  # the saved copy, with no wait
            self.assertTrue(done.wait(5))
        self.assertEqual(saved, [("fx:modules:test-k", {"data": [2]})])

    def test_a_detail_older_than_keep_is_fetched_now(self):
        server._clear_cache()
        with patch.object(cache_mod, "get_weather_cache", return_value=({"data": [1]}, int(time.time()) - 90000)),              patch.object(cache_mod, "is_daytime", return_value=True), patch.object(cache_mod, "put_weather_cache"):
            got = server._cached_foxess_read("modules:test-j", 900, lambda: {"data": [2]}, keep=86400)
        self.assertEqual(got, {"data": [2]})


class SunlightRequestsAreCounted(unittest.TestCase):
    def test_weather_requests_are_queued_with_their_provider(self):
        import weather_client as wc
        import weather_http
        weather_http.drain_weather_calls()
        with patch("urllib.request.urlopen", side_effect=OSError("offline")):
            try:
                weather_http.get_json("https://api.open-meteo.com/v1/forecast", {"a": 1})
            except OSError:
                pass
        got = weather_http.drain_weather_calls()
        self.assertEqual([(h, p) for _t, h, p in got], [("forecast", "Open-Meteo")])

    def test_a_failing_warm_entry_backs_off_instead_of_retrying_every_pass(self):
        calls = []
        def boom():
            calls.append(1)
            raise RuntimeError("x")
        key = (server.OWNER_WORKSPACE, "k-fail")
        server._swr_registry[key] = {"ws": server.OWNER_WORKSPACE, "key": "k-fail", "compute": boom, "cacheable": lambda r: True, "warm": 1, "seen": time.monotonic()}
        server._workspace_activity[server.OWNER_WORKSPACE] = time.monotonic()
        try:
            with patch.object(cache_mod, "is_daytime", return_value=True):
                server._warm_once(); server._warm_once()
        finally:
            server._swr_registry.pop(key, None)
        self.assertEqual(len(calls), 1)


class BrowserContributedSunlightIsUsedByTheServer(unittest.TestCase):
    def test_contributed_days_are_stored_under_the_servers_own_key_and_junk_is_dropped(self):
        import weather_client as wc
        import weather_http
        stored = {}
        hours = [{"isoHour": f"2026-12-05T{h:02d}:00", "ghiWm2": 500 if h == 12 else 0, "gtiWm2": 520 if h == 12 else 0, "cloudPct": 10, "tempC": 28} for h in range(24)]
        hours.append({"isoHour": "garbage"})
        hours[3]["ghiWm2"] = 99999  # implausible: kept as missing, not as a number
        with patch.object(wc, "_day_cache_put_many", side_effect=lambda b: stored.update(b)):
            days = wc.store_contributed_weather(11.6726, 78.0524, 15.0, 213.0, hours, [], True)
        self.assertEqual(days, 1)
        key = "v4d:11.6726,78.0524:True:15.0:33.0:2026-12-05"
        self.assertIn(key, stored)
        day = stored[key]
        self.assertEqual(len(day["hours"]), 24)
        self.assertIsNone(day["hours"][3]["ghiWm2"])
        self.assertEqual(day["hours"][12]["gtiWm2"], 520.0)


class FewerDatabaseTrips(unittest.TestCase):
    def test_history_for_many_days_is_one_query_and_a_save_replaces(self):
        import os, tempfile
        from pathlib import Path
        import storage
        from storage import engine
        with tempfile.TemporaryDirectory() as root:
            # Isolated: importing server loads .env, so without this the test would write to the real database.
            patches = [patch.dict(os.environ, {}, clear=True), patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"),
                       patch.object(engine, "DATA_DIR", Path(root)), patch.object(engine, "_schema_ready", False), patch.object(engine, "load_project_env")]
            for p in patches:
                p.start()
            try:
                self.assertEqual(storage.get_storage_mode(), "sqlite")
                series = {v: {"variable": v, "data": [{"time": "2026-01-01 12:00:00", "value": 1}]} for v in ("a", "b", "c")}
                for d in ("2026-01-01", "2026-01-02"):
                    storage.put_history_day("SN", d, series)
                got = storage.get_history_days("SN", ["2026-01-01", "2026-01-02", "2026-01-03"], ["a", "b", "c"])
                self.assertEqual(sorted(got), ["2026-01-01", "2026-01-02"])
                self.assertEqual(sorted(got["2026-01-01"]), ["a", "b", "c"])
                storage.put_history_day("SN", "2026-01-01", {"a": {"variable": "a", "data": []}})
                self.assertEqual(storage.get_history_days("SN", ["2026-01-01"], ["a"])["2026-01-01"]["a"][0]["data"], [])
            finally:
                for p in reversed(patches):
                    p.stop()


class DebugHeadersAreAlwaysLegal(unittest.TestCase):
    def test_header_text_is_printable_ascii_without_edge_spaces(self):
        # A query label cut at 48 characters ended in a space, which made the server refuse to send the whole response.
        self.assertEqual(server._header_safe("9x SELECT variable, payload, fetched_at FROM device "), "9x SELECT variable, payload, fetched_at FROM device")
        self.assertEqual(server._header_safe("a\nb\u00e9 c "), "ab c")
