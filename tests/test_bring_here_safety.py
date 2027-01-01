"""Bring here never writes a brought-over world over a world that's already on this PC
(found in a review on Jan 1: it restored with no safety backup into save folders that can be
a server's here, like VintagestoryData under the user's home)."""

import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import bring_here as bh  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class BringHereSafetyTests(unittest.TestCase):
    def _backup(self):
        outside = Path(tempfile.mkdtemp()) / "WorldData"
        (outside / "Saves").mkdir(parents=True)
        (outside / "Saves" / "world.dat").write_text("the old PC's world")
        old = engine(make_env([{"id": "a", "name": "Valley", "savePaths": [str(outside)]}])).manager
        mirror = Path(tempfile.mkdtemp()) / "copies"
        old.set_setting("backup_mirror_dir", str(mirror))
        old.backup_server_world("a")
        return mirror

    def _bring_into(self, m, mirror, folder):
        real = bh.plan

        def plan(*a, **k):
            p = real(*a, **k)
            p["external"] = {key: str(folder) for key in p["external"]}      # as a home folder would map
            return p
        e = bh.scan(m, str(mirror))["servers"][0]
        with mock.patch.object(bh, "plan", plan):
            return bh.bring(m, e, tempfile.mkdtemp(), progress=lambda s: None)

    def test_a_save_folder_a_server_here_uses_is_never_written_over(self):
        mirror = self._backup()
        mine = Path(tempfile.mkdtemp()) / "VintagestoryData"
        (mine / "Saves").mkdir(parents=True)
        (mine / "Saves" / "world.dat").write_text("this PC's world")
        m = engine(make_env([{"id": "here", "name": "Home world", "savePaths": [str(mine)]}])).manager
        with self.assertRaisesRegex(RuntimeError, "Home world here already keeps its world there"):
            self._bring_into(m, mirror, mine)
        self.assertEqual((mine / "Saves" / "world.dat").read_text(), "this PC's world")
        self.assertEqual([s["id"] for s in m.load_servers()], ["here"])       # nothing added

    def test_files_nobody_here_claims_are_kept_in_a_copy_first(self):
        mirror = self._backup()
        stray = Path(tempfile.mkdtemp()) / "VintagestoryData"
        (stray / "Saves").mkdir(parents=True)
        (stray / "Saves" / "world.dat").write_text("a world left from before")
        m = engine(make_env([])).manager
        res = self._bring_into(m, mirror, stray)
        self.assertEqual((stray / "Saves" / "world.dat").read_text(), "the old PC's world")
        kept = [b for b in (m.config_path.parent / "backups" / res["server_id"]).iterdir()
                if b.name.startswith("pre_restore_bring_")]
        self.assertEqual(len(kept), 1)
        with zipfile.ZipFile(kept[0]) as z:
            self.assertEqual(z.read("Saves/world.dat").decode(), "a world left from before")
        self.assertTrue(any("a copy was kept" in n for n in res["notes"]))

    def test_an_empty_folder_needs_no_copy(self):
        mirror = self._backup()
        empty = Path(tempfile.mkdtemp()) / "New"
        empty.mkdir()
        m = engine(make_env([])).manager
        res = self._bring_into(m, mirror, empty)
        self.assertFalse(any("a copy was kept" in n for n in res["notes"]))


if __name__ == "__main__":
    unittest.main()
