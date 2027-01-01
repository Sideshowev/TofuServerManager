"""ARK faults found in a review on Jan 1: mod lists, passwords, +Key lines, zero weights."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import server_manager as SM  # noqa: E402
from test_engine import engine, make_env  # noqa: E402
from core import ark_ini  # noqa: E402


def cluster():
    tmp = make_env([])
    inst = tmp / "ASA"
    (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
    m = engine(tmp).manager
    made = m.setup_ark_cluster(str(inst), "C", ["The Island", "Ragnarok"], settings={"adminPassword": "a"})
    return m, made, inst


class ArkSmallFaultTests(unittest.TestCase):
    def test_mod_lists_typed_any_way_become_comma_separated_ids(self):
        self.assertEqual(SM.clean_ark_mods("928988 929420"), "928988,929420")
        self.assertEqual(SM.clean_ark_mods("928988; 929420,\n928988 ,"), "928988,929420")
        self.assertEqual(SM.clean_ark_mods(""), "")
        m, made, _ = cluster()
        m.apply_cluster_settings("C", {"adminPassword": "a", "mods": "928988 929420"})
        for s in made:
            args = m.get_server(s["id"])["launchArgs"]
            self.assertIn("-mods=928988,929420", args)
        self.assertEqual(m.get_cluster_settings("C")["mods"], "928988,929420")

    def test_passwords_ark_would_cut_off_are_refused(self):
        m, made, _ = cluster()
        for bad in ("ab?cd", "two words", 'qu"ote'):
            with self.assertRaisesRegex(ValueError, "can't contain spaces, \\? or quotes"):
                m.apply_cluster_settings("C", {"adminPassword": bad})
        with self.assertRaisesRegex(ValueError, "server password"):
            m.apply_cluster_settings("C", {"adminPassword": "ok", "serverPassword": "a?b"})
        self.assertIn("ServerAdminPassword=a", m.get_server(made[0]["id"])["launchArgs"])    # unchanged
        with self.assertRaises(ValueError):
            m.setup_ark_cluster(str(Path(made[0]["directory"])), "D", ["Aberration"], settings={"adminPassword": "x y"})

    def test_plus_lines_are_read_and_replaced(self):
        p = Path(tempfile.mkdtemp()) / "Game.ini"
        p.write_text("[/script/shootergame.shootergamemode]\n"
                     '+NPCReplacements=(FromClassName="Raptor_Character_BP_C",ToClassName="")\n'
                     '-NPCReplacements=(FromClassName="Dodo_Character_BP_C",ToClassName="")\n'
                     "OtherKey=1\n")
        self.assertEqual([r["from"] for r in ark_ini.read_spawns(str(p))], ["Raptor_Character_BP_C"])
        ark_ini.write_keys(str(p), {"NPCReplacements": ark_ini.spawn_lines([{"from": "Rex_Character_BP_C", "to": ""}])})
        text = p.read_text()
        self.assertNotIn("Raptor", text)
        self.assertNotIn("Dodo", text)
        self.assertEqual(text.count("NPCReplacements"), 1)
        self.assertIn("OtherKey=1", text)

    def test_an_item_weight_of_zero_stays_zero(self):
        line = ark_ini.loot_to_struct({"crate": "SupplyCrate_Level03_C", "mode": "add", "sets": [
            {"name": "S", "entries": [{"items": [{"cls": "PrimalItem_A_C", "weight": 0.0},
                                                 {"cls": "PrimalItem_B_C", "weight": 2}], "weight": 1}]}]})
        self.assertIn("ItemsWeights=(0.0,2.0)", line.replace(" ", ""))


if __name__ == "__main__":
    unittest.main()
