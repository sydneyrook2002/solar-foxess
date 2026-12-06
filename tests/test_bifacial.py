"""The bifacial uplift is a measured difference (white roof on a frame), applied only where it was measured."""

import unittest

from solar_model.bifacial import WHITE_FRAME_UPLIFT, mean_gain, measured_uplift, resolve_mounting, with_measured_uplift


class UpliftTest(unittest.TestCase):
    def test_only_a_white_roof_under_a_frame_gets_the_measured_uplift(self):
        self.assertEqual(measured_uplift("frame", "white"), WHITE_FRAME_UPLIFT)
        for mounting, surface in (("frame", "grey"), ("frame", "dark"), ("frame", None), ("flush", "white"), (None, "white"), (None, None)):
            self.assertEqual(measured_uplift(mounting, surface), 0.0, (mounting, surface))

    def test_the_uplift_is_the_measured_8_percent(self):
        self.assertAlmostEqual(WHITE_FRAME_UPLIFT, 0.08)

    def test_a_flat_roof_is_flush_and_an_owner_choice_wins(self):
        self.assertEqual(resolve_mounting(None, "flat"), "flush")
        self.assertEqual(resolve_mounting("frame", "flat"), "frame")
        self.assertIsNone(resolve_mounting(None, "low"))


class WeatherTest(unittest.TestCase):
    def _weather(self):
        return {"tiltedPlane": True, "hours": [{"gtiWm2": 800.0}, {"gtiWm2": None}], "minutely15": [{"gtiWm2": 400.0}]}

    def test_white_frame_roof_lifts_the_tilted_sunlight_and_keeps_the_front_value(self):
        out = with_measured_uplift(self._weather(), "frame", "white")
        self.assertAlmostEqual(out["hours"][0]["gtiWm2"], 864.0)
        self.assertEqual(out["hours"][0]["gtiFrontWm2"], 800.0)
        self.assertEqual(out["hours"][1], {"gtiWm2": None})
        self.assertAlmostEqual(out["minutely15"][0]["gtiWm2"], 432.0)
        self.assertAlmostEqual(mean_gain(out), WHITE_FRAME_UPLIFT, places=3)

    def test_other_roofs_and_unknown_setups_are_left_alone(self):
        w = self._weather()
        self.assertIs(with_measured_uplift(w, "frame", "grey"), w)
        self.assertIs(with_measured_uplift(w, None, "white"), w)
        flat = {"tiltedPlane": False, "hours": [{"gtiWm2": 800.0}]}
        self.assertIs(with_measured_uplift(flat, "frame", "white"), flat)
        self.assertIsNone(with_measured_uplift(None, "frame", "white"))


if __name__ == "__main__":
    unittest.main()
