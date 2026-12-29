"""A plant's place is looked up once, kept in the database, and a failed lookup is not remembered for a month."""
import contextlib
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import weather_http
import weather_places as wp
from storage import engine

PLANT = {"city": "Salem", "country": "IN"}
ANSWER = {"results": [{"name": "Salem", "admin1": "Tamil Nadu", "country": "India", "latitude": 11.65, "longitude": 78.15}]}


class GeocodeSavedTests(unittest.TestCase):
    def setUp(self):
        self._stack = contextlib.ExitStack()
        root = self._stack.enter_context(tempfile.TemporaryDirectory())
        self._stack.enter_context(mock.patch.dict(os.environ, {}, clear=True))
        self._stack.enter_context(mock.patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"))
        self._stack.enter_context(mock.patch.object(engine, "DATA_DIR", Path(root)))
        self._stack.enter_context(mock.patch.object(engine, "_schema_ready", False))
        self._stack.enter_context(mock.patch.object(engine, "load_project_env"))
        self.addCleanup(self._stack.close)
        wp._geo_cache.clear()

    def test_second_lookup_after_a_restart_does_not_ask_again(self):
        with mock.patch.object(weather_http, "get_json", return_value=ANSWER) as http:
            first = wp.geocode_plant_location(PLANT)
            wp._geo_cache.clear()  # a restart empties memory; the database keeps the place
            second = wp.geocode_plant_location(PLANT)
        self.assertEqual(http.call_count, 1)
        self.assertEqual(first["latitude"], second["latitude"])

    def test_failed_lookup_is_not_saved_and_is_retried_soon(self):
        with mock.patch.object(weather_http, "get_json", side_effect=OSError("down")) as http:
            self.assertIsNone(wp.geocode_plant_location(PLANT))
            self.assertIsNone(wp.geocode_plant_location(PLANT))   # inside the retry wait: no new call
            self.assertEqual(http.call_count, 1)
            wp._geo_cache[next(iter(wp._geo_cache))] = (wp._geo_cache[next(iter(wp._geo_cache))][0] - wp.MISS_TTL_SECONDS - 1, None)
            self.assertIsNone(wp.geocode_plant_location(PLANT))
            self.assertEqual(http.call_count, 2)


if __name__ == "__main__":
    unittest.main()
