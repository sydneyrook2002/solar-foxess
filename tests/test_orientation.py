"""Roof-angle fit: recovers a known angle from synthetic output, and tells a wrong angle from a shadow."""

import random
import unittest
from datetime import date, timedelta

from solar_model import geometry as geo
from solar_model.orientation import fit_orientation

LAT, LON = 11.6727, 78.0525


def _days(n=7):
    return [date(2026, 11, 28) + timedelta(days=i) for i in range(n)]


def _ghi(d, h):
    cos_z, _ = geo.sun_position(LAT, LON, d, h - 0.5)
    return 0.92 * geo.clear_sky_ghi(cos_z)


def _observations(true_tilt, true_facing, morning_factor=1.0, noise=0.03, seed=3):
    rnd = random.Random(seed)
    out = []
    for d in _days():
        for h in range(7, 18):
            g = _ghi(d, h)
            if g < 20:
                continue
            kw = 0.0035 * geo.tilted_irradiance(g, LAT, LON, d, h, true_tilt, true_facing) * (1 + rnd.uniform(-noise, noise))
            if h <= 10:
                kw *= morning_factor
            out.append({"date": d, "hour": h, "ghi": g, "kw": kw})
    return out


class GeometryTest(unittest.TestCase):
    def test_noon_sun_in_salem_in_december(self):
        cos_z, az = geo.sun_position(LAT, LON, date(2026, 12, 6), 12.3)
        self.assertAlmostEqual(cos_z, 0.827, delta=0.01)
        self.assertAlmostEqual(az, 180, delta=8)

    def test_a_clear_hour_reads_as_no_cloud_and_a_dim_one_as_cloud(self):
        d = date(2026, 12, 6)
        clear = geo.clear_sky_ghi(geo.sun_position(LAT, LON, d, 10.5)[0])
        self.assertEqual(geo.sky_cover_pct(clear * 0.98, LAT, LON, d, 11), 0)
        self.assertEqual(geo.sky_cover_pct(clear * 0.40, LAT, LON, d, 11), 60)
        self.assertIsNone(geo.sky_cover_pct(50, LAT, LON, d, 18))   # dusk: no figure, not "100%"
        self.assertIsNone(geo.sky_cover_pct(None, LAT, LON, d, 11))

    def test_a_west_tilted_roof_gets_more_in_the_afternoon_than_an_east_one(self):
        d = date(2026, 12, 6)
        west = [geo.tilted_irradiance(_ghi(d, h), LAT, LON, d, h, 30, 270) for h in (10, 15)]
        east = [geo.tilted_irradiance(_ghi(d, h), LAT, LON, d, h, 30, 90) for h in (10, 15)]
        self.assertGreater(west[1] / west[0], 1.5)
        self.assertLess(east[1] / east[0], 0.7)


class OrientationFitTest(unittest.TestCase):
    def test_wrong_entered_angle_is_found_and_the_true_one_recovered(self):
        obs = _observations(30, 260)
        res = fit_orientation(obs, LAT, LON, entered_tilt=6, entered_facing=125)
        self.assertEqual(res["verdict"], "mismatch")
        self.assertTrue(res["angleFits"])
        self.assertLessEqual(abs(res["best"]["facingDeg"] - 260), 30)
        self.assertGreaterEqual(res["best"]["tiltDeg"], 15)
        self.assertGreater(res["entered"]["rms"], res["best"]["rms"] + 0.05)

    def test_a_correct_entered_angle_is_ok(self):
        res = fit_orientation(_observations(15, 213), LAT, LON, entered_tilt=15, entered_facing=213)
        self.assertEqual(res["verdict"], "ok")

    def test_a_morning_shadow_is_a_mismatch_with_the_low_hours_shown(self):
        res = fit_orientation(_observations(15, 213, morning_factor=0.55), LAT, LON, entered_tilt=15, entered_facing=213)
        self.assertEqual(res["verdict"], "mismatch")
        self.assertLess(res["entered"]["windows"]["morning"]["pct"], 80)
        self.assertGreaterEqual(res["entered"]["windows"]["afternoon"]["pct"], 95)

    def test_too_little_data_is_unknown(self):
        res = fit_orientation(_observations(15, 213)[:10], LAT, LON, entered_tilt=15, entered_facing=213)
        self.assertEqual(res["verdict"], "unknown")


if __name__ == "__main__":
    unittest.main()


class HourProfileTest(unittest.TestCase):
    def test_a_morning_shadow_is_found_on_most_days_and_nothing_else_is_flagged(self):
        from solar_model.profile import hour_profile
        obs = _observations(15, 213, morning_factor=0.6)
        res = hour_profile(obs, LAT, LON, 15, 213)
        self.assertEqual(len(res["lowWindows"]), 1)
        w = res["lowWindows"][0]
        self.assertLessEqual(w["to"], 10)
        self.assertGreaterEqual(w["days"], 5)
        self.assertLess(w["medianPct"], 85)

    def test_a_healthy_plant_has_no_low_window(self):
        from solar_model.profile import hour_profile
        res = hour_profile(_observations(15, 213), LAT, LON, 15, 213)
        self.assertEqual(res["lowWindows"], [])

    def test_a_cloudy_hour_on_one_day_is_not_a_pattern(self):
        from solar_model.profile import hour_profile
        obs = _observations(15, 213)
        for o in obs:
            if o["date"] == obs[0]["date"] and o["hour"] in (9, 10):
                o["kw"] *= 0.4
        self.assertEqual(hour_profile(obs, LAT, LON, 15, 213)["lowWindows"], [])

    def test_no_data_gives_an_empty_profile(self):
        from solar_model.profile import hour_profile
        self.assertEqual(hour_profile([], LAT, LON, 15, 213)["days"], 0)
