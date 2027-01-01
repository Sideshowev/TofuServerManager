"""7 Days to Die faults found in a review on Jan 1: a new server that loads for minutes and
closes was restarted for ever; a backup's saveworld counted as a typed stop; settings inside
<!-- --> were read as real (so the world was never backed up)."""

import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env  # noqa: E402

STOCK = '''<?xml version="1.0"?>
<ServerSettings>
\t<property name="ServerName" value="My Game Host" />
\t<!-- <property name="UserDataFolder" value="absolute path" /> -->
\t<!--
\t<property name="SaveGameFolder" value="absolute path" />
\t-->
\t<property name="ServerPort" value="26900" />
</ServerSettings>
'''


class SevenDaysReviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_env([{"id": "sd", "name": "7 Days", "appId": "294420"}])
        self.m = engine(self.tmp).manager
        self.d = Path(self.m.get_server("sd")["directory"])
        (self.d / "serverconfig.xml").write_text(STOCK)

    def test_a_new_server_that_never_came_up_uses_up_its_tries(self):
        info = type("P", (), {"start_time": time.time() - 400})()
        self.assertFalse(self.m._run_counted_as_up("sd", info, 400))   # never seen ready, but 7DTD has a line
        self.m._write_registry("sd", ready_at=info.start_time + 200)
        self.assertTrue(self.m._run_counted_as_up("sd", info, 400))

    def test_saveworld_isnt_a_stop_but_shutdown_is(self):
        srv = self.m.get_server("sd")
        self.assertFalse(self.m._is_quit_command(srv, "saveworld"))
        self.assertTrue(self.m._is_quit_command(srv, "shutdown"))
        self.assertFalse(self.m._note_console_stop("sd", srv, "saveworld"))

    def test_a_stop_while_the_world_loads_waits_for_it_then_saves(self):
        from unittest import mock
        info = type("P", (), {"start_time": time.time() - 30, "is_alive": True, "proc": object()})()
        sent, polls = [], []
        srv = self.m.get_server("sd")

        def note(mgr, sid, answered):          # the game prints StartGame done on the third look
            polls.append(1)
            if len(polls) == 3:
                self.m._write_registry("sd", ready_at=time.time(), ready_known=True)
        with mock.patch("core.ready.note", note), mock.patch.object(time, "sleep", lambda s: None), \
                mock.patch.object(self.m, "_request_graceful_stop", lambda s, i: sent.append(1) or True):
            self.assertTrue(self.m._stop_once_loaded("sd", srv, info, 120))
        self.assertEqual((len(polls), len(sent)), (3, 1))
        self.m._write_registry("sd", ready_at=info.start_time + 5)      # it was up already: no waiting
        self.assertFalse(self.m._stop_once_loaded("sd", srv, info, 120))

    def test_commented_settings_are_not_settings(self):
        from core import save_places, config_forms, quick_settings
        with unittest.mock.patch.object(save_places, "appdata", lambda: "/appdata"):
            got = save_places._seven_days(str(self.d), "")
        self.assertEqual([Path(p) for p in got], [Path("/appdata") / "7DaysToDie" / "Saves"])
        keys = [e["key"] for e in config_forms.scan(STOCK.splitlines(), "xmlprop")]
        self.assertEqual(keys, ["ServerName", "ServerPort"])

    def test_a_random_world_goes_into_backups_with_its_save(self):
        from core import save_places
        app = Path(tempfile.mkdtemp())
        (app / "7DaysToDie" / "Saves" / "East Nikazohi Territory" / "MyGame").mkdir(parents=True)
        (app / "7DaysToDie" / "GeneratedWorlds" / "East Nikazohi Territory").mkdir(parents=True)
        (app / "7DaysToDie" / "GeneratedWorlds" / "Old Unused World").mkdir(parents=True)
        with unittest.mock.patch.object(save_places, "appdata", lambda: str(app)):
            got = save_places._seven_days(str(self.d), "")
        self.assertEqual(got, [str(app / "7DaysToDie" / "Saves"),
                               str(app / "7DaysToDie" / "GeneratedWorlds" / "East Nikazohi Territory")])

    def test_the_quick_setting_reader_and_writer_use_the_live_line(self):
        from core import quick_settings as Q
        path = self.d / "serverconfig.xml"
        path.write_text(STOCK.replace("<!-- <property", '<!-- <property name="ServerPort" value="1" /> <property'))
        srv = self.m.get_server("sd")
        where = ("xml_prop", "serverconfig.xml", "ServerPort")
        self.assertEqual(Q.read_value(srv, where), "26900")
        r = Q.write_value(srv, where, "27000", "int")
        text = path.read_text()
        self.assertIn('<property name="ServerPort" value="27000" />', text, r)
        self.assertIn('<!-- <property name="ServerPort" value="1" />', text)

if __name__ == "__main__":
    unittest.main()
