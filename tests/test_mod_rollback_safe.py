"""Putting the old mods back after a crash never leaves a server without its mods."""

import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import mod_updates  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class RollbackTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.server = Path(self.m.get_server("a")["directory"])
        self.mods = self.server / "Mods"
        self.mods.mkdir()
        self.mod = self.mods / "big.jar"
        self.mod.write_text("old")
        snap = mod_updates.snapshot(self.m, "a", str(self.mods))
        self.mod.write_text("new")
        self.m._write_registry(
            "a",
            mod_rollback={
                "at": time.time(),
                "snapshot": snap,
                "folder": str(self.mods),
                "keys": [],
                "ids": [],
                "names": ["Big"],
                "done": False,
            },
        )
        self.told = []

    def crash(self):
        return mod_updates.on_crash(
            self.m, "a", notify=lambda title, text: self.told.append((title, text)), log=lambda s: None
        )

    def leftovers(self):
        return [p.name for p in self.server.iterdir() if ".tofu-" in p.name]

    def test_the_old_mods_come_back(self):
        self.assertTrue(self.crash())
        self.assertEqual(self.mod.read_text(), "old")
        self.assertEqual(self.leftovers(), [])
        aside = list(
            (Path(self.m.config_path).parent / "backups" / "a").glob("rolled-back-mods-*")
        )
        self.assertEqual(len(aside), 1)
        self.assertEqual((aside[0] / "big.jar").read_text(), "new")

    def test_a_full_drive_leaves_the_mods_as_they_were(self):
        def full(src, dst, **k):
            os.makedirs(dst)
            raise OSError(28, "No space left on device")

        with mock.patch.object(mod_updates.shutil, "copytree", full):
            self.assertFalse(self.crash())
        self.assertEqual(self.mod.read_text(), "new")
        self.assertEqual(self.leftovers(), [])
        self.assertEqual(len(self.told), 1)
        self.assertIn("Alpha", self.told[0][0])
        self.assertIn("No space left", self.told[0][1])
        self.assertIn("Big", self.told[0][1])

    def test_mods_in_use_are_left_as_they_were(self):
        snap_folder = self.m._read_registry("a")["mod_rollback"]["snapshot"]
        with mock.patch.object(
            mod_updates.os, "replace", side_effect=PermissionError(13, "in use")
        ), mock.patch.object(mod_updates.safe_write, "WAITS", ()):
            with self.assertRaises(OSError):
                mod_updates._put_back(snap_folder, str(self.mods), str(self.server / "aside"))
        self.assertEqual(self.mod.read_text(), "new")
        self.assertEqual(self.leftovers(), [])

    def test_a_folder_that_is_held_for_a_moment(self):
        real, tries = os.replace, []

        def held_once(src, dst):
            tries.append(src)
            if len(tries) == 1:
                raise PermissionError(13, "in use")
            return real(src, dst)
        snap_folder = self.m._read_registry("a")["mod_rollback"]["snapshot"]
        with mock.patch.object(mod_updates.os, "replace", held_once):
            mod_updates._put_back(snap_folder, str(self.mods), str(self.server / "aside"))
        self.assertEqual(self.mod.read_text(), "old")

    def test_old_mods_come_back_even_when_the_new_ones_cannot_be_kept_aside(self):
        with mock.patch.object(mod_updates.shutil, "move", side_effect=OSError(28, "full")):
            self.assertTrue(self.crash())
        self.assertEqual(self.mod.read_text(), "old")
        self.assertEqual(len(self.leftovers()), 1)
        self.assertIn(self.leftovers()[0], self.told[0][1])


if __name__ == "__main__":
    unittest.main()
