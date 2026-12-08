"""Today's sunlight ahead is the average of several forecasts."""

import unittest
from unittest import mock

import weather_client as W


def rows():
    return [{"isoHour": f"2026-12-0{d} 12:00", "date": f"2026-12-0{d}", "ghiWm2": 800.0, "gtiWm2": 900.0} for d in (7, 8)]


class AverageTest(unittest.TestCase):
    PARAMS = {"latitude": 11.6, "longitude": 78.0, "hourly": "shortwave_radiation,global_tilted_irradiance", "minutely_15": "x"}

    def test_the_day_asked_for_gets_the_average(self):
        got = {"time": ["2026-12-08T12:00"]}
        for i, m in enumerate(W.FORECAST_MODELS):
            got[f"shortwave_radiation_{m}"] = [400.0 + i * 100]
            got[f"global_tilted_irradiance_{m}"] = [500.0 + i * 100 if i else None]
        hours = rows()
        with mock.patch.object(W.weather_http, "get_json", return_value={"hourly": got}):
            self.assertTrue(W._average_forecasts(hours, self.PARAMS, "2026-12-08"))
        self.assertEqual((hours[0]["gtiWm2"], hours[1]["ghiWm2"], hours[1]["gtiWm2"]), (900.0, 550.0, 700.0))

    def test_a_refusal_leaves_the_one_forecast(self):
        hours = rows()
        with mock.patch.object(W.weather_http, "get_json", side_effect=RuntimeError("no")):
            self.assertFalse(W._average_forecasts(hours, self.PARAMS, "2026-12-08"))
        self.assertEqual(hours, rows())


if __name__ == "__main__":
    unittest.main()
