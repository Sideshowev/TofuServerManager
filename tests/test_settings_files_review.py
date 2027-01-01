"""Settings-file faults found in a review on Jan 1: Minecraft's server.properties without Java's
escapes, DayZ in a folder named cfg written Source-style, JSON in UTF-16 unreadable on the Settings tab."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import config_forms, java_props, quick_settings as Q  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class JavaPropsTests(unittest.TestCase):
    def test_round_trip(self):
        for v in ("Back\\slash: C:\\new \\o/", "hi §bblue", " leading", "a=b#c!d", "plain text", "日本"):
            self.assertEqual(java_props.unescape(java_props.escape(v)), v, v)
        self.assertEqual(java_props.unescape("A Minecraft Server\\: hi \\u00A7bblue"), "A Minecraft Server: hi §bblue")
        self.assertNotIn("\\u", java_props.escape("plain") )

    def test_quick_settings_motd(self):
        m = engine(make_env([{"id": "mc", "name": "MC", "executable": "server.jar", "launchArgs": "nogui"}])).manager
        d = Path(m.get_server("mc")["directory"])
        (d / "server.properties").write_text("motd=A Minecraft Server\\: hi \\u00A7bblue\nserver-port=25565\n")
        srv = m.get_server("mc")
        where = ("ini", "server.properties", None, "motd")
        self.assertEqual(Q.read_value(srv, where), "A Minecraft Server: hi §bblue")
        Q.write_value(srv, where, "Back\\slash: C:\\new §a", "text")
        raw = (d / "server.properties").read_text()
        self.assertIn("motd=Back\\\\slash\\: C\\:\\\\new \\u00A7a", raw)
        self.assertEqual(Q.read_value(srv, where), "Back\\slash: C:\\new §a")


class SettingsTabPropertiesTests(unittest.TestCase):
    def test_the_settings_tab_shows_and_saves_java_escapes(self):
        m = engine(make_env([{"id": "mc", "name": "MC", "executable": "server.jar", "launchArgs": "nogui"}])).manager
        d = Path(m.get_server("mc")["directory"])
        (d / "server.properties").write_text("motd=Tofu\\: \\u00A7bblue\nserver-port=25565\n")
        f = config_forms.form(m, "mc", "rel:server.properties")
        fields = {x["key"]: x for g in f["groups"] for x in g["fields"]}
        self.assertEqual(fields["motd"]["value"], "Tofu: §bblue")
        config_forms.save(m, "mc", "rel:server.properties", {fields["motd"]["id"]: "New: §a \\o/"})
        self.assertIn("motd=New\\: \\u00A7a \\\\o/", (d / "server.properties").read_text())


class CfgStyleTests(unittest.TestCase):
    def test_dayz_in_a_cfg_folder_gets_dayz_lines(self):
        m = engine(make_env([{"id": "dz", "name": "DayZ", "appId": "223350",
                              "launchArgs": "-config=cfg/serverDZ.cfg"}])).manager
        d = Path(m.get_server("dz")["directory"])
        (d / "cfg").mkdir()
        (d / "cfg" / "serverDZ.cfg").write_text('hostname = "Old";   // the name\nmaxPlayers = 60;\n')
        srv = m.get_server("dz")
        Q.write_value(srv, ("cfg", "{config}", "hostname"), 'Bob\'s "Best" Server', "text")
        Q.write_value(srv, ("cfg", "{config}", "maxPlayers"), 40, "int")
        text = (d / "cfg" / "serverDZ.cfg").read_text()
        self.assertIn('hostname = "Bob\'s \'Best\' Server";   // the name', text)
        self.assertIn("maxPlayers = 40;", text)


class JsonEncodingTests(unittest.TestCase):
    def test_utf16_json_opens_and_keeps_its_encoding(self):
        import tempfile
        import os
        path = os.path.join(tempfile.mkdtemp(), "settings.json")
        with open(path, "wb") as f:
            f.write('{\r\n  "serverName": "Café",\r\n  "maxCarSlots": 10\r\n}'.encode("utf-16"))
        data, strict, _t = config_forms._json_load(path)
        self.assertTrue(strict)
        self.assertEqual(data["serverName"], "Café")
        f = {"id": '["maxCarSlots"]'}
        config_forms._save_json(path, [(f, 12, "12")])
        raw = open(path, "rb").read()
        self.assertTrue(raw.startswith(b"\xff\xfe"))
        text = raw.decode("utf-16")
        self.assertIn('"maxCarSlots": 12', text)
        self.assertIn("\r\n", text)
        self.assertIn("Café", text)


class JsoncQuickSettingsTests(unittest.TestCase):
    def test_comments_stay(self):
        import tempfile
        import os
        d = tempfile.mkdtemp()
        path = os.path.join(d, "cfg.json")
        Path(path).write_text('{\n  // the name\n  "name": "Old",\n  "slots": 8,\n}\n')
        srv = {"id": "x", "directory": d}
        Q.write_value(srv, ("json", "cfg.json", "name"), "New name", "text")
        Q.write_value(srv, ("json", "cfg.json", "slots"), 12, "int")
        text = Path(path).read_text()
        self.assertIn("// the name", text)
        self.assertIn('"name": "New name"', text)
        self.assertIn('"slots": 12', text)
        self.assertEqual(Q.read_value(srv, ("json", "cfg.json", "name")), "New name")


class MoreReviewTests(unittest.TestCase):
    def test_unreal_2_and_3_ini_files_are_held_while_the_game_runs(self):
        for p in (r"C:\KF2\KFGame\Config\PCServer-KFGame.ini", r"C:\C\UDKGame\Config\PCServer-UDKGame.ini",
                  r"D:\RS2\ROGame\Config\ROGame.ini", r"D:\KF\System\KillingFloor.ini",
                  r"C:\ARK\ShooterGame\Saved\Config\WindowsServer\Game.ini"):
            self.assertTrue(config_forms.rewritten_on_exit(p), p)
        self.assertFalse(config_forms.rewritten_on_exit(r"C:\MC\server.properties"))

    def test_zomboid_ports_from_its_ini(self):
        from core import port_plan
        m = engine(make_env([{"id": "pz", "name": "PZ", "appId": "380870", "launchArgs": "-servername tofu"},
                             {"id": "gm", "name": "GMod", "appId": "4020", "launchArgs": "+maxplayers 8 -port 27015"}])).manager
        ini = Q._resolve(m.get_server("pz"), "{pzini}")
        Path(ini).parent.mkdir(parents=True, exist_ok=True)
        Path(ini).write_text("DefaultPort=27015\nUDPPort=27016\n")
        rows = {r["role"]: r["port"] for r in port_plan.rows(m, m.get_server("pz"))}
        self.assertEqual((rows["game"], rows["udp"]), (27015, 27016))
        self.assertTrue(port_plan.clash_pairs(m))


if __name__ == "__main__":
    unittest.main()
