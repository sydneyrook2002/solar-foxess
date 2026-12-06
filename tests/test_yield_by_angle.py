import unittest

from solar_model.yield_by_angle import suggest_rotation

LAT, LON = 11.65, 78.15   # Salem


class SuggestRotationTest(unittest.TestCase):
    def test_unknown_angle_gives_nothing(self):
        self.assertIsNone(suggest_rotation(LAT, LON, None, 180))

    def test_best_never_loses_to_the_installed_angle(self):
        r = suggest_rotation(LAT, LON, 15, 213)
        self.assertGreaterEqual(r["best"]["gainPct"], r["bestRotation"]["gainPct"] - 0.05)
        self.assertGreaterEqual(r["bestRotation"]["gainPct"], -0.05)

    def test_near_the_equator_a_low_roof_is_not_worth_rotating(self):
        self.assertFalse(suggest_rotation(LAT, LON, 6, 125)["worthSaying"])

    def test_a_steep_roof_facing_away_loses_a_lot(self):
        r = suggest_rotation(LAT, LON, 30, 0)   # steep, facing north, in the northern hemisphere
        self.assertTrue(r["worthSaying"])
        self.assertGreater(r["bestRotation"]["gainPct"], 4)   # at 11.7 N the sun is north of overhead part of the year, so the loss is modest
        self.assertEqual(r["bestRotation"]["facingDeg"], 180)


if __name__ == "__main__":
    unittest.main()
