"""Correctness checks for the energy, irradiance and cleaning calculations."""

import unittest
from datetime import datetime

import analytics as a

DAYS = [f"2026-11-{d:02d}" for d in range(1, 21)]
NOW = datetime(2026, 11, 20, 20, 0)


def day_hours(day, gti=500.0, drop=(), only=None):
    rows = []
    for h in range(5, 20):
        if only is not None and h not in only:
            continue
        level = gti if 8 <= h < 16 else 0.0
        rows.append({
            "date": day, "hour": h, "isoHour": f"{day} {h:02d}:00",
            "ghiWm2": level, "gtiWm2": None if h in drop else level,
            "tilted": h not in drop, "cloudPct": 20.0,
        })
    return rows


def weather(day_rows):
    return {"tiltedPlane": True, "hours": [row for rows in day_rows for row in rows], "minutely15": []}


class PerformanceRatioFit(unittest.TestCase):
    def test_fit_ignores_outliers_and_needs_five_days(self):
        self.assertIsNone(a._fit_reference_pr([0.8] * 4))
        fit = a._fit_reference_pr([0.80, 0.81, 0.79, 0.80, 0.82, 0.30, 1.4])
        self.assertEqual(fit[1], 5)
        self.assertAlmostEqual(fit[0], 0.80, places=2)

    def test_fit_uses_only_complete_tilted_days(self):
        rows = [day_hours(d) for d in DAYS[:10]]
        # 4 kWh/m2 per day (500 W/m2 x 8 h), 3 kWp, 9.6 kWh => PR 0.8
        generation = {d: 9.6 for d in DAYS[:10]}
        fit, info = a.assess_plant_pr(weather(rows), generation, 3.0)
        self.assertEqual(info["status"], "fitted")
        self.assertAlmostEqual(fit[0], 0.8, places=3)
        rows[0] = day_hours(DAYS[0], only=range(5, 12))  # truncated day is not usable
        _, info = a.assess_plant_pr(weather(rows), generation, 3.0)
        self.assertEqual(info["completeIrradianceDays"], 9)


class Interpolation(unittest.TestCase):
    def test_interpolates_between_midpoints_and_rejects_outside(self):
        pts = [(0, 0.0), (3_600_000, 600.0)]
        self.assertEqual(a._interp_irrad_at(pts, 1_800_000), 300.0)
        self.assertIsNone(a._interp_irrad_at(pts, -1))
        self.assertIsNone(a._interp_irrad_at(pts, 3_600_001))
        self.assertIsNone(a._interp_irrad_at([(0, 1.0)], 0))

    def test_hourly_values_are_centred_before_the_label_then_moved_by_the_measured_lag(self):
        wx = {"hours": [{"isoHour": "2026-11-10 10:00", "ghiWm2": 400.0, "gtiWm2": 400.0}]}
        (ts, value), = a._build_wx_interp_points(wx, True)
        label = int(datetime(2026, 11, 10, 10, 0, tzinfo=a.SOLAR_TIMEZONE).timestamp() * 1000)
        self.assertEqual(ts, label - 1_800_000 + a.MODEL_LAG_MS)
        self.assertEqual(value, 400.0)


class EnergyIntegration(unittest.TestCase):
    def test_kw_samples_integrate_to_kwh(self):
        # constant 2 kW for one hour in 5-minute samples = 2 kWh
        series = [{"variable": "generationPower", "data": [
            {"time": f"2026-11-10 10:{m:02d}:00 IST+0530", "value": 2.0} for m in range(0, 60, 5)
        ] + [{"time": "2026-11-10 11:00:00 IST+0530", "value": 2.0}]}]
        hours = [{"isoHour": f"2026-11-10 {h:02d}:00", "date": "2026-11-10", "hour": h,
                  "ghiWm2": 600.0, "gtiWm2": 600.0, "cloudPct": 10.0} for h in range(6, 19)]
        out = a.summarize_single_plant_weather(series, {"tiltedPlane": True, "hours": hours}, 3.0)
        self.assertEqual(out["actualAcKwh"], 2.0)

    def test_timezone_offsets_are_normalised_to_ist(self):
        dt = a.parse_foxess_time("2026-11-10 04:30:00 UTC+0000")
        self.assertEqual((dt.hour, dt.minute), (10, 0))


