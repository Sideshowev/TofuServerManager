"""The drive space alert covers every drive that matters, not only the ones with server folders."""

import collections
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import alerts  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

GB = 1024 ** 3
Usage = collections.namedtuple("Usage", "total used free")


@unittest.skipUnless(os.name == "nt", "drive letters")
class DriveSpaceTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Beta"}])).manager
        self.told = []
        self.a = alerts.AlertCenter(self.m, log=lambda s: None)
        self.a.notify = lambda kind, sid, title, text="", **k: self.told.append((kind, sid, title, text))

    def check(self, free, dirs=("X:\\a", "X:\\b"), tofu="X:\\Tofu\\servers.json", worlds=None):
        """Run a check_resources call and return the disk alerts that were sent."""
        # free: dict mapping drive letter (e.g. "X:") to free GB
        servers = [
            {"id": i, "name": n, "directory": d}
            for i, n, d in zip("ab", ("Alpha", "Beta"), dirs)
        ]
        self.asked = []

        def usage(p):
            drive = os.path.splitdrive(str(p))[0].upper()
            self.asked.append(drive)
            return Usage(1, 1, free.get(drive, 500) * GB)

        with mock.patch.object(self.m, "load_servers", return_value=servers), \
             mock.patch.object(self.m, "config_path", new=Path(tofu)), \
             mock.patch.object(self.m, "_backup_sources", side_effect=worlds or (lambda srv: [])), \
             mock.patch.object(alerts.os.path, "exists", return_value=True), \
             mock.patch.object(alerts.os.path, "isdir", return_value=True), \
             mock.patch.object(alerts.shutil, "disk_usage", side_effect=usage):
            self.a.check_resources([])

        return [e for e in self.told if e[0] == "disk"]

    def test_the_drive_with_the_worlds(self):
        r = self.check(
            {"W:": 1},
            worlds=lambda srv: [
                ("saves", "X:\\a\\saves"),
                ("_external/0", "W:\\AppData\\" + srv["id"]),
            ],
        )
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0][1], "drive:W:")
        self.assertIn("1.0 GB free on W:", r[0][2])
        self.assertIn("the worlds of Alpha, the worlds of Beta", r[0][3])

    def test_the_drive_with_the_backups(self):
        r = self.check({"T:": 2}, tofu="T:\\Tofu\\servers.json")
        self.assertEqual(len(r), 1)
        self.assertIn("Tofu and its backups", r[0][3])

    def test_each_drive_is_looked_at_once(self):
        r = self.check({}, dirs=("x:\\a", "X:\\b"))
        self.assertEqual(self.asked, ["X:"])
        self.assertEqual(r, [])       # only drives: this PC itself may be short of RAM

    def test_one_bad_server_does_not_hide_the_rest(self):
        def worlds(srv):
            if srv["id"] == "a":
                raise OSError("gone")
            return [("_external/0", "W:\\w")]

        r = self.check({"W:": 1}, worlds=worlds)
        self.assertEqual(len(r), 1)
        self.assertIn("Beta", r[0][3])

    def test_a_server_drive_still_counts(self):
        r = self.check({"X:": 3})
        self.assertEqual(len(r), 1)
        self.assertIn("It holds servers, Tofu and its backups.", r[0][3])     # each kind named once


if __name__ == "__main__":
    unittest.main()
