import threading
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import cache
import overview_service as ov
from solar_model.timeutil import SOLAR_TIMEZONE


class AfterALongGap(unittest.TestCase):
    def test_todays_old_overview_is_shown_at_once_and_renewed_behind(self):
        now = datetime.now(SOLAR_TIMEZONE)
        old = {"fetchedAt": (now - timedelta(hours=3)).isoformat(timespec="seconds"), "nextReportAt": None,
               "accounts": [{"id": "a", "name": "A"}]}
        cache.clear_all_caches()
        cache.set_cached("overview", old, age=3 * 3600)
        asked = threading.Event()
        with patch.object(ov, "is_daytime", return_value=True), patch.object(ov, "overview_compute", side_effect=lambda r: asked.set() or old):
            got = ov.get_overview_data(False)
            self.assertEqual(got["accounts"][0]["staleReading"]["source"], "saved")  # old, and says so
            self.assertTrue(asked.wait(5))  # the new one is fetched behind it


if __name__ == "__main__":
    unittest.main()
