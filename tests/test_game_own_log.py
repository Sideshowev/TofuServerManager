"""7 Days to Die writes its log to a file and prints next to nothing, so Tofu's console showed a few
lines about memory and no reason when the server kept closing (seen on a real server, Dec 24). Tofu now
names the log file on the launch line, copies it into its console while the game runs, knows a few of the
game's reasons, and stops restarting a server that never gets as far as letting players in."""

from __future__ import annotations

import os
import stat
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env, wait_for

GAME = '''#!%s
import sys, time
a = sys.argv[1:]
log = a[a.index("-logfile") + 1]
print("[UnityMemory] Configuration Parameters", flush=True)          # all the real game prints
with open(log, "w") as f:
    f.write("INF Starting 7 Days to Die\\n")
    f.flush()
    time.sleep(0.4)
    f.write("ERR Error parsing configfile: XmlException: Name cannot begin with the '&' character. Line 12\\n")
    f.flush()
    f.write("INF Shutting down")                                       # no line end: still has to arrive
print("[ALLOC_TYPETREE] Peak Large allocation bytes 0 B", flush=True)
sys.exit(0 if a[-1] == "-dedicated" else 9)
''' % sys.executable


class LaunchLineTests(unittest.TestCase):
    def _req(self, args):
        from core import game_defaults as gd
        srv = {"id": "s", "appId": "294420", "launchArgs": args, "directory": "/srv/7d"}
        out, notes = gd.required(srv)
        self.assertEqual(gd.required(dict(srv, launchArgs=out)), (out, []))     # settled after one go
        return out, notes

    def test_log_file_is_named_first_and_dedicated_stays_last(self):
        log = os.path.join("logs", "output_log_dedi.txt")
        out, notes = self._req("")
        self.assertEqual(out, "-logfile %s -quit -batchmode -nographics -configfile=serverconfig.xml -dedicated" % log)
        self.assertTrue(any("console shows it" in n for n in notes))
        out, _ = self._req("-batchmode -nographics -dedicated")
        self.assertTrue(out.startswith("-logfile ") and out.endswith(" -dedicated"), out)
        self.assertEqual(out.count("-dedicated"), 1)

    def test_an_owners_own_config_file_and_log_file_are_kept(self):
        out, _ = self._req("-quit -batchmode -nographics -configfile=mine.xml -dedicated")
        self.assertEqual(out.count("-configfile="), 1)                  # the default one used to be put in front
        self.assertIn("-configfile=mine.xml", out)
        out, _ = self._req("-configfile=mine.xml")
        self.assertEqual(out.count("-configfile="), 1)
        self.assertTrue(out.endswith(" -dedicated"), out)
        mine = '-logfile "D:\\My Logs\\7d.txt" -quit -batchmode -nographics -configfile=serverconfig.xml -dedicated'
        self.assertEqual(self._req(mine), (mine, []))
        from core import game_defaults as gd
        self.assertEqual(gd.own_log({"appId": "294420", "launchArgs": mine, "directory": "/srv/7d"}),
                         os.path.normpath("D:\\My Logs\\7d.txt"))
        self.assertEqual(gd.own_log({"appId": "294420", "launchArgs": self._req("")[0], "directory": "/srv/7d"}),
                         os.path.normpath("/srv/7d/logs/output_log_dedi.txt"))
        self.assertEqual(gd.own_log({"appId": "892970", "launchArgs": "-logfile x.txt", "directory": "/v"}), "")


class FollowerTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.d = Path(tempfile.mkdtemp(prefix="tofusm_follow_"))
        self.src, self.out = self.d / "game.txt", self.d / "console.log"

    def _f(self, **k):
        from core.game_log import Follower
        return Follower(str(self.src), str(self.out), **k)

    def _console(self):
        return self.out.read_text(encoding="utf-8") if self.out.exists() else ""

    def test_whole_lines_as_they_come_and_the_rest_at_the_end(self):
        t0 = time.time()
        self.src.write_text("old run\n")
        os.utime(self.src, (t0 - 60, t0 - 60))
        f = self._f(started=t0)
        self.assertEqual(f.copy(), 0)                              # last run's file: not copied
        self.src.write_text("one\ntw")
        os.utime(self.src, (t0 + 1, t0 + 1))
        f.copy()
        self.assertEqual(self._console(), "one\n")
        with open(self.src, "a") as fh:
            fh.write("o\nthree")
        f.copy()
        self.assertEqual(self._console(), "one\ntwo\n")
        f.finish()
        self.assertEqual(self._console(), "one\ntwo\nthree\n")

    def test_a_log_started_anew_is_read_from_its_top(self):
        t0 = time.time() - 5
        self.src.write_text("a long first line\nand another\n")
        f = self._f(started=t0)
        f.copy()
        self.src.write_text("fresh\n")
        f.copy()
        self.assertEqual(self._console(), "a long first line\nand another\nfresh\n")

    def test_taking_over_a_running_game_starts_at_the_end(self):
        t0 = time.time() - 5
        self.src.write_text("already shown\n")
        f = self._f(started=t0, from_end=True)
        f.copy()
        with open(self.src, "a") as fh:
            fh.write("new\n")
        f.copy()
        self.assertEqual(self._console(), "new\n")

    def test_runs_by_itself_until_told_the_game_ended(self):
        f = self._f(started=time.time() - 5, poll=0.05).start()
        self.src.write_text("hello\n")
        self.assertTrue(wait_for(lambda: "hello" in self._console(), timeout=5, step=0.05))
        with open(self.src, "a") as fh:
            fh.write("last words")
        f.finish()
        self.assertTrue(self._console().endswith("last words\n"))


