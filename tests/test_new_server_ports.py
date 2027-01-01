"""Test port plan functionality."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import port_plan  # noqa: E402
from core.game_catalog import GAME_PRESETS  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


def game(app_id):
    for name in GAME_PRESETS:
        if str(GAME_PRESETS[name].get("appId")) == app_id:
            return name
    return None


class NewServerPortTests(unittest.TestCase):
    def setUp(self):
        self.eng = engine(make_env([]))
        self.m = self.eng.manager
        self.m.set_setting("default_install_dir", tempfile.mkdtemp())
        self._patcher = mock.patch.object(port_plan, "_os_busy", return_value=False)
        self._patcher.start()
        self.addCleanup(self._patcher.stop)

    def add(self, app_id, name, port=None):
        r = self.eng.api.process(
            "server.add_preset",
            {"game": game(app_id), "name": name, "port": port, "user": "t"},
        )
        self.assertTrue(r.success, r.error)
        return r.data

    def ports(self, data):
        return {
            r["role"]: r["port"]
            for r in port_plan.rows(self.m, self.m.get_server(data["server"]["id"]))
        }

    def test_a_typed_port_that_is_taken_is_swapped_and_said(self):
        a = self.add("896660", "V1", 2456)
        b = self.add("896660", "V2", 2456)
        self.assertEqual(self.ports(a)["game"], 2456)
        p = self.ports(b)["game"]
        self.assertTrue(set(range(2456, 2459)).isdisjoint(set(range(p, p + 3))))
        texts = " ".join(w["title"] + " " + w["fix"] for w in b["warnings"])
        self.assertIn("2456", texts)
        self.assertIn("V1", texts)
        self.assertIn(str(p), texts)

    def test_a_typed_port_that_is_free_is_kept(self):
        self.add("896660", "V1", 2456)
        b = self.add("896660", "V2", 2500)
        self.assertEqual(self.ports(b)["game"], 2500)
        for w in b["warnings"]:
            self.assertNotIn("couldn't be used", w["title"] + w["fix"])

    def test_two_ark_servers_never_share_an_rcon_port(self):
        a = self.add("2430930", "Ark1")
        b = self.add("2430930", "Ark2")
        self.assertNotEqual(self.ports(a)["rcon"], self.ports(b)["rcon"])

    def test_changing_one_port_leaves_a_switched_off_rcon_port_alone(self):
        a = self.add("2430930", "Ark1")
        before = self.ports(a)["rcon"]
        port_plan.set_game_port(self.m, a["server"]["id"], 7801)
        self.assertEqual(self.ports(a)["rcon"], before)


if __name__ == "__main__":
    unittest.main()
