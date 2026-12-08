"""FoxESS is left alone when nothing can arrive: before sunrise, and once an inverter has stopped after sunset."""

import unittest
from datetime import datetime, timedelta
from unittest.mock import MagicMock, patch

import history_service
import overview_service
from solar_model.timeutil import SOLAR_TIMEZONE


def at(hour, minute=0):
    return datetime(2026, 12, 7, hour, minute, tzinfo=SOLAR_TIMEZONE)


def plant(last, read):
    return {"id": "a", "name": "A", "devices": [{"lastUpdateTime": last}], "readAt": read.isoformat()}


class QuietAfterDark(unittest.TestCase):
    def test_a_stopped_inverter_is_not_asked_after_sunset(self):
        snap = plant("2026-12-07 18:15:00 IST+0530", at(18, 20))
        self.assertFalse(overview_service.needs_reading(snap, at(19, 0)))
        self.assertFalse(overview_service.needs_reading(snap, at(23, 0)))

    def test_one_still_reporting_after_sunset_is_asked(self):
        self.assertTrue(overview_service.needs_reading(plant("2026-12-07 18:05:00 IST+0530", at(18, 6)), at(18, 11)))

    def test_a_silent_inverter_in_daylight_is_checked_every_quarter_hour(self):
        quiet = "2026-12-06 18:15:00 IST+0530"
        self.assertFalse(overview_service.needs_reading(plant(quiet, at(11, 0)), at(11, 10)))
        self.assertTrue(overview_service.needs_reading(plant(quiet, at(11, 0)), at(11, 15)))

    def test_refresh_does_not_ask_about_a_finished_day(self):
        done = plant("2026-12-07 18:15:00 IST+0530", at(18, 20))
        clock = MagicMock(wraps=datetime)
        clock.now.return_value = at(21, 0)
        account = MagicMock(id="a")
        with patch.object(overview_service, "datetime", clock), patch.object(overview_service, "fetch_account_snapshot", side_effect=AssertionError("asked")), patch.object(overview_service, "note_saved") as saved:
            clock.fromisoformat = datetime.fromisoformat
            self.assertEqual(overview_service.read_plants([account], {"accounts": [done]}, True), [done])
        saved.assert_called_once()

    def test_a_late_reading_makes_the_online_flag_be_checked_sooner(self):
        noon = datetime(2026, 12, 8, 12, 0, tzinfo=SOLAR_TIMEZONE)

        def ttl(minutes_ago):
            last = (noon - timedelta(minutes=minutes_ago)).strftime("%Y-%m-%d %H:%M:%S")
            held = {"accounts": [{"id": "a", "devices": [{"status": 1, "lastUpdateTime": last}]}]}
            with patch.object(overview_service, "peek_cached", lambda key: held):
                return overview_service.device_list_ttl("a", noon)

        self.assertEqual(ttl(3), 900)
        self.assertEqual(ttl(9), 120)

    def test_no_history_is_asked_for_before_sunrise(self):
        today = datetime.now(SOLAR_TIMEZONE).date().isoformat()
        with patch.object(history_service, "solar_day_final", lambda d: float("inf")), patch.object(history_service, "sun_phase", lambda: "before"), \
                patch.object(history_service, "foxess", side_effect=AssertionError("asked")), patch.object(history_service, "note_saved"):
            out = history_service.history_day_series(MagicMock(), "SN-dawn", today, ["generationPower"])
        self.assertEqual(out["generationPower"]["data"], [])

    def test_a_copy_taken_after_the_inverter_went_quiet_is_the_whole_day(self):
        quiet = (datetime.now(SOLAR_TIMEZONE) - timedelta(hours=1)).replace(tzinfo=None)
        history_service.set_cached("done-test", {"x": 1})
        with patch.object(history_service, "last_report", return_value=quiet), patch.object(history_service, "sun_phase", lambda: "down"):
            self.assertEqual(history_service.done_copy("done-test", "SN"), {"x": 1})
        with patch.object(history_service, "last_report", return_value=quiet), patch.object(history_service, "sun_phase", lambda: "up"):
            self.assertIsNone(history_service.done_copy("done-test", "SN"))


if __name__ == "__main__":
    unittest.main()
