"""Round 133: every game's setup matches how its server really installs and starts.

Checked against each game's own server guide, its Steam launch settings or LinuxGSM.
Fake servers in temporary folders only - nothing here starts a real game server.
"""
import os
import re
import shutil
import tempfile
import unittest
import zipfile

from core import game_defaults as G
from core import port_plan as P
from core import quick_settings as Q
from core.game_catalog import GAME_PRESETS, RETIRED


def _srv(name, preset, directory="", **extra):
    s = {"id": "t-" + re.sub(r"\W", "", name)[:20], "name": "Tofu Test", "appId": preset.get("appId"),
         "type": preset.get("type"), "executable": preset.get("executable") or "",
         "port": preset.get("port") or 27015, "launchArgs": preset.get("args") or "", "directory": directory}
    s.update(extra)
    return s


class CatalogTests(unittest.TestCase):
    def test_retired_games_are_gone(self):
        for name in RETIRED:
            self.assertNotIn(name, GAME_PRESETS, name)
        self.assertIn("Pavlov", RETIRED)
        self.assertTrue(all(RETIRED.values()))          # each one says why

    def test_fixed_programs_app_ids_and_ports(self):
        want = {
            "Contagion": ("293030", "contagionds.exe", 27015),
            "The Front": ("2612550", "ProjectWar/Binaries/Win64/TheFrontServer.exe", 5001),
            "Astro Colony": ("2662210", "AstroColonyServer.exe", None),
            "Serious Sam Classics: Revolution": ("227780", "Bin/DedicatedServer.exe", None),
            "Arma 3": (None, "arma3server_x64.exe", None),
            "Euro Truck Simulator 2": (None, "bin/win_x64/eurotrucks2_server.exe", 27015),
            "Killing Floor": (None, "System/UCC.exe", 7707),
            "Stationeers": (None, None, 27016),
            "Enshrouded": (None, None, 15637),
            "Unturned": (None, "Unturned.exe", None),
            "ASTRONEER": (None, "AstroServer.exe", None),
            "American Truck Simulator": (None, "bin/win_x64/amtrucks_server.exe", 27015),
        }
        for name, (app, exe, port) in want.items():
            p = GAME_PRESETS[name]
            if app:
                self.assertEqual(str(p["appId"]), app, name)
            if exe:
                self.assertEqual(p["executable"].replace("\\", "/"), exe, name)
            if port:
                self.assertEqual(p["port"], port, name)


