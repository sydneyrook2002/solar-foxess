"""A screen that needs many past days waits for the newest few; the rest are fetched behind it, once each, and saved."""

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import foxess_gateway
import history_fill
import history_service
__import__("os").environ.pop("DATABASE_URL", None)  # tests must never touch the real database
from analytics import SOLAR_TIMEZONE
from storage import engine


def _series(var):
    return {"variable": var, "unit": "kW", "name": var, "data": [{"time": f"2026-12-01 10:{i:02d}:00 IST+0530", "value": 1.0 + i} for i in range(3)]}


class HistoryFillTest(unittest.TestCase):
    def setUp(self):
        self.root = tempfile.TemporaryDirectory()
        self._patches = [
            patch.dict(os.environ, {}, clear=True),
            patch.object(engine, "SQLITE_PATH", Path(self.root.name) / "t.db"),
            patch.object(engine, "DATA_DIR", Path(self.root.name)),
            patch.object(engine, "_schema_ready", False),
            patch.object(engine, "load_project_env"),
            patch.object(history_fill, "PAUSE_SECONDS", 0),
            patch.object(history_fill, "RETRY_AFTER", 0),
            patch.object(history_fill, "_start_worker", lambda: None),   # the test runs the worker itself, so nothing races
        ]
        for p in self._patches:
            p.start()
        history_fill._queue.clear()
        history_fill._done.clear()
        history_fill._seeded.clear()
        self.asked: list[int] = []
        self.fail_once: set[int] = set()
        test = self

        class Fake:
            def __init__(self, **kw): pass
            def get_history_data(self, sn, variables, begin_ms, end_ms):
                if begin_ms in test.fail_once:
                    test.fail_once.discard(begin_ms)
                    raise RuntimeError("FoxESS hiccup")
                test.asked.append(begin_ms)
                return [{"deviceSN": sn, "datas": [_series(v) for v in variables]}]

        self._fake = patch.object(foxess_gateway, "FoxESSClient", Fake)
        self._fake.start()
        self.acc = MagicMock(api_key="k", base_url="https://x.test")
        self.acc.id = "plant-1"
        today = datetime.now(SOLAR_TIMEZONE).date()
        self.days = [(today - timedelta(days=i)).isoformat() for i in range(10, 0, -1)]   # ten finished days, oldest first

    def tearDown(self):
        self._fake.stop()
        for p in reversed(self._patches):
            p.stop()
        self.root.cleanup()

    def test_screen_waits_for_the_newest_three_and_the_rest_is_filled_behind_it(self):
        out = history_service.days_series(self.acc, "SN1", self.days, ["generationPower"])
        self.assertEqual(len(self.asked), history_service.FOREGROUND_DAYS)
        self.assertTrue(all(out[i]["generationPower"]["data"] for i in range(7, 10)), "the newest three have readings")
        self.assertTrue(all(out[i]["generationPower"]["data"] == [] for i in range(7)), "older days are empty for now, not invented")
        self.assertEqual(history_fill.progress()["left"], 7)

        history_fill._run()   # the background worker, to the end of the queue
        self.assertEqual(len(self.asked), 10, "every day fetched exactly once")
        self.assertEqual(history_fill.progress()["left"], 0)

        before = len(self.asked)
        again = history_service.days_series(self.acc, "SN1", self.days, ["generationPower"])
        self.assertEqual(len(self.asked), before, "everything is saved now: no call at all")
        self.assertTrue(all(day["generationPower"]["data"] for day in again))

    def test_newest_days_are_filled_first(self):
        history_fill.enqueue(self.acc, "SN1", self.days)
        first = history_fill._next()
        self.assertEqual(first["day"], self.days[-1])

    def test_a_day_that_failed_is_asked_again_and_a_queued_day_is_not_queued_twice(self):
        self.assertEqual(history_fill.enqueue(self.acc, "SN1", self.days[:3]), 3)
        self.assertEqual(history_fill.enqueue(self.acc, "SN1", self.days[:3]), 0)
        first_day_ms = int(datetime.strptime(self.days[2], "%Y-%m-%d").replace(tzinfo=SOLAR_TIMEZONE).timestamp()) * 1000
        self.fail_once.add(first_day_ms)
        history_fill._run()
        self.assertEqual(len(self.asked), 3)
        self.assertEqual(history_fill.progress()["left"], 0)

    def test_seed_queues_only_what_is_not_saved(self):
        history_service.days_series(self.acc, "SN1", self.days[-3:], ["generationPower"])   # the last three are saved
        history_fill.seed(self.acc, "SN1")
        left = history_fill.progress()["left"]
        self.assertEqual(left, history_fill.SEED_DAYS - 3)
        history_fill.seed(self.acc, "SN1")   # a second look does nothing
        self.assertEqual(history_fill.progress()["left"], left)


if __name__ == "__main__":
    unittest.main()
