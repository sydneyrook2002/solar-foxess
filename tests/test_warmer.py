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
