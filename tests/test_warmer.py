import time
import unittest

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
