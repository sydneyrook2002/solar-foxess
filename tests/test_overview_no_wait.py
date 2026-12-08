import threading
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import cache
import overview_service
from solar_model.timeutil import SOLAR_TIMEZONE


class NoWait(unittest.TestCase):
    def setUp(self):
        cache.clear_all_caches()
        self.addCleanup(cache.clear_all_caches)

    def test_a_held_copy_is_shown_at_once_while_a_due_reading_is_fetched_behind_it(self):
        held = {"nextReportAt": "2000-01-01T00:00:00+05:30", "accounts": []}
        cache.set_cached("overview", held)
        release, started = threading.Event(), threading.Event()

        def slow(_refresh):
            started.set()
            release.wait(5)
            return {}

        with patch.object(overview_service, "overview_compute", slow), patch.object(overview_service, "is_daytime", return_value=True):
            self.assertIs(overview_service.get_overview_data(), held)
            self.assertTrue(started.wait(2))
            release.set()

    def _restart_with(self, fetched):
        """What a restarted server answers when this is the overview it saved."""
        saved = {"fetchedAt": fetched.isoformat(timespec="seconds"), "nextReportAt": None, "accounts": [{"id": "a"}]}
        with patch.object(overview_service, "get_weather_cache", return_value=(saved, int(fetched.timestamp()))),                 patch.object(overview_service, "is_daytime", return_value=True),                 patch.object(overview_service, "overview_compute", lambda _refresh: {"computed": True, "accounts": []}):
            return overview_service.get_overview_data()

    def test_after_a_restart_todays_saved_copy_is_shown_and_marked_old(self):
        now = datetime.now(SOLAR_TIMEZONE)
        if now.hour == 0 and now.minute < 40:
            self.skipTest("half an hour ago was yesterday")
        got = self._restart_with(now - timedelta(minutes=30))
        self.assertEqual(got["accounts"][0]["staleReading"]["source"], "saved")

    def test_yesterdays_saved_copy_is_not_shown_as_today(self):
        got = self._restart_with(datetime.now(SOLAR_TIMEZONE) - timedelta(days=1))
        self.assertTrue(got["computed"])


if __name__ == "__main__":
    unittest.main()
