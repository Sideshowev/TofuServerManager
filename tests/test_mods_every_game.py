"""Round 132: adding mods works for every game Tofu knows how to mod.

Every game in the catalog is added the way the Add Server form adds it. Mods are then
added, turned off and on, moved and removed through the Mods tab's own code, with the
downloads faked. Nothing is downloaded and no real server is touched.
"""
import io
import json
import os
import sys
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_engine import make_env, engine  # noqa: E402
from core import game_catalog as gc, game_defaults as gd, mod_sources as ms  # noqa: E402
from core import mods_sites, mods_ids, mods_enable  # noqa: E402
from core.mods import ModManager, ModError  # noqa: E402


def zbytes(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, data in files.items():
            z.writestr(n, data)
    return buf.getvalue()


def add_server(preset, extra=None):
    tmp = make_env([{"id": "x", "name": "x"}])
    m = engine(tmp).manager
    d = os.path.join(str(tmp), "srv")
    os.makedirs(d, exist_ok=True)
    exe = gc.windows_exe(preset.get("executable"))
    entry = {"id": "s", "name": "My Server", "type": preset.get("type", "custom"), "directory": d,
             "executable": os.path.join(d, exe) if exe else None, "launchArgs": preset.get("args") or "",
             "appId": preset.get("appId"), "port": preset.get("port"), "autoRestart": False}
    entry["launchArgs"] = gd.new_server_args(entry, [])
    entry.update(extra or {})
    servers = m.load_servers()
    servers.append(entry)
    m.save_servers(servers)
    if exe:
        Path(d, exe).parent.mkdir(parents=True, exist_ok=True)
        Path(d, exe).write_text("x")
    mm = ModManager(m)
    mm.steam_details = lambda ids: {}
    return m, mm, d


def ids_for(prof):
    site = prof.get("site")
    if site == "reforger":
        return ["5AAAC70D754245DD", "5AAAC70D754245DE", "5AAAC70D754245DF"]
    if site == "curseforge":
        return ["928793", "928794", "928795"]
    if site == "modio":
        return ["71385", "116918", "2001234"]
    return ["111111111", "222222222", "333333333"]


# files a game makes on its first start, which some writers only change
FIRST_START = {
    "pz_ini": ("HOME", "Zomboid/Server/MyServer.ini", "PVP=true\nMods=\nWorkshopItems=\n"),
    "se_cfg": ("APPDATA", "SpaceEngineersDedicated/SpaceEngineers-Dedicated.cfg",
               '<?xml version="1.0"?>\n<MyConfigDedicated>\n  <Mods />\n</MyConfigDedicated>\n'),
    "kf2_ini": ("DIR", "KFGame/Config/PCServer-KFEngine.ini", "[IpDrv.TcpNetDriver]\nNetServerMaxTickRate=30\n"),
    "reforger_json": ("DIR", "config.json", json.dumps({"game": {"name": "x"}})),
    "mordhau_ini": ("DIR", "Mordhau/Saved/Config/WindowsServer/Game.ini",
                    "[/Script/Mordhau.MordhauGameSession]\nServerName=x\n"),
}


class EveryGameAddsMods(unittest.TestCase):

    def test_every_game_with_a_mod_source_adds_turns_off_and_removes(self):
        problems, tried = [], 0
        sources = {}
        for name, p in sorted(gc.GAME_PRESETS.items()):
            m, mm, d = add_server(p)
            srv = m.get_server("s")
            prof = ms.profile_for(srv)
            sources[name] = prof["source"]
            try:
                if prof["source"] == "id_list":
                    tried += 1
                    self._id_list(m, mm, d, prof)
                elif prof["source"] == "folder":
                    tried += 1
                    self._folder(m, mm, d, prof)
            except Exception as e:
                problems.append("%s: %s: %s" % (name, type(e).__name__, e))
        self.assertEqual(problems, [])
        modded = [n for n, s in sources.items() if s != "none"]
        self.assertGreaterEqual(len(modded), 60, sorted(n for n, s in sources.items() if s == "none"))
        self.assertGreaterEqual(tried, 50)

    def _id_list(self, m, mm, d, prof):
        w = prof["writer"]
        if w in FIRST_START:
            where, rel, text = FIRST_START[w]
            base = {"HOME": os.environ["USERPROFILE"], "APPDATA": os.environ["APPDATA"], "DIR": d}[where]
            Path(base, rel).parent.mkdir(parents=True, exist_ok=True)
            Path(base, rel).write_text(text)
        a, b, c = ids_for(prof)
        for x in (a, b, c):
            mm.install("s", x)
        multi = prof.get("max_items") != 1
        if multi:
            mm.set_enabled("s", b, False)
            mm.move("s", c, -1)
            mm.remove("s", a)
        be, _p = mm.backend(m.get_server("s"))
        in_game = [i["id"] for i in be.writer.read(m.get_server("s"))]
        expect = [c] if not multi else [c]           # b is off, a removed
        if w == "asa_launch" or w in ("abiotic_launch", "soulmask_launch", "gmod_collection"):
            self.assertEqual(in_game, expect, (w, m.get_server("s")["launchArgs"]))
        else:
            self.assertEqual(in_game, expect, w)
        if multi:
            mm.set_enabled("s", b, True)
            self.assertEqual([i["id"] for i in be.writer.read(m.get_server("s"))], [c, b], w)
            listed = [x["id"] for x in mm.list("s")["mods"]]
            self.assertEqual(listed, [c, b], w)

    def _folder(self, m, mm, d, prof):
        srv = m.get_server("s")
        be, _p = mm.backend(srv)
        if "{game}" in str(prof.get("folder")):
            game = gd.game_folder_for(srv) or "cstrike"
            servers = m.load_servers()
            for s in servers:
                if s["id"] == "s" and not "-game" in (s.get("launchArgs") or ""):
                    s["launchArgs"] = ((s.get("launchArgs") or "") + " -game " + game).strip()
            m.save_servers(servers)
        z = Path(d).parent / "Cool Mod.zip"
        z.write_bytes(zbytes({"CoolMod/readme.txt": "hi", "CoolMod/info.json": '{"name": "coolmod"}'}))
        if prof.get("keep_zip"):
            z = Path(d).parent / "coolmod_1.0.0.zip"
            z.write_bytes(zbytes({"coolmod/info.json": '{"name": "coolmod"}'}))
        r = mm.install_file("s", str(z))
        key = [x for x in mm.list("s")["mods"]]
        self.assertEqual(len(key), 1, (prof, key, r))
        k = key[0]["key"]
        mm.set_enabled("s", k, False)
        self.assertEqual([x["enabled"] for x in mm.list("s")["mods"]], [False])
        mm.set_enabled("s", k, True)
        self.assertEqual([x["enabled"] for x in mm.list("s")["mods"]], [True])
        mm.remove("s", k)
        self.assertEqual(mm.list("s")["mods"], [])


class FolderModsAreSafe(unittest.TestCase):

    def _palworld(self):
        return add_server(gc.GAME_PRESETS["7 Days to Die"])

    def test_a_web_page_is_not_saved_as_a_mod(self):
        m, mm, d = self._palworld()
        with mock.patch.object(mods_sites, "http_bytes", return_value=b"<!DOCTYPE html><html>Download</html>"):
            with self.assertRaises(ModError) as cm:
                mm.install("s", "https://www.nexusmods.com/7daystodie/mods/1")
        self.assertIn("web page", str(cm.exception))
        self.assertEqual(mm.list("s")["mods"], [])

    def test_7z_and_rar_are_explained(self):
        m, mm, d = self._palworld()
        with mock.patch.object(mods_sites, "http_bytes", return_value=b"7z\xbc\xaf\x27\x1c rest"):
            with self.assertRaises(ModError) as cm:
                mm.install("s", "https://example.com/files/Modlet.7z")
        self.assertIn("can't unpack", str(cm.exception))

    def test_mac_junk_is_left_out_and_the_mod_folder_kept_whole(self):
        m, mm, d = self._palworld()
        data = zbytes({"__MACOSX/._Modlet": "x", "Modlet/ModInfo.xml": "<x/>", "Modlet/.DS_Store": "x"})
        with mock.patch.object(mods_sites, "http_bytes", return_value=data):
            mm.install("s", "https://example.com/files/Modlet.zip")
        self.assertTrue(Path(d, "Mods", "Modlet", "ModInfo.xml").is_file())
        self.assertFalse(Path(d, "Mods", "__MACOSX").exists())
        self.assertFalse(Path(d, "Mods", "Modlet", ".DS_Store").exists())

    def test_loose_files_get_their_own_folder(self):
        m, mm, d = self._palworld()
        data = zbytes({"ModInfo.xml": "<x/>", "Config/items.xml": "<y/>"})
        with mock.patch.object(mods_sites, "http_bytes", return_value=data):
            mm.install("s", "https://example.com/files/Better%20Bags.zip")
        self.assertTrue(Path(d, "Mods", "Better_Bags", "ModInfo.xml").is_file())

    def test_a_new_version_replaces_the_old_one_whole(self):
        m, mm, d = self._palworld()
        with mock.patch.object(mods_sites, "http_bytes",
                               return_value=zbytes({"Modlet/ModInfo.xml": "1", "Modlet/old.xml": "o"})):
            mm.install("s", "https://example.com/Modlet.zip")
        with mock.patch.object(mods_sites, "http_bytes", return_value=zbytes({"Modlet/ModInfo.xml": "2"})):
            mm.install("s", "https://example.com/Modlet.zip")
        self.assertEqual(Path(d, "Mods", "Modlet", "ModInfo.xml").read_text(), "2")
        self.assertFalse(Path(d, "Mods", "Modlet", "old.xml").exists())     # the old copy went to the trash

    def test_a_download_link_without_zip_in_its_name(self):
        m, mm, d = self._palworld()
        with mock.patch.object(mods_sites, "http_bytes", return_value=zbytes({"Modlet/ModInfo.xml": "1"})):
            mm.install("s", "https://example.com/download?id=5")
        self.assertTrue(Path(d, "Mods", "Modlet", "ModInfo.xml").is_file())

    def test_a_mod_folder_from_this_pc(self):
        m, mm, d = self._palworld()
        src = Path(d).parent / "pick" / "MyModlet"
        src.mkdir(parents=True)
        (src / "ModInfo.xml").write_text("<x/>")
        mm.install_file("s", str(src))
        self.assertTrue(Path(d, "Mods", "MyModlet", "ModInfo.xml").is_file())


class GamesThatNameEachMod(unittest.TestCase):

    def test_fivem_ensures_each_resource(self):
        m, mm, d = add_server(gc.GAME_PRESETS["FiveM (GTA V roleplay)"])
        Path(d, "server.cfg").write_text("sv_hostname x\nensure chat\n")
        Path(d, "resources", "[cfx-default]").mkdir(parents=True)
        for name in ("esx_menu", "chat"):
            z = Path(d).parent / (name + ".zip")
            z.write_bytes(zbytes({name + "/fxmanifest.lua": "fx_version 'cerulean'"}))
            mm.install_file("s", str(z))
        cfg = Path(d, "server.cfg").read_text()
        self.assertIn("ensure esx_menu", cfg)
        self.assertEqual(cfg.count("ensure chat"), 1)            # already started by hand
        self.assertNotIn("[cfx-default]", cfg)
        mm.set_enabled("s", "esx_menu", False)
        self.assertNotIn("ensure esx_menu", Path(d, "server.cfg").read_text())
        self.assertIn("sv_hostname x", Path(d, "server.cfg").read_text())

    def test_altv_lists_resources_in_server_toml(self):
        m, mm, d = add_server(gc.GAME_PRESETS["alt:V (GTA V)"])
        Path(d, "server.toml").write_text('name = "x"\nresources = [\n  "old",\n]\nmodules = ["js-module"]\n\n[voice]\n')
        Path(d, "resources", "old").mkdir(parents=True)
        z = Path(d).parent / "freeroam.zip"
        z.write_bytes(zbytes({"freeroam/resource.toml": "type = 'js'"}))
        mm.install_file("s", str(z))
        t = Path(d, "server.toml").read_text()
        self.assertIn('resources = ["freeroam", "old"]', t)
        self.assertIn('modules = ["js-module"]', t)
        self.assertIn("[voice]", t)

    def test_luanti_turns_mods_on_in_the_world(self):
        m, mm, d = add_server(gc.GAME_PRESETS["Luanti (Minetest)"])
        Path(d, "worlds", "w").mkdir(parents=True)
        Path(d, "worlds", "w", "world.mt").write_text("gameid = minetest\nload_mod_mesecons = false\n")
        z = Path(d).parent / "mesecons.zip"
        z.write_bytes(zbytes({"mesecons/mod.conf": "name = mesecons\n", "mesecons/init.lua": ""}))
        mm.install_file("s", str(z))
        self.assertIn("load_mod_mesecons = true", Path(d, "worlds", "w", "world.mt").read_text())
        self.assertNotIn("= false", Path(d, "worlds", "w", "world.mt").read_text())
        mm.set_enabled("s", "mesecons", False)
        self.assertIn("load_mod_mesecons = false", Path(d, "worlds", "w", "world.mt").read_text())

    def test_mta_starts_resources(self):
        m, mm, d = add_server(gc.GAME_PRESETS["Multi Theft Auto (GTA San Andreas)"])
        conf = Path(d, "server", "mods", "deathmatch", "mtaserver.conf")
        conf.parent.mkdir(parents=True)
        conf.write_text('<config>\n    <resource src="admin" startup="1" protected="0" />\n</config>\n')
        z = Path(d).parent / "race.zip"
        z.write_bytes(zbytes({"meta.xml": "<meta/>"}))
        mm.install_file("s", str(z))
        self.assertTrue(Path(d, "server", "mods", "deathmatch", "resources", "race.zip").is_file())
        t = conf.read_text()
        self.assertIn('<resource src="race" startup="1" protected="0" />', t)
        self.assertTrue(t.rstrip().endswith("</config>"))
        mm.remove("s", "race.zip")
        self.assertNotIn('src="race"', conf.read_text())
        self.assertIn('src="admin"', conf.read_text())

    def test_factorio_mods_stay_zipped_and_are_listed(self):
        m, mm, d = add_server(gc.GAME_PRESETS["Factorio"])
        z = Path(d).parent / "even-distribution_1.0.7.zip"
        z.write_bytes(zbytes({"even-distribution_1.0.7/info.json": json.dumps({"name": "even-distribution"})}))
        mm.install_file("s", str(z))
        self.assertTrue(Path(d, "mods", "even-distribution_1.0.7.zip").is_file())
        data = json.loads(Path(d, "mods", "mod-list.json").read_text())
        self.assertEqual(data["mods"], [{"name": "base", "enabled": True},
                                        {"name": "even-distribution", "enabled": True}])
        mm.set_enabled("s", "even-distribution_1.0.7.zip", False)
        data = json.loads(Path(d, "mods", "mod-list.json").read_text())
        self.assertIn({"name": "even-distribution", "enabled": False}, data["mods"])
        self.assertEqual([x["key"] for x in mm.list("s")["mods"]], ["even-distribution_1.0.7.zip"])

    def test_tmodloader_enabled_json_and_its_own_mods_folder(self):
        m, mm, d = add_server(gc.GAME_PRESETS["tModLoader (Terraria mods)"])
        f = Path(d).parent / "CalamityMod.tmod"
        f.write_bytes(b"TMOD....")
        mm.install_file("s", str(f))
        self.assertEqual(json.loads(Path(d, "Mods", "enabled.json").read_text()), ["CalamityMod"])
        self.assertIn("-modpath Mods", m.get_server("s")["launchArgs"])

    def test_amx_mod_x_plugins_ini(self):
        m, mm, d = add_server(gc.GAME_PRESETS["Counter-Strike 1.6"])
        Path(d, "cstrike").mkdir()
        Path(d, "cstrike", "liblist.gam").write_text("x")
        amxx = zbytes({"addons/amxmodx/dlls/amxmodx_mm.dll": "x", "addons/amxmodx/configs/plugins.ini": "admin.amxx\n"})
        z = Path(d).parent / "amxmodx-base.zip"
        z.write_bytes(amxx)
        mm.install_file("s", str(z))                                   # unpacked into cstrike/
        self.assertTrue(Path(d, "cstrike", "addons", "amxmodx", "dlls", "amxmodx_mm.dll").is_file())
        p = Path(d).parent / "gungame.amxx"
        p.write_bytes(b"amxx")
        mm.install_file("s", str(p))
        ini = Path(d, "cstrike", "addons", "amxmodx", "configs", "plugins.ini").read_text()
        self.assertIn("admin.amxx", ini)
        self.assertIn("gungame.amxx", ini)
        mapf = Path(d).parent / "de_custom.bsp"
        mapf.write_bytes(b"bsp")
        mm.install_file("s", str(mapf))
        self.assertTrue(Path(d, "cstrike", "maps", "de_custom.bsp").is_file())
        keys = [x["key"] for x in mm.list("s")["mods"]]
        self.assertIn("de_custom.bsp", keys)
        mm.set_enabled("s", "de_custom.bsp", False)
        self.assertFalse(Path(d, "cstrike", "maps", "de_custom.bsp").exists())
        mm.set_enabled("s", "de_custom.bsp", True)
        self.assertTrue(Path(d, "cstrike", "maps", "de_custom.bsp").exists())

    def test_source_games_sourcemod_and_plugins(self):
        m, mm, d = add_server(gc.GAME_PRESETS["Team Fortress 2"])
        Path(d, "tf").mkdir()
        Path(d, "tf", "gameinfo.txt").write_text("x")
        sm = zbytes({"addons/sourcemod/bin/sourcemod_mm.dll": "x", "cfg/sourcemod/sourcemod.cfg": "x"})
        z = Path(d).parent / "sourcemod.zip"
        z.write_bytes(sm)
        mm.install_file("s", str(z))
        self.assertTrue(Path(d, "tf", "addons", "sourcemod", "bin", "sourcemod_mm.dll").is_file())
        self.assertTrue(Path(d, "tf", "cfg", "sourcemod", "sourcemod.cfg").is_file())
        p = Path(d).parent / "rtv.smx"
        p.write_bytes(b"smx")
        mm.install_file("s", str(p))
        self.assertTrue(Path(d, "tf", "addons", "sourcemod", "plugins", "rtv.smx").is_file())

    def test_cs2_metamod_line_added_and_put_back_before_start(self):
        m, mm, d = add_server(gc.GAME_PRESETS["Counter-Strike 2"])
        gi = Path(d, "game", "csgo", "gameinfo.gi")
        gi.parent.mkdir(parents=True, exist_ok=True)
        original = ('"GameInfo"\n{\n\tFileSystem\n\t{\n\t\tSearchPaths\n\t\t{\n\t\t\tGame_LowViolence\tcsgo_lv // x\n'
                    '\t\t\tGame\tcsgo\n\t\t}\n\t}\n}\n')
        gi.write_text(original)
        z = Path(d).parent / "mmsource.zip"
        z.write_bytes(zbytes({"addons/metamod/bin/win64/server.dll": "x", "addons/metamod.vdf": "x"}))
        mm.install_file("s", str(z))
        text = gi.read_text()
        self.assertLess(text.index("Game_LowViolence"), text.index("csgo/addons/metamod"))
        self.assertLess(text.index("csgo/addons/metamod"), text.index("\tGame\tcsgo\n"))
        mods_enable.cs2_gameinfo(m.get_server("s"))
        self.assertEqual(gi.read_text().count("csgo/addons/metamod"), 1)     # added once only
        gi.write_text(original)                                            # what a CS2 update does
        with mock.patch.object(m, "launch_plan", side_effect=RuntimeError("stop here")):
            try:
                m.start_server("s")
            except Exception:
                pass
        self.assertIn("csgo/addons/metamod", gi.read_text())

    def test_hytale_is_not_minecraft(self):
        prof = ms.profile_for({"type": "hytale", "executable": "C:/s/Server/HytaleServer.jar"})
        self.assertEqual(prof["source"], "folder")
        m, mm, d = add_server(gc.GAME_PRESETS["Hytale"])
        j = Path(d).parent / "Essentials.jar"
        j.write_bytes(b"PK\x03\x04jar")
        mm.install_file("s", str(j))
        self.assertTrue(Path(d, "Server", "mods", "Essentials.jar").is_file())


class ModIoAndLaunchListGames(unittest.TestCase):

    def test_sandstorm_mods_txt_and_flag(self):
        m, mm, d = add_server(gc.GAME_PRESETS["Insurgency: Sandstorm"])
        r = mm.install("s", "1141916")
        self.assertIn("access token", r.get("note", ""))
        self.assertEqual(Path(d, "Insurgency", "Config", "Server", "Mods.txt").read_text().split(), ["1141916"])
        self.assertIn("-Mods", m.get_server("s")["launchArgs"].split())
        mm.remove("s", "1141916")
        self.assertNotIn("-Mods", m.get_server("s")["launchArgs"].split())

    def test_soulmask_and_abiotic_launch_lists(self):
        m, mm, d = add_server(gc.GAME_PRESETS["Soulmask"])
        mm.install("s", "3325629900 3325143163")
        self.assertIn('-mod="3325629900,3325143163"', m.get_server("s")["launchArgs"])
        m, mm, d = add_server(gc.GAME_PRESETS["Abiotic Factor"])
        mm.install("s", "6472275")
        mm.install("s", "6472552")
        self.assertIn("-Mods=6472275;6472552", m.get_server("s")["launchArgs"])

    def test_modio_id_is_checked(self):
        m, mm, d = add_server(gc.GAME_PRESETS["Mordhau"])
        with self.assertRaises(ModError):
            mm.install("s", "not-a-number")


class SmallFixes(unittest.TestCase):

    def test_reforger_mod_without_version_has_no_empty_version(self):
        m, mm, d = add_server(gc.GAME_PRESETS.get("Arma Reforger") or {"appId": "1874900", "executable": "ArmaReforgerServer.exe"})
        Path(d, "config.json").write_text(json.dumps({"game": {"name": "x"}}))
        mm.install("s", "5AAAC70D754245DD")
        mods = json.loads(Path(d, "config.json").read_text())["game"]["mods"]
        self.assertNotIn("version", mods[0])

    def test_documents_folder_not_guessed_in_tests(self):
        from core.mods_common import documents_dir
        self.assertEqual(documents_dir(), os.path.join(os.environ["USERPROFILE"], "Documents"))

    def test_risk_of_rain_2_uses_thunderstore(self):
        self.assertEqual(ms.profile_for({"appId": "1180760"})["community"], "riskofrain2")


if __name__ == "__main__":
    unittest.main()