class EveryGameLaunchLineTests(unittest.TestCase):
    """The launch line Tofu really starts each game with (what required() fills in)."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_every_game_gets_a_finished_line_and_nothing_twice(self):
        checked = 0
        for name, preset in GAME_PRESETS.items():
            if not preset.get("executable"):
                continue
            srv = _srv(name, preset, self.tmp)
            args, _notes = G.required(srv)
            self.assertNotIn("{port}", args, name)
            self.assertNotIn("{name}", args, name)
            again, more = G.required(dict(srv, launchArgs=args))
            self.assertEqual(again, args, "%s: a second start added %s" % (name, more))
            checked += 1
        self.assertGreater(checked, 150)

    def test_the_port_on_the_line_is_the_servers_port(self):
        """The port Tofu gives a server is the one on its line, once, after every start."""
        for name, preset in GAME_PRESETS.items():
            if not preset.get("executable"):
                continue
            srv = _srv(name, preset, self.tmp, port=24680)
            rows = P.spec(srv)
            if not rows:
                continue
            game = [r for r in rows if r["role"] == "game"][0]
            if game["where"][0] not in ("launch", "settings_arg", "exec", "bare"):
                continue
            srv["launchArgs"] = G.required(srv)[0]
            if P.read_row(srv, game) != 24680:          # ports written when the server is added
                P.write_port(srv, game["where"], 24680)
                srv["launchArgs"] = G.required(srv)[0]
            self.assertEqual(P.read_row(srv, game), 24680, name)
            self.assertEqual(srv["launchArgs"].count("24680"), 1,
                             "%s: %s" % (name, srv["launchArgs"]))

    def test_new_games_have_ports(self):
        for app in ("220070", "4940", "3809400", "1420710", "2728330", "1348640", "439660", "2662210",
                    "3796810", "1512690", "920720", "2131400", "2612550", "33905", "33935", "600760",
                    "105600", "405100"):
            self.assertTrue(P.spec({"appId": app}), app)

    def test_source_and_half_life_programs_have_a_port_whatever_the_app_id(self):
        for exe in ("srcds.exe", "contagionds.exe", "ndsrv.exe", "hlds.exe", "svends.exe"):
            rows = P.spec({"appId": "999001", "executable": exe})
            self.assertEqual(rows[0]["where"][:2], ("launch", "-port"), exe)
        self.assertTrue(P.spec({"executable": "TShock.Server.exe"}))
        self.assertTrue(P.spec({"executable": "PathOfTitansServer.exe"}))
        self.assertIsNone(P.spec({"appId": "999001", "executable": "SomethingElse.exe"}))

    def test_contagion_and_nuclear_dawn_are_source_games(self):
        d = tempfile.mkdtemp()
        try:
            os.makedirs(os.path.join(d, "contagion", "maps"))
            open(os.path.join(d, "contagion", "gameinfo.txt"), "w").close()
            open(os.path.join(d, "contagion", "maps", "ce_barlowe.bsp"), "w").close()
            args, _ = G.required({"appId": "293030", "executable": "contagionds.exe", "directory": d,
                                  "port": 27015})
            self.assertIn("-game contagion", args)
            self.assertIn("+map ce_barlowe", args)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class LeadingOptionTests(unittest.TestCase):
    def test_owner_map_is_not_pushed_back(self):
        srv = {"appId": "220070", "port": 7777, "launchArgs": "AOCFFA-Arena3_p -Port=7777"}
        args, _ = G.required(srv)
        self.assertTrue(args.startswith("AOCFFA-Arena3_p -seekfreeloadingserver"), args)
        self.assertNotIn("AOCTO-Hillside", args)
        srv = {"appId": "581330", "port": 27102, "launchArgs": "Farmhouse?Scenario=Scenario_Farmhouse_Push_Security"}
        args, _ = G.required(srv)
        self.assertTrue(args.startswith("Farmhouse?"), args)
        self.assertNotIn("Oilfield", args)

    def test_empty_line_gets_the_games_own_start(self):
        args, _ = G.required({"appId": "220070", "port": 7777, "launchArgs": ""})
        self.assertEqual(args, "AOCTO-Hillside_p?steamsockets -seekfreeloadingserver -Port=7777")
        args, _ = G.required({"appId": "2612550", "port": 5001, "launchArgs": ""})
        self.assertEqual(args, "ProjectWar_Start?DedicatedServer -server -log -port=5001")
        args, _ = G.required({"appId": "215350", "port": 7707, "launchArgs": ""})
        self.assertTrue(args.startswith("server KF-BioticsLab.rom?game=KFmod.KFGameType"), args)

    def test_only_missing_options_are_added(self):
        self.assertEqual(G._lead_missing("-log", "-nosteamclient -game -server -log"),
                         "-nosteamclient -game -server")
        self.assertEqual(G._lead_missing("+set net_serverPort 1", "+set net_serverDedicated 1"),
                         "+set net_serverDedicated 1")
        self.assertEqual(G._lead_missing("-consoleport 5", "-console"), "-console")
        self.assertEqual(G._lead_missing("?listen -log", "?listen"), "")

    def test_server_name_goes_in_quoted(self):
        args, _ = G.required({"appId": "4940", "port": 27015, "name": 'My "NS" box'})
        self.assertEqual(args, '-name "My NS box" -port 27015 -map ns2_summit -limit 24')
        args, _ = G.required({"appId": "2089300", "port": 17777, "name": "Ice Base"})
        self.assertIn('-SteamServerName="Ice Base"', args)


class GameStartTests(unittest.TestCase):
    def test_stationeers_uses_file_start_and_moves_old_lines_over(self):
        args, notes = G.required({"appId": "600760", "name": "Moon Base", "port": 27016, "launchArgs": ""})
        self.assertIn("-file start MoonBase Lunar -settings StartLocalHost true ServerVisible true "
                      "GamePort 27016 UpdatePort 27015", args)
        self.assertNotIn("-load", args)
        old = ("-batchmode -nographics -load Base Mars2 -settings StartLocalHost true ServerVisible true "
               "GamePort 27016 UpdatePort 27015")
        args, notes = G.required({"appId": "600760", "port": 27016, "launchArgs": old})
        self.assertEqual(args, old.replace("-load Base Mars2", "-file start Base Mars2"))
        # a port written before the world: the world still goes in front of -settings
        args, _ = G.required({"appId": "600760", "name": "X", "port": 1,
                              "launchArgs": "-settings GamePort 27016 UpdatePort 27015"})
        self.assertIn("-file start X Lunar -settings GamePort 27016", args)

    def test_terraria_family_makes_a_world(self):
        for exe in ("TShock.Server.exe", "TerrariaServer.exe", "start-tModLoaderServer.bat"):
            args, _ = G.required({"executable": exe, "directory": "/srv/t", "port": 7777})
            self.assertIn("-autocreate 2", args, exe)
            self.assertIn("-port 7777", args, exe)
            self.assertEqual("-nosteam" in args, exe.startswith("start-tModLoader"), exe)
        args, _ = G.required({"executable": "TShock.Server.exe", "directory": "/srv/t",
                              "launchArgs": "-maxplayers 20"})
        self.assertNotIn("-players", args)

    def test_sven_coop(self):
        args, _ = G.required({"appId": "276060", "executable": "svends.exe", "port": 27015})
        self.assertEqual(args, "-console +map _server_start +maxplayers 12 -port 27015")

    def test_path_of_titans_keeps_one_server_id(self):
        srv = {"executable": "PathOfTitansServer.exe", "directory": "/srv/pot", "id": "a",
               "launchArgs": "-Port=7777"}
        a1, _ = G.required(srv)
        a2, _ = G.required(dict(srv))
        self.assertEqual(a1, a2)
        self.assertIn("-BranchKey=production", a1)
        self.assertIn("-Database=Local", a1)
        self.assertRegex(a1, r"-ServerGUID=[0-9a-f-]{36}")
        other, _ = G.required(dict(srv, directory="/srv/pot2", id="b"))
        self.assertNotEqual(re.search(r"-ServerGUID=\S+", a1).group(0),
                            re.search(r"-ServerGUID=\S+", other).group(0))

    def test_hurtworld_name_and_port_in_its_exec_block(self):
        args, _ = G.required({"appId": "405100", "name": "Hurt Me", "port": 12871, "launchArgs": ""})
        self.assertIn('-exec "host 12871;servername Hurt Me"', args)
        self.assertIn("-batchmode", args)
        self.assertIn("-logfile gamelog.txt", args)
        args2, _ = G.required({"appId": "405100", "name": "Other", "port": 1, "launchArgs": args})
        self.assertEqual(args2, args)                    # the owner's own values stay

    def test_unreal_two_games_start_in_their_system_folder(self):
        for app in ("215350", "223240"):
            d = tempfile.mkdtemp()
            try:
                os.makedirs(os.path.join(d, "System"))
                exe = os.path.join(d, "System", "UCC.exe")
                self.assertEqual(os.path.normcase(G.working_dir({"appId": app}, exe, d)),
                                 os.path.normcase(os.path.join(d, "System")))
            finally:
                shutil.rmtree(d, ignore_errors=True)


class FirstFilesTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_jc2mp_config_from_its_sample_once(self):
        with open(os.path.join(self.d, "default_config.lua"), "w") as f:
            f.write("Server = {}")
        notes = Q.prepare({"appId": "261140", "directory": self.d})
        self.assertTrue(any("config.lua" in n for n in notes))
        with open(os.path.join(self.d, "config.lua"), "w") as f:
            f.write("mine")
        Q.prepare({"appId": "261140", "directory": self.d})
        with open(os.path.join(self.d, "config.lua")) as f:
            self.assertEqual(f.read(), "mine")         # never over the owner's own file

    def test_nightingale_settings_from_its_sample(self):
        os.makedirs(os.path.join(self.d, "NWX", "Config"))
        open(os.path.join(self.d, "NWX", "Config", "ExampleServerSettings.ini"), "w").close()
        Q.prepare({"appId": "3796810", "directory": self.d})
        self.assertTrue(os.path.isfile(os.path.join(self.d, "NWX", "Config", "ServerSettings.ini")))

    def test_portal_knights_unpacked_and_nothing_outside(self):
        with zipfile.ZipFile(os.path.join(self.d, "dedicated_server.zip"), "w") as z:
            z.writestr("pk_dedicated_server.exe", "x")
            z.writestr("server_config.json", "{}")
            z.writestr("../evil.txt", "x")
        notes = Q.prepare({"appId": "374040", "directory": self.d})
        self.assertTrue(os.path.isfile(os.path.join(self.d, "dedicated_server", "pk_dedicated_server.exe")))
        self.assertTrue(any("unpacked" in n for n in notes))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(self.d), "evil.txt")))
        self.assertFalse(os.path.exists(os.path.join(self.d, "evil.txt")))


class WhatTheOwnerMustSupplyTests(unittest.TestCase):
    def test_notes_for_games_that_need_something_first(self):
        for app, word in (("2239530", "export_server_packages"), ("1948160", "export_server_packages"),
                          ("920720", "CustomerKey"), ("320850", "MariaDB"), ("3017590", "token"),
                          ("996560", "--acceptEULA")):
            self.assertIn(word, G.FIRST_NEEDS[app], app)

    def test_truck_server_waits_for_its_packages(self):
        d = tempfile.mkdtemp()
        try:
            srv = {"appId": "1948160", "directory": d, "launchArgs": "-homedir " + os.path.join(d, "home")}
            self.assertIn("server_packages", G.start_blocker(srv))
            os.makedirs(os.path.join(d, "home"))
            for n in ("server_packages.sii", "server_packages.dat"):
                open(os.path.join(d, "home", n), "w").close()
            self.assertEqual(G.start_blocker(srv), "")
        finally:
            shutil.rmtree(d, ignore_errors=True)

    def test_last_oasis_waits_for_its_keys(self):
        self.assertIn("CustomerKey", G.start_blocker({"appId": "920720", "launchArgs": "-log"}))
        self.assertEqual(G.start_blocker({"appId": "920720", "launchArgs": "-CustomerKey=x -ProviderKey=y"}), "")

    def test_scp_eula_is_never_accepted_for_the_owner(self):
        args, _ = G.required({"appId": "996560", "executable": "LocalAdmin.exe", "port": 7777})
        self.assertNotIn("acceptEULA", args)


class NewSettingsFieldsTests(unittest.TestCase):
    def test_natural_selection_2_and_last_oasis_fields(self):
        self.assertEqual([f[0] for f in Q.GAMES["4940"]["fields"]], ["name", "password", "limit", "map"])
        self.assertEqual([f[0] for f in Q.GAMES["920720"]["fields"]], ["identifier", "slots"])
        srv = {"appId": "4940", "launchArgs": G.required({"appId": "4940", "port": 27015, "name": "A"})[0]}
        res = Q.write_value(srv, ("launch", "-limit", " "), "16", "int")
        self.assertIn("-limit 16", res[1])
        self.assertEqual(Q.read_value(dict(srv, launchArgs=res[1]), ("launch", "-name", " ")), "A")


if __name__ == "__main__":
    unittest.main()
