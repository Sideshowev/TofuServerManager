"""Two ARK clusters can each have The Island (found in a review on Jan 1: the second cluster's
Island was skipped as "Already set up" because the check went by server name)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import ark_setup, port_plan  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class TwoClusterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_env([])
        self.m = engine(self.tmp).manager
        self.pvp = self.tmp / "ASA PvP"
        self.pve = self.tmp / "ASA PvE"
        for d in (self.pvp, self.pve):
            d.mkdir()
        ark_setup.create(self.m, str(self.pvp), "PvP", ["The Island"], settings={"adminPassword": "a"},
                         check_os=False, lookup=False)

    def test_a_second_cluster_gets_its_own_island(self):
        p = ark_setup.plan(self.m, str(self.pve), "PvE", ["The Island"], check_os=False, lookup=False)
        self.assertTrue(p["ok"], p["problems"])
        row = p["maps"][0]
        self.assertNotIn("skip", row)
        self.assertEqual(row["server"], "ARK - The Island (PvE)")
        made = ark_setup.create(self.m, str(self.pve), "PvE", ["The Island"], settings={"adminPassword": "a"},
                                check_os=False, lookup=False)
        self.assertEqual(len(made["created"]), 1)
        names = sorted(s["name"] for s in self.m.load_servers())
        self.assertEqual(names, ["ARK - The Island", "ARK - The Island (PvE)"])
        self.assertEqual(port_plan.clash_pairs(self.m), [])               # ports moved apart

    def test_the_same_cluster_still_skips_a_map_it_has(self):
        p = ark_setup.plan(self.m, "", "PvP", ["The Island"], check_os=False, lookup=False)
        self.assertEqual(p["maps"][0].get("skip"), "Already set up")
        self.assertEqual(self.m.setup_ark_cluster(str(self.pvp), "PvP", ["The Island"]), [])

    def test_two_clusters_in_one_install_dont_share_a_world(self):
        p = ark_setup.plan(self.m, str(self.pvp), "Other", ["The Island"], check_os=False, lookup=False)
        self.assertIn("already saves its world in TheIsland", p["maps"][0].get("skip") or "")


if __name__ == "__main__":
    unittest.main()
