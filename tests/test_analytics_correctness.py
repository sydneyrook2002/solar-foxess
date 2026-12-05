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

    def _soiling_run(self, drops):
        rows = [day_hours(d) for d in DAYS]
        daily = {}
        for name, drop in drops.items():
            daily[name] = {d: (15.0 * (1 - drop) if d in DAYS[-3:] else 15.0) for d in DAYS}
        weather_map = {n: weather(rows) for n in daily}
        return a.compute_cleaning_analytics(
            daily, {n: 5.0 for n in daily}, [], reference_plant="P1", today_date=DAYS[-1],
            plant_weather_map=weather_map, now_ist=datetime(2026, 11, 20, 20),
            nearby_by_plant={n: set(daily) - {n} for n in daily},
        )["plantSummaries"]["P1"]

    def test_drop_shared_with_other_plants_is_not_called_dust(self):
        s1 = self._soiling_run({"P1": 0.3, "P2": 0.3, "P3": 0.3})
        self.assertFalse(s1["cleanRecommended"])

    def test_drop_only_on_this_plant_is_called_dust(self):
        s1 = self._soiling_run({"P1": 0.3, "P2": 0.0, "P3": 0.0})
        self.assertTrue(s1["cleanRecommended"])

    def test_unwashed_plant_is_flagged_when_its_washed_twin_jumps_ahead(self):
        rows = [day_hours(d) for d in DAYS]
        wash_day = DAYS[12]  # evening wash: counts from the next day
        # P1 (never washed) is slightly ahead of the dusty twin P2 before; after the wash P2 is clearly ahead.
        daily = {
            "P1": {d: 15.0 for d in DAYS},
            "P2": {d: (14.5 if d <= wash_day else 16.0) for d in DAYS},
        }
        logs = [{"plantName": "P2", "cleanedDate": wash_day, "washTime": "evening", "createdAt": ""}]
        res = a.compute_cleaning_analytics(
            daily, {"P1": 5.0, "P2": 5.0}, logs, reference_plant="P1", today_date=DAYS[-1],
            plant_weather_map={n: weather(rows) for n in daily}, now_ist=datetime(2026, 11, 20, 20),
            nearby_by_plant={"P1": {"P2"}, "P2": {"P1"}},
        )["plantSummaries"]["P1"]
        self.assertTrue(res["cleanRecommended"])
        self.assertIn("P2", res["recommendationText"])

    def test_far_away_plant_cannot_clear_or_flag_a_plant(self):
        s1 = self._soiling_run({"P1": 0.3, "P2": 0.3, "P3": 0.3})
        self.assertFalse(s1["cleanRecommended"])

    def test_fixed_reference_exposes_a_plant_that_has_always_been_weak(self):
        rows = [day_hours(d) for d in DAYS]
        daily = {n: {d: kwh for d in DAYS} for n, kwh in {"P1": 15.0, "P2": 15.0, "P3": 14.6, "P4": 8.0}.items()}
        res = a.compute_cleaning_analytics(
            daily, {n: 5.0 for n in daily}, [], reference_plant="P1", today_date=DAYS[-1],
            plant_weather_map={n: weather(rows) for n in daily}, now_ist=datetime(2026, 11, 20, 20),
        )["plantSummaries"]
        self.assertGreater(res["P1"]["vsReferencePct"], 95)
        self.assertLess(res["P4"]["vsReferencePct"], 65)  # constant shortfall: invisible to its own history, obvious against the fleet
        self.assertEqual(res["P1"]["referencePrPct"], res["P4"]["referencePrPct"])


    def _run(self, kwhs, cloud=20.0, nearby=None):
        rows = [day_hours(d) for d in DAYS]
        for r in rows:
            for h in r:
                h["cloudPct"] = cloud
        daily = {n: {d: kwh for d in DAYS} for n, kwh in kwhs.items()}
        return a.compute_cleaning_analytics(
            daily, {n: 5.0 for n in daily}, [], reference_plant=next(iter(daily)), today_date=DAYS[-1],
            plant_weather_map={n: weather(rows) for n in daily}, now_ist=datetime(2026, 11, 20, 20),
            nearby_by_plant=nearby,
        )["plantSummaries"]

    def test_reference_survives_most_plants_sharing_a_defect(self):
        res = self._run({"P1": 15.0, "P2": 15.0, "P3": 10.0, "P4": 10.0, "P5": 10.0})
        self.assertGreater(res["P1"]["vsReferencePct"], 95)
        self.assertLess(res["P3"]["vsReferencePct"], 75)  # a median anchor would have called these 100%

    def test_whole_fleet_low_is_flagged_by_the_physical_check(self):
        res = self._run({"P1": 10.0, "P2": 10.0, "P3": 10.0, "P4": 10.0})
        self.assertTrue(res["P1"]["fleetWideLow"])

    def test_monsoon_days_still_give_a_reference_with_lower_confidence(self):
        res = self._run({"P1": 15.0, "P2": 15.0, "P3": 15.0, "P4": 8.0}, cloud=90.0)
        self.assertEqual(res["P1"]["referenceCloudLimit"], 100)
        self.assertEqual(res["P1"]["referenceConfidence"], "low")
        self.assertLess(res["P4"]["vsReferencePct"], 65)

    def test_same_sky_neighbours_score_a_plant_in_any_weather(self):
        res = self._run({"P1": 15.0, "P2": 15.0, "P4": 8.0}, cloud=90.0, nearby={"P4": {"P1", "P2"}})
        self.assertLess(res["P4"]["vsNeighboursPct"], 65)
        self.assertGreaterEqual(res["P4"]["neighbourDays"], 4)
        self.assertIsNone(res["P1"]["vsNeighboursPct"])  # no neighbours given for it


    def test_twin_pair_acts_as_measured_sky_for_a_plant_on_another_roof(self):
        rows = [day_hours(d) for d in DAYS]
        kwh = {"P1": 15.0, "P2": 15.0, "P3": 8.0}
        daily = {n: {d: v for d in DAYS} for n, v in kwh.items()}
        res = a.compute_cleaning_analytics(
            daily, {n: 5.0 for n in daily}, [], reference_plant="P1", today_date=DAYS[-1],
            plant_weather_map={n: weather(rows) for n in daily}, now_ist=datetime(2026, 11, 20, 20),
            nearby_by_plant={"P1": {"P2"}, "P2": {"P1"}},
            sky_by_plant={"P1": {"P2", "P3"}, "P2": {"P1", "P3"}, "P3": {"P1", "P2"}},
        )
        s3 = res["plantSummaries"]["P3"]
        self.assertEqual(sorted(s3["anchorPlants"]), ["P1", "P2"])
        self.assertLess(s3["vsAnchorsPct"], 60)
        self.assertGreaterEqual(s3["anchorDays"], 4)
        self.assertTrue(res["skyIndex"])
        self.assertTrue(all(abs(v - 1.0) < 0.05 for v in res["skyIndex"].values()))
        self.assertIsNone(res["plantSummaries"]["P3"]["vsNeighboursPct"])  # P3 has no same-roof twin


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
