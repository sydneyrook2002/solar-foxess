"""Local-first storage: writes land in SQLite at once, reach Neon through the outbox, and a fresh disk is refilled from Neon."""

import os
import sqlite3
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import local_first
import storage
from storage import engine


class _FakeCursor:
    def __init__(self, conn):
        self._cur = conn.cursor()

    def execute(self, sql, params=()):
        self._cur.execute(sql.replace("%%", "\x00").replace("%s", "?").replace("\x00", "%"), params)

    def executemany(self, sql, rows):
        self._cur.executemany(sql.replace("%%", "\x00").replace("%s", "?").replace("\x00", "%"), rows)

    def fetchall(self):
        return [dict(r) for r in self._cur.fetchall()]


class FakeNeon:
    """A second SQLite file that speaks the small part of the psycopg connection API the sync code uses."""

    def __init__(self, path):
        self._conn = sqlite3.connect(path)
        self._conn.row_factory = sqlite3.Row

    def cursor(self):
        return _FakeCursor(self._conn)

    @contextmanager
    def transaction(self):
        try:
            yield
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise

    def close(self):
        self._conn.close()


class LocalFirstTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.neon_path = root / "neon.db"
        self.local_path = root / "local.db"
        # Build the "Neon" schema by initialising plain SQLite at its path.
        with patch.dict(os.environ, {}, clear=True), patch.object(engine, "SQLITE_PATH", self.neon_path), \
                patch.object(engine, "DATA_DIR", root), patch.object(engine, "_schema_ready", False), patch.object(engine, "load_project_env"):
            storage.init_storage()
        self.patches = [
            patch.dict(os.environ, {"DATABASE_URL": "postgresql://fake/db"}, clear=True),
            patch.object(engine, "SQLITE_PATH", self.local_path),
            patch.object(engine, "DATA_DIR", root),
            patch.object(engine, "_schema_ready", False),
            patch.object(engine, "_outbox_ready", set()),
            patch.object(engine, "load_project_env"),
            patch.object(engine, "psycopg", object()),
            patch.object(engine, "_open_postgres", lambda: FakeNeon(str(self.neon_path))),
            patch.object(local_first, "start"),  # the tests drive flush and hydrate themselves
        ]
        for p in self.patches:
            p.start()
        local_first._state.update({"hydrated": False, "sent": 0, "dead": 0, "last_error": None})

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def _neon(self, sql, params=()):
        conn = sqlite3.connect(str(self.neon_path))
        try:
            return conn.execute(sql, params).fetchall()
        finally:
            conn.close()

    def test_a_write_is_local_first_then_reaches_neon(self):
        self.assertTrue(local_first.enabled())
        self.assertEqual(storage.get_storage_mode(), "postgres")
        self.assertEqual(storage._engine_mode(), "sqlite")
        storage.init_storage()
        self.assertEqual(local_first.pending_count(), 0)  # local set-up and seeding are never sent to Neon
        storage.put_weather_cache("k1", {"a": 1})
        self.assertEqual(storage.get_weather_cache("k1")[0], {"a": 1})  # read back locally
        self.assertEqual(self._neon("SELECT COUNT(*) FROM weather_cache WHERE cache_key='k1'")[0][0], 0)  # Neon has not seen it yet
        self.assertGreater(local_first.pending_count(), 0)
        local_first.flush()
        self.assertEqual(local_first.pending_count(), 0)
        self.assertEqual(self._neon("SELECT COUNT(*) FROM weather_cache WHERE cache_key='k1'")[0][0], 1)

    def test_history_batches_and_replace_semantics_survive_the_trip(self):
        series = {"variable": "pv", "unit": "kW", "name": "pv", "data": [{"time": "2026-12-01 10:00:00 IST+0530", "value": 1.5}]}
        storage.put_history_day("SN1", "2026-12-01", {"pv": series})
        storage.put_history_day("SN1", "2026-12-01", {"pv": series})  # overwrite, not duplicate
        local_first.flush()
        self.assertEqual(self._neon("SELECT COUNT(*) FROM device_history")[0][0], 1)

    def test_insert_or_ignore_and_percent_signs_translate(self):
        self.assertIn("ON CONFLICT DO NOTHING", local_first.to_postgres("INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)"))
        up = local_first.to_postgres("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)")
        self.assertIn("ON CONFLICT (key) DO UPDATE SET value = excluded.value", up)
        self.assertEqual(local_first.to_postgres("SELECT 1 WHERE a LIKE '50%' AND b = ?"), "SELECT 1 WHERE a LIKE '50%%' AND b = %s")

    def test_a_fresh_disk_is_refilled_from_neon_and_unsent_writes_are_never_wiped(self):
        storage.put_weather_cache("keep", {"v": 1})
        local_first.flush()
        # New deploy: empty local file.
        self.local_path.unlink()
        engine._outbox_ready.clear()
        engine._schema_ready = False
        storage.init_storage()
        self.assertIsNone(storage.get_weather_cache("keep"))
        self.assertTrue(local_first.hydrate())
        self.assertEqual(storage.get_weather_cache("keep")[0], {"v": 1})
        # A write that has not been sent yet must survive a pull attempt while Neon is down.
        storage.put_weather_cache("unsent", {"v": 2})
        with patch.object(engine, "_open_postgres", side_effect=RuntimeError("neon down")):
            self.assertFalse(local_first.hydrate())
        self.assertEqual(storage.get_weather_cache("unsent")[0], {"v": 2})
        self.assertGreater(local_first.pending_count(), 0)
        local_first.flush()  # Neon back
        self.assertEqual(local_first.pending_count(), 0)

    def test_a_write_made_while_the_pull_downloads_is_kept(self):
        storage.init_storage()
        real = engine._open_postgres

        def writes_meanwhile():
            conn = real()
            make = conn.cursor

            def cursor():
                if not storage.get_weather_cache("during"):
                    storage.put_weather_cache("during", {"v": 9})
                return make()
            conn.cursor = cursor
            return conn

        with patch.object(engine, "_open_postgres", writes_meanwhile):
            self.assertTrue(local_first.hydrate())
        self.assertEqual(storage.get_weather_cache("during")[0], {"v": 9})
        self.assertGreater(local_first.pending_count(), 0)  # still to be sent

    def test_only_a_disk_without_a_copy_waits_for_the_pull(self):
        storage.init_storage()
        self.assertFalse(local_first._has_copy())
        self.assertTrue(local_first.hydrate())
        self.assertTrue(local_first._has_copy())

    def test_neon_down_keeps_writes_queued_and_reads_working(self):
        with patch.object(engine, "_open_postgres", side_effect=RuntimeError("neon down")):
            storage.put_weather_cache("q", {"v": 3})
            self.assertEqual(local_first.flush(), 0)
            self.assertIn("neon down", local_first.status()["last_error"])
        self.assertEqual(storage.get_weather_cache("q")[0], {"v": 3})
        self.assertGreater(local_first.pending_count(), 0)


if __name__ == "__main__":
    unittest.main()
