import unittest

from solar_model.healthy import healthy_pr, hour_pr


class HealthyPrTest(unittest.TestCase):
    def test_a_hot_hour_is_worse_than_a_cool_one(self):
        self.assertGreater(hour_pr(15, 800), hour_pr(35, 800))

    def test_warm_sun_gives_a_sensible_ratio(self):
        self.assertTrue(0.78 < hour_pr(29, 800) < 0.90)

    def test_weighted_by_sunlight_and_ignores_dark_hours(self):
        w = {"hours": [{"hour": 12, "gtiWm2": 800, "tempC": 30}, {"hour": 7, "gtiWm2": 50, "tempC": 25}, {"hour": 3, "gtiWm2": 0, "tempC": 20}]}
        pr = healthy_pr(w)
        self.assertTrue(hour_pr(30, 800) - 0.01 < pr < hour_pr(25, 50) + 0.01)

    def test_no_sunlight_gives_none(self):
        self.assertIsNone(healthy_pr({"hours": [{"hour": 12, "gtiWm2": 0, "tempC": 30}]}))
        self.assertIsNone(healthy_pr(None))


if __name__ == "__main__":
    unittest.main()


class OpticalTest(unittest.TestCase):
    def test_flat_roof_loses_more_to_low_sun_than_a_tilted_one(self):
        from datetime import date
        from solar_model.geometry import optical_factor
        lat, lon, day = 11.1, 77.3, date(2026, 12, 1)
        flat_low = optical_factor(250, lat, lon, day, 8, 0, 90)
        flat_noon = optical_factor(900, lat, lon, day, 12, 0, 90)
        self.assertLess(flat_low, flat_noon)
        self.assertGreater(flat_noon, 0.93)
        self.assertLess(flat_low, 0.96)

    def test_healthy_pr_drops_when_the_roof_is_given(self):
        w = {"hours": [{"hour": 8, "date": "2026-12-01", "gtiWm2": 250, "ghiWm2": 250, "tempC": 25},
                       {"hour": 12, "date": "2026-12-01", "gtiWm2": 900, "ghiWm2": 880, "tempC": 30}]}
        self.assertLess(healthy_pr(w, 11.1, 77.3, 0, 90), healthy_pr(w))
