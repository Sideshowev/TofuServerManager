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
        new = Path(self.ac.separate(self.m, self.ids["Ragnarok"])["target"])
        _put(new / "7DaysToDie" / "7DaysToDieServer.exe", "copy")
        chk = self.ac.check(self.m, self.ids["Ragnarok"])
        hit = [i for i in chk["issues"] if "aren't ARK's" in i["title"] and str(new) in i["title"]]
        self.assertEqual(len(hit), 1, chk["issues"])
        self.assertIn("no server in Tofu runs from them: 7DaysToDie", hit[0]["fix"])
        self.assertEqual(hit[0]["servers"], [self.ids["Ragnarok"]])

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
