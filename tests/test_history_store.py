"""A finished day of readings is fetched from FoxESS once and then read from the database."""

import os
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

import foxess_gateway
import cache as cache_mod
import history_service
import server
__import__("os").environ.pop("DATABASE_URL", None)  # importing server loads .env; tests must never touch the real database
import storage
from storage import engine
from analytics import SOLAR_TIMEZONE


def _series(var, n=3):
    return {"variable": var, "unit": "kW", "name": var, "data": [{"time": f"2026-12-01 10:{i:02d}:00 IST+0530", "value": 1.0 + i} for i in range(n)]}


class HistoryStoreTest(unittest.TestCase):
    def _env(self, root):
        return (
            patch.dict(os.environ, {}, clear=True),
            patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"),
            patch.object(engine, "DATA_DIR", Path(root)),
            patch.object(engine, "_schema_ready", False),
            patch.object(engine, "load_project_env"),
        )

    def test_store_round_trips_and_keeps_empty_series(self):
        with tempfile.TemporaryDirectory() as root:
            ps = self._env(root)
            for p in ps:
                p.start()
            try:
                storage.put_history_day("SN1", "2026-12-01", {"generationPower": _series("generationPower"), "quiet": {"variable": "quiet", "unit": "", "name": "quiet", "data": []}})
                got = storage.get_history_day("SN1", "2026-12-01", ["generationPower", "quiet", "absent"])
                self.assertEqual(set(got), {"generationPower", "quiet"})
                self.assertEqual(got["generationPower"][0]["data"][2]["value"], 3.0)
                self.assertEqual(got["quiet"][0]["data"], [])
            finally:
                for p in reversed(ps):
                    p.stop()

    def test_past_day_is_fetched_once_and_today_is_always_live(self):
        with tempfile.TemporaryDirectory() as root:
            ps = self._env(root)
            for p in ps:
                p.start()
            try:
                acc = MagicMock(api_key="k", base_url="https://x.test")
                calls = []

                class Fake:
                    def __init__(self, **kw): pass
                    def get_history_data(self, sn, variables, begin_ms, end_ms):
                        calls.append(list(variables))
                        return [{"deviceSN": sn, "datas": [_series(v) for v in variables]}]

                with patch.object(foxess_gateway, "FoxESSClient", Fake):
                    old = (datetime.now(SOLAR_TIMEZONE) - timedelta(days=3)).date().isoformat()
                    a = server._history_day_series(acc, "SN9", old, ["generationPower"])
                    b = server._history_day_series(acc, "SN9", old, ["generationPower"])
                    self.assertEqual(len(calls), 1)  # second read came from the database
                    self.assertEqual(a["generationPower"]["data"], b["generationPower"]["data"])
                    c = server._history_day_series(acc, "SN9", old, ["generationPower", "pvPower"])
                    self.assertEqual(len(calls), 1)  # the first call already brought every reading the app uses
                    server._history_day_series(acc, "SN9", old, ["pv7Volt"])
                    self.assertEqual(calls[-1], ["pv7Volt"])  # only what was missing
                    self.assertEqual(set(c), {"generationPower", "pvPower"})
                    today = datetime.now(SOLAR_TIMEZONE).date().isoformat()
                    n = len(calls)
                    # Daytime: today is never saved, and is shared for four minutes only (FoxESS reports every five).
                    with patch.object(history_service, "solar_day_final", lambda d: time.time() + 3600), patch.object(history_service, "sun_phase", lambda: "up"):
                        server._history_day_series(acc, "SN9", today, ["generationPower"])
                        got = server._history_day_series(acc, "SN9", today, ["pvPower", "RVolt"])
                        self.assertEqual((len(calls), list(got)), (n + 1, ["pvPower", "RVolt"]))  # other readings, same copy
                        cache_mod._cache.clear()
                        server._history_day_series(acc, "SN9", today, ["generationPower"])
                        self.assertEqual(len(calls), n + 2)
                    # After the solar day is over today is final: fetched once, then read from the database for good.
                    with patch.object(history_service, "solar_day_final", lambda d: time.time() - 10):
                        server._history_day_series(acc, "SN9", today, ["generationPower"])
                        k = len(calls)
                        cache_mod._cache.clear()
                        server._history_day_series(acc, "SN9", today, ["generationPower"])
                        self.assertEqual(len(calls), k)
            finally:
                for p in reversed(ps):
                    p.stop()

    def test_a_day_with_a_hole_is_asked_again_once_the_inverter_is_back(self):
        with tempfile.TemporaryDirectory() as root:
            ps = self._env(root)
            for p in ps:
                p.start()
            try:
                acc = MagicMock(api_key="k", base_url="https://x.test")
                old = (datetime.now(SOLAR_TIMEZONE) - timedelta(days=2)).date().isoformat()
                last = ["12:25"]
                calls = []

                def readings(until):
                    return [{"time": f"{old} {h:02d}:{m:02d}:00 IST+0530", "value": 1} for h in range(6, 19) for m in range(0, 60, 5) if f"{h:02d}:{m:02d}" <= until]

                class Fake:
                    def __init__(self, **kw): pass
                    def get_history_data(self, sn, variables, begin_ms, end_ms):
                        calls.append(1)
                        return [{"datas": [{"variable": v, "data": readings(last[0])} for v in variables]}]

                def ask():
                    return len(server._history_day_series(acc, "SN5", old, ["pvPower"])["pvPower"]["data"])

                with patch.object(foxess_gateway, "FoxESSClient", Fake), patch.object(history_service, "last_report", lambda sn: datetime.now(SOLAR_TIMEZONE).replace(tzinfo=None) + timedelta(hours=3)):
                    short = ask()
                    last[0] = "18:30"
                    self.assertEqual(ask(), short)  # saved less than an hour ago
                    later = time.time() + 2 * 3600
                    with patch.object(history_service.time, "time", lambda: later):
                        self.assertGreater(ask(), short)  # the late readings are picked up
                    with patch.object(history_service.time, "time", lambda: later + 3 * 3600):
                        ask()
                    self.assertEqual(len(calls), 2)  # a whole day is never asked for again
            finally:
                for p in reversed(ps):
                    p.stop()

    def test_todays_fault_list_is_shared_for_a_few_minutes(self):
        with tempfile.TemporaryDirectory() as root:
            ps = self._env(root)
            for p in ps:
                p.start()
            try:
                acc = MagicMock(api_key="k", base_url="https://x.test")
                calls = []

                class Fake:
                    def __init__(self, **kw): pass
                    def get_fault_history(self, sn, day):
                        calls.append(1)
                        return []

                today = datetime.now(SOLAR_TIMEZONE).date().isoformat()
                with patch.object(foxess_gateway, "FoxESSClient", Fake), patch.object(history_service, "solar_day_final", lambda d: time.time() + 3600):
                    history_service.fault_history_raw(acc, "SN-faults", today)
                    history_service.fault_history_raw(acc, "SN-faults", today)
                self.assertEqual(len(calls), 1)
            finally:
                for p in reversed(ps):
                    p.stop()

    def test_finished_month_report_is_fetched_once(self):
        with tempfile.TemporaryDirectory() as root:
            ps = self._env(root)
            for p in ps:
                p.start()
            try:
                acc = MagicMock(id="a1", api_key="k", base_url="https://x.test")
                calls = []

                class Fake:
                    def __init__(self, **kw): pass
                    def get_report(self, sn, dimension, year, month, variables):
                        calls.append((year, month))
                        return [{"values": [5.0, 0, 7.5]}]

                with patch.object(foxess_gateway, "FoxESSClient", Fake):
                    first = server._fetch_monthly_daily_kwh(acc, "SN7", 2026, 9)
                    server._clear_all_caches()  # as after a restart: only the database remains
                    second = server._fetch_monthly_daily_kwh(acc, "SN7", 2026, 9)
                self.assertEqual(calls, [(2026, 9)])
                self.assertEqual(first, second)
                self.assertEqual(second, {"2026-09-01": 5.0, "2026-09-03": 7.5})
            finally:
                for p in reversed(ps):
                    p.stop()

    def test_window_report_and_faults_all_come_from_the_database_once_finished(self):
        with tempfile.TemporaryDirectory() as root:
            ps = self._env(root)
            for p in ps:
                p.start()
            try:
                acc = MagicMock(id="a2", api_key="k", base_url="https://x.test")
                calls = []
                old = datetime.now(SOLAR_TIMEZONE) - timedelta(days=4)
                day = old.date().isoformat()

                class Fake:
                    def __init__(self, **kw): pass
                    def get_history_data(self, sn, variables, begin_ms, end_ms):
                        calls.append("history")
                        return [{"deviceSN": sn, "datas": [{"variable": v, "unit": "", "name": v, "data": [
                            {"time": f"{day} 09:00:00 IST+0530", "value": 1.0}, {"time": f"{day} 15:00:00 IST+0530", "value": 2.0}]} for v in variables]}]
                    def get_report(self, sn, dimension, year, month=None, day=None, variables=None):
                        calls.append("report")
                        return [{"values": [1.0, 2.0]}]
                    def get_fault_history(self, sn, d):
                        calls.append("faults")
                        return {"faults": [{"faultCode": "1"}]}

                begin = int(old.replace(hour=8, minute=0, second=0).timestamp() * 1000)
                end = int(old.replace(hour=12, minute=0, second=0).timestamp() * 1000)
                with patch.object(foxess_gateway, "FoxESSClient", Fake):
                    for _ in range(2):
                        got = server._history_range(acc, "SN5", begin, end, ["generationPower"])
                        self.assertEqual([p["value"] for p in got[0]["data"]], [1.0])  # only the 08:00-12:00 window, not the whole day
                        server._report_raw(acc, "SN5", "month", old.year, old.month, None, ["generation"])
                        self.assertEqual(server._fault_history_raw(acc, "SN5", day)["faults"][0]["faultCode"], "1")
                    self.assertEqual(sorted(calls), ["faults", "history", "report"])  # each once, the second round came from the database
                    today = datetime.now(SOLAR_TIMEZONE)
                    server._report_raw(acc, "SN5", "day", today.year, today.month, today.day, ["generation"])
                    server._report_raw(acc, "SN5", "day", today.year, today.month, today.day, ["generation"])
                    self.assertEqual(calls.count("report"), 2)  # running day: one fetch, then kept for half an hour
            finally:
                for p in reversed(ps):
                    p.stop()


