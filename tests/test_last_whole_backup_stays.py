"""Backups that miss the world never push out the last one that has it."""

import os
import shutil
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import backup_notes, nightly  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class LastWholeBackupStaysTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.saves = Path(tempfile.mkdtemp()) / "saves"
        self.put_back()
        servers = self.m.load_servers()
        servers[0]["savePaths"] = [str(self.saves)]
        self.m.save_servers(servers)
        self.at = time.time() - 50 * 3600

    def put_back(self):
        self.saves.mkdir(exist_ok=True)
        (self.saves / "world.db").write_bytes(b"x" * 9000)

    def unplug(self):
        shutil.rmtree(self.saves)

    def backup(self, keep=3):
        self.at += 3600
        stamp, real = "%d" % self.at, time.strftime     # each its own name, also within one second
        with mock.patch.object(time, "strftime",
                               side_effect=lambda f, *a: stamp if f == "%Y%m%d_%H%M%S" else real(f, *a)):
            r = self.m.backup_server_world("a", keep=keep)
        os.utime(r["zip_path"], (self.at, self.at))
        return r

    def with_world(self, folder=None):
        folder = folder or backup_notes.folder(self.m, "a")
        found = []
        for p in folder.glob("*.zip"):
            with zipfile.ZipFile(p) as z:
                if any(n.endswith("world.db") for n in z.namelist()):
                    found.append(p.name)
        return sorted(found)

    def test_the_last_whole_one_stays(self):
        first = Path(self.backup()["zip_path"]).name
        self.unplug()
        for _ in range(6):
            self.backup()
        self.assertEqual(self.with_world(), [first])
        folder = backup_notes.folder(self.m, "a")
        self.assertLessEqual(len(list(folder.glob("*.zip"))), 5)

    def test_it_goes_again_once_there_are_new_whole_ones(self):
        first = Path(self.backup()["zip_path"]).name
        self.unplug()
        self.backup()
        self.put_back()
        for _ in range(4):
            self.backup()
        self.assertNotIn(first, self.with_world())
        self.assertGreaterEqual(len(self.with_world()), 3)

    def test_the_second_folder_keeps_it_too(self):
        second = Path(tempfile.mkdtemp())
        real = self.m.get_setting

        def setting(key, default=None):
            return str(second) if key == "backup_mirror_dir" else real(key, default)

        with mock.patch.object(self.m, "get_setting", side_effect=setting):
            first = Path(self.backup()["zip_path"]).name
            os.utime(second / "a" / first, (self.at, self.at))
            self.unplug()
            for _ in range(6):
                self.backup()
            self.assertEqual(self.with_world(second / "a"), [first])

    def test_an_empty_backup_counts_as_missing(self):
        folder = Path(tempfile.mkdtemp())
        for n, whole in enumerate([True, False, False]):
            p = folder / ("b%d.zip" % n)
            p.write_bytes(b"z")
            os.utime(p, (1000 + n, 1000 + n))
            backup_notes.record(folder, p.name, "manual", whole)
        self.assertEqual(backup_notes.last_whole(folder, folder), {"b0.zip"})
        backup_notes.record(folder, "b2.zip", "manual", True)
        self.assertEqual(backup_notes.last_whole(folder, folder), {"b2.zip"})

    def test_the_nightly_restart_passes_the_warning_on(self):
        self.unplug()
        told = []

        def notify(title, text):
            told.append((title, text))

        with mock.patch.object(self.m, "is_running", return_value=True), \
             mock.patch.object(self.m, "stop_all"), \
             mock.patch.object(self.m, "warn_players"), \
             mock.patch.object(
                 self.m,
                 "backup_server_world",
                 return_value={
                     "warning": "This backup is missing 1 file",
                     "mirror_error": "no network",
                 },
             ), \
             mock.patch.object(nightly, "config", return_value={"days": 2, "warn": [], "backup": True}), \
             mock.patch.object(nightly, "plan", return_value={"bring_back": [], "sleeping": [], "reasons": {}}):
            nightly.run(
                self.m,
                notify=notify,
                log=lambda s: None,
                reboot=lambda: True,
            )
        text = "\n".join(x for t, x in told if "backup failed" in t)
        self.assertIn("Alpha: This backup is missing 1 file", text)
        self.assertIn("no network", text)


if __name__ == "__main__":
    unittest.main()
