"""A .bat start file that starts the game in its own window and ends (7 Days to Die's
startdedicated.bat): Tofu follows the game it left running instead of calling it a crash."""

import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import server_manager as SM  # noqa: E402
from test_engine import engine, make_env  # noqa: E402
from core import outside_copy  # noqa: E402


class BatHandoffTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_env([{"id": "sd", "name": "7 Days", "appId": "294420", "executable": "startdedicated.bat"}])
        (self.tmp / "sd" / "startdedicated.bat").write_text("start 7DaysToDieServer.exe\r\n")
        self.m = engine(self.tmp).manager
        self.game = self.tmp / "sd" / "7DaysToDieServer"
        shutil.copy2(os.path.realpath(sys.executable), self.game)
        self.procs = []
        self.bat = str(self.tmp / "sd" / "startdedicated.bat")
        self.m._resolve_executable = lambda srv: (self.bat, [])

    def tearDown(self):
        for p in self.procs:
            p.kill()
            p.wait()

    def _run(self, *args):
        p = subprocess.Popen([str(self.game), "-c", "import time; time.sleep(30)"] + list(args))
        self.procs.append(p)
        return p

    def _launcher(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])      # the .bat: ends at once
        self.procs.append(p)
        info = SM.ServerProcess("sd", "7 Days", proc=p)
        self.m.processes["sd"] = info
        return info

    def test_the_game_the_start_file_left_is_followed(self):
        info = self._launcher()
        game = self._run()
        info.wait(5)
        nxt = self.m._follow_handoff("sd", info)
        self.assertIsNotNone(nxt)
        self.assertEqual(nxt.pid, game.pid)
        self.assertIs(self.m.processes["sd"], nxt)
        self.assertTrue(nxt.is_alive)
        self.assertEqual(self.m._read_registry("sd").get("pid"), game.pid)
        self.assertIsNone(self.m._follow_handoff("sd", nxt))         # a taken-over game is never handed on

    def test_an_older_copy_or_a_long_run_is_never_taken(self):
        self._run()                                  # was already running before this start
        time.sleep(2.5)
        info = self._launcher()
        info.wait(5)
        self.assertIsNone(self.m._follow_handoff("sd", info))
        info2 = self._launcher()
        info2.start_time = time.time() - 600         # the start file ran for ten minutes: a real stop
        self._run()
        self.assertIsNone(self.m._follow_handoff("sd", info2))

    def test_two_left_behind_is_not_a_guess(self):
        info = self._launcher()
        self._run()
        self._run()
        info.wait(5)
        with mock.patch("builtins.print") as said:
            self.assertIsNone(self.m._follow_handoff("sd", info))
        self.assertIn("not guessing", " ".join(str(c) for c in said.call_args_list))

    def test_a_copy_left_running_outside_tofu_blocks_a_bat_start(self):
        game = self._run()
        srv = self.m.get_server("sd")
        found = []
        for _ in range(40):
            found = outside_copy.find(self.m, srv, self.bat)
            if found:
                break
            time.sleep(0.05)
        self.assertEqual([c["pid"] for c in found], [game.pid])

    def test_programs_of_another_server_inside_the_folder_dont_count(self):
        servers = self.m.load_servers()
        inner = self.tmp / "sd" / "Other"
        inner.mkdir()
        servers.append({"id": "o", "name": "Other", "directory": str(inner), "executable": "x"})
        self.m.save_servers(servers)
        other = inner / "OtherServer"
        shutil.copy2(os.path.realpath(sys.executable), other)
        p = subprocess.Popen([str(other), "-c", "import time; time.sleep(20)"])
        self.procs.append(p)
        time.sleep(0.5)
        self.assertEqual(outside_copy.game_programs(self.m, self.m.get_server("sd")), [])


if __name__ == "__main__":
    unittest.main()
