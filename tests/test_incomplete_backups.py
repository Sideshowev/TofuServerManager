"""A backup that misses something is never taken for a good one."""

import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import alerts, backup_mirror, backup_notes  # noqa: E402
from core.mods import ModManager  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

MISSING = {"zip_path": "x/b.zip", "warning": "This backup is missing 1 file"}


class IncompleteBackupTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.folder = backup_notes.folder(self.m, "a")
        self.folder.mkdir(parents=True, exist_ok=True)

    def zip(self, name, age, whole=True, reason="nightly"):
        p = self.folder / name
        p.write_bytes(b"z")
        at = time.time() - age
        os.utime(p, (at, at))
        backup_notes.record(self.folder, name, reason, whole)

    def test_the_list_says_it_is_incomplete(self):
        self.zip("good.zip", 100)
        self.zip("bad.zip", 50, whole=False)
        rows = {b["name"]: b for b in self.m.list_server_backups("a")}
        self.assertTrue(rows["bad.zip"]["missing"] is True)
        self.assertTrue(rows["good.zip"]["missing"] is False)
        self.assertEqual(rows["bad.zip"]["reason"], "Nightly, incomplete")
        self.assertEqual(rows["good.zip"]["reason"], "Nightly")
        self.assertEqual(backup_notes.describe({"missing": True}), "Incomplete")

    def test_an_update_says_so(self):
        with mock.patch.object(self.m, "backup_server_world", return_value=dict(MISSING)):
            saved, problems = self.m._backup_before_update(["a"])
            self.assertEqual(saved, {"a": "b.zip"})
            self.assertEqual(problems, ["Alpha: This backup is missing 1 file"])

    def test_an_update_alerts_about_its_backup(self):
        told = []
        a = alerts.AlertCenter(self.m, log=lambda s: None)
        a.notify = lambda kind, sid, title, text="", **k: told.append((kind, sid, text))
        with mock.patch.object(self.m, "_emit", side_effect=lambda event, sid, **info: a.on_event(event, sid, info)), \
             mock.patch.object(self.m, "backup_server_world", side_effect=OSError("the drive is full")):
            self.m._backup_before_update(["a"])
        self.assertEqual(len(told), 1)
        self.assertEqual(told[0][0], "backup_failed")
        self.assertEqual(told[0][1], "a")
        self.assertIn("the drive is full", told[0][2])
        self.assertIn("before the game update", told[0][2])

    def test_a_mod_change_does_not_trust_it(self):
        self.zip("bad.zip", 5, whole=False)
        mods = ModManager(self.m)
        with mock.patch.object(self.m, "backup_server_world", return_value=dict(MISSING)) as made:
            text = mods._before_change("a", True)
            made.assert_called_once()
            self.assertIn("missing 1 file", text)

    def test_a_mod_change_still_trusts_a_fresh_whole_one(self):
        self.zip("good.zip", 5)
        mods = ModManager(self.m)
        with mock.patch.object(self.m, "backup_server_world", return_value={"zip_path": "x/b.zip"}) as made:
            text = mods._before_change("a", True)
            self.assertIsNone(text)
            made.assert_not_called()

    def test_the_second_folder_gets_the_last_whole_one(self):
        self.zip("good.zip", 9000)
        for n in range(12):
            self.zip("bad%02d.zip" % n, 8000 - n * 100, whole=False)
        self.assertIn("good.zip", [p.name for p in backup_mirror.wanted(self.m, "a")])


if __name__ == "__main__":
    unittest.main()
