"""A failed roof-angle sunlight request must never be kept in place of the roof's own sunlight."""

import unittest
from datetime import date
from unittest import mock

import weather_client as w


class FlatFallbackTest(unittest.TestCase):
    def test_flat_sunlight_saved_under_a_tilted_roof_is_ignored(self):
        flat = ({"final": True, "meta": {"tiltedPlane": False}, "hours": [{"hour": 12}]}, 0)
        day = date(2026, 12, 1)
        with mock.patch.object(w, "_day_cache_get_many", return_value={"v4d:1,2:True:5.0:34.0:2026-12-01": flat}):
            self.assertIsNone(w._assemble_from_days("1,2:True:5.0:34.0", day, day, date(2026, 12, 8), {}, allow_stale=True))
        with mock.patch.object(w, "_day_cache_get_many", return_value={"v4d:1,2:False:0.0:0.0:2026-12-01": flat}):
            self.assertIsNotNone(w._assemble_from_days("1,2:False:0.0:0.0", day, day, date(2026, 12, 8), {}, allow_stale=False))


if __name__ == "__main__":
    unittest.main()