@unittest.skipIf(os.name == "nt", "the stand-in game is a script that only starts by itself off Windows")
class RealStartTests(unittest.TestCase):
    def test_the_games_reason_reaches_the_console_and_the_crash_help(self):
        tmp = make_env([{"id": "sd", "name": "Zeds", "appId": "294420", "executable": "fake7d.py",
                         "launchArgs": "", "updateBeforeStart": False}])
        d = tmp / "sd"
        game = d / "fake7d.py"
        game.write_text(GAME)
        game.chmod(game.stat().st_mode | stat.S_IEXEC)
        (d / "logs").mkdir(exist_ok=True)
        (d / "logs" / "output_log_dedi.txt").write_text("OLD RUN LINE\n")
        m = engine(tmp).manager
        m.start_server("sd")
        self.assertTrue(wait_for(lambda: m._states.get("sd") == "crashed" or
                                 (m._read_registry("sd") or {}).get("state") == "crashed", timeout=20))
        args = m.get_server("sd")["launchArgs"]
        self.assertTrue(args.startswith("-logfile ") and args.endswith("-dedicated"), args)
        console = (d / "logs" / "tofusm-sd.log").read_text(encoding="utf-8")
        self.assertIn("ERR Error parsing configfile", console)
        self.assertIn("INF Shutting down\n", console)
        self.assertNotIn("OLD RUN LINE", console)
        self.assertIn("==== Tofu: added to this server's launch options", console)
        help_ = m.crash_help("sd", 0, 1)
        self.assertEqual(help_[0]["key"], "config_xml")
        self.assertIn("XmlException", help_[0]["line"])


class ReasonsTests(unittest.TestCase):
    def test_seven_days_reasons(self):
        from core.diagnose import explain
        cases = {
            "config_xml": "2026-12-24T15:00:01 0.512 EXC XmlException: Name cannot begin with the '&' character.",
            "mod_outdated": "ERR [MODS] HarmonyException: Patching exception in method ...",
            "world_missing": 'ERR GameWorld "Old Pregen 8k" not found',
        }
        for key, line in cases.items():
            self.assertEqual(explain(0, ["INF something", line, "[ALLOC_TYPETREE] ..."], {})[0]["key"], key, line)
        self.assertEqual(explain(0, ["MissingMethodException: Method not found: 'Void GameManager.Foo()'"],
                                 {})[0]["key"], "mod_outdated")

    def test_up_lines_from_the_games_log(self):
        from core.ready import READY_RX
        self.assertTrue(READY_RX.search("2026-12-24T15:02:11 71.4 INF StartGame done"))
        self.assertTrue(READY_RX.search("INF [Steamworks.NET] GameServer.LogOn successful, SteamID=9"))


class NeverUpTests(unittest.TestCase):
    def test_a_long_run_that_never_came_up_still_counts_as_a_failed_try(self):
        tmp = make_env([{"id": "s", "name": "S"}])
        m = engine(tmp).manager
        info = type("P", (), {"start_time": time.time() - 600})()
        self.assertTrue(m._run_counted_as_up("s", info, 600))          # a game Tofu can't read: as before
        m._write_registry("s", ready_known=True, ready_at=info.start_time - 5000)
        self.assertFalse(m._run_counted_as_up("s", info, 600))         # came up in the past, not this time
        self.assertTrue(m._run_counted_as_up("s", info, m.NEVER_UP_MINUTES * 60))
        m._write_registry("s", ready_at=info.start_time + 90)
        self.assertTrue(m._run_counted_as_up("s", info, 600))


if __name__ == "__main__":
    unittest.main()
