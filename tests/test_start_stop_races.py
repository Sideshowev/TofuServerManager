"""Start and Stop pressed at awkward moments never end in two copies of one server, and a
Stop is never lost (found in a review on Jan 1)."""

import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env, wait_for  # noqa: E402


class RaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_env([{"id": "s", "name": "S", "autoRestart": True, "maxRestarts": 3}])
        self.m = engine(self.tmp).manager
        self.m.agent_available = lambda: False

    def tearDown(self):
        try:
            self.m.stop_server("s", timeout=2)
        except Exception:
            pass

    def test_start_while_the_watchdog_waits_to_restart_is_not_a_second_start(self):
        self.m._states["s"] = "restarting"
        r = self.m.start_server("s")
        self.assertEqual(r["status"], "already_starting")
        self.assertIn("again after it stopped", r["note"])
        self.assertFalse(self.m.is_running("s"))

    def test_start_stop_start_while_getting_ready_launches_once(self):
        gate = threading.Event()
        launches = []
        real_plan = self.m.launch_plan

        def slow_plan(srv, exe=None):
            gate.wait(5)                  # stands in for a long update before the start
            return real_plan(srv, exe=exe)
        results = []
        with mock.patch.object(self.m, "launch_plan", slow_plan):
            t1 = threading.Thread(target=lambda: results.append(self.m.start_server("s")))
            t1.start()
            self.assertTrue(wait_for(lambda: self.m._states.get("s") == "starting", 5))
            self.assertTrue(self.m.stop_server("s").get("cancelled_start"))
            t2 = threading.Thread(target=lambda: results.append(self.m.start_server("s")))
            t2.start()
            time.sleep(0.3)
            gate.set()
            t1.join(10)
            t2.join(10)
        statuses = sorted(r["status"] for r in results)
        launches = [r for r in results if r["status"] == "started"]
        self.assertEqual(len(launches), 1, results)
        self.assertIn(statuses[0], ("already_running", "already_starting", "cancelled"))
        self.assertTrue(self.m.is_running("s"))

    def test_a_stop_pressed_just_after_a_crash_holds(self):
        self.m.start_server("s")
        self.assertTrue(wait_for(lambda: self.m.is_running("s"), 10))
        gate = threading.Event()
        real_help = self.m.crash_help

        def slow_help(*a, **k):
            gate.wait(5)                  # reading logs and looking for copies takes a moment
            return real_help(*a, **k)
        with mock.patch.object(self.m, "crash_help", slow_help):
            info = self.m.processes["s"]
            info.proc.kill()
            self.assertTrue(wait_for(lambda: not info.is_alive, 5))
            r = self.m.stop_server("s")
            self.assertEqual(r["status"], "not_running")
            gate.set()
            time.sleep(1.5)
        self.assertFalse(wait_for(lambda: self.m.is_running("s"), 3))      # the Watchdog didn't bring it back


if __name__ == "__main__":
    unittest.main()
