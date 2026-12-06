"""Bifacial rear gain: raised frames gain, panels flush on the roof barely do, brighter roofs gain more, unknown mounting adds nothing."""

import unittest

from solar_model.bifacial import albedo_of, mean_gain, rear_gain, resolve_mounting, with_rear_gain


def _hour(ghi=800.0, gti=840.0):
    return {"date": "2026-12-05", "hour": 12, "ghiWm2": ghi, "gtiWm2": gti, "tilted": True}


class RearGainTest(unittest.TestCase):
    def test_a_raised_frame_over_a_grey_roof_gains_what_the_clear_days_say(self):
        # An assumed typical value (about 5%), not confirmed by this fleet's data.
        g = rear_gain(800, 840, 15, "frame", albedo_of("grey")[0])
        self.assertTrue(0.03 <= g <= 0.08, g)

    def test_panels_flush_on_the_roof_gain_almost_nothing(self):
        g = rear_gain(800, 840, 6, "flush", albedo_of("grey")[0])
        self.assertLess(g, 0.015)

    def test_brighter_roofs_gain_more(self):
        gains = [rear_gain(800, 840, 15, "frame", albedo_of(s)[0]) for s in ("dark", "grey", "white")]
        self.assertEqual(gains, sorted(gains))
        self.assertLess(gains[0], gains[2] / 3)
        self.assertLess(rear_gain(800, 840, 15, 'flush', 0.28) * 2, rear_gain(800, 840, 15, 'frame', 0.28))

    def test_unknown_mounting_adds_nothing_and_a_flat_roof_is_flush(self):
        self.assertEqual(rear_gain(800, 840, 15, None, 0.3), 0.0)
        self.assertEqual(resolve_mounting(None, "flat"), "flush")
        self.assertEqual(resolve_mounting("frame", "flat"), "frame")
        self.assertIsNone(resolve_mounting(None, "low"))

    def test_a_dim_hour_or_missing_data_gives_no_gain(self):
        self.assertEqual(rear_gain(5, 10, 15, "frame", 0.3), 0.0)
        self.assertEqual(rear_gain(None, 840, 15, "frame", 0.3), 0.0)

    def test_the_gain_is_capped(self):
        self.assertLessEqual(rear_gain(800, 100, 15, "frame", 0.9), 0.20)

    def test_unset_roof_surface_is_marked_as_an_assumption(self):
        self.assertEqual(albedo_of(None)[1], True)
        self.assertEqual(albedo_of("white")[1], False)


class WeatherCopyTest(unittest.TestCase):
    def test_the_copy_lifts_tilted_sunlight_keeps_the_front_figure_and_leaves_the_original_alone(self):
        original = {"tiltedPlane": True, "hours": [_hour()], "minutely15": []}
        out = with_rear_gain(original, 15, "frame", 0.28)
        self.assertGreater(out["hours"][0]["gtiWm2"], 840)
        self.assertEqual(out["hours"][0]["gtiFrontWm2"], 840)
        self.assertEqual(original["hours"][0]["gtiWm2"], 840)
        self.assertAlmostEqual(mean_gain(out), out["hours"][0]["rearGain"], places=3)

    def test_unknown_mounting_returns_the_weather_untouched(self):
        original = {"tiltedPlane": True, "hours": [_hour()], "minutely15": []}
        self.assertIs(with_rear_gain(original, 15, None, 0.28), original)

    def test_weather_without_a_tilted_plane_is_untouched(self):
        original = {"tiltedPlane": False, "hours": [_hour()], "minutely15": []}
        self.assertIs(with_rear_gain(original, 15, "frame", 0.28), original)


if __name__ == "__main__":
    unittest.main()
