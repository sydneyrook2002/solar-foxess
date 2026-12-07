import unittest
from datetime import date

from solar_model.season import season_adjust

SALEM = (11.6728, 78.0526, 6.0, 213.0)


def bins(*minutes):
    return [{"minute": m, "kw": 1.0, "lo": 0.9, "hi": 1.1} for m in minutes]


class SeasonAdjustTests(unittest.TestCase):
    def test_the_same_date_changes_nothing(self):
        out = season_adjust(bins(450, 735), [date(2026, 12, 7)], date(2026, 12, 7), *SALEM)
        self.assertEqual([b["kw"] for b in out], [1.0, 1.0])

    def test_october_days_seen_from_december_lower_the_early_morning_not_midday(self):
        early, midday = season_adjust(bins(450, 735), [date(2026, 10, 30)], date(2026, 12, 7), *SALEM)
        self.assertLess(early["kw"], 0.85)
        self.assertAlmostEqual(midday["kw"], 1.0, delta=0.02)
        self.assertLess(early["lo"], early["hi"])


if __name__ == "__main__":
    unittest.main()
