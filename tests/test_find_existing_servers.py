"""Find existing servers: sensible names, and an earlier Tofu's own list when there is one.

Reported on Dec 24: "the detect servers is garbage it fucks their names up and everything". A found
server was named after its folder and nothing else about it was known, even when the list of an
earlier Tofu (or BaoBun Control Panel) with every server's real name and settings sat on the same disk.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env


def put(path: Path, text: str = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


SDTD_CFG = '<?xml version="1.0"?>\n<ServerSettings>\n  <property name="ServerName" value="%s"/>\n</ServerSettings>\n'


class NamesTests(unittest.TestCase):
    def setUp(self):
        from core import importer
        self.imp = importer
        self.tmp = make_env([])
        self.root = self.tmp / "Games"

    def scan(self, **kw):
        return {Path(f["directory"]).name: f for f in self.imp.scan(str(self.root), **kw)}

    def test_the_name_in_the_servers_own_settings_wins(self):
        put(self.root / "srv_7d" / "7DaysToDieServer.exe")
        put(self.root / "srv_7d" / "serverconfig.xml", SDTD_CFG % "Tofu Zombie Night")
        self.assertEqual(self.scan()["srv_7d"]["name"], "Tofu Zombie Night")

    def test_a_name_the_game_ships_with_says_nothing_so_the_game_is_named(self):
        put(self.root / "srv_7d" / "7DaysToDieServer.exe")
        put(self.root / "srv_7d" / "serverconfig.xml", SDTD_CFG % "My Game Host")
        self.assertEqual(self.scan()["srv_7d"]["name"], "7 Days to Die")

    def test_never_just_the_folder(self):
        put(self.root / "x_1" / "valheim_server.exe")
        got = self.scan()["x_1"]
        self.assertEqual(got["name"], "Valheim")
        m = engine(self.tmp).manager
        self.assertEqual(self.imp.import_servers(m, [got])[0]["name"], "Valheim")

    def test_two_of_one_game_are_told_apart_by_their_folders(self):
        put(self.root / "Family" / "valheim_server.exe")
        put(self.root / "Friends" / "valheim_server.exe")
        got = self.scan()
        self.assertEqual({got["Family"]["name"], got["Friends"]["name"]}, {"Valheim (Family)", "Valheim (Friends)"})

    def test_an_ark_server_is_named_after_the_map_it_last_ran(self):
        d = self.root / "asa"
        put(d / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe")
        put(d / "ShooterGame" / "Saved" / "Logs" / "ShooterGame.log",
            "LogInit: Command Line: Ragnarok_WP?listen?Port=7781 -clusterid=Tofu\n")
        got = self.scan()["asa"]
        self.assertEqual(got["name"], "ARK - Ragnarok")
        self.assertTrue(got["settings"]["launchArgs"].startswith("Ragnarok_WP?listen"))

    def test_a_typed_name_is_the_one_that_is_used(self):
        import importlib
        import types
        fake = types.ModuleType("customtkinter")
        tk = types.ModuleType("tkinter")
        tk.filedialog = types.SimpleNamespace()
        old = {k: sys.modules.get(k) for k in ("customtkinter", "tkinter", "ui.import_dialog")}
        sys.modules.update({"customtkinter": fake, "tkinter": tk})
        sys.modules.pop("ui.import_dialog", None)
        try:
            d = importlib.import_module("ui.import_dialog")
            put(self.root / "x_1" / "valheim_server.exe")
            got = self.scan()["x_1"]
            self.assertEqual(d.named(got, "  Viking   Night ")["name"], "Viking Night")
            self.assertEqual(d.named(got, "   ")["name"], "Valheim")              # an empty box keeps the suggestion
            self.assertEqual(d.row_title(got), "Valheim")                         # the name is in its box, not twice
            m = engine(self.tmp).manager
            self.assertEqual(self.imp.import_servers(m, [d.named(got, "Viking Night")])[0]["name"], "Viking Night")
        finally:
            for k, v in old.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v
        src = (ROOT / "ui" / "import_dialog.py").read_text(encoding="utf-8")
        self.assertIn("picks.append((var, f, name_var))", src)                   # every row gets a name box
        self.assertIn("ctk.CTkEntry(name_row, textvariable=name_var", src)


class EarlierListTests(unittest.TestCase):
    def setUp(self):
        from core import importer
        self.imp = importer
        self.tmp = make_env([])
        self.disk = self.tmp / "disk"
        self.sd = self.disk / "Servers" / "7dtd_main"
        put(self.sd / "7DaysToDieServer.exe")
        put(self.sd / "serverconfig.xml", SDTD_CFG % "Name in the game's file")
        self.ark = self.disk / "Servers" / "ASA"
        self.exe = put(self.ark / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe")
        self.old = self.disk / "Server Manager" / "BaoBunControlPanel"
        maps = (("The Island", "TheIsland_WP", 0), ("Ragnarok", "Ragnarok_WP", 5), ("Aberration", "Aberration_WP", 2))
        self.entries = [
            {"id": "a1", "name": "Tofu 7 Days - Horde_Night", "type": "steamcmd", "appId": "294420",
             "directory": str(self.sd), "executable": str(self.sd / "7DaysToDieServer.exe"), "port": 26900,
             "launchArgs": "-configfile=serverconfig.xml -dedicated", "manualStart": False, "autoRestart": True,
             "webAccess": {"anyone": True}, "pid": 4321},
        ] + [
            {"id": "k%d" % i, "name": "ARK - " + friendly, "type": "custom", "appId": "2430930",
             "directory": str(self.ark), "executable": str(self.exe), "clusterId": "Tofu", "arkMap": mid,
             "arkFriendly": friendly, "arkIndex": i, "arkMapMod": "",
             "launchArgs": "%s?listen?Port=%d?RCONPort=%d?ServerAdminPassword=pw -clusterid=Tofu -mods=111,222"
                           % (mid, 7777 + 2 * i, 32330 + 2 * i), "manualStart": True}
            for friendly, mid, i in maps
        ] + [
            {"id": "gone", "name": "Old Palworld", "directory": str(self.disk / "Servers" / "deleted"), "appId": "2394010"},
            {"id": "rel", "name": "Relative", "directory": "somewhere\\else"},
            "not a server",
            {"name": 5, "directory": str(self.sd)},
        ]
        put(self.old / "servers.json", json.dumps(self.entries))
        put(self.old / "ark_clusters.json", json.dumps({"Tofu": {"mods": "111,222", "adminPassword": "pw",
                                                                  "serverPassword": "", "serverNames": {"Ragnarok": "Tofu Rag"},
                                                                  "something_else": "ignored"}}))
        self.m = engine(self.tmp).manager

    def scan(self):
        servers = self.m.load_servers()
        return self.imp.scan(str(self.disk), known_dirs=[s.get("directory") for s in servers], known_servers=servers,
                             own_list=str(self.m.config_path))

    def test_the_earlier_list_is_offered_as_it_was(self):
        found = self.scan()
        self.assertEqual([f["name"] for f in found],
                         ["Tofu 7 Days - Horde_Night", "ARK - The Island", "ARK - Ragnarok", "ARK - Aberration"])
        self.assertTrue(all(f["from"] == "your earlier Tofu list (BaoBunControlPanel)" for f in found))
        self.assertEqual(found[0]["game"], "7 Days to Die")
        self.assertEqual(found[1]["game"], "ARK: Survival Ascended")
        self.assertFalse(any(f.get("already_added") for f in found))
        # nothing guessed is left for the same folders, and the deleted / broken entries aren't offered
        self.assertEqual(len(found), 4)

    def test_adding_them_brings_names_options_and_the_cluster(self):
        added = self.imp.import_servers(self.m, self.scan())
        self.assertEqual(len(added), 4)
        by = {s["name"]: s for s in self.m.load_servers()}
        sd = by["Tofu 7 Days - Horde_Night"]
        self.assertEqual((sd["port"], sd["launchArgs"], sd["manualStart"], sd["appId"]),
                         (26900, "-configfile=serverconfig.xml -dedicated", False, "294420"))
        self.assertNotIn("webAccess", sd)                       # who may use it on the web is set again on purpose
        self.assertNotIn("pid", sd)
        rag = by["ARK - Ragnarok"]
        self.assertEqual((rag["clusterId"], rag["arkMap"], rag["arkFriendly"], rag["arkIndex"]),
                         ("Tofu", "Ragnarok_WP", "Ragnarok", 5))
        self.assertIn("Ragnarok_WP?listen?Port=7787", rag["launchArgs"])
        self.assertEqual(rag["directory"], os.path.normpath(str(self.ark)))
        self.assertEqual(len({s["id"] for s in by.values()}), 4)
        cs = self.m.get_cluster_settings("Tofu")
        self.assertEqual((cs["mods"], cs["adminPassword"], cs["serverNames"]), ("111,222", "pw", {"Ragnarok": "Tofu Rag"}))
        self.assertNotIn("something_else", cs)
        # Tofu sees them as one cluster
        from core import ark_cluster
        sc = ark_cluster.scope(self.m, rag["id"])
        self.assertEqual((sc["cluster"], len(sc["members"])), ("Tofu", 3))

    def test_nothing_is_added_twice_and_a_second_look_says_so(self):
        self.imp.import_servers(self.m, self.scan())
        again = self.scan()
        self.assertTrue(all(f["already_added"] for f in again), [(f["name"], f["already_added"]) for f in again])
        self.assertEqual(self.imp.import_servers(self.m, again), [])
        self.assertEqual(len(self.m.load_servers()), 4)

    def test_one_map_can_be_added_later(self):
        found = self.scan()
        self.imp.import_servers(self.m, [f for f in found if f["name"] != "ARK - Aberration"])
        again = {f["name"]: f["already_added"] for f in self.scan()}
        self.assertEqual(again, {"Tofu 7 Days - Horde_Night": True, "ARK - The Island": True, "ARK - Ragnarok": True,
                                 "ARK - Aberration": False})
        self.assertEqual([s["name"] for s in self.imp.import_servers(self.m, self.scan())], ["ARK - Aberration"])

    def test_cluster_settings_this_tofu_already_has_are_kept(self):
        self.m._save_cluster_settings("Tofu", {"mods": "999", "adminPassword": "mine", "serverPassword": ""})
        self.imp.import_servers(self.m, self.scan())
        self.assertEqual(self.m.get_cluster_settings("Tofu")["mods"], "999")

    def test_this_tofus_own_list_is_not_an_earlier_one(self):
        self.imp.import_servers(self.m, self.scan())
        home = Path(self.m.config_path).parent
        self.assertEqual(len(self.imp.old_list(str(home), {})), 4)                # it reads like a list of servers
        self.assertEqual(self.imp.old_list(str(home), {}, skip_file=str(self.m.config_path)), [])

    def test_files_that_only_share_the_name_are_ignored(self):
        other = self.disk / "Other"
        put(other / "a" / "servers.json", '{"servers": []}')
        put(other / "b" / "servers.json", "not json at all")
        put(other / "c" / "servers.json", "[1, 2, 3]")
        self.assertEqual(self.imp.scan(str(other)), [])

    def test_a_map_id_that_is_not_one_is_not_made_a_cluster_map(self):
        self.assertEqual(self.imp._safe_ark({"arkMap": "Rag nar?ok", "clusterId": "Tofu"}), {})
        self.assertEqual(self.imp._safe_ark({"arkMap": "Ragnarok_WP", "clusterId": "To fu", "arkIndex": True}),
                         {"arkMap": "Ragnarok_WP", "clusterId": "Tofu"})

    def test_a_program_that_moved_gets_a_note(self):
        self.entries[0]["executable"] = str(self.sd / "gone.exe")
        put(self.old / "servers.json", json.dumps(self.entries))
        notes = self.scan()[0]["notes"]
        self.assertTrue(any("wasn't found where the old list has it" in n for n in notes), notes)


if __name__ == "__main__":
    unittest.main()
