"""A viewer's own details for a comparison plant must show for them and never touch the owner's record."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import storage
from storage import engine


class ViewerOverrideTest(unittest.TestCase):
    def test_override_is_private_to_the_viewer(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {}, clear=True):
            with (
                patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"),
                patch.object(engine, "DATA_DIR", Path(root)),
                patch.object(engine, "_schema_ready", False),
                patch.object(engine, "load_project_env"),
            ):
                storage.init_storage()
                conn = storage._connect()
                cur = conn.cursor()
                cur.execute("INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at, workspace_id) VALUES ('p1','Plant','k-12345678','https://x.test',3.66,1,'2026-12-01','ownerws')")
                cur.execute("INSERT INTO user_plant_links (workspace_id, account_id, role, alias_name, is_primary, sort_order, created_at) VALUES ('viewerws','p1','viewer',NULL,0,1,'2026-12-01')")
                conn.commit()
                conn.close()

                tok = storage.workspace_id.set("viewerws")
                try:
                    self.assertTrue(storage.set_link_overrides("p1", site_meta={"tiltDeg": 12, "facingDeg": 214}, dc_capacity_kwp=3.9))
                    mine = storage.list_stored_accounts()[0]
                    self.assertFalse(mine.can_edit)
                    self.assertEqual(mine.dc_capacity_kwp, 3.9)
                    self.assertEqual((mine.site_meta or {}).get("tiltDeg"), 12)
                finally:
                    storage.workspace_id.reset(tok)

                tok = storage.workspace_id.set("ownerws")
                try:
                    theirs = storage.list_stored_accounts()[0]
                    self.assertEqual(theirs.dc_capacity_kwp, 3.66)
                    self.assertFalse((theirs.site_meta or {}).get("tiltDeg"))
                finally:
                    storage.workspace_id.reset(tok)


if __name__ == "__main__":
    unittest.main()


class SharedDetailsTest(unittest.TestCase):
    """Details any linked user enters for a plant nobody described are shared; the owner's always win."""

    def _setup(self, root, owner_dc):
        conn = storage._connect()
        cur = conn.cursor()
        cur.execute("INSERT INTO accounts (id, name, api_key, base_url, dc_capacity_kwp, sort_order, created_at, workspace_id) VALUES ('p1','Plant','k-12345678','https://x.test',?,1,'2026-12-01','ownerws')", (owner_dc,))
        for ws in ("viewerA", "viewerB"):
            cur.execute("INSERT INTO user_plant_links (workspace_id, account_id, role, alias_name, is_primary, sort_order, created_at) VALUES (?,'p1','viewer',NULL,0,1,'2026-12-01')", (ws,))
        conn.commit()
        conn.close()

    def _ctx(self, root):
        return (
            patch.dict(os.environ, {}, clear=True),
            patch.object(engine, "SQLITE_PATH", Path(root) / "t.db"),
            patch.object(engine, "DATA_DIR", Path(root)),
            patch.object(engine, "_schema_ready", False),
            patch.object(engine, "load_project_env"),
        )

    def _as(self, ws, fn):
        tok = storage.workspace_id.set(ws)
        try:
            return fn()
        finally:
            storage.workspace_id.reset(tok)

    def test_gap_is_shared_then_locked_for_others(self):
        with tempfile.TemporaryDirectory() as root:
            a, b, c, d, e = self._ctx(root)
            with a, b, c, d, e:
                storage.init_storage()
                self._setup(root, None)
                self.assertEqual(self._as("viewerA", lambda: storage.contribute_plant_details("p1", site_meta={"tiltDeg": 12}, dc_capacity_kwp=3.9)), "shared")
                # Everyone linked, including the (unclaimed) owner side, now sees it, labelled as another user's.
                for ws in ("viewerB", "ownerws"):
                    acc = self._as(ws, lambda: storage.list_stored_accounts()[0])
                    self.assertEqual(acc.dc_capacity_kwp, 3.9)
                    self.assertEqual(acc.dc_source, "community")
                    self.assertEqual((acc.site_meta or {}).get("tiltDeg"), 12)
                # Someone else editing within a day is kept private, not shared.
                self.assertEqual(self._as("viewerB", lambda: storage.contribute_plant_details("p1", site_meta=None, dc_capacity_kwp=4.4)), "locked")
                mine = self._as("viewerB", lambda: storage.list_stored_accounts()[0])
                self.assertEqual((mine.dc_capacity_kwp, mine.dc_source), (4.4, "mine"))
                self.assertEqual(self._as("viewerA", lambda: storage.list_stored_accounts()[0]).dc_capacity_kwp, 3.9)

    def test_owner_value_wins_and_viewer_stays_private(self):
        with tempfile.TemporaryDirectory() as root:
            a, b, c, d, e = self._ctx(root)
            with a, b, c, d, e:
                storage.init_storage()
                self._setup(root, 3.66)
                self.assertEqual(self._as("viewerA", lambda: storage.contribute_plant_details("p1", site_meta=None, dc_capacity_kwp=9.9)), "private")
                self.assertEqual(self._as("viewerB", lambda: storage.list_stored_accounts()[0]).dc_capacity_kwp, 3.66)
                self.assertEqual(self._as("ownerws", lambda: storage.list_stored_accounts()[0]).dc_source, "owner")

    def test_not_linked_returns_none(self):
        with tempfile.TemporaryDirectory() as root:
            a, b, c, d, e = self._ctx(root)
            with a, b, c, d, e:
                storage.init_storage()
                self._setup(root, None)
                self.assertIsNone(self._as("stranger", lambda: storage.contribute_plant_details("p1", site_meta=None, dc_capacity_kwp=5)))


