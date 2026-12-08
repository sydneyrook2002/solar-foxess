"""Stops: every fall to nothing in daylight, and what was recorded about it."""

import unittest

from solar_model.stops import explain, find_stops

H = 60


def day(zero=(), missing=(), start=6 * H + 30, end=18 * H):
    return [(m, 0.0 if m in zero else 2.0) for m in range(start, end, 5) if m not in missing]


class FindStopsTest(unittest.TestCase):
    def test_a_short_cut_is_found_with_when_output_returned(self):
        stops = find_stops(day(zero={7 * H + 35, 7 * H + 40}))
        self.assertEqual(stops, [{"kind": "zero", "from": 455, "to": 465, "open": False}])

    def test_dawn_and_dusk_zeros_are_not_stops(self):
        readings = [(6 * H, 0.0), (6 * H + 30, 0.0), *day(start=7 * H, end=17 * H + 15), (17 * H + 30, 0.0)]
        self.assertEqual(find_stops(readings), [])

    def test_a_hole_in_the_readings_is_a_silent_stop(self):
        missing = set(range(11 * H, 12 * H, 5))
        self.assertEqual(find_stops(day(missing=missing))[0]["kind"], "silent")

    def test_today_readings_that_stopped_are_reported_as_still_silent(self):
        stops = find_stops(day(end=11 * H + 25), now=12 * H + 10)
        self.assertEqual((stops[0]["from"], stops[0]["open"]), (11 * H + 20, True))


class ExplainTest(unittest.TestCase):
    stop = {"kind": "zero", "from": 455, "to": 465, "open": False}

    def test_a_logged_cut_wins(self):
        got = explain(self.stop, [(454, "No utility")], [(455, 0.0)])
        self.assertEqual((got["cause"], got["at"], got["gridV"]), ("cut", 454, 0))

    def test_grid_voltage_is_evidence_when_nothing_was_logged(self):
        self.assertEqual(explain(self.stop, [], [(455, 0.2)])["cause"], "noGrid")

    def test_voltages_show_an_inverter_that_stopped_by_itself(self):
        got = explain(self.stop, [], [(455, 238.0), (465, 240.0)], [(455, 287.0), (465, 250.0)])
        self.assertEqual((got["cause"], got["gridV"], got["panelV"]), ("none", 238, 287))  # the 465 reading is output back again

    def test_nothing_recorded_is_said_plainly(self):
        self.assertEqual(explain(self.stop, [(600, "No utility")], [(455, 231.0)])["cause"], "none")
        self.assertEqual(explain(self.stop, None)["cause"], "unread")


if __name__ == "__main__":
    unittest.main()
