"""A scheduled game update set to wait until nobody plays waits for every map it stops, not just
its own (found in a review on Jan 1: an ARK cluster's update kicked players off the other maps)."""

import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import schedule_runner  # noqa: E402


class M:
    def __init__(self, players):
        self.players = players

    def get_server(self, sid):
        return {"id": sid, "name": sid, "clusterId": "c1", "appId": "376030"}

    def player_count(self, sid):
        return self.players[sid]

    def is_running(self, sid):
        return True

    def _read_registry(self, sid):
        return {"players_at": 1}

    def update_group(self, sid):
        return ["mapA", "mapB"]


class Api:
    def __init__(self):
        self.calls = []

    def process(self, op, params, user_id=None):
        self.calls.append((op, params))
        return types.SimpleNamespace(success=True, data={"status": "updated"})


class ScheduleUpdateGroupTests(unittest.TestCase):
    def run_(self, players):
        api = Api()
        r = schedule_runner.run_task(M(players), api, "mapA",
                                     {"kind": "update", "skip_if_players": True, "postpone_minutes": 0},
                                     log=lambda *a: None, wait=lambda s: True)
        return r, api.calls

    def test_players_on_another_map_hold_it(self):
        r, calls = self.run_({"mapA": 0, "mapB": 3})
        self.assertFalse(r["ran"])
        self.assertEqual(calls, [])

    def test_all_empty_runs_and_checks_again_at_the_update(self):
        r, calls = self.run_({"mapA": 0, "mapB": 0})
        self.assertTrue(r["ran"])
        self.assertTrue(calls[0][1]["skip_if_players"])


if __name__ == "__main__":
    unittest.main()
