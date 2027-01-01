"""7 Days to Die set to start through its own startdedicated.bat (found in the fifth review on Jan 1):
the .bat starts the game in the background and then waits for a key press, so it never ended while
Tofu watched it. A crash went unseen, the game's log wasn't followed and every stop was forced.
Tofu now starts the game's program directly."""
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import game_defaults  # noqa: E402
from test_engine import engine  # noqa: E402


class SevenDaysBatTests(unittest.TestCase):
    def test_the_program_beside_the_bat_is_used(self):
        d = Path(tempfile.mkdtemp())
        (d / "startdedicated.bat").write_text("start 7DaysToDieServer.exe\r\npause\r\n")
        (d / "7DaysToDieServer.exe").write_text("")
        srv = {"appId": "294420", "directory": str(d)}
        self.assertEqual(game_defaults.seven_days_direct(srv, str(d / "startdedicated.bat")),
                         str(d / "7DaysToDieServer.exe"))
        self.assertEqual(game_defaults.seven_days_direct(srv, str(d / "7DaysToDieServer.exe")), "")
        self.assertEqual(game_defaults.seven_days_direct(dict(srv, appId="376030"),
                                                         str(d / "startdedicated.bat")), "")

    @unittest.skipIf(os.name == "nt", "the stand-in game is a script")
    def test_a_crash_is_seen_and_the_game_log_followed(self):
        tmp = Path(tempfile.mkdtemp())
        d = tmp / "sd"
        d.mkdir()
        game = d / "7DaysToDieServer.exe"
        game.write_text("#!%s\nimport sys, time\na = sys.argv[1:]\nlog = a[a.index('-logfile') + 1]\n"
                        "import os\nos.makedirs(os.path.dirname(log), exist_ok=True)\n"
                        "f = open(log, 'w'); f.write('INF StartGame done\\n'); f.flush(); time.sleep(1.5)\n"
                        "f.write('EXC the game crashed\\n'); f.flush(); sys.exit(1)\n" % sys.executable)
        game.chmod(0o755)
        bat = d / "startdedicated.bat"
        bat.write_text("#!/bin/sh\ncd \"$(dirname \"$0\")\"\n./7DaysToDieServer.exe -logfile x.txt &\nread x\n")
        bat.chmod(0o755)
        (tmp / "servers.json").write_text(json.dumps([{
            "id": "sd", "name": "Zeds", "type": "steamcmd", "appId": "294420", "directory": str(d),
            "executable": "startdedicated.bat", "launchArgs": "", "autoRestart": False,
            "updateBeforeStart": False}]))
        m = engine(tmp).manager
        self.assertIn(m.start_server("sd")["status"], ("started", "starting", "running"))
        try:
            end = time.time() + 15
            while time.time() < end and m.is_running("sd"):
                time.sleep(0.3)
            self.assertFalse(m.is_running("sd"), "the crash wasn't seen")
            time.sleep(1.5)
            console = (d / "logs" / "tofusm-sd.log").read_text()
            self.assertIn("started 7DaysToDieServer.exe directly", console)
            self.assertIn("StartGame done", console)
        finally:
            try:
                m.stop_server("sd", timeout=3)
            except Exception:
                pass


class SevenDaysQueryPortTests(unittest.TestCase):
    def test_the_player_count_asks_the_port_in_serverconfig(self):
        from unittest import mock
        import core.a2s as a2s
        tmp = Path(tempfile.mkdtemp())
        d = tmp / "sd"
        d.mkdir()
        (d / "serverconfig.xml").write_text('<?xml version="1.0"?>\n<ServerSettings>\n'
                                            '<property name="ServerPort" value="26910"/>\n</ServerSettings>\n')
        (tmp / "servers.json").write_text(json.dumps([{
            "id": "sd", "name": "Zeds", "type": "steamcmd", "appId": "294420", "directory": str(d), "port": 26900,
            "executable": "7DaysToDieServer.exe",
            "launchArgs": "-quit -batchmode -nographics -configfile=serverconfig.xml -dedicated"}]))
        m = engine(tmp).manager
        srv = m.get_server("sd")
        tried = []
        with mock.patch.object(a2s, "query_info", lambda h, p, timeout=1.0: tried.append(p)):
            m.plugin_for(srv).query_players(srv)
        self.assertIn(26910, tried)
        self.assertNotIn(26900, tried)


if __name__ == "__main__":
    unittest.main()
