"""A full drive never leaves a game with an empty settings file."""
import builtins
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import mods_enable, quick_settings  # noqa: E402

GAMEINFO = '"GameInfo"\n{\n\tSearchPaths\n\t{\n\t\tGame\tcsgo\n\t}\n}\n'


class _Full:
    """An open file on a drive without any room."""

    def __init__(self, f):
        self.f = f

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.f.close()

    def __getattr__(self, name):
        return getattr(self.f, name)

    def write(self, data):
        raise OSError(28, "No space left on device")


def full_drive():
    real_open, real_fdopen = builtins.open, os.fdopen

    def fake_open(p, mode="r", *a, **k):
        f = real_open(p, mode, *a, **k)
        return _Full(f) if "w" in mode else f

    def fake_fdopen(fd, mode="r", *a, **k):
        f = real_fdopen(fd, mode, *a, **k)
        return _Full(f) if "w" in mode else f
    return mock.patch.multiple(builtins, open=fake_open), mock.patch.object(os, "fdopen", fake_fdopen)


class FullDriveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def with_full_drive(self, fn, *args):
        a, b = full_drive()
        with a, b:
            with self.assertRaises(OSError):
                fn(*args)

    def cs2(self):
        csgo = self.dir / "game" / "csgo"
        (csgo / "addons" / "metamod").mkdir(parents=True)
        gi = csgo / "gameinfo.gi"
        gi.write_bytes(GAMEINFO.encode())
        return gi

    def test_cs2_keeps_its_gameinfo(self):
        gi = self.cs2()
        self.with_full_drive(mods_enable.cs2_gameinfo, {"directory": str(self.dir)})
        self.assertEqual(gi.read_bytes(), GAMEINFO.encode())

    def test_cs2_gets_its_line(self):
        gi = self.cs2()
        mods_enable.cs2_gameinfo({"directory": str(self.dir)})
        text = gi.read_bytes().decode()
        self.assertIn(mods_enable.CS2_LINE, text)
        self.assertNotIn("\r", text)

    def test_a_first_settings_file_is_made_again_after_a_full_drive(self):
        srv = {"id": "a", "name": "Alpha", "appId": "1874900", "directory": str(self.dir)}
        path = self.dir / "cfg" / "server.json"
        self.with_full_drive(quick_settings._make_first_json, srv, str(path))
        self.assertFalse(path.exists())
        self.assertTrue(quick_settings._make_first_json(srv, str(path)))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["game"]["name"], "Alpha")

    def test_factorio_too(self):
        srv = {"id": "a", "name": "Alpha", "directory": str(self.dir)}
        path = self.dir / "data" / "server-settings.json"
        self.with_full_drive(quick_settings._make_factorio_settings, srv, str(path))
        self.assertFalse(path.exists())
        self.assertTrue(quick_settings._make_factorio_settings(srv, str(path)))
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["name"], "Alpha")

    def test_nothing_is_left_behind(self):
        gi = self.cs2()
        self.with_full_drive(mods_enable.cs2_gameinfo, {"directory": str(self.dir)})
        self.assertEqual([p.name for p in gi.parent.iterdir() if p.name.endswith(".tmp")], [])


if __name__ == "__main__":
    unittest.main()
