import unittest
from unittest.mock import patch

import overview_service

COUNTERS = {"today": 0, "month": 78.5, "cumulative": 4280.6}


class OfflineCounter(unittest.TestCase):
    def read(self, data, status, phase="up"):
        with patch.object(overview_service, "sun_phase", lambda: phase):
            return overview_service.honest_generation(data, status)

    def test_zero_from_an_offline_inverter_is_not_a_figure(self):
        self.assertNotIn("today", self.read(COUNTERS, 3))
        self.assertEqual(self.read(COUNTERS, 3)["month"], 78.5)

    def test_zero_from_a_working_inverter_stands(self):
        self.assertEqual(self.read(COUNTERS, 1)["today"], 0)

    def test_a_real_total_from_an_inverter_asleep_for_the_night_stands(self):
        self.assertEqual(self.read({"today": 17.4}, 3, "down")["today"], 17.4)

    def test_todays_energy_comes_from_the_lifetime_meter(self):
        points = [{"time": "06:30", "value": 4280.6}, {"time": "12:25", "value": 4288.9}]
        self.assertEqual(overview_service.meter_today(points), {"today": 8.3, "todayUpTo": "12:25"})
        self.assertEqual(overview_service.meter_today(points[:1]), {})


if __name__ == "__main__":
    unittest.main()
