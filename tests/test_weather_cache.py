"""Sunlight data must survive a rate-limited provider."""
import time
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

import weather_client as wc

TODAY = datetime.now(wc.SOLAR_TIMEZONE).date()
PAYLOAD = {"available": True, "hourly": [{"hour": 12, "ghiWm2": 600}], "source": "test"}


class WeatherCacheTests(unittest.TestCase):
    def setUp(self):
        wc._wx_cache.clear()
        wc._backoff_until = 0.0

    def call(self):
        return wc.fetch_hourly_solar_weather(None, TODAY - timedelta(days=3), TODAY - timedelta(days=1), latitude=11.7, longitude=78.2)

    def test_finished_days_come_from_shared_cache_without_calling_provider(self):
        with mock.patch("storage.get_weather_cache", return_value=(PAYLOAD, int(time.time()) - 5 * 86400)), \
             mock.patch.object(wc, "_http_get_json", side_effect=AssertionError("provider must not be called")):
            self.assertEqual(self.call(), PAYLOAD)

    def test_rate_limit_serves_stale_copy_and_backs_off(self):
        err = wc.urllib.error.HTTPError("u", 429, "limit", {}, None)
        stale = (PAYLOAD, int(time.time()) - 5 * 86400)
        # today in range, so the stored copy is not immutable and the provider is tried
        def fetch():
            return wc.fetch_hourly_solar_weather(None, TODAY - timedelta(days=1), TODAY, latitude=11.7, longitude=78.2)
        with mock.patch("storage.get_weather_cache", return_value=stale), \
             mock.patch.object(wc, "_http_get_json", side_effect=err) as http:
            first = fetch()
            calls = http.call_count
            second = fetch()
            self.assertTrue(first and first.get("stale"))
            self.assertTrue(second and second.get("stale"))
            self.assertEqual(http.call_count, calls, "no further provider calls during back-off")


if __name__ == "__main__":
    unittest.main()
