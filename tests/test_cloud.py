"""Low stretches: marked until output is back, cloud only from the plant's own evidence, shade never counted as cloud."""

import unittest

from solar_model.cloud import in_shade, judge, less_light, low_stretches, usual_kw

NOON = 12 * 60


def day(values, start=NOON):
    return [(start + 5 * i, kw) for i, kw in enumerate(values)]


class CloudTest(unittest.TestCase):
    def test_the_whole_low_stretch_is_marked_until_output_is_back(self):
        got = low_stretches(day([2.9, 1.5, 1.4, 2.0, 1.5, 2.8]), lambda m: 3.0, 3.66)
        self.assertEqual([(s["from"], s["to"], s["open"]) for s in got], [(NOON + 5, NOON + 25, False)])

    def test_a_brief_return_does_not_split_a_cloudy_stretch(self):
        got = low_stretches(day([1.5, 1.4, 2.9, 1.5, 1.4, 2.9]), lambda m: 3.0, 3.66)
        self.assertEqual([(s["from"], s["to"]) for s in got], [(NOON, NOON + 25)])

    def test_still_low_is_left_open(self):
        got = low_stretches(day([2.9, 1.5, 1.4]), lambda m: 3.0, 3.66)
        self.assertTrue(got[0]["open"])

    def test_a_daily_shadow_is_inside_the_usual_level_so_it_is_not_a_stretch(self):
        shaded = [day([0.6, 0.6, 0.6])] * 6
        self.assertEqual(low_stretches(day([0.6, 0.55, 0.6]), lambda m: usual_kw(shaded, m), 3.66), [])

    def test_a_small_wobble_is_ignored(self):
        self.assertEqual(low_stretches(day([2.9, 2.1, 2.9]), lambda m: 3.0, 3.66), [])

    def test_voltage_must_stay_normal_to_call_it_less_light(self):
        readings = day([3.0, 3.0, 3.0, 1.5])
        stretch = {"from": NOON + 15, "to": NOON + 15}
        self.assertTrue(less_light(stretch, day([210, 210, 210, 218]), readings))
        self.assertFalse(less_light(stretch, day([210, 210, 210, 290]), readings))
        self.assertIsNone(less_light(stretch, [], readings))

    def test_verdicts(self):
        short = {"from": NOON, "to": NOON + 20, "jumps": False}
        steady = {"from": NOON, "to": NOON + 200, "jumps": False}
        self.assertEqual(judge(True, short, False), "cloud")
        self.assertEqual(judge(True, steady, False), "long")
        self.assertEqual(judge(True, {**steady, "jumps": True}, False), "cloud")
        self.assertEqual(judge(True, short, True), "light")
        self.assertEqual(judge(False, short, False), "other")

    def test_shade_hours(self):
        windows = [{"from": 13.0, "to": 16.0}]
        self.assertTrue(in_shade({"from": 14 * 60, "to": 14 * 60 + 30}, windows))
        self.assertFalse(in_shade({"from": NOON, "to": NOON + 30}, windows))

    def test_usual_needs_enough_days(self):
        days = [[(NOON, kw)] for kw in (1.0, 2.0, 2.8, 2.9, 3.0)]
        self.assertEqual(usual_kw(days, NOON), 2.9)
        self.assertIsNone(usual_kw(days[:4], NOON))


if __name__ == "__main__":
    unittest.main()
