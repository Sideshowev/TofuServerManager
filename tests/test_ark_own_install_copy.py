"""Giving an ARK map its own install folder copies ARK's files only.

Reported on Dec 24: "the map download function for the ark cluster just downloaded
multiple copies of other games into its folders". The copy took everything in the
ARK install folder, so when that folder also held other game servers, every map that
got its own folder got a copy of all of them too.
"""
import os
import unittest
from pathlib import Path

from tests.test_engine import engine, make_env


def _put(path: Path, text: str = "x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _shared_root(tmp: Path) -> Path:
    """One folder with ARK's files at its top and other games in folders beside them."""
    root = tmp / "Servers"
    _put(root / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe", "ARK")
    _put(root / "ShooterGame" / "Saved" / "Config" / "WindowsServer" / "GameUserSettings.ini", "[ServerSettings]\n")
    _put(root / "Engine" / "Binaries" / "ThirdParty" / "lib.dll", "E" * 10)
    _put(root / "Manifest_UFSFiles_Win64.txt", "files")
    _put(root / "steamapps" / "appmanifest_2430930.acf", "ark")
    _put(root / "steamapps" / "appmanifest_294420.acf", "seven days")
    _put(root / "steamapps" / "common" / "SomeGame" / "big.pak", "G" * 5000)
    _put(root / "steamapps" / "downloading" / "2430930" / "half.bin", "H" * 5000)
    _put(root / "7DaysToDie" / "7DaysToDieServer.exe", "S" * 4000)           # a server Tofu runs
    _put(root / "7DaysToDie" / "Data" / "world.bin", "S" * 4000)
    _put(root / "Valheim" / "steamapps" / "appmanifest_896660.acf", "v")      # a game Tofu doesn't know
    _put(root / "Valheim" / "valheim_server_Data" / "level0", "V" * 4000)
    _put(root / "VintageStory" / "VintagestoryServer.exe", "W" * 4000)        # not from Steam
    _put(root / "My notes" / "ports.txt", "7777")                              # a plain folder: kept
    return root


class OwnInstallCopyTests(unittest.TestCase):
    def setUp(self):
        from core import ark_cluster
        self.ac = ark_cluster
        self.tmp = make_env([])
        self.root = _shared_root(self.tmp)
        self.m = engine(self.tmp).manager
        servers = self.m.load_servers()
        servers.append({"id": "sd", "name": "Seven Days", "type": "custom", "appId": "294420",
                        "directory": str(self.root / "7DaysToDie"),
                        "executable": str(self.root / "7DaysToDie" / "7DaysToDieServer.exe")})
        self.m.save_servers(servers)
        made = self.m.setup_ark_cluster(str(self.root), "Tofu", ["The Island", "Ragnarok"], settings={})
        self.ids = {e["arkFriendly"]: e["id"] for e in made}

    def test_other_games_in_the_folder_are_named(self):
        found = self.ac.not_arks(self.m, str(self.root))
        self.assertEqual([r["name"] for r in found], ["7DaysToDie", "Valheim", "VintageStory"])
        self.assertEqual(found[0]["servers"], ["Seven Days"])
        self.assertEqual(found[1]["servers"], [])

    def test_a_folder_with_only_ark_has_nothing_to_name(self):
        clean = self.tmp / "ASA"
        _put(clean / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe")
        _put(clean / "Engine" / "x.dll")
        _put(clean / "steamapps" / "appmanifest_2430930.acf")
        self.assertEqual(self.ac.not_arks(self.m, str(clean)), [])
        self.assertEqual(self.ac.not_arks(self.m, str(self.tmp / "nowhere")), [])

    def test_the_plan_says_what_stays_behind_and_does_not_count_it(self):
        plan = self.ac.separate_plan(self.m, self.ids["Ragnarok"])
        self.assertEqual(plan["left_out"], ["7DaysToDie", "Valheim", "VintageStory"])
        self.assertIn("7DaysToDie, Valheim, VintageStory", plan["left_out_note"])
        self.assertLess(plan["bytes"], 1000)           # the other games are 4,000 bytes and more each

    def test_the_copy_holds_ark_and_none_of_the_other_games(self):
        res = self.ac.separate(self.m, self.ids["Ragnarok"])
        new = Path(res["target"])
        for rel in ("ShooterGame/Binaries/Win64/ArkAscendedServer.exe", "Engine/Binaries/ThirdParty/lib.dll",
                    "Manifest_UFSFiles_Win64.txt", "steamapps/appmanifest_2430930.acf", "My notes/ports.txt",
                    "ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini"):
            self.assertTrue((new / rel).is_file(), rel)
        for rel in ("7DaysToDie", "Valheim", "VintageStory", "steamapps/common", "steamapps/downloading",
                    "steamapps/appmanifest_294420.acf"):
            self.assertFalse((new / rel).exists(), rel)
        self.assertIn("Left out of the copy", res["note"])
        self.assertEqual(res["left_out"], ["7DaysToDie", "Valheim", "VintageStory"])
        # the other games are untouched where they were, and the other server still points at its folder
        self.assertTrue((self.root / "7DaysToDie" / "7DaysToDieServer.exe").is_file())
        self.assertEqual(self.m.get_server("sd")["directory"], str(self.root / "7DaysToDie"))
        self.assertEqual(self.m.get_server(self.ids["Ragnarok"])["directory"], str(new))

    def test_a_second_map_does_not_pick_up_the_first_maps_copy(self):
        first = self.ac.separate(self.m, self.ids["Ragnarok"])["target"]
        # a third map so The Island still shares the old folder with one other
        self.m.setup_ark_cluster(str(self.root), "Tofu", ["Aberration"], settings={})
        ab = next(s["id"] for s in self.m.load_servers() if s.get("arkFriendly") == "Aberration")
        second = self.ac.separate(self.m, ab)["target"]
        self.assertNotEqual(os.path.normcase(first), os.path.normcase(second))
        self.assertFalse(os.path.normcase(second).startswith(os.path.normcase(first) + os.sep))
        self.assertFalse((Path(second) / "7DaysToDie").exists())

    def test_health_page_says_when_an_install_folder_holds_other_things(self):
        chk = self.ac.check(self.m, self.ids["The Island"])
        hit = [i for i in chk["issues"] if "aren't ARK's" in i["title"]]
        self.assertEqual(len(hit), 1, chk["issues"])
        self.assertIn("Other servers run from folders inside it: 7DaysToDie", hit[0]["fix"])
        self.assertIn("no server in Tofu runs from them: Valheim, VintageStory", hit[0]["fix"])
        self.assertEqual(sorted(hit[0]["servers"]), sorted(self.ids.values()))

    def test_health_page_finds_what_an_older_copy_brought_along(self):
        # what 1.1.4 and older left behind: a map's own folder with a copy of another game in it
        import shutil
        new = Path(self.ac.separate(self.m, self.ids["Ragnarok"])["target"])
        shutil.copytree(self.root / "7DaysToDie", new / "7DaysToDie")       # what 1.1.4 did
        _put(new / "Only here" / "Game.exe", "not a copy")                   # no original anywhere: stays
        chk = self.ac.check(self.m, self.ids["Ragnarok"])
        hit = [i for i in chk["issues"] if "Copies of other games" in i["title"] and str(new) in i["title"]]
        self.assertEqual(len(hit), 1, chk["issues"])
        self.assertIn("7DaysToDie was copied here", hit[0]["fix"])
        self.assertEqual(hit[0]["action"], "remove_copies")
        self.assertEqual(hit[0]["servers"], [self.ids["Ragnarok"]])
        rest = [i for i in chk["issues"] if "aren't ARK's" in i["title"] and str(new) in i["title"]]
        self.assertEqual(len(rest), 1)
        self.assertIn("Only here", rest[0]["fix"])
        self.assertNotIn("7DaysToDie", rest[0]["fix"])

    def test_the_copies_are_removed_and_nothing_else(self):
        new = Path(self.ac.separate(self.m, self.ids["Ragnarok"])["target"])
        _put(new / "7DaysToDie" / "7DaysToDieServer.exe", "copy" * 1000)
        _put(new / "Valheim" / "steamapps" / "appmanifest_896660.acf", "v")
        _put(new / "Only here" / "Game.exe", "not a copy")
        self.m.is_running = lambda sid: sid == self.ids["Ragnarok"]
        with self.assertRaisesRegex(RuntimeError, "Stop ARK - Ragnarok first"):
            self.ac.fix(self.m, self.ids["Ragnarok"], "remove_copies")
        self.assertTrue((new / "7DaysToDie").exists())
        self.m.is_running = lambda sid: False
        r = self.ac.fix(self.m, self.ids["The Island"], "remove_copies")      # any map of the cluster
        self.assertIn("Removed 2 copied folders", r["note"])
        self.assertFalse((new / "7DaysToDie").exists())
        self.assertFalse((new / "Valheim").exists())
        self.assertTrue((new / "Only here" / "Game.exe").is_file())
        self.assertTrue((new / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe").is_file())
        self.assertTrue((self.root / "7DaysToDie" / "7DaysToDieServer.exe").is_file())      # the original
        self.assertTrue((self.root / "Valheim" / "valheim_server_Data" / "level0").is_file())
        self.assertEqual(self.ac.fix(self.m, self.ids["Ragnarok"], "remove_copies")["removed"], [])

    def test_a_folder_with_files_of_its_own_is_not_a_copy(self):
        import shutil
        new = Path(self.ac.separate(self.m, self.ids["Ragnarok"])["target"])
        shutil.copytree(self.root / "Valheim", new / "Valheim")
        _put(new / "Valheim" / "my_own_notes.txt", "mine")                  # not in the original
        _put(new / "7DaysToDie" / "7DaysToDieServer.exe", "a different program")
        self.assertEqual(self.ac.copied_games(self.m, str(new), [str(self.root), str(new)]), [])

    def test_an_install_reached_by_another_path_is_never_cleaned(self):
        import shutil
        new = Path(self.ac.separate(self.m, self.ids["Ragnarok"])["target"])
        shutil.copytree(self.root / "Valheim", new / "Valheim")
        alias = self.tmp / "alias-of-new"
        os.symlink(new, alias, target_is_directory=True)
        self.assertEqual(self.ac.copied_games(self.m, str(alias), [str(self.root), str(alias)]), [])
        twin = self.tmp / "alias-of-root"                           # the original seen by a second name
        os.symlink(self.root, twin, target_is_directory=True)
        self.assertFalse(self.ac._same_place(str(new), str(self.root)))
        self.assertTrue(self.ac._same_place(str(twin), str(self.root)))

    def test_when_it_cant_tell_which_is_the_original_nothing_counts(self):
        a, b = self.tmp / "A", self.tmp / "B"
        for d in (a, b):
            _put(d / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe")
            _put(d / "Palworld" / "PalServer.exe")
        made = self.m.setup_ark_cluster(str(a), "Two", ["Extinction"], settings={})
        servers = self.m.load_servers()
        servers.append(dict(made[0], id="x2", name="ARK - Other", directory=str(b), arkFriendly="Other"))
        self.m.save_servers(servers)
        self.assertEqual(self.ac.copied_games(self.m, str(a), [str(a), str(b)]), [])
        self.assertEqual(self.ac.copied_games(self.m, str(b), [str(a), str(b)]), [])

    def test_a_folder_a_server_runs_from_is_never_a_copy(self):
        new = Path(self.ac.separate(self.m, self.ids["Ragnarok"])["target"])
        _put(new / "7DaysToDie" / "7DaysToDieServer.exe", "a second server of its own")
        servers = self.m.load_servers()
        servers.append({"id": "sd2", "name": "Seven Days 2", "appId": "294420", "directory": str(new / "7DaysToDie")})
        self.m.save_servers(servers)
        self.assertEqual(self.ac.copied_games(self.m, str(new), [str(self.root), str(new)]), [])
        self.ac.fix(self.m, self.ids["Ragnarok"], "remove_copies")
        self.assertTrue((new / "7DaysToDie" / "7DaysToDieServer.exe").is_file())

    def test_a_clean_install_gets_no_such_warning(self):
        clean = self.tmp / "ASA"
        _put(clean / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe")
        made = self.m.setup_ark_cluster(str(clean), "Clean", ["Extinction", "The Center"], settings={})
        chk = self.ac.check(self.m, made[0]["id"])
        self.assertFalse([i for i in chk["issues"] if "aren't ARK's" in i["title"]], chk["issues"])
        plan = self.ac.separate_plan(self.m, made[0]["id"])
        self.assertEqual(plan["left_out"], [])
        self.assertEqual(plan["left_out_note"], "")

    def test_setup_warns_before_ark_goes_into_a_folder_of_other_games(self):
        from core import ark_setup
        other = self.tmp / "Games"
        _put(other / "Palworld" / "PalServer.exe")
        p = ark_setup.plan(self.m, str(other), "New", ["The Island"], check_os=False, lookup=False)
        warn = [w for w in p["warnings"] if "already holds other games" in w]
        self.assertEqual(len(warn), 1, p["warnings"])
        self.assertIn("Palworld", warn[0])
        self.assertIn(os.path.join(str(other), "ARK"), warn[0])
        empty = self.tmp / "JustArk"
        empty.mkdir()
        p = ark_setup.plan(self.m, str(empty), "New", ["The Island"], check_os=False, lookup=False)
        self.assertFalse([w for w in p["warnings"] if "already holds other games" in w])


if __name__ == "__main__":
    unittest.main()
