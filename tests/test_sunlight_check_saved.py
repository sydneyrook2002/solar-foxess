import unittest
from unittest.mock import patch

import benchmark_service as b
import cache


class SunlightCheckIsShownFromTheSavedCopy(unittest.TestCase):
    def test_a_restarted_server_answers_from_the_saved_copy(self):
        cache.clear_all_caches()
        saved = {"sites": [{"available": True}], "source": "x"}
        import time
        with patch.object(b, "get_weather_cache", return_value=(saved, time.time() - 3600)), \
             patch.object(b, "sunlight_check_payload", side_effect=AssertionError("worked out again")):
            self.assertEqual(b.sunlight_check_data(30, False), saved)
