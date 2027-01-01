"""A save for every map of a cluster keeps what a map with its own install has of its own
(found in a review on Jan 1): only what the page changed goes everywhere."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env  # noqa: E402
from core import ark_cluster as AC, ark_drops, ark_ini, ark_levels  # noqa: E402


def crate(name, item):
    return {"crate": name, "mode": "add", "sets_min": 1, "sets_max": 1, "no_repeat_sets": True,
            "sets": [{"name": "S", "no_repeat": True, "entries": [
                {"items": [{"cls": item, "weight": 1.0}], "weight": 1.0, "qty_min": 1, "qty_max": 1,
                 "quality_min": 0, "quality_max": 0, "blueprint": 0}]}]}


class AllMapsSaveTests(unittest.TestCase):
    def setUp(self):
        tmp = make_env([])
        inst = tmp / "ASA"
        (inst / "ShooterGame" / "Binaries" / "Win64").mkdir(parents=True)
        (inst / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe").write_text("x")
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        self.m = engine(tmp).manager
        made = self.m.setup_ark_cluster(str(inst), "C", ["The Island", "Ragnarok", "The Center"],
                                        settings={"adminPassword": "a"})
        self.ids = {e["arkFriendly"]: e["id"] for e in made}
        self.rag_dir = AC.separate(self.m, self.ids["Ragnarok"])["target"]
        self.isl = self.ids["The Island"]
        self.rag = self.ids["Ragnarok"]
        AC.save_loot(self.m, self.rag, [crate("SupplyCrate_RagOnly_C", "PrimalItem_Rag_C")], where="this")
        AC.save_stacks(self.m, self.rag, [{"cls": "PrimalItemResource_Stone_C", "max": 500}], where="this")

    def _loot(self, d):
        return {r["crate"] for r in ark_ini.read_loot(ark_ini.game_ini(d))}

    def test_mod_items_for_every_map_keep_a_maps_own_drops(self):
        ark_drops.add_items(self.m, self.isl, ["SupplyCrate_Level15_C"], ["PrimalItem_Mod_C"])
        self.assertEqual(self._loot(self.rag_dir), {"SupplyCrate_RagOnly_C", "SupplyCrate_Level15_C"})
        shared = self.m.get_server(self.isl)["directory"]
        self.assertEqual(self._loot(shared), {"SupplyCrate_Level15_C"})

    def test_a_drop_removed_on_the_page_goes_everywhere_but_others_stay(self):
        AC.save_loot(self.m, self.isl, [crate("SupplyCrate_Level03_C", "PrimalItem_A_C")])
        self.assertIn("SupplyCrate_Level03_C", self._loot(self.rag_dir))
        AC.save_loot(self.m, self.isl, [])
        self.assertEqual(self._loot(self.rag_dir), {"SupplyCrate_RagOnly_C"})

    def test_stacks_for_every_map_keep_a_maps_own(self):
        AC.save_stacks(self.m, self.isl, [{"cls": "PrimalItemResource_Wood_C", "max": 300}])
        rows = {r["cls"]: r["max"] for r in ark_ini.read_stacks(ark_ini.game_ini(self.rag_dir))}
        self.assertEqual(rows, {"PrimalItemResource_Stone_C": 500, "PrimalItemResource_Wood_C": 300})

    def test_levels_of_a_maps_own_are_left_and_said(self):
        AC.save_levels(self.m, self.rag, {"player": [10, 30, 60], "dino": None}, where="this")
        r = AC.save_levels(self.m, self.isl, {"player": [5, 15], "dino": None})
        self.assertIn("ARK - Ragnarok has levels of its own", r["note"])
        self.assertEqual(ark_levels.read(ark_ini.game_ini(self.rag_dir))["player"][:3], [10, 30, 60])


if __name__ == "__main__":
    unittest.main()
