import unittest

import analytics as a


class ClearBenchmarkTest(unittest.TestCase):
    def test_cutoff_scales_with_plant_size(self):
        # A 3.66 kWp plant on a summer-length day: about 18 kWh is a clear day (20.5% CUF).
        self.assertAlmostEqual(a.clear_day_cutoff_kwh(3.66, {}, "2026-12-05"), 18.0, delta=0.1)
        # A 3.3 kWp plant needs proportionally less.
        self.assertAlmostEqual(a.clear_day_cutoff_kwh(3.3, {}, "2026-12-05"), 16.2, delta=0.1)

    def test_winter_cutoff_follows_the_plants_own_best_days(self):
        daily = {f"2026-11-{d:02d}": 17.5 for d in range(1, 20)}
        self.assertAlmostEqual(a.clear_day_cutoff_kwh(3.66, daily, "2026-12-05"), 0.88 * 17.5, delta=0.01)  # below 18: shorter days
        weak = {f"2026-11-{d:02d}": 15.0 for d in range(1, 20)}
        self.assertAlmostEqual(a.clear_day_cutoff_kwh(3.66, weak, "2026-12-05"), 0.17 * 3.66 * 24, delta=0.01)  # never below the floor

    def test_pick_clear_days_takes_recent_clear_days_before_the_viewed_day(self):
        daily = {"2026-11-01": 19.0, "2026-11-02": 9.0, "2026-11-03": 18.5, "2026-11-04": 20.0, "2026-12-05": 19.0}
        self.assertEqual(a.pick_clear_days(daily, 18.0, "2026-12-05"), ["2026-11-04", "2026-11-03", "2026-11-01"])
        self.assertEqual(a.pick_clear_days(daily, 18.0, "2026-12-05", limit=2), ["2026-11-04", "2026-11-03"])

    def test_benchmark_is_the_median_across_days_and_needs_enough_days(self):
        days = [[(m, 1.0 + i) for m in range(600, 615)] for i in range(3)]  # three days, 10:00-10:15 at 1, 2, 3 kW
        rows = a.build_clear_benchmark(days)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kw"], 2.0)
        self.assertEqual(rows[0]["minute"], 607)
        self.assertEqual(a.build_clear_benchmark(days[:2]), [])


if __name__ == "__main__":
    unittest.main()
