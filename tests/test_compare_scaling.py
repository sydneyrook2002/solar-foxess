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
