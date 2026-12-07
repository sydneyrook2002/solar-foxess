"""Usage is recorded with the reason that started it, and read back with quota and warnings."""

import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import server
from routes import system as system_routes
__import__("os").environ.pop("DATABASE_URL", None)  # importing server loads .env; tests must never touch the real database
import storage
from storage import engine
from analytics import SOLAR_TIMEZONE


class UsageLogTest(unittest.TestCase):
    def _env(self, root):
        return (
            patch.dict(os.environ, {}, clear=True),
            patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"),
            patch.object(engine, "DATA_DIR", Path(root)),
            patch.object(engine, "_schema_ready", False),
            patch.object(engine, "load_project_env"),
        )

    def test_route_reason_collapses_ids(self):
        self.assertEqual(server._route_reason("/api/accounts/account-3/overview"), "user:accounts/{id}/overview")
        self.assertEqual(server._route_reason("/api/overview"), "user:overview")

    def test_calls_skips_and_db_work_are_stored_and_reported(self):
        with tempfile.TemporaryDirectory() as root:
            ps = self._env(root)
            for p in ps:
                p.start()
            try:
                server._usage_pending.clear()
                mine = patch.object(system_routes, "load_accounts", return_value=[SimpleNamespace(name="Pugal")])
                mine.start()
                self.addCleanup(mine.stop)
                now = time.time()
                for _ in range(3):
                    server._record_foxess_event({"op": "get_real_time_data", "plant": "Pugal", "reason": "warmer", "ms": 100, "at": now, "skipped": False})
                server._record_foxess_event({"op": "get_real_time_data", "plant": "Pugal", "reason": "warmer", "ms": 0, "at": now, "skipped": True})
                server._record_db_work("user:overview", [12, 640.0, {}], 900.0)
                server._flush_usage()
                out = system_routes.get_foxess_usage_report(days=1)
                reason = {r["reason"]: r for r in out["byReason"]}["warmer"]
                self.assertEqual((reason["calls"], reason["skipped"], reason["today"]), (3, 1, 3))
                db = {r["reason"]: r for r in out["db"]}["user:overview"]
                self.assertEqual((db["requests"], db["queries"], db["ms"]), (1, 12, 900))
                self.assertEqual(out["quota"][0]["plant"], "Pugal")
                self.assertEqual(out["quota"][0]["busiestCalls"], 3)
                # a second flush adds to the same rows rather than replacing them
                server._record_foxess_event({"op": "get_real_time_data", "plant": "Pugal", "reason": "warmer", "ms": 50, "at": now, "skipped": False})
                server._flush_usage()
                out = system_routes.get_foxess_usage_report(days=1)
                self.assertEqual(out["byReason"][0]["calls"], 4)
            finally:
                for p in reversed(ps):
                    p.stop()

    def test_a_key_near_its_limit_raises_a_warning(self):
        with tempfile.TemporaryDirectory() as root:
            ps = self._env(root)
            for p in ps:
                p.start()
            try:
                server._usage_pending.clear()
                day = datetime.now(SOLAR_TIMEZONE).date().isoformat()
                server._usage_add((day, "foxess", "Kumar", "user:overview", "get_real_time_data"), n=1000, ms=1)
                server._flush_usage()
                with patch.object(system_routes, "load_accounts", return_value=[SimpleNamespace(name="Someone else")]):
                    self.assertEqual(system_routes.get_foxess_usage_report(days=1)["quota"], [])  # not their plant, not shown
                with patch.object(system_routes, "load_accounts", return_value=[SimpleNamespace(name="Kumar")]):
                    out = system_routes.get_foxess_usage_report(days=1)
                self.assertTrue(any("Kumar" in w and "69.4%" in w for w in out["warnings"]), out["warnings"])
            finally:
                for p in reversed(ps):
                    p.stop()


if __name__ == "__main__":
    unittest.main()
