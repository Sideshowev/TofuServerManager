"""Two Valheim servers on one PC keep their own worlds (seventh review, Jan 1): Valheim keeps every
server's worlds in one folder per Windows user, and Tofu names every world "Dedicated"."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from core import game_defaults as gd  # noqa: E402
from core import save_places as sp  # noqa: E402


class ValheimOwnWorldTests(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        p = mock.patch.object(sp, "_local_low", lambda *parts: os.path.join(self.home, *parts))
        p.start()
        self.addCleanup(p.stop)

    def _new(self, name, others):
        d = tempfile.mkdtemp()
        s = {"id": name, "appId": "896660", "name": name, "directory": d, "port": 2456, "launchArgs": ""}
        s["launchArgs"] = gd.new_server_args(s, others)
        s["launchArgs"] = gd.required(s)[0]
        return s

    def test_two_new_servers_get_two_worlds(self):
        a = self._new("Alpha", [])
        b = self._new("Beta", [a])
        wa = sp._valheim(a["directory"], a["launchArgs"])[0]
        wb = sp._valheim(b["directory"], b["launchArgs"])[0]
        self.assertNotEqual(wa, wb)
        self.assertTrue(wa.startswith(a["directory"]), wa)

    def test_the_owners_own_world_is_kept(self):
        world = os.path.join(self.home, "IronGate", "Valheim", "worlds_local", "Dedicated.db")
        os.makedirs(os.path.dirname(world))
        open(world, "wb").close()
        a = self._new("Alpha", [])
        self.assertNotIn("-savedir", a["launchArgs"])
        self.assertEqual(sp._valheim(a["directory"], a["launchArgs"])[0], world)
        b = self._new("Beta", [a])
        self.assertIn("-savedir", b["launchArgs"])


if __name__ == "__main__":
    unittest.main()
