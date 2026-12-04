"""A viewer's own details for a comparison plant must show for them and never touch the owner's record."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import storage


class ViewerOverrideTest(unittest.TestCase):
    def test_override_is_private_to_the_viewer(self):
        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, {}, clear=True):
            with (
                patch.object(storage, "SQLITE_PATH", Path(root) / "t.db"),
                patch.object(storage, "DATA_DIR", Path(root)),
                patch.object(storage, "_schema_ready", False),
                patch.object(storage, "load_project_env"),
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
