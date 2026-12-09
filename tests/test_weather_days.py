"""Sunlight data is kept per day, so overlapping windows reuse it and a refused provider falls back to saved days."""

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import storage
from storage import engine
import weather_client as wc
import weather_http
from analytics import SOLAR_TIMEZONE


def _fake_http(calls):
    def get(url, params, timeout=9.0):
        calls.append(url)
        d0 = datetime.strptime(params["start_date"], "%Y-%m-%d")
        d1 = datetime.strptime(params["end_date"], "%Y-%m-%d")
        days = [(d0 + timedelta(days=i)).strftime("%Y-%m-%d") for i in range((d1 - d0).days + 1)]
        times = [f"{d}T{h:02d}:00" for d in days for h in range(24)]
        out = {"hourly": {"time": times, "shortwave_radiation": [500.0] * len(times), "global_tilted_irradiance": [600.0] * len(times)}, "latitude": 11.6, "longitude": 78.0}
        if "minutely_15" in params:
            m = [f"{d}T{h:02d}:{q:02d}" for d in days for h in range(24) for q in (0, 15, 30, 45)]
            out["minutely_15"] = {"time": m, "shortwave_radiation": [500.0] * len(m), "global_tilted_irradiance": [600.0] * len(m)}
        return out
    return get


class WeatherDaysTest(unittest.TestCase):
    def test_days_are_reused_and_saved_days_back_up_a_refused_provider(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {}, clear=True), \
                patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"), patch.object(engine, "DATA_DIR", Path(root)), \
                patch.object(engine, "_schema_ready", False), patch.object(engine, "load_project_env"):
            calls: list[str] = []
            today = datetime.now(SOLAR_TIMEZONE).date()
            kw = dict(latitude=11.6, longitude=78.0, tilt_deg=15, compass_facing_deg=213)
            wc._wx_cache.clear()
            with patch.object(wc, "_backoff_until", 0.0), patch.object(weather_http, "get_json", _fake_http(calls)):
                first = wc.fetch_hourly_solar_weather(None, today - timedelta(days=3), today, **kw)
                n = len(calls)
                self.assertTrue(first and len(first["hours"]) == 4 * 24)
                wc._wx_cache.clear()  # as after a restart: only the database remains
                one = wc.fetch_hourly_solar_weather(None, today - timedelta(days=2), today - timedelta(days=1), **kw)
                self.assertEqual(len(calls), n)  # an overlapping window needed no new request
                self.assertEqual(len(one["hours"]), 2 * 24)
                self.assertTrue({h["date"] for h in one["hours"]} == {(today - timedelta(days=2)).isoformat(), (today - timedelta(days=1)).isoformat()})
            # A copy kept earlier today is shown at once (the renewal runs behind it and may fail without harm).
            wc._wx_cache.clear()
            refuse = __import__("urllib.error").error.HTTPError("u", 429, "limit", {}, None)
            with patch.object(weather_http, "get_json", side_effect=refuse),                     patch("weather_client.time.time", return_value=__import__("time").time() + 2 * 3600), patch.object(wc, "_backoff_until", 0.0):
                shown = wc.fetch_hourly_solar_weather(None, today - timedelta(days=1), today, **kw)
            self.assertTrue(shown and not shown.get("stale"))
            self.assertEqual(len(shown["hours"]), 2 * 24)
            # The provider refuses and the copy is a whole working day old: it still comes back, marked stale.
            wc._wx_cache.clear()
            with patch.object(weather_http, "get_json", side_effect=refuse),                     patch("weather_client.time.time", return_value=__import__("time").time() + 10 * 3600), patch.object(wc, "_backoff_until", 0.0):
                stale = wc.fetch_hourly_solar_weather(None, today - timedelta(days=1), today, **kw)
            self.assertTrue(stale and stale.get("stale"))
            self.assertEqual(len(stale["hours"]), 2 * 24)
            self.assertGreater(stale["asOf"], 0)

if __name__ == "__main__":
    unittest.main()
