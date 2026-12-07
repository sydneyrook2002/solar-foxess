import random
import unittest
from datetime import date

from solar_model.geometry import tilted_irradiance
from solar_model.orientation import FIT_HOURS, direction_estimate

LAT, LON = 11.67, 78.05


def clear_days(tilt, facing):
    """A healthy plant whose panels really face `facing`, on a few winter days, with the hour-to-hour scatter real plants show (about 15%)."""
    scatter = random.Random(7)
    out = []
    for day in (date(2026, 12, d) for d in range(1, 7)):
        for hour in FIT_HOURS:
            ghi = 850.0 - 45.0 * abs(hour - 12.5)
            out.append({"date": day, "hour": hour, "ghi": ghi, "kw": 0.003 * tilted_irradiance(ghi, LAT, LON, day, hour, tilt, facing) * (1 + scatter.gauss(0, 0.15))})
    return out


class DirectionEstimateTests(unittest.TestCase):
    def test_steep_roof_direction_is_recovered(self):
        for facing in (90, 270):
            got = direction_estimate(clear_days(30, facing), LAT, LON, 30)
            self.assertTrue(got["canTell"], got)
            self.assertLessEqual(abs(got["facingDeg"] - facing), 20)

    def test_nearly_flat_roof_cannot_tell(self):
        got = direction_estimate(clear_days(5, 210), LAT, LON, 5)
        self.assertEqual(got, {"canTell": False, "why": "flat"})

    def test_output_no_direction_explains_cannot_tell(self):
        obs = clear_days(30, 180)
        for o in obs:
            if o["hour"] % 2:
                o["kw"] *= 0.3
        self.assertEqual(direction_estimate(obs, LAT, LON, 30)["why"], "noFit")


if __name__ == "__main__":
    unittest.main()
