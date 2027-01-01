"""An ARK map that already runs outside Tofu isn't started a second time; another map of the same install is."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import outside_copy  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class SameMapTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "x", "name": "X"}])).manager
        folder = Path(self.m.config_path).parent / "ark"
        exe = folder / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"x")
        self.m.setup_ark_cluster(str(folder), "clu", ["The Island", "Scorched Earth"])
        self.island, self.scorched = [s for s in self.m.load_servers() if s.get("arkMap")]
        self.said = []
        self.m._emit = lambda event, sid, **kw: self.said.append(event)

    def check(self, srv, args):
        copy = {"pid": 9, "name": "ArkAscendedServer.exe", "parent": None}
        with mock.patch.object(outside_copy, "find", return_value=[copy]), \
             mock.patch.object(outside_copy, "command_line", return_value=args):
            self.m._outside_copy_check(srv)

    def args(self, srv):
        return list(self.m._resolve_executable(srv)[1])

    def test_the_same_map_is_refused(self):
        with self.assertRaisesRegex(RuntimeError, "already running outside Tofu"):
            self.check(self.island, self.args(self.island))

    def test_another_map_only_warns(self):
        self.check(self.scorched, self.args(self.island))
        self.assertEqual(self.said, ["port_warning"])

    def test_a_copy_that_cannot_be_read_only_warns(self):
        self.check(self.island, [])
        self.assertEqual(self.said, ["port_warning"])

    def test_same_server(self):
        cases = [
            (["TheIsland_WP?listen", "-Port=7777"], ["theisland_wp?listen?Port=7777"], True),
            (["TheIsland_WP?listen", "-Port=7777"], ["TheIsland_WP?listen", "-Port=7787"], False),
            (["TheIsland_WP?listen", "-Port=7777"], ["TheIsland_WP?listen", "-QueryPort=7777"], False),
            (["TheIsland_WP", "-Port=7777", "-AltSaveDirectoryName=One"],
             ["TheIsland_WP", "-Port=7777", "-AltSaveDirectoryName=Two"], False),
            (["TheIsland_WP", "-Port=7777", "-AltSaveDirectoryName=One"],
             ["TheIsland_WP", "-Port=7787", "-AltSaveDirectoryName=\"One\""], True),
            (["-batchmode"], ["-batchmode"], False),
        ]
        for mine, theirs, expected in cases:
            with self.subTest(mine=mine, theirs=theirs):
                self.assertEqual(outside_copy.same_server(mine, theirs), expected)

    def test_reading_a_command_line(self):
        self.assertEqual(outside_copy.command_line(0x7FFFFFF0), [])


if __name__ == "__main__":
    unittest.main()
