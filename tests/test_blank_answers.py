import unittest
from datetime import date
from unittest.mock import patch

import cache
import model_compare_service as m


class BlankAnswersAreNotSaved(unittest.TestCase):
    def test_a_blank_plant_is_shown_but_worked_out_again(self):
        blank = {"plants": [{"days": [{"expected": None}]}]}
        full = {"plants": [{"days": [{"expected": 18.0}]}]}
        answers, saved = [blank, full], []
        cache.clear_all_caches()
        with patch.object(cache, "get_weather_cache", return_value=None), patch.object(cache, "_keep", side_effect=lambda k, v: saved.append(v)):
            ask = lambda: cache.held_answer(("blank-test",), date(2026, 1, 1), lambda: answers.pop(0), "x", complete=m._all_expected)
            self.assertEqual(ask(), blank)
            self.assertEqual(ask(), full)
        self.assertEqual(saved, [full])
