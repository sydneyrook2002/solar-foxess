import time
import unittest
from unittest.mock import patch

import server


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
        server._site_center = (11.67, 78.05)
        try:
            ws, we = server._day_window_hours(date(2026, 12, 5))
            ss, se = server._day_window_hours(date(2026, 6, 21))
            self.assertLess(ws, 6.0)
            self.assertGreater(we, 19.0)
            self.assertLess(ss, ws)      # earlier start in June
            self.assertGreater(se, we)   # later end in June
        finally:
            server._site_center = None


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
        with patch.object(server, "get_weather_cache", return_value=(snap, int(__import__("time").time()) - 3 * 3600)), \
             patch.object(server, "_is_daytime", return_value=False), \
             patch.object(server, "_fetch_account_snapshot", side_effect=lambda *a, **k: calls.append(1)), \
             patch.object(server, "load_accounts", side_effect=lambda: calls.append(1) or []):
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
        with patch.object(server, "get_history_day", return_value={"pvPower": (series, int(evening))}), \
             patch.object(server, "FoxESSClient", side_effect=AssertionError("must not call FoxESS")):
            acc = type("A", (), {"api_key": "k", "base_url": "u"})()
            out = server._history_day_series(acc, "SN", day, ["pvPower"])
        self.assertEqual(out["pvPower"]["data"][0]["value"], 1)


class MetadataComesFromDatabaseFirst(unittest.TestCase):
    def test_stored_metadata_is_used_without_calling_foxess(self):
        server._clear_cache()
        stored = ({"data": [1]}, int(time.time()) - 600)
        with patch.object(server, "get_weather_cache", return_value=stored), patch.object(server, "_is_daytime", return_value=True):
            got = server._cached_foxess_read("devices:test-x", 900, lambda: (_ for _ in ()).throw(AssertionError("called FoxESS")))
        self.assertEqual(got, {"data": [1]})

    def test_an_old_copy_is_refetched_and_stored(self):
        server._clear_cache()
        saved = []
        with patch.object(server, "get_weather_cache", return_value=({"data": [1]}, int(time.time()) - 5000)), \
             patch.object(server, "_is_daytime", return_value=True), \
             patch.object(server, "put_weather_cache", side_effect=lambda k, v: saved.append(k)):
            got = server._cached_foxess_read("devices:test-y", 900, lambda: {"data": [2]})
        self.assertEqual(got, {"data": [2]})
        self.assertEqual(saved, ["fx:devices:test-y"])
