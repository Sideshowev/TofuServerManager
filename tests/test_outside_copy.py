"""A server already running outside Tofu (old BaoBun program, a start.bat run by hand):
Tofu refuses to start a second copy that would close at once and look like a restart loop."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env  # noqa: E402
from core import outside_copy  # noqa: E402


class P:
    def __init__(self, pid, exe, name=None, ppid=None):
        self.pid = pid
        self.info = {"pid": pid, "exe": exe, "name": name or os.path.basename(exe), "ppid": ppid}


def env(servers=None):
    servers = servers or [{"id": "sd", "name": "7 Days", "executable": "7DaysToDieServer.exe", "appId": "294420"}]
    dirs = [(s.get("_dir") or s["id"], s["executable"]) for s in servers]
    tmp = make_env(servers)
    for d, exe in dirs:
        (tmp / d / exe).write_text("x")
    return engine(tmp).manager, tmp


class OutsideCopyTests(unittest.TestCase):
    def test_only_the_games_own_program_counts(self):
        srv = {"directory": "/games/sd"}
        self.assertTrue(outside_copy.applies(srv, "/games/sd/7DaysToDieServer.exe"))
        self.assertTrue(outside_copy.applies(srv, "/games/sd/bin/Server.exe"))
        self.assertFalse(outside_copy.applies(srv, "/games/sd-other/Server.exe"))
        self.assertFalse(outside_copy.applies(srv, "/games/sd/java.exe"))
        self.assertFalse(outside_copy.applies(srv, "/usr/bin/java"))
        self.assertFalse(outside_copy.applies({"directory": ""}, "/x/Server.exe"))

    def test_finds_copies_tofu_doesnt_own(self):
        m, tmp = env()
        srv = m.get_server("sd")
        exe = str(tmp / "sd" / "7DaysToDieServer.exe")
        procs = [P(101, exe, ppid=7), P(102, str(tmp / "other.exe")), P(os.getpid(), exe), P(103, exe)]
        with mock.patch.object(m, "_server_pid", lambda sid: 103), \
                mock.patch.object(outside_copy, "_parent_name", lambda ppid, ps: "BaoBunCP.exe" if ppid else None):
            found = outside_copy.find(m, srv, exe, processes=procs)
        self.assertEqual([c["pid"] for c in found], [101])        # 103 is Tofu's own, the other is another game
        text = outside_copy.message(srv, found)
        self.assertIn("already running outside Tofu", text)
        self.assertIn("BaoBunCP.exe", text)
        self.assertIn("process 101", text)

    def test_start_is_refused_with_plain_words(self):
        m, tmp = env()
        with mock.patch.object(outside_copy, "find", lambda mgr, srv, exe: [{"pid": 55, "name": "7DaysToDieServer.exe",
                                                                             "parent": "explorer.exe"}]), \
                mock.patch.object(m, "agent_available", lambda: False):
            with self.assertRaisesRegex(RuntimeError, "already running outside Tofu.*started by hand"):
                m.start_server("sd")
        self.assertFalse(m.is_running("sd"))
        self.assertNotEqual(m._states.get("sd"), "starting")        # not stuck as starting

    def test_shared_install_only_warns(self):
        m, tmp = env([{"id": "a", "name": "Island", "executable": "Game.exe", "_dir": "ark"},
                      {"id": "b", "name": "Center", "executable": "Game.exe", "_dir": "ark"}])
        said = []
        m._emit = lambda ev, sid, **kw: said.append((ev, kw.get("message")))
        with mock.patch.object(outside_copy, "find", lambda mgr, srv, exe: [{"pid": 9, "name": "Game.exe",
                                                                             "parent": None}]):
            m._outside_copy_check(m.get_server("a"))                  # no error
        self.assertTrue(any(ev == "port_warning" and "outside Tofu" in (t or "") for ev, t in said))

    def test_crash_help_names_the_outside_copy_first(self):
        m, tmp = env()
        with mock.patch.object(outside_copy, "find", lambda mgr, srv, exe: [{"pid": 7, "name": "7DaysToDieServer.exe",
                                                                             "parent": "BaoBunCP.exe"}]):
            found = m.crash_help("sd", 0, uptime=12)
            self.assertEqual(found[0]["key"], "outside_copy")
            later = m.crash_help("sd", 0, uptime=3600)      # after a long run it isn't the reason
            self.assertNotIn("outside_copy", [f.get("key") for f in later])

    def test_a_real_process_started_outside_tofu_is_seen(self):
        import shutil
        import subprocess
        import time
        m, tmp = env()
        exe = tmp / "sd" / "GameServer"
        shutil.copy2(os.path.realpath(sys.executable), exe)       # a game program in the server's folder
        srv = dict(m.get_server("sd"), executable=str(exe))
        p = subprocess.Popen([str(exe), "-c", "import time; time.sleep(20)"])
        try:
            found = []
            for _ in range(40):
                found = outside_copy.find(m, srv, str(exe))
                if found:
                    break
                time.sleep(0.05)
            self.assertEqual([c["pid"] for c in found], [p.pid])
        finally:
            p.kill()
            p.wait()


if __name__ == "__main__":
    unittest.main()
