"""Found in a review on Jan 1: the Settings tab rounded typed decimals to the file's old precision
(2.25 saved as 2.2), and an RCON port of two servers with RCON switched off blocked a start."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import config_forms, port_plan  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class DecimalTests(unittest.TestCase):
    def test_typed_digits_are_kept(self):
        for typed, old, want in (("2.25", "1.5", "2.25"), ("0.05", "1.0", "0.05"), ("0.0000001", "1.000000", "0.0000001"),
                                 ("2", "1.000000", "2.000000"), ("3", "2", "3"), ("0.001", "0.5", "0.001")):
            self.assertEqual(config_forms.coerce("float", typed, old)[1], want, (typed, old))


class SwitchedOffPortTests(unittest.TestCase):
    def _two(self, rcon: str):
        m = engine(make_env([{"id": "a", "name": "MC A", "executable": "server.jar", "launchArgs": "nogui"},
                             {"id": "b", "name": "MC B", "executable": "server.jar", "launchArgs": "nogui"}])).manager
        for sid, port in (("a", 25565), ("b", 25566)):
            d = Path(m.get_server(sid)["directory"])
            (d / "server.properties").write_text("server-port=%d\nenable-rcon=%s\nrcon.port=25575\nrcon.password=pw\n"
                                                 % (port, rcon))
        from core import rcon_config
        rcon_config.forget()
        m.is_running = lambda sid: sid == "a"
        return m

    def test_rcon_off_on_both_is_no_clash(self):
        m = self._two("false")
        self.assertEqual(port_plan.clash_pairs(m), [])
        self.assertEqual(port_plan.start_check(m, m.get_server("b"), check_os=False)["block"], [])

    def test_rcon_on_still_clashes(self):
        m = self._two("true")
        self.assertTrue(port_plan.clash_pairs(m))
        self.assertTrue(port_plan.start_check(m, m.get_server("b"), check_os=False)["block"])


if __name__ == "__main__":
    unittest.main()


class PickedPortTests(unittest.TestCase):
    def test_a_port_picked_inside_another_servers_block_is_refused(self):
        m = engine(make_env([{"id": "a", "name": "VH", "appId": "896660", "launchArgs": "-port 2456"},
                             {"id": "b", "name": "VH2", "appId": "896660", "launchArgs": "-port 2470"}])).manager
        with self.assertRaisesRegex(ValueError, "2457 is already used by VH"):
            port_plan.apply(m, "b", wanted={"game": 2457}, check_os=False)
        self.assertIn("-port 2470", m.get_server("b")["launchArgs"])
        port_plan.apply(m, "b", wanted={"game": 2480}, check_os=False)
        self.assertIn("-port 2480", m.get_server("b")["launchArgs"])


class SevenDaysDashboardTests(unittest.TestCase):
    def _two(self, enabled):
        m = engine(make_env([{"id": "a", "name": "7D A", "appId": "294420"},
                             {"id": "b", "name": "7D B", "appId": "294420"}])).manager
        for sid, port, tel in (("a", 26900, 8081), ("b", 26910, 8091)):
            d = Path(m.get_server(sid)["directory"])
            (d / "serverconfig.xml").write_text(
                '<?xml version="1.0"?>\n<ServerSettings>\n<property name="ServerPort" value="%d" />\n'
                '<property name="TelnetPort" value="%d" />\n<property name="WebDashboardEnabled" value="%s" />\n'
                '<property name="WebDashboardPort" value="8080" />\n</ServerSettings>\n' % (port, tel, enabled))
        return m

    def test_two_dashboards_on_8080_clash(self):
        m = self._two("true")
        self.assertTrue(any(8080 in p["ports"] for p in port_plan.clash_pairs(m)), port_plan.clash_pairs(m))

    def test_dashboards_switched_off_dont(self):
        self.assertEqual(port_plan.clash_pairs(self._two("false")), [])


class SharedFileTests(unittest.TestCase):
    def test_two_servers_reading_one_settings_file_are_not_moved_through_it(self):
        m = engine(make_env([{"id": "a", "name": "Pal1", "appId": "2394010", "launchArgs": "-port=8211", "_dir": "pal"},
                             {"id": "b", "name": "Pal2", "appId": "2394010", "launchArgs": "-port=8211", "_dir": "pal"}])).manager
        d = Path(m.get_server("a")["directory"])
        ini = d / "Pal" / "Saved" / "Config" / "WindowsServer" / "PalWorldSettings.ini"
        ini.parent.mkdir(parents=True)
        text = ('[/Script/Pal.PalGameWorldSettings]\nOptionSettings=(ServerName="x",RCONEnabled=True,'
                'RCONPort=25575,RESTAPIPort=8212)\n')
        ini.write_text(text)
        res = port_plan.fix_all(m, check_os=False)
        self.assertEqual(ini.read_text(), text)                     # the other server's file untouched
        self.assertTrue(any("also uses" in s["reason"] for s in res["skipped"]), res)
        self.assertEqual(res["moved"], [])
