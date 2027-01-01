"""A server hidden from Discord on a linked PC stays hidden on this PC's Discord panel (found in a
review on Jan 1: the linked server's own settings were dropped, so it showed and anyone could start it)."""

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import linked_pcs  # noqa: E402


class Local:
    def get_setting(self, k, d=None):
        return [{"id": "gserver", "name": "gserver", "address": "x:8792", "key_protected": ""}] \
            if k == "linked_pcs" else d

    def get_all_statuses(self):
        return []

    def get_server(self, sid):
        return None


class LinkedVisibleTests(unittest.TestCase):
    def test_discord_visible_comes_along(self):
        local = Local()
        f = linked_pcs.fleet(local)
        f._cache["gserver"] = {"at": time.time(), "ok": True, "data": {
            "statuses": [{"id": "s1", "name": "Staff test world", "isRunning": False}],
            "servers": {"s1": {"name": "Staff test world", "discordVisible": False, "clusterId": "Bao"}}}}
        fm = linked_pcs.FleetManager(local)
        sid = fm.get_all_statuses()[0]["id"]
        got = fm.get_server(sid)
        self.assertIs(got["discordVisible"], False)
        self.assertNotIn("clusterId", got)        # its cluster's Start ARK runs on the other PC, not here
        self.assertTrue(got["remote"])


if __name__ == "__main__":
    unittest.main()
