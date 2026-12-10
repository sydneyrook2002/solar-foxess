import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import cache
import weather_client as wc
from solar_model.timeutil import SOLAR_TIMEZONE
from storage import engine


class MissingSunlight(unittest.TestCase):
    def test_days_without_a_copy_are_listed_until_a_browser_hands_them_over(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {}, clear=True), \
                patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"), patch.object(engine, "DATA_DIR", Path(root)), \
                patch.object(engine, "_schema_ready", False), patch.object(engine, "load_project_env"):
            today = datetime.now(SOLAR_TIMEZONE).date()
            begin = today - timedelta(days=1)
            roof = (11.6, 78.0, 6.0, 213.0)
            self.assertEqual(wc.days_missing(*roof, begin, today), [begin.isoformat(), today.isoformat()])
            hours = [{"isoHour": f"{d.isoformat()} {h:02d}:00", "ghiWm2": 500, "gtiWm2": 600} for d in (begin, today) for h in range(24)]
            before = cache.settings_mark([])
            self.assertEqual(wc.store_contributed_weather(*roof, hours, [], True), 2)
            cache.sunlight_arrived()
            self.assertEqual(wc.days_missing(*roof, begin, today), [])
            self.assertNotEqual(cache.settings_mark([]), before)   # answers worked out without the sunlight are done again
            with patch.object(wc.time, "time", return_value=time.time() + 2 * 3600):
                self.assertEqual(wc.days_missing(*roof, begin, today), [today.isoformat()])

    def test_the_route_lists_a_refused_roof_once(self):
        import urllib.error
        from types import SimpleNamespace
        import routes.weather as rw
        import weather_http
        acc = SimpleNamespace(id="a", site_meta={"latitude": 11.61, "longitude": 78.01, "tiltDeg": 6, "facingDeg": 213}, array_spec=None)
        refuse = urllib.error.HTTPError("u", 429, "limit", {}, None)
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {}, clear=True), \
                patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"), patch.object(engine, "DATA_DIR", Path(root)), \
                patch.object(engine, "_schema_ready", False), patch.object(engine, "load_project_env"), \
                patch.object(wc, "_backoff_until", 0.0), patch.object(weather_http, "get_json", side_effect=refuse), \
                patch.object(rw, "load_accounts", return_value=[acc, acc]):
            wc._wx_cache.clear()
            sites = rw.get_missing_sunlight()["sites"]
        today = datetime.now(SOLAR_TIMEZONE).date()
        self.assertEqual(len(sites), 1)
        self.assertEqual((sites[0]["start"], sites[0]["end"]), ((today - timedelta(days=45)).isoformat(), today.isoformat()))