class CleaningAnalytics(unittest.TestCase):
    def test_ratio_compares_like_with_like(self):
        daily = {"Ref": {d: 20.0 for d in DAYS}, "NoCap": {d: 12.0 for d in DAYS}}
        res = a.compute_cleaning_analytics(daily, {"Ref": 5.0, "NoCap": None}, [], today_date="2026-11-20", now_ist=NOW)
        # reference has a capacity but this plant does not: no meaningful ratio
        self.assertIsNone(res["series"][-2]["plants"]["NoCap"]["ratioVsRefPct"])
        res = a.compute_cleaning_analytics(daily, {"Ref": 5.0, "NoCap": 3.0}, [], today_date="2026-11-20", now_ist=NOW)
        self.assertEqual(res["series"][-2]["plants"]["NoCap"]["ratioVsRefPct"], 100.0)
        res = a.compute_cleaning_analytics(daily, {"Ref": None, "NoCap": None}, [], today_date="2026-11-20", now_ist=NOW)
        self.assertEqual(res["series"][-2]["plants"]["NoCap"]["ratioVsRefPct"], 60.0)

    def test_incomplete_irradiance_day_gives_no_expected_energy_or_pr(self):
        rows = [day_hours(d) for d in DAYS]
        rows[18] = day_hours(DAYS[18], only=range(5, 11))  # 2026-11-19 has 6 of 15 hours
        res = a.compute_cleaning_analytics(
            {"P": {d: 15.0 for d in DAYS}}, {"P": 5.0}, [], today_date="2026-11-20",
            plant_weather_map={"P": weather(rows)}, now_ist=NOW,
        )
        day = next(r for r in res["series"] if r["date"] == "2026-11-19")["plants"]["P"]
        self.assertIsNone(day["expectedKwh"])
        self.assertIsNone(day["weatherPrPct"])
        complete = next(r for r in res["series"] if r["date"] == "2026-11-18")["plants"]["P"]
        self.assertEqual(complete["irradianceBasis"], "tilted")
        self.assertIsNotNone(complete["expectedKwh"])

    def test_missing_tilted_hours_are_flagged_as_mixed_basis(self):
        rows = [day_hours(d) for d in DAYS]
        rows[18] = day_hours(DAYS[18], drop=(10, 11))
        res = a.compute_cleaning_analytics(
            {"P": {d: 15.0 for d in DAYS}}, {"P": 5.0}, [], today_date="2026-11-20",
            plant_weather_map={"P": weather(rows)}, now_ist=NOW,
        )
        day = next(r for r in res["series"] if r["date"] == "2026-11-19")["plants"]["P"]
        self.assertEqual(day["irradianceBasis"], "mixed")

    def test_summary_reports_confidence(self):
        rows = [day_hours(d) for d in DAYS]
        res = a.compute_cleaning_analytics(
            {"P": {d: 15.0 for d in DAYS}}, {"P": 5.0}, [], today_date="2026-11-20",
            plant_weather_map={"P": weather(rows)}, now_ist=NOW,
        )
        summary = res["plantSummaries"]["P"]
        self.assertEqual(summary["confidence"], "high")
        self.assertTrue(summary["calibrated"])
        sparse = a.compute_cleaning_analytics({"P": {d: 15.0 for d in DAYS[:3]}}, {"P": 5.0}, [], today_date="2026-11-03", now_ist=datetime(2026, 11, 3, 20))
        self.assertEqual(sparse["plantSummaries"]["P"]["confidence"], "low")


class RootCauseLogic(unittest.TestCase):
    @staticmethod
    def causes(ref_facing, other_facing, other_source="configured", interruptions=False):
        def stats(facing, source, spec):
            return {
                "dcCapacityKwp": 3.66, "dcCapacitySource": source, "arraySpec": None,
                "siteMeta": {"facingDeg": facing, "facingCardinal": "S"} if facing is not None else None,
                "meanEfficiencyPct": 95.0, "meanPvCurrent": 5.0, "matchedAcSpecificYield": spec,
                "matchedAcKwh": spec * 3.66, "activeStrings": ["PV1"], "maxGridVolt": 240.0,
            }
        rows = []
        for minute in range(8 * 60, 17 * 60, 5):
            zero = interruptions is False and False
            rows.append({"ts": minute * 60000, "shortTime": f"12-04 {minute // 60:02d}:{minute % 60:02d}",
                         "plants": {n: {"pv1Volt": 220.0, "pv1Current": 5.0, "pv1Power": 1.1, "generationPower": 1.0, "RVolt": 235.0}
                                    for n in ("Ref", "Other")}})
        per = {"Other": {"morning": {"meanRatioVsRef": 1.06}, "midday": {"meanRatioVsRef": 0.9}, "afternoon": {"meanRatioVsRef": 0.6}}}
        return a._diagnose_root_causes(
            ["Ref", "Other"],
            {"Ref": stats(ref_facing, "configured", 5.0), "Other": stats(other_facing, other_source, 4.0)},
            per, rows, "Ref", 245.0, {"Other": {"coveragePct": 95.0, "periodCoverage": {}}},
        )["Other"]

    def test_opposite_facing_is_not_blamed_on_shade(self):
        cause = self.causes(38.0, 214.0)
        self.assertIn("Different array direction", cause["possibleCauseLabel"])
        self.assertTrue(any("not evidence of shading" in r for r in cause["reasons"]))

    def test_unknown_facing_is_called_out(self):
        cause = self.causes(38.0, None)
        self.assertTrue(any("direction is not set" in r for r in cause["reasons"]))

    def test_unverified_capacity_is_flagged(self):
        cause = self.causes(180.0, 180.0, other_source="foxcloud")
        self.assertFalse(cause["capacityVerified"])
        self.assertTrue(any("FoxCloud's recorded size" in r for r in cause["reasons"]))

    def test_no_interruption_action_without_interruptions(self):
        cause = self.causes(180.0, 180.0)
        self.assertFalse(any("interruption" in action and "  " in action for action in cause["actions"]))
        self.assertTrue(all("Inspect the  " not in action for action in cause["actions"]))


if __name__ == "__main__":
    unittest.main()
