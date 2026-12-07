import unittest
from datetime import datetime, timedelta

from overview_service import needs_reading, next_report_at
from solar_model.timeutil import SOLAR_TIMEZONE

NOW = datetime(2026, 12, 7, 11, 13, tzinfo=SOLAR_TIMEZONE)


def plant(last):
    return {"devices": [{"lastUpdateTime": last}]}


class NextReport(unittest.TestCase):
    def test_wakes_for_the_first_plant_due(self):
        out = next_report_at([plant("2026-12-07 11:11:18 IST+0530"), plant("2026-12-07 11:12:55 IST+0530")], NOW)
        self.assertEqual(out, datetime(2026, 12, 7, 11, 16, 48, tzinfo=SOLAR_TIMEZONE))

    def test_only_a_plant_with_a_newer_report_due_is_asked_again(self):
        read = (NOW - timedelta(minutes=3)).isoformat()
        self.assertTrue(needs_reading({**plant("2026-12-07 11:07:00 IST+0530"), "readAt": read}, NOW))
        self.assertFalse(needs_reading({**plant("2026-12-07 11:11:00 IST+0530"), "readAt": read}, NOW))

    def test_a_silent_plant_is_looked_at_only_at_the_ordinary_pace(self):
        quiet = plant("2026-12-06 18:15:07 IST+0530")
        self.assertFalse(needs_reading({**quiet, "readAt": (NOW - timedelta(seconds=30)).isoformat()}, NOW))
        self.assertTrue(needs_reading({**quiet, "readAt": (NOW - timedelta(hours=1)).isoformat()}, NOW))

    def test_a_silent_inverter_is_not_waited_for(self):
        out = next_report_at([plant("2026-12-06 18:15:07 IST+0530"), plant("2026-12-07 11:11:00 IST+0530")], NOW)
        self.assertEqual(out, datetime(2026, 12, 7, 11, 16, 30, tzinfo=SOLAR_TIMEZONE))

    def test_a_late_report_is_not_asked_for_more_than_once_a_minute(self):
        out = next_report_at([{**plant("2026-12-07 11:05:00 IST+0530"), "readAt": NOW.isoformat()}], NOW)
        self.assertEqual(out, NOW + timedelta(seconds=60))

    def test_nothing_reporting_means_no_due_time(self):
        self.assertIsNone(next_report_at([plant("2026-12-06 18:15:07 IST+0530"), plant(None)], NOW))
