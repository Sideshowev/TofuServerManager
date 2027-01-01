"""Round 134: settings pages for games that had none, and Arma reading its settings file.

Fake install folders in temporary directories only - nothing here starts a real game server.
"""
import os
import shutil
import tempfile
import unittest

from core import game_defaults as G
from core import quick_settings as Q

NEW_PAGES = ("33905", "215350", "418480", "220070", "1512690", "2329680", "2584780", "3796810",
             "3937860", "3930080", "2533070", "1489630", "2227360", "374040", "2662210")
SAMPLE = {"text": "Tofu Test", "password": "pw12345", "int": "12"}


def _empty_file(path):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        return
    with open(path, "w", encoding="utf-8") as fh:
        if path.endswith(".json"):
            fh.write("{}")
        elif path.endswith(".xml"):
            fh.write('<?xml version="1.0" encoding="UTF-8"?>\n<data port="25565"/>\n')


class NewSettingsPagesTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_every_new_page_saves_and_reads_back_each_field(self):
        for app in NEW_PAGES:
            d = os.path.join(self.d, app)
            os.makedirs(d)
            srv = {"id": app, "appId": app, "directory": d, "name": "Tofu Test", "port": 7777}
            srv["launchArgs"] = G.required(srv)[0]
            Q.prepare(srv)
            self.assertEqual(Q.game_key(srv), app)
            for fkey, label, typ, where in Q.GAMES[app]["fields"]:
                if where[0] not in ("launch", "ark_url", "cfg") and len(where) > 1:
                    _empty_file(Q._resolve(srv, where[1]))
                value = SAMPLE.get(typ, "True") if isinstance(typ, str) else typ[0][0]
                res = Q.write_value(srv, where, value, typ if isinstance(typ, str) else "text")
                if res and res[0] == "args":
                    srv["launchArgs"] = res[1]
                self.assertEqual(str(Q.read_value(srv, where)).strip('"'), value, "%s %s" % (app, fkey))
            again, _ = G.required(srv)
            if app == "2227360":       # Plains of Pain: -config is added once its settings file is there
                srv["launchArgs"] = again
                again, _ = G.required(srv)
            self.assertEqual(again, srv["launchArgs"], app)         # the settings don't upset the start line

    def test_plains_of_pain_settings_from_its_default_file(self):
        os.makedirs(os.path.join(self.d, "configs"))
        with open(os.path.join(self.d, "configs", "default.json"), "w") as fh:
            fh.write('{"serverName": "x", "maxPlayers": 10}')
        Q.prepare({"appId": "2227360", "directory": self.d})
        srv = {"appId": "2227360", "directory": self.d}
        self.assertEqual(Q.read_value(srv, ("json", "configs/server.json", "maxPlayers")), "10")


class MapLineMaxPlayersTests(unittest.TestCase):
    def test_killing_floor_keeps_server_first(self):
        srv = {"appId": "215350", "port": 7707, "launchArgs": ""}
        res = Q.write_value(srv, ("ark_url", "MaxPlayers"), "10", "int")
        self.assertTrue(res[1].startswith("server KF-BioticsLab.rom?"), res[1])
        self.assertIn("MaxPlayers=10", res[1])
        self.assertNotIn("MaxPlayers=6", res[1])

    def test_chivalry_max_players_is_in_its_ini_not_the_map(self):
        # LinuxGSM's real PCServer-UDKGame.ini: [Engine.GameInfo] MaxPlayers=32
        where = [f for f in Q.GAMES["220070"]["fields"] if f[0] == "MaxPlayers"][0][3]
        self.assertEqual(where, ("ini", Q.CHIV_INI, "Engine.GameInfo", "MaxPlayers"))


class ArmaSettingsFileTests(unittest.TestCase):
    def test_arma_reads_the_file_tofu_writes(self):
        for app in ("233780", "33905", "33935"):
            d = tempfile.mkdtemp()
            try:
                srv = {"appId": app, "directory": d, "name": "Tofu Arma", "port": 2302, "launchArgs": ""}
                srv["launchArgs"] = G.required(srv)[0]
                self.assertIn("-config=server.cfg", srv["launchArgs"], app)
                self.assertIn("-port=2302", srv["launchArgs"], app)
                Q.prepare(srv)
                with open(os.path.join(d, "server.cfg")) as fh:
                    self.assertIn('hostname = "Tofu Arma";', fh.read())
                if app != "33935":
                    key = Q.game_key(srv)
                    Q.write_value(srv, Q.GAMES[key]["fields"][3][3], "40", "int")
                    self.assertEqual(Q.read_value(srv, ("cfg", "{config}", "maxPlayers")), "40")
                with open(os.path.join(d, "server.cfg"), "w") as fh:
                    fh.write("mine")
                Q.prepare(srv)
                with open(os.path.join(d, "server.cfg")) as fh:
                    self.assertEqual(fh.read(), "mine")        # the owner's file is never replaced
            finally:
                shutil.rmtree(d, ignore_errors=True)

    def test_an_owner_config_name_is_kept(self):
        args, _ = G.required({"appId": "233780", "port": 2302, "launchArgs": "-config=mine.cfg -port=2302"})
        self.assertEqual(args, "-config=mine.cfg -port=2302")


class PortalKnightsFolderTests(unittest.TestCase):
    def test_starts_where_its_config_is(self):
        d = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d, "dedicated_server"))
            exe = os.path.join(d, "dedicated_server", "pk_dedicated_server.exe")
            self.assertEqual(G.working_dir({"appId": "374040"}, exe, d), os.path.join(d, "dedicated_server"))
        finally:
            shutil.rmtree(d, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
