"""Faults found in the seventh review (Jan 1 night): game settings and start options."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import game_defaults as gd  # noqa: E402
from core import launch_catalog as lc  # noqa: E402
from core import quick_settings as qs  # noqa: E402


class TerrariaPlayersTests(unittest.TestCase):
    def _srv(self, args=""):
        return {"appId": "105600", "name": "T", "directory": "/srv/t", "port": 7777,
                "executable": "TerrariaServer.exe", "launchArgs": args}

    def test_a_config_file_keeps_its_own_limit(self):
        self.assertNotIn("players", gd.required(self._srv("-config serverconfig.txt"))[0])

    def test_one_limit_on_the_line_for_both_pages(self):
        s = self._srv()
        s["launchArgs"] = gd.required(s)[0]
        s["launchArgs"] = lc.write(s["launchArgs"], ("arg", "-maxplayers", " "), "16")
        self.assertEqual(qs.read_value(s, ("launch", "-players", " ")), "16")
        r = qs.write_value(s, ("launch", "-players", " "), "4", "int")
        s["launchArgs"] = r[1]
        self.assertIn("-maxplayers 4", s["launchArgs"])
        self.assertNotRegex(s["launchArgs"], r"(^|\s)-players\b")
        self.assertEqual(lc.read(s["launchArgs"], ("arg", "-maxplayers", " ")), "4")


class MinecraftNoguiTests(unittest.TestCase):
    def test_nogui_stays_with_other_options(self):
        from unittest import mock
        from core import minecraft as mc
        s = {"name": "M", "directory": r"C:\mc", "executable": "server.jar", "javaMemoryMB": 2048}
        with mock.patch.object(mc, "resolve_java", lambda srv: r"C:\Java\bin\java.exe"):
            self.assertTrue(mc.launch_command(s, r"C:\mc\server.jar", "--world survival", windows=True)
                            .endswith("--world survival nogui"))
            self.assertEqual(mc.launch_command(s, r"C:\mc\server.jar", "--nogui", windows=True).count("nogui"), 1)


class VRisingSettingsTests(unittest.TestCase):
    def test_settings_go_into_the_servers_own_folder(self):
        import json
        import os
        import tempfile
        d = tempfile.mkdtemp()
        tpl = os.path.join(d, "VRisingServer_Data", "StreamingAssets", "Settings")
        os.makedirs(tpl)
        json.dump({"Name": "V Rising Server", "Port": 9876}, open(os.path.join(tpl, "ServerHostSettings.json"), "w"))
        json.dump({"GameModeType": "PvP"}, open(os.path.join(tpl, "ServerGameSettings.json"), "w"))
        srv = {"appId": "1829350", "directory": d, "name": "V", "executable": "VRisingServer.exe"}
        srv["launchArgs"] = gd.required(srv)[0]
        qs.write_value(srv, ("json", "{vrising}", "Name"), "My VR", "text")
        own = os.path.join(d, "save-data", "Settings")
        self.assertEqual(json.load(open(os.path.join(own, "ServerHostSettings.json")))["Name"], "My VR")
        self.assertTrue(os.path.isfile(os.path.join(own, "ServerGameSettings.json")))
        self.assertEqual(json.load(open(os.path.join(tpl, "ServerHostSettings.json")))["Name"], "V Rising Server")


class SonsOfTheForestPortTests(unittest.TestCase):
    def test_second_server_gets_its_own_ports_and_clashes_are_seen(self):
        import json
        import os
        import sys as _s
        _s.path.insert(0, os.path.join(os.path.dirname(__file__)))
        from core import port_plan
        from test_engine import engine, make_env
        a = qs.first_json({"appId": "2465200", "name": "A", "port": 8766})
        b = qs.first_json({"appId": "2465200", "name": "B", "port": 8776})
        self.assertNotEqual((a["QueryPort"], a["BlobSyncPort"]), (b["QueryPort"], b["BlobSyncPort"]))
        m = engine(make_env([{"id": "a", "name": "A", "appId": "2465200", "port": 8766,
                              "launchArgs": "-userdatapath ud"},
                             {"id": "b", "name": "B", "appId": "2465200", "port": 8776,
                              "launchArgs": "-userdatapath ud"}])).manager
        for sid, port in (("a", 8766), ("b", 8776)):
            srv = m.get_server(sid)
            target = qs._resolve(srv, "{sotf}")
            cfg = dict(qs.first_json(dict(srv, port=port)), QueryPort=27016, BlobSyncPort=9700)
            os.makedirs(os.path.dirname(target), exist_ok=True)
            json.dump(cfg, open(target, "w"))
        self.assertTrue(port_plan.spec({"appId": "2465200"}))
        self.assertTrue(any(27016 in p["ports"] for p in port_plan.clash_pairs(m)), port_plan.clash_pairs(m))


class SourceTokenTests(unittest.TestCase):
    def test_cs2_token_field_writes_the_launch_option_and_is_hidden_on_the_web(self):
        from core import api_layer
        srv = {"appId": "730", "name": "CS", "directory": "/srv/cs2", "executable": "game/bin/win64/cs2.exe",
               "launchArgs": "-dedicated +map de_dust2"}
        self.assertIn("sv_setsteamaccount", [f[0] for f in qs.GAMES["source"]["fields"]])
        r = qs.write_value(srv, ("launch", "+sv_setsteamaccount", " "), "ABCDEF0123456789", "password")
        self.assertIn("+sv_setsteamaccount ABCDEF0123456789", r[1])
        self.assertNotIn("ABCDEF0123456789", api_layer.redact(r[1]))


class PalworldEmptyFileTests(unittest.TestCase):
    def test_an_empty_settings_file_gets_the_games_full_list(self):
        import os
        import tempfile
        d = tempfile.mkdtemp()
        open(os.path.join(d, "DefaultPalWorldSettings.ini"), "w").write(
            "[/Script/Pal.PalGameWorldSettings]\nOptionSettings=(Difficulty=None,ExpRate=1.000000,ServerName=\"Default\")\n")
        ini = os.path.join(d, "Pal", "Saved", "Config", "WindowsServer", "PalWorldSettings.ini")
        os.makedirs(os.path.dirname(ini))
        open(ini, "w").write("")
        srv = {"appId": "2394010", "directory": d, "name": "P", "launchArgs": ""}
        where = next(f[3] for f in qs.GAMES["2394010"]["fields"] if f[0] == "ServerName")
        qs.write_value(srv, where, "Tofu Pals", "text")
        text = open(ini).read()
        self.assertIn("ExpRate=1.000000", text)
        self.assertIn("Tofu Pals", text)


class SpaceEngineersPortTests(unittest.TestCase):
    def test_ports_are_on_the_ports_page_and_can_be_written(self):
        import os
        import tempfile
        from core import port_plan
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, "Content", "CustomWorlds", "Star System"))
        srv = {"id": "se", "appId": "298740", "name": "SE", "directory": d, "port": 27026,
               "launchArgs": "-console -path \"%s\"" % os.path.join(d, "Instance")}
        path = qs._resolve(srv, "{secfg}")
        self.assertTrue(qs._make_space_engineers_cfg(srv, path))
        rows = {r["role"]: r for r in port_plan.spec(srv)}
        self.assertEqual(port_plan.read_port(srv, rows["game"]["where"]), 27026)
        self.assertEqual(port_plan.read_port(srv, rows["steam"]["where"]), 8776)
        port_plan.write_port(srv, rows["game"]["where"], 27036)
        self.assertEqual(port_plan.read_port(srv, rows["game"]["where"]), 27036)


class OnePlayerLimitTests(unittest.TestCase):
    def test_satisfactory_quick_settings_follow_the_launch_option(self):
        import os
        import tempfile
        d = tempfile.mkdtemp()
        flag = "-ini:Game:[/Script/Engine.GameSession]:MaxPlayers"
        srv = {"appId": "1690800", "directory": d, "name": "S", "launchArgs": "-log -unattended %s=8" % flag}
        where = next(f[3] for f in qs.GAMES["1690800"]["fields"] if f[0] == "MaxPlayers")
        self.assertEqual(str(qs.read_value(srv, where)), "8")
        os.makedirs(os.path.join(d, "FactoryGame", "Saved", "Config", "WindowsServer"))
        qs.write_value(srv, where, "6", "int")
        self.assertIn("%s=6" % flag, srv.pop("_also_args"))

    def test_palworld_players_option(self):
        import tempfile
        d = tempfile.mkdtemp()
        srv = {"appId": "2394010", "directory": d, "name": "P", "launchArgs": "-port=8211 -players=16"}
        where = next(f[3] for f in qs.GAMES["2394010"]["fields"] if f[0] == "ServerPlayerMaxNum")
        self.assertEqual(str(qs.read_value(srv, where)), "16")
        r = qs.write_value(srv, where, "20", "int")
        self.assertIn("-players=20", r[1] if r[0] == "args" else srv.pop("_also_args"))

    def test_without_the_option_the_file_counts(self):
        srv = {"appId": "2394010", "directory": "/nowhere", "name": "P", "launchArgs": "-port=8211"}
        where = next(f[3] for f in qs.GAMES["2394010"]["fields"] if f[0] == "ServerPlayerMaxNum")
        self.assertIsNone(qs._line_wins(srv, where))


if __name__ == "__main__":
    unittest.main()
