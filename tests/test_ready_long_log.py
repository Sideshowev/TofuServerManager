"""A game's "up" line is found however much it writes after it (fifth review, Jan 1): each look
read only the last 256 KB of the console, so 7 Days to Die with big mods was never marked up."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import ready  # noqa: E402

NOISE = "2027-01-01T01:00:01 72.0 WRN [XML] Patch for entityclasses.xml: xpath matched nothing %05d\n"


class FakeMgr:
    def __init__(self, d, started):
        self.d, self.reg = d, {"started_at": started}

    def _read_registry(self, sid):
        return dict(self.reg)

    def _write_registry(self, sid, **f):
        self.reg.update(f)

    def get_server(self, sid):
        return {"id": sid, "directory": self.d, "appId": "294420"}


class LongLogTests(unittest.TestCase):
    def _setup(self):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "logs"))
        return d, os.path.join(d, "logs", "tofusm-sd.log"), time.time() - 60

    def test_up_line_then_lots_before_the_first_look(self):
        d, p, started = self._setup()
        with open(p, "w") as f:
            f.write("==== Tofu: starting Zeds ====\n2027-01-01T01:00:00 71.4 INF StartGame done\n")
            f.write("2027-01-01T01:00:00 INF [Steamworks.NET] GameServer.LogOn successful, SteamID=9\n")
            for i in range(3000):
                f.write(NOISE % i)
        self.assertTrue(ready.note(FakeMgr(d, started), "sd", answered=False))

    def test_up_line_between_two_looks_then_lots(self):
        d, p, started = self._setup()
        m = FakeMgr(d, started + 1)
        with open(p, "w") as f:
            f.write("==== Tofu: starting Zeds ====\nloading\n")
        self.assertFalse(ready.note(m, "sd", answered=False))
        with open(p, "a") as f:
            f.write("2027-01-01T01:00:00 71.4 INF StartGame done\n")
            f.write("2027-01-01T01:00:00 INF [Steamworks.NET] GameServer.LogOn successful, SteamID=9\n")
            for i in range(3000):
                f.write(NOISE % i)
        self.assertTrue(ready.note(m, "sd", answered=False))

    def test_an_older_run_doesnt_count(self):
        d, p, started = self._setup()
        with open(p, "w") as f:
            f.write("==== Tofu: starting Zeds ====\n2027-01-01T01:00:00 71.4 INF StartGame done\n")
            f.write("2027-01-01T01:00:00 INF [Steamworks.NET] GameServer.LogOn successful, SteamID=9\n")
            f.write("==== Tofu: starting Zeds ====\nloading\n")
        self.assertFalse(ready.note(FakeMgr(d, started + 2), "sd", answered=False))


if __name__ == "__main__":
    unittest.main()
