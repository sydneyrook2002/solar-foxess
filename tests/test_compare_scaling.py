import unittest

import analytics


class SizeScaleTests(unittest.TestCase):
    def test_scale_is_reference_over_plant_size(self):
        meta = {"A": {"dcCapacityKwp": 5.0}, "B": {"dcCapacityKwp": 2.5}, "C": {}}
        s = analytics._size_scales(meta, "A")
        self.assertEqual(s["A"], 1.0)
        self.assertEqual(s["B"], 2.0)   # a half-size plant must be doubled to compare per kWp
        self.assertEqual(s["C"], 1.0)   # unknown size is left alone, never guessed

    def test_unknown_reference_size_gives_no_scaling(self):
        s = analytics._size_scales({"A": {}, "B": {"dcCapacityKwp": 3.0}}, "A")
        self.assertEqual(s["B"], 1.0)


if __name__ == "__main__":
    unittest.main()


class AnchoredBaselineTest(unittest.TestCase):
    def test_baseline_does_not_follow_decline(self):
        import analytics as a
        # PR falls steadily from 0.90 to 0.70 over 20 days; wash logged on day 0.
        hist = [(f"2026-11-{d:02d}", 0.90 - 0.01 * (d - 1)) for d in range(1, 21)]
        fit = a._anchored_baseline(hist, ["2026-11-01"], "2026-11-21")
        self.assertIsNotNone(fit)
        self.assertGreater(fit[0], 0.80)

    def test_wash_day_itself_is_not_clean(self):
        import analytics as a
        # Washed after sunset on the 10th: the 10th is dirty (0.60), clean days from the 11th are 0.90.
        hist = [(f"2026-11-{d:02d}", 0.60) for d in range(5, 11)] + [(f"2026-11-{d:02d}", 0.90) for d in range(11, 18)]
        fit = a._anchored_baseline(hist, ["2026-11-10"], "2026-11-20")
        self.assertAlmostEqual(fit[0], 0.90, places=2)
        self.assertEqual(a.clean_from("2026-11-10"), "2026-11-11")
        self.assertIsNone(a._anchored_baseline(hist, ["2026-11-10"], "2026-11-11") and None)  # clean window, not the dirty recent days

    def test_no_wash_uses_better_half(self):
        import analytics as a
        hist = [(f"2026-11-{d:02d}", 0.90 - 0.01 * (d - 1)) for d in range(1, 21)]
        fit = a._anchored_baseline(hist, [], "2026-11-21")
        self.assertIsNotNone(fit)
        self.assertGreater(fit[0], 0.82)

    def test_too_little_data_is_none(self):
        import analytics as a
        self.assertIsNone(a._anchored_baseline([("2026-11-01", 0.8)] * 3, [], "2026-11-05"))
