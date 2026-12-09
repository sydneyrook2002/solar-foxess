import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import prediction_service
import storage
from solar_model.prediction_check import check_finish, check_sky
from storage import engine

DAY = [(m, 2.0) for m in range(8 * 60, 17 * 60 + 1, 5)]


class CheckTest(unittest.TestCase):
    def test_a_forecast_is_held_against_what_came_after_it(self):
        out = check_finish({"at": 12 * 60, "made": 8.0, "rest": 11.0, "give": 0.5}, DAY)
        self.assertEqual((out["actual"], out["predicted"], out["miss"], out["within"]), (18.0, 19.0, 1.0, False))
        self.assertTrue(check_finish({"at": 12 * 60, "made": 8.0, "rest": 10.2, "give": 0.5}, DAY)["within"])
        # A plant silent since 14:30 made an unknown amount after that, not nothing.
        self.assertIsNone(check_finish({"at": 720, "made": 8, "rest": 5, "give": 1}, [r for r in DAY if r[0] <= 870]))
        self.assertIsNone(check_finish({"at": 720, "made": 0, "rest": 1, "give": 1}, []))

    def test_a_forecast_with_no_range_is_still_checked(self):
        got = check_finish({"at": 720, "made": 5.0, "rest": 3.0, "give": None}, [(m, 1.0) for m in range(480, 1021, 5)])
        self.assertIsNone(got["within"])

    def test_the_satellite_has_to_show_the_cloud(self):
        clear = [{11: 800.0, 12: 900.0}] * 6
        self.assertEqual(check_sky(600, 720, {11: 400.0, 12: 450.0}, clear), {"sun": "less", "pct": 50})
        self.assertEqual(check_sky(600, 720, {11: 790.0, 12: 880.0}, clear)["sun"], "normal")
        self.assertEqual(check_sky(600, 720, {11: 680.0, 12: 765.0}, clear)["sun"], "less")  # 85%
        self.assertEqual(check_sky(600, 620, {11: 400.0}, clear)["sun"], "tooShort")
        self.assertIsNone(check_sky(600, 720, {11: 400.0}, clear))  # an hour is missing
        self.assertIsNone(check_sky(600, 720, {11: 400.0, 12: 450.0}, clear[:3]))


class LogTest(unittest.TestCase):
    def test_first_forecast_of_an_hour_stays_and_a_growing_dip_is_updated(self):
        with tempfile.TemporaryDirectory() as root:
            ps = (patch.dict(os.environ, {}, clear=True), patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"),
                  patch.object(engine, "DATA_DIR", Path(root)), patch.object(engine, "_schema_ready", False),
                  patch.object(engine, "load_project_env"), patch.dict(prediction_service._written, {}, clear=True))
            for p in ps:
                p.start()
            try:
                day = date(2026, 12, 1)
                for rest in (5.0, 6.0):
                    prediction_service.record_finish("a", "SN", day, DAY, {"at": 720, "rest": rest, "give": 1.0, "days": 9})
                for to in (700, 760):
                    prediction_service.record_verdicts("a", "SN", day, [{"cause": "cloud", "from": 660, "to": to}, {"cause": "shade", "from": 480, "to": 600}])
                rows = storage.get_predictions("2026-12-01")
                self.assertEqual([(r["kind"], r["said"].get("rest"), r["said"].get("to")) for r in rows], [("dip", None, 760), ("finish", 5.0, None)])
                storage.save_outcome(rows[1], {"miss": 0.2, "within": True})
                done = storage.get_predictions("2026-12-01")
                summary = prediction_service.summarize(done)
                self.assertEqual((summary["finish"]["checked"], summary["finish"]["withinRange"], summary["waiting"]), (1, 1, 1))
            finally:
                for p in reversed(ps):
                    p.stop()


if __name__ == "__main__":
    unittest.main()


class EveryVisitLogsEveryPlant(unittest.TestCase):
    def test_one_note_per_plant_per_hour_and_none_at_night(self):
        import threading
        from types import SimpleNamespace
        from unittest.mock import patch
        import stops_service as st
        st._logged_hour.clear()
        seen, done = [], threading.Event()
        plants = [SimpleNamespace(id="a"), SimpleNamespace(id="b")]
        overview = {"accounts": [{"id": "a", "devices": [{"deviceSN": "SA"}]}, {"id": "b", "devices": [{"deviceSN": "SB"}]}]}
        def forecast(acc, sn, today):
            seen.append(acc.id)
            if len(seen) == 2:
                done.set()
        with patch.object(st, "load_accounts", return_value=plants), patch.object(st, "overview_any_age", return_value=overview), \
             patch.object(st, "_forecast", side_effect=forecast):
            with patch.object(st, "sun_phase", return_value="after"):
                st.log_predictions_for_all_plants()
            self.assertEqual(seen, [])
            with patch.object(st, "sun_phase", return_value="up"):
                st.log_predictions_for_all_plants()
                self.assertTrue(done.wait(5))
                st.log_predictions_for_all_plants()   # the same hour again: nothing more
        self.assertEqual(sorted(seen), ["a", "b"])
