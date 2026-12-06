"""Sunlight data must survive a rate-limited provider."""
import contextlib
import os
import tempfile
import time
import unittest
from pathlib import Path
from datetime import date, datetime, timedelta
from unittest import mock

import weather_client as wc
import weather_http
from storage import engine

TODAY = datetime.now(wc.SOLAR_TIMEZONE).date()
PAYLOAD = {"available": True, "hourly": [{"hour": 12, "ghiWm2": 600}], "source": "test"}


class WeatherCacheTests(unittest.TestCase):
    def setUp(self):
        # Isolated: fetching saves sunlight days to the database, so without this the test would write to the real one (.env is loaded on first use).
        self._stack = contextlib.ExitStack()
        root = self._stack.enter_context(tempfile.TemporaryDirectory())
        self._stack.enter_context(mock.patch.dict(os.environ, {}, clear=True))
        self._stack.enter_context(mock.patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"))
        self._stack.enter_context(mock.patch.object(engine, "DATA_DIR", Path(root)))
        self._stack.enter_context(mock.patch.object(engine, "_schema_ready", False))
        self._stack.enter_context(mock.patch.object(engine, "load_project_env"))
        self.addCleanup(self._stack.close)
        wc._wx_cache.clear()
        wc._backoff_until = 0.0

    def call(self):
        return wc.fetch_hourly_solar_weather(None, TODAY - timedelta(days=3), TODAY - timedelta(days=1), latitude=11.7, longitude=78.2)

    def test_finished_days_come_from_shared_cache_without_calling_provider(self):
        with mock.patch("storage.get_weather_cache", return_value=(PAYLOAD, int(time.time()) - 5 * 86400)), \
             mock.patch.object(weather_http, "get_json", side_effect=AssertionError("provider must not be called")):
            self.assertEqual(self.call(), PAYLOAD)

    def test_rate_limit_serves_stale_copy_and_backs_off(self):
        err = wc.urllib.error.HTTPError("u", 429, "limit", {}, None)
        stale = (PAYLOAD, int(time.time()) - 5 * 86400)
        # today in range, so the stored copy is not immutable and the provider is tried
        def fetch():
            return wc.fetch_hourly_solar_weather(None, TODAY - timedelta(days=1), TODAY, latitude=11.7, longitude=78.2)
        with mock.patch("storage.get_weather_cache", return_value=stale), \
             mock.patch.object(weather_http, "get_json", side_effect=err) as http:
            first = fetch()
            calls = http.call_count
            second = fetch()
            self.assertTrue(first and first.get("stale"))
            self.assertTrue(second and second.get("stale"))
            self.assertEqual(http.call_count, calls, "no further provider calls during back-off")


if __name__ == "__main__":
    unittest.main()
