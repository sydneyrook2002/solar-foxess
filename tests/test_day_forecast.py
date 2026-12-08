"""A plant's expected line, whether it is on track, and where it is likely to finish."""

import unittest

from solar_model.day_forecast import plant_day


def day(kw, end=18 * 60):
    return [(m, kw) for m in range(7 * 60, end + 1, 5)]


SUN = {h: 500.0 for h in range(8, 19)}


def past(kw=2.0, n=6, sun=SUN):
    return {f"2026-11-{10 + i:02d}": (day(kw), sun) for i in range(n)}


class ForecastTest(unittest.TestCase):
    def test_the_line_is_what_the_plant_makes_of_that_sunlight(self):
        got = plant_day(day(2.0, 12 * 60), past(), SUN)
        noon = dict(got["line"])[12 * 60 + 7]
        self.assertAlmostEqual(noon, 2.0, delta=0.01)
        self.assertEqual(got["basis"], "cloud-free days")
        self.assertAlmostEqual(got["soFarPct"], 100, delta=3)
        brighter = plant_day(day(2.0, 12 * 60), past(), {h: 750.0 for h in SUN})
        self.assertAlmostEqual(brighter["lineKwh"], got["lineKwh"] * 1.5, delta=0.05)

    def test_what_the_plant_found_of_the_sky_is_mixed_into_the_rest(self):
        rest = lambda kw, ahead=SUN: plant_day(day(kw, 12 * 60), past(), ahead)["rest"]
        self.assertAlmostEqual(rest(1.0), rest(2.0) * 0.8, delta=0.1)     # half a clear day so far, counting 0.4 at noon
        self.assertEqual(rest(2.4), rest(2.0))                            # more than a clear day is not carried forward
        cloud_forecast = {h: (500.0 if h <= 12 else 250.0) for h in SUN}
        self.assertGreater(rest(2.0, cloud_forecast) - rest(1.0, cloud_forecast), 1.5)   # a clear morning against a cloudy forecast

    def test_where_the_plant_beat_the_satellite_the_plant_is_believed(self):
        dull_seen = {h: (200.0 if h <= 12 else 500.0) for h in SUN}
        got = plant_day(day(2.0, 12 * 60), past(), dull_seen)             # a clear morning the satellite called dull
        self.assertTrue(got["clearer"])
        self.assertAlmostEqual(got["soFarPct"], 100, delta=8)             # not 250% of a dull expectation
        agreed = plant_day(day(0.8, 12 * 60), past(), dull_seen)          # both saw cloud: on track, nothing raised
        self.assertFalse(agreed["clearer"])
        self.assertAlmostEqual(agreed["soFarPct"], 100, delta=8)

    def test_cloud_free_days_since_the_wash_come_first(self):
        history = {**past(2.0), "2026-11-20": (day(2.4), SUN), "2026-11-21": (day(2.4), SUN)}
        got = plant_day(day(2.4, 12 * 60), history, SUN, washed="2026-11-20")
        self.assertEqual((got["days"], got["basis"]), (2, "cloud-free days since the wash"))
        self.assertAlmostEqual(got["soFarPct"], 100, delta=3)

    def test_a_jagged_day_does_not_draw_the_line(self):
        cloudy = [(m, 2.0 if m % 10 else 0.5) for m, _ in day(0)]
        got = plant_day(day(2.0, 12 * 60), {**past(), "2026-11-30": (cloudy, SUN)}, SUN)
        self.assertEqual(got["days"], 6)

    def test_the_satellites_clear_sky_marks_the_day_for_a_shaded_roof(self):
        sawn = [(m, 2.0 if m % 10 else 0.5) for m, _ in day(0)]
        history = {d: (sawn, SUN) for d in past()}
        self.assertEqual(plant_day(day(2.0, 12 * 60), history, SUN)["basis"], "recent days")
        self.assertEqual(plant_day(day(2.0, 12 * 60), history, SUN, clear_sky={"2026-11-10", "2026-11-11"})["basis"], "cloud-free days")

    def test_the_plants_own_bad_day_is_not_expected_of_it(self):
        got = plant_day(day(2.0, 12 * 60), {**past(), "2026-11-30": (day(1.2), SUN)}, SUN)
        self.assertEqual((got["days"], got["soFarPct"] >= 97), (6, True))

    def test_a_new_plant_has_no_line_until_it_has_days(self):
        got = plant_day(day(2.0, 12 * 60), past(n=1), SUN)
        self.assertEqual((got["line"], got["lineKwh"], got["soFarPct"], got["rest"]), ([], None, None, None))

    def test_without_sunlight_figures_only_the_usual_is_used(self):
        history = {d: (r, {}) for d, (r, _) in past().items()}
        got = plant_day(day(2.0, 12 * 60), history, None)
        self.assertEqual((got["rest"], got["line"], got["lineKwh"]), (12.0, [], None))

    def test_says_no_finish_late_in_the_day(self):
        self.assertIsNone(plant_day(day(2.0, 17 * 60), past(), SUN)["rest"])


if __name__ == "__main__":
    unittest.main()
