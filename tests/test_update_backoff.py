"""An automatic game update that fails waits hours before it tries again (found in a review on Jan 1:
it retried every 30 minutes, each time with a new before-update backup that pushed out older ones)."""

import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import update_backoff  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class UpdateBackoffTests(unittest.TestCase):
    def test_the_waits_grow(self):
        now = 100000.0
        self.assertFalse(update_backoff.waiting({}, now))
        rec = {"auto_update_failures": 1, "auto_update_failed_at": now}
        self.assertTrue(update_backoff.waiting(rec, now + 2 * 3600))
        self.assertFalse(update_backoff.waiting(rec, now + 3 * 3600 + 1))
        rec["auto_update_failures"] = 9
        self.assertTrue(update_backoff.waiting(rec, now + 20 * 3600))
        self.assertFalse(update_backoff.waiting(rec, now + 24 * 3600 + 1))

    def test_the_agent_holds_off_after_a_failure_and_starts_again_after_a_good_one(self):
        from tofusm_agent import TofuSMAgent
        tmp = make_env([{"id": "a", "name": "A", "appId": "896660", "autoUpdateWhenEmpty": True}])
        agent = TofuSMAgent.__new__(TofuSMAgent)
        eng = engine(tmp)
        agent.mgr = eng.manager
        calls, ok = [], {"v": False}

        class Api:
            def process(self, action, params, user_id=None):
                calls.append(params)
                return type("R", (), {"success": ok["v"], "error": "Disk full"})()

        class Alerts:
            def on_event(self, *a, **k):
                pass
        agent.engine = type("E", (), {"api": Api()})()
        agent.alerts = Alerts()
        agent.mgr.is_running = lambda sid: True
        agent.mgr.player_count = lambda sid: 0
        agent._auto_update({"a": True})
        agent._auto_update({"a": True})                       # half an hour later
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0]["skip_if_players"])
        agent.mgr._write_registry("a", auto_update_failed_at=time.time() - 4 * 3600)
        ok["v"] = True
        agent._auto_update({"a": True})
        self.assertEqual(len(calls), 2)
        self.assertFalse(agent.mgr._read_registry("a").get("auto_update_failures"))


if __name__ == "__main__":
    unittest.main()