class MountingMetaTest(unittest.TestCase):
    def test_mounting_is_kept_only_when_valid(self):
        self.assertEqual(storage.normalize_site_meta({"mounting": "flush"}), {"mounting": "flush"})
        self.assertEqual(storage.normalize_site_meta({"mounting": "Frame", "slopePreset": "medium"}).get("mounting"), "frame")
        self.assertIsNone(storage.normalize_site_meta({"mounting": "roof-top"}))


class OwnerReviewTest(SharedDetailsTest):
    """The owner sees what others suggested and can accept it (everyone then follows the owner) or dismiss it."""

    def test_accept_and_dismiss(self):
        with tempfile.TemporaryDirectory() as root:
            a, b, c, d, e = self._ctx(root)
            with a, b, c, d, e:
                storage.init_storage()
                self._setup(root, None)
                self.assertIsNone(self._as("ownerws", lambda: storage.list_stored_accounts()[0]).suggestion)
                self._as("viewerA", lambda: storage.contribute_plant_details("p1", site_meta={"tiltDeg": 12, "facingDeg": 200}, dc_capacity_kwp=3.9))
                sug = self._as("ownerws", lambda: storage.list_stored_accounts()[0]).suggestion
                self.assertEqual({f["key"] for f in sug["fields"]}, {"tiltDeg", "facingDeg", "facingCardinal", "dcCapacityKwp"})
                # Viewers never see the owner's review prompt.
                self.assertIsNone(self._as("viewerB", lambda: storage.list_stored_accounts()[0]).suggestion)
                # Only the owner can answer.
                self.assertFalse(self._as("viewerA", lambda: storage.resolve_community_suggestion("p1", "accept")))
                self.assertTrue(self._as("ownerws", lambda: storage.resolve_community_suggestion("p1", "accept")))
                acc = self._as("ownerws", lambda: storage.list_stored_accounts()[0])
                self.assertIsNone(acc.suggestion)
                self.assertEqual((acc.dc_capacity_kwp, acc.dc_source, acc.site_source), (3.9, "owner", "owner"))

    def test_dismiss_discards_the_suggestion(self):
        with tempfile.TemporaryDirectory() as root:
            a, b, c, d, e = self._ctx(root)
            with a, b, c, d, e:
                storage.init_storage()
                self._setup(root, None)
                self._as("viewerA", lambda: storage.contribute_plant_details("p1", site_meta={"tiltDeg": 12}, dc_capacity_kwp=3.9))
                self.assertTrue(self._as("ownerws", lambda: storage.resolve_community_suggestion("p1", "dismiss")))
                for ws in ("ownerws", "viewerB"):
                    acc = self._as(ws, lambda: storage.list_stored_accounts()[0])
                    self.assertIsNone(acc.suggestion)
                    self.assertIsNone(acc.dc_capacity_kwp)
