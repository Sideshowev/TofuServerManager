"""A server that can't start on its schedule, or by itself, is told to the owner and not only logged."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import tofusm_agent  # noqa: E402
from core import schedule_runner  # noqa: E402
from core.alerts import AlertCenter  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class FailedStartIsToldTests(unittest.TestCase):
    def setUp(self):
        self.e = engine(make_env([{"id": "a", "name": "Alpha"}]))
        self.m = self.e.manager
        self.alerts = AlertCenter(self.m)
        self.told = []
        self.alerts.notify = lambda event, sid, title, text, **k: self.told.append((event, sid, title, text))
        patch = mock.patch.object(self.m, "start_server", side_effect=RuntimeError("port 2456 is taken"))
        patch.start()
        self.addCleanup(patch.stop)

    def agent(self):
        a = object.__new__(tofusm_agent.TofuSMAgent)
        a.mgr = self.m
        a.alerts = self.alerts
        return a

    def test_a_scheduled_start_that_fails_is_told(self):
        r = schedule_runner.run_task(self.m, self.e.api, "a", {"kind": "start"}, log=lambda s: None, alerts=self.alerts)
        self.assertIs(r["ran"], False)
        self.assertEqual(len(self.told), 1)
        event, sid, title, text = self.told[0]
        self.assertEqual(event, "start_failed")
        self.assertIn("Alpha", title)
        self.assertIn("scheduled start", text)
        self.assertIn("port 2456 is taken", text)

    def test_a_start_with_the_pc_that_fails_is_told(self):
        with mock.patch.object(tofusm_agent, "agent_log"):
            self.agent()._safe_start("a")
        self.assertEqual(len(self.told), 1)
        self.assertIn("started by itself", self.told[0][3])
        self.assertIn("port 2456 is taken", self.told[0][3])

    def test_a_failing_alert_never_stops_the_service(self):
        self.alerts.notify = mock.Mock(side_effect=OSError("no internet"))
        with mock.patch.object(tofusm_agent, "agent_log") as log:
            self.agent()._safe_start("a")  # raises nothing
        self.assertTrue(any("no internet" in str(c) for c in log.call_args_list))

    def test_no_alerts_set_up_is_fine(self):
        a = self.agent()
        a.alerts = None
        with mock.patch.object(tofusm_agent, "agent_log"):
            a._safe_start("a")
        self.assertEqual(self.told, [])

    def test_a_failed_restart_still_says_so(self):
        self.alerts.on_event("start_failed", "a", {"name": "Alpha", "error": "x"})
        self.assertIn("stopped it to restart it", self.told[0][3])

    def test_a_start_that_works_tells_nothing(self):
        self.m.start_server.side_effect = None
        schedule_runner.run_task(self.m, self.e.api, "a", {"kind": "start"}, log=lambda s: None, alerts=self.alerts)
        self.assertEqual(self.told, [])


if __name__ == "__main__":
    unittest.main()
