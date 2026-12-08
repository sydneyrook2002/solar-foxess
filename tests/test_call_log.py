"""Which FoxESS calls count as wasted, and what the log keeps."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from call_log import asked_for, came_empty, why_again
from foxess_client import FoxESSClient
from storage import engine
from storage.call_store import add_calls, drop_live_calls_before, get_calls


def row(at=100, op="get_history_data", period="2026-12-07", names="a,b", past=1, ok=1, empty=0, note=""):
    return {"at": at, "op": op, "period": period, "vars": names, "past": past, "ok": ok, "empty": empty, "note": note}


class WhyAgain(unittest.TestCase):
    def test_a_finished_day_we_already_have_is_wasted(self):
        self.assertEqual(why_again(row(200), []), "new")
        self.assertEqual(why_again(row(200), [row()]), "wasted")
        self.assertEqual(why_again(row(200, names="a"), [row()]), "wasted")

    def test_asking_again_for_a_reason_is_not_wasted(self):
        self.assertEqual(why_again(row(200), [row(ok=0)]), "retry")
        self.assertEqual(why_again(row(200), [row(empty=1)]), "retry")
        self.assertEqual(why_again(row(200, names="a,c"), [row()]), "more")
        self.assertEqual(why_again(row(200, note="late"), [row()]), "late")

    def test_a_fault_log_asked_again_after_late_readings_is_late(self):
        had = row(100, op="get_fault_history", names="")
        late = row(150, note="late")
        self.assertEqual(why_again(row(200, op="get_fault_history", names=""), [had, late]), "late")

    def test_todays_readings_are_never_counted(self):
        self.assertEqual(why_again(row(past=0), [row()]), "")


class AskedFor(unittest.TestCase):
    def test_each_call_says_which_day_it_is_about(self):
        begin = 1_796_581_800_000  # 00:00 IST, 7 Dec 2026
        self.assertEqual(asked_for("get_history_data", (), {"sn": "X", "variables": ["b", "a"], "begin_ms": begin, "end_ms": begin + 1}),
                         ("X", "2026-12-07", "a,b"))
        self.assertEqual(asked_for("get_fault_history", ("X", "2026-12-02"), {}), ("X", "2026-12-02", ""))
        self.assertEqual(asked_for("get_report", (), {"sn": "X", "dimension": "month", "year": 2026, "month": 11, "day": None}),
                         ("X", "2026-11", ""))
        self.assertEqual(asked_for("list_devices", (), {}), ("", "", ""))

    def test_an_empty_day_is_noticed(self):
        self.assertTrue(came_empty("get_history_data", [{"datas": [{"data": []}]}]))
        self.assertFalse(came_empty("get_history_data", [{"datas": [{"data": [{"value": 1}]}]}]))


class OneDayOneRequest(unittest.TestCase):
    def test_a_whole_day_is_not_split_in_two(self):
        client = FoxESSClient(api_key="KEY-ONE-DAY")
        with patch.object(FoxESSClient, "_request", return_value=[]) as sent:
            client.get_history_data("X", ["a"], 0, 86_399_000)
        self.assertEqual(sent.call_count, 1)


class Kept(unittest.TestCase):
    def test_a_repeat_is_marked_and_only_todays_rows_age_out(self):
        base = {"day": "2026-12-08", "plant": "P", "op": "get_history_data", "sn": "X", "period": "2026-12-07", "vars": "a",
                "reason": "user:compare", "ok": 1, "empty": 0, "requests": 1, "ms": 5, "note": ""}
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {}, clear=True),                 patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"), patch.object(engine, "DATA_DIR", Path(root)),                 patch.object(engine, "_schema_ready", False), patch.object(engine, "load_project_env"):
            add_calls([{**base, "at": 100, "past": 1}, {**base, "at": 101, "past": 0}])
            add_calls([{**base, "at": 200, "past": 1}])
            self.assertEqual([r["why"] for r in get_calls("2026-12-08")], ["wasted", "", "new"])
            drop_live_calls_before(10_000)
            self.assertEqual([r["past"] for r in get_calls("2026-12-08")], [1, 1])


if __name__ == "__main__":
    unittest.main()
