import unittest

from solar_model.profile import hour_kw_table


class HourKwTableTests(unittest.TestCase):
    def test_medians_share_of_model_and_day_dots(self):
        rows = [
            {"date": "2026-12-01", "hour": 9, "real": 0.5, "model": 1.0},
            {"date": "2026-12-02", "hour": 9, "real": 0.6, "model": 1.0},
            {"date": "2026-12-03", "hour": 9, "real": 0.4, "model": 1.0},
            {"date": "2026-12-01", "hour": 15, "real": 2.0, "model": 1.0},
        ]
        t = hour_kw_table(rows)
        self.assertEqual(t[9]["realKw"], 0.5)
        self.assertEqual(t[9]["modelKw"], 1.0)
        self.assertEqual(t[9]["pctOfModel"], 50)
        self.assertEqual(t[9]["dayKw"], [0.5, 0.6, 0.4])
        self.assertEqual(t[15]["pctOfModel"], 200)

    def test_hours_without_a_model_value_are_left_out(self):
        self.assertEqual(hour_kw_table([{"date": "2026-12-01", "hour": 7, "real": 0.2, "model": 0.0}]), {})

    def test_alternate_angle_median_is_reported_only_when_given(self):
        rows = [{"date": "2026-12-01", "hour": 9, "real": 0.5, "model": 1.0, "alt": 0.4},
                {"date": "2026-12-02", "hour": 9, "real": 0.5, "model": 1.0, "alt": 0.6}]
        self.assertEqual(hour_kw_table(rows)[9]["altKw"], 0.5)
        self.assertNotIn("altKw", hour_kw_table([{"date": "2026-12-01", "hour": 9, "real": 0.5, "model": 1.0}])[9])


if __name__ == "__main__":
    unittest.main()
