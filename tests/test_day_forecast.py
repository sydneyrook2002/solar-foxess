"""The likely finish: from the plant's own days, nudged by today."""

import unittest

from solar_model.day_forecast import forecast_rest


def day(kw, end=18 * 60):
    return [(m, kw) for m in range(7 * 60, end + 1, 5)]


class ForecastTest(unittest.TestCase):
    def test_a_usual_day_finishes_as_usual(self):
        got = forecast_rest(day(2.0, 12 * 60), [day(2.0)] * 6)
        self.assertEqual((got["rest"], got["give"], got["days"]), (12.0, 0.0, 6))

    def test_a_slow_day_lowers_the_rest_half_way(self):
        self.assertEqual(forecast_rest(day(1.0, 12 * 60), [day(2.0)] * 6)["rest"], 9.0)

    def test_says_nothing_without_enough_days_or_at_dawn(self):
        self.assertIsNone(forecast_rest(day(2.0, 12 * 60), [day(2.0)] * 4))
        self.assertIsNone(forecast_rest(day(2.0, 7 * 60 + 30), [day(2.0)] * 6))


if __name__ == "__main__":
    unittest.main()
