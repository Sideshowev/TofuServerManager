"""A server Tofu can't stop is told to the owner: a scheduled or automatic restart has nobody watching."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import server_manager  # noqa: E402
from core import alerts, schedule_runner  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class WontStopTests(unittest.TestCase):
    def setUp(self):
        self.e = engine(make_env([{"id": "a", "name": "Alpha"}]))
        self.m = self.e.manager
        self.told = []
        self.a = alerts.AlertCenter(self.m, log=lambda s: None)
        self.a.notify = lambda kind, sid, title, text="", **k: self.told.append((kind, sid, title, text))

        # A process that never ends
        info = mock.Mock(pid=4242, is_alive=True, adopted=False, exit_code=None)
        info.name = "Alpha"
        info.wait.return_value = False
        self.m.processes["a"] = info

        # Patch several methods, adding cleanup for each
        patches = [
            mock.patch.object(server_manager, "kill_tree"),
            mock.patch.object(self.m, "_request_graceful_stop", return_value=True),
            mock.patch.object(self.m, "is_running", return_value=True),
            mock.patch.object(self.m, "warn_players"),
            mock.patch.object(self.m, "_emit", side_effect=lambda event, sid, **i: self.a.on_event(event, sid, i)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        self.addCleanup(self.m.processes.pop, "a", None)

    def test_a_stop_that_fails_is_told(self):
        with self.assertRaises(RuntimeError):
            self.m.stop_server("a", timeout=0)
        self.assertEqual(len(self.told), 1)
        kind, sid, title, text = self.told[0]
        self.assertEqual(kind, "stop_failed")
        self.assertEqual(sid, "a")
        self.assertIn("Alpha", title)
        self.assertIn("won't stop", title)
        self.assertIn("Task Manager", text)

    def test_a_scheduled_restart_that_cannot_stop_is_told_once(self):
        with mock.patch.object(self.m, "start_server") as start:
            r = schedule_runner.run_task(self.m, self.e.api, "a", {"kind": "restart"}, log=lambda s: None, alerts=self.a)
            self.assertEqual(r["ran"], False)
            start.assert_not_called()
            self.assertEqual([t[0] for t in self.told], ["stop_failed"])

    def test_it_is_one_of_the_alerts_people_can_pick(self):
        self.assertIn("stop_failed", alerts.ALL_EVENTS)
        self.assertEqual(alerts.EVENT_LABELS["stop_failed"], "A server couldn't be stopped")
        self.assertIn("stop_failed", alerts.COOLDOWN)
        self.assertTrue(self.a.enabled("stop_failed"))


if __name__ == "__main__":
    unittest.main()