if __name__ == "__main__":
    unittest.main()


class SavedCopyRule(unittest.TestCase):
    """history_service.copy_is_good / stored_copy: the one rule for whether a saved copy may be used instead of asking FoxESS."""

    def test_copy_saved_after_the_thing_finished_is_good_forever(self):
        import history_service as hs
        import time as _t
        self.assertTrue(hs.copy_is_good(({"x": 1}, int(_t.time()) - 10_000), final_at=_t.time() - 50_000))

    def test_copy_saved_before_it_finished_is_refused_unless_fresh(self):
        import history_service as hs
        import time as _t
        saved = ({"x": 1}, int(_t.time()) - 600)
        self.assertFalse(hs.copy_is_good(saved, final_at=_t.time() + 3600))
        self.assertTrue(hs.copy_is_good(saved, final_at=_t.time() + 3600, fresh_for=900))
        self.assertFalse(hs.copy_is_good(saved, final_at=_t.time() + 3600, fresh_for=300))
        self.assertFalse(hs.copy_is_good(None, final_at=0, fresh_for=900))

    def test_unfinished_thing_with_no_fresh_window_does_not_even_ask_the_database(self):
        import history_service as hs
        import time as _t
        from unittest.mock import patch
        with patch.object(hs, "get_history_day", side_effect=AssertionError("must not query")):
            self.assertIsNone(hs.stored_copy("SN", "k", "faults", final_at=_t.time() + 3600))
