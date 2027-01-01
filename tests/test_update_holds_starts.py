"""While SteamCMD updates an install, no server of that install can be started - the stopped ones
included (found in a review on Jan 1: only the servers that were running were marked updating)."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env  # noqa: E402


class UpdateHoldsStartsTests(unittest.TestCase):
    def setUp(self):
        tmp = make_env([{"id": "a", "name": "MapA", "appId": "376030", "_dir": "ark", "clusterId": "c1"},
                        {"id": "b", "name": "MapB", "appId": "376030", "_dir": "ark", "clusterId": "c1"}])
        self.m = engine(tmp).manager
        self.m.agent_available = lambda: False

    def test_a_start_during_the_update_is_held(self):
        m, seen = self.m, {}

        def fake_update(*a, **k):
            seen["busy"] = (m._busy_state("a"), m._busy_state("b"))
            seen["start_b"] = m.start_server("b", user="discord").get("status")
        with mock.patch.object(m, "_steamcmd_app_update", side_effect=fake_update), \
                mock.patch.object(m, "check_steam_update", return_value={"update_available": True, "installed": "1"}), \
                mock.patch.object(m, "_backup_before_update", return_value=({}, [])):
            self.assertEqual(m.update_server("a")["status"], "updated")
        self.assertEqual(seen["busy"], ("updating", "updating"))
        self.assertNotEqual(seen["start_b"], "started")
        self.assertIsNone(m._busy_state("a"))
        self.assertIsNone(m._busy_state("b"))
        self.assertFalse(m.is_running("b"))

    def test_a_failed_backup_leaves_nothing_held(self):
        m = self.m
        with mock.patch.object(m, "check_steam_update", return_value={"update_available": True, "installed": "1"}), \
                mock.patch.object(m, "_backup_before_update", side_effect=RuntimeError("disk full")):
            with self.assertRaises(RuntimeError):
                m.update_server("a")
        self.assertIsNone(m._busy_state("a"))
        self.assertIsNone(m._busy_state("b"))


if __name__ == "__main__":
    unittest.main()
