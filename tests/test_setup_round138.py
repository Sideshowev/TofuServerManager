"""Round 138: every game's settings checked against real files - LinuxGSM's default config files
(GameServerManagers/Game-Server-Configs), its start settings, the Pelican eggs and each game's own
docs. The file text below is copied from those sources (secrets blanked). Fake install folders in
temporary directories only - no real game server runs.
"""
import os
import shutil
import tempfile
import unittest

from core import game_defaults as G
from core import port_plan as P
from core import quick_settings as Q

# barotraumagame.com/wiki/Serversettings.xml: "name" sets the server name; "ServerName" is only a
# copy of it ("any changes made to this value won't apply")
BAROTRAUMA = ('<?xml version="1.0" encoding="utf-8"?>\n<serversettings\n name="Server"\n ServerName="Server"\n'
              ' port="27015"\n queryport="27016"\n password=""\n MaxPlayers="10" />\n')
# LinuxGSM gsc/cmw/PCServer-UDKGame.ini (Chivalry: Medieval Warfare), first lines and the access block
CHIVALRY = ("[Engine.GameInfo]\nDefaultGame=AOC.AOCGame\nDefaultServerGame=AOC.AOCGame\nbAdminCanPause=false\n"
            "MaxPlayers=32\nGameDifficulty=1.000000\n\n[Engine.AccessControl]\nAdminPassword=\nGamePassword=\n")
# Rising Storm 2: server settings live in ROGame/Config/ROGame.ini (pingperfect knowledgebase 501)
RS2 = "[Engine.GameReplicationInfo]\nServerName=\n\n[Engine.AccessControl]\nAdminPassword=\nGamePassword=\n"


class RealFileTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _file(self, rel, text):
        path = os.path.join(self.d, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        return path

    def _field(self, key, fkey):
        return [f for f in Q.GAMES[key]["fields"] if f[0] == fkey][0][3]

    def test_barotrauma_name_is_the_attribute_the_game_reads(self):
        path = self._file("serversettings.xml", BAROTRAUMA)
        srv = {"appId": "1026340", "directory": self.d, "launchArgs": ""}
        where = Q.GAMES["1026340"]["fields"][0][3]
        Q.write_value(srv, where, "Tofu Sub", "text")
        text = open(path, encoding="utf-8").read()
        self.assertIn(' name="Tofu Sub"\n ServerName="Server"', text)
        self.assertEqual(Q.read_value(srv, where), "Tofu Sub")

    def test_chivalry_max_players_goes_in_the_game_info_block(self):
        path = self._file(Q.CHIV_INI, CHIVALRY)
        srv = {"appId": "220070", "directory": self.d, "launchArgs": ""}
        Q.write_value(srv, self._field("220070", "MaxPlayers"), "40", "int")
        text = open(path, encoding="utf-8").read()
        self.assertIn("bAdminCanPause=false\nMaxPlayers=40\nGameDifficulty", text)
        self.assertNotIn("MaxPlayers", G.required(srv)[0])

    def test_rising_storm_2_settings_go_in_rogame_ini(self):
        self.assertEqual(Q.RS2_INI, "ROGame/Config/ROGame.ini")
        path = self._file(Q.RS2_INI, RS2)
        srv = {"appId": "418480", "directory": self.d, "launchArgs": ""}
        Q.write_value(srv, self._field("418480", "ServerName"), "Tofu Jungle", "text")
        self.assertIn("[Engine.GameReplicationInfo]\nServerName=Tofu Jungle\n", open(path, encoding="utf-8").read())

    def test_stationeers_update_port_matches_the_games_own_file(self):
        # LinuxGSM gsc/st/setting.xml: <UpdatePort>27015</UpdatePort> <GamePort>27016</GamePort>
        rows = P.spec({"appId": "600760"})
        self.assertEqual([(r["role"], r["default"]) for r in rows], [("game", 27016), ("update", 27015)])
        args, _ = G.required({"appId": "600760", "name": "Moon", "port": 27016, "launchArgs": ""})
        self.assertIn("GamePort 27016 UpdatePort 27015", args)

    def test_plains_of_pain_names_its_settings_file(self):
        self._file("configs/default.json", '{"serverName": "My Server", "maxPlayers": 10, "port": 7777}')
        srv = {"appId": "2227360", "directory": self.d, "port": 7777, "launchArgs": ""}
        args, notes = G.required(srv)
        self.assertTrue(args.startswith("-batchmode -nographics -ignorecompilererrors"), args)
        self.assertEqual(G._value(args, "-config"), os.path.join(self.d, "configs", "server.json"))
        self.assertEqual(G.required(dict(srv, launchArgs=args))[0], args)
        # no settings file at all: nothing to name
        args, _ = G.required({"appId": "2227360", "directory": os.path.join(self.d, "none"), "port": 7777})
        self.assertNotIn("-config", args)

    def test_ddnet_settings_and_port_go_in_its_data_folder(self):
        # ddnet storage.cfg searches the user folder, then data/, then the current folder; the
        # release ships data/autoexec_server.cfg, so a copy next to the program is never read
        os.makedirs(os.path.join(self.d, "data"))
        open(os.path.join(self.d, "DDNet-Server.exe"), "w").close()
        srv = {"executable": "DDNet-Server.exe", "directory": self.d, "launchArgs": ""}
        Q.write_value(srv, self._field("ddnet", "sv_name"), "Tofu Race", "text")
        row = P.spec(srv)[0]
        P.write_row(srv, row, 8305)
        text = open(os.path.join(self.d, "data", "autoexec_server.cfg"), encoding="utf-8").read()
        self.assertIn("sv_name", text)
        self.assertIn("sv_port 8305", text)
        self.assertFalse(os.path.exists(os.path.join(self.d, "autoexec_server.cfg")))

    def test_myth_of_empires_gets_its_map_and_server_options(self):
        # Pelican egg: MOEServer.exe {{MAP_NAME}} -game -server -DataLocalFile -NotCheckServerSteamAuth
        # -LOCALLOGTIMES -PrivateServer ... -Port= -QueryPort=  (map LargeTerrain_Central_Main)
        args, _ = G.required({"appId": "1794810", "port": 11888, "launchArgs": ""})
        self.assertTrue(args.startswith("LargeTerrain_Central_Main -game -server -DataLocalFile "
                                        "-NotCheckServerSteamAuth -LOCALLOGTIMES -PrivateServer"), args)
        self.assertIn("-Port=11888", args)
        rows = P.spec({"appId": "1794810"})
        self.assertEqual([(r["role"], r["default"]) for r in rows], [("game", 11888), ("query", 12888)])
        srv = {"appId": "1794810", "port": 11888, "launchArgs": args}
        res = Q.write_value(srv, self._field("1794810", "SessionName"), "Tofu Isles", "text")
        self.assertEqual(res[0], "args")
        self.assertIn('-SessionName="Tofu Isles"', res[1])
        self.assertEqual(G.required(dict(srv, launchArgs=res[1]))[0].split()[0], "LargeTerrain_Central_Main")
        # the owner's own map stays first
        args, _ = G.required({"appId": "1794810", "port": 11888, "launchArgs": "DesertMap_Main -Port=11888"})
        self.assertTrue(args.startswith("DesertMap_Main -game -server"), args)

    def test_sunkenland_says_it_needs_a_world_first(self):
        srv = {"appId": "2667530", "port": 25000, "launchArgs": ""}
        self.assertIn("-worldGuid", G.start_blocker(srv))
        self.assertIn("-worldGuid", G.FIRST_NEEDS["2667530"])
        args, _ = G.required(srv)
        self.assertTrue(args.startswith("-nographics -batchmode"), args)
        srv["launchArgs"] = args + " -worldGuid 11223344-5566-7788-99aa-bbccddeeff00"
        self.assertEqual(G.start_blocker(srv), "")

    def test_garrys_mod_starts_on_its_own_map(self):
        # wiki.facepunch.com: srcds.exe -console +gamemode sandbox +map gm_construct
        self._file("garrysmod/gameinfo.txt", '"GameInfo" {}')
        for m in ("gm_flatgrass", "gm_construct"):
            self._file("garrysmod/maps/%s.bsp" % m, "")
        args, _ = G.required({"appId": "4020", "executable": "srcds.exe", "directory": self.d,
                              "port": 27015, "launchArgs": ""})
        self.assertEqual(G._value(args, "+map"), "gm_construct")
        self.assertEqual(G._value(args, "-game"), "garrysmod")

    def test_eco_runs_without_its_own_window(self):
        # LinuxGSM ecoserver/_default.cfg: startparameters="-nogui ..."
        args, _ = G.required({"appId": "739590", "port": 3000, "launchArgs": ""})
        self.assertIn("-nogui", args.split())
        old = "-batchmode -nographics"
        self.assertIn("-nogui", G.required({"appId": "739590", "launchArgs": old})[0].split())


if __name__ == "__main__":
    unittest.main()
