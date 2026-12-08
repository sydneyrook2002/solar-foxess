import unittest

from solar_model.day_gap import half_hours, split_day, usual_shares

HOURLY = {h: 2.0 for h in range(9, 17)}      # 2 kW expected from 08:00 to 16:00, seen 20 minutes later on the roof
SHADE = [{"from": 13, "to": 16}]


def _readings(share, until=17.0):
    return [(m / 60, 2.0 * share(m / 60)) for m in range(8 * 60 + 20, int(until * 60), 5) if m < 16 * 60 + 20]


class DayGapTest(unittest.TestCase):
    def test_a_full_day_leaves_nothing_to_explain(self):
        res = split_day(_readings(lambda h: 1.0), HOURLY, [], 16.0, 16.0)
        self.assertEqual(res, {"stopped": 0.0, "shade": 0.0, "cloud": 0.0, "other": 0.0})

    def test_shade_hours_and_a_stop_are_told_apart_and_add_up(self):
        res = split_day(_readings(lambda h: 0.0 if 10 <= h < 11 else 0.5 if 13 <= h < 16 else 0.9), HOURLY, SHADE, 16.0, 10.0)
        self.assertEqual(res["stopped"], 2.0)
        self.assertEqual(res["shade"], 3.0)
        self.assertAlmostEqual(res["stopped"] + res["shade"] + res["other"], 6.0, places=2)

    def test_unevenly_timed_readings_are_not_a_stop(self):
        readings = [((8 * 60 + 20 + i * 5.2) / 60, 2.0) for i in range(93)]
        self.assertEqual(split_day(readings, HOURLY, [], 16.0, 16.0)["stopped"], 0.0)

    def test_no_readings_at_all_is_all_stopped(self):
        self.assertEqual(split_day([], HOURLY, SHADE, 16.0, 0.0)["stopped"], 16.0)

    def test_a_day_in_progress_does_not_count_the_hours_to_come(self):
        res = split_day(_readings(lambda h: 1.0, until=12.0), HOURLY, SHADE, 7.3, 7.3, until=12.0)
        self.assertEqual((res["stopped"], res["shade"]), (0.0, 0.0))

    def test_cloud_is_measured_against_the_same_hours_on_clear_days(self):
        # On its clear days this plant makes 0.9 of the model; 11:00 to 13:00 it made 0.5, so 0.4 of those 4 kWh is the sky.
        clear = [half_hours(_readings(lambda h: 0.9), HOURLY)]
        res = split_day(_readings(lambda h: 0.5 if 11 <= h < 13 else 0.9), HOURLY, [], 16.0, 12.8, clouds=[(11.0, 13.0)],
                        usual=usual_shares(clear))
        self.assertEqual((res["cloud"], res["other"]), (1.6, 1.6))

    def test_a_plant_low_at_that_hour_even_when_clear_gets_only_the_extra_drop(self):
        clear = [half_hours(_readings(lambda h: 0.3 if 9 <= h < 11 else 1.0), HOURLY)]
        res = split_day(_readings(lambda h: 0.2 if 9 <= h < 11 else 1.0), HOURLY, [], 16.0, 12.8, clouds=[(9.0, 11.0)],
                        usual=usual_shares(clear))
        self.assertEqual(res["cloud"], 0.4)

    def test_without_a_clear_day_no_cloud_figure_is_given(self):
        res = split_day(_readings(lambda h: 0.5 if 11 <= h < 13 else 1.0), HOURLY, [], 16.0, 14.0, clouds=[(11.0, 13.0)], usual={})
        self.assertEqual((res["cloud"], res["other"]), (None, 2.0))

    def test_half_hours_pair_what_was_made_with_what_was_expected(self):
        rows = {at: (made, expected) for at, made, expected in half_hours(_readings(lambda h: 0.5), HOURLY)}
        self.assertEqual(rows[10.0], (1.0, 2.0))
        self.assertNotIn(6.0, rows)


if __name__ == "__main__":
    unittest.main()
