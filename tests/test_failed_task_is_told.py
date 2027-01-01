"""A scheduled settings change or command that fails is told: a weekend boost must not stay on unnoticed."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import alerts, schedule_runner, settings_switch  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

BOOST_OFF = {"kind": "settings", "values": {"x": "1"}, "label": "Back to normal rates"}


class TaskFailedTests(unittest.TestCase):
    def setUp(self):
        self.e = engine(make_env([{"id": "a", "name": "Alpha"}]))
        self.m = self.e.manager
        self.told = []
        self.a = alerts.AlertCenter(self.m, log=lambda s: None)
        self.a.notify = lambda kind, sid, title, text="", **k: self.told.append((kind, sid, title, text))

    def run_task(self, cfg):
        return schedule_runner.run_task(self.m, self.e.api, "a", cfg, log=lambda s: None, alerts=self.a)

    def test_settings_that_cannot_be_written(self):
        with mock.patch.object(settings_switch, "apply", side_effect=OSError("file is locked")):
            r = self.run_task(BOOST_OFF)
        self.assertFalse(r["ran"])
        self.assertEqual(len(self.told), 1)
        kind, sid, title, text = self.told[0]
        self.assertEqual(kind, "task_failed")
        self.assertEqual(sid, "a")
        self.assertIn("Alpha", title)
        self.assertIn("Back to normal rates", text)
        self.assertIn("file is locked", text)

    def test_some_settings_refused(self):
        with mock.patch.object(settings_switch, "apply", return_value={
                "saved": 1, "failed": [{"label": "XP rate", "error": "not found"}]}):
            r = self.run_task(BOOST_OFF)
        self.assertEqual(len(self.told), 1)
        self.assertIn("XP rate: not found", self.told[0][3])
        self.assertIn("XP rate: not found", r["note"])

    def test_a_command_that_cannot_be_sent(self):
        with mock.patch.object(self.m, "is_running", return_value=True), \
             mock.patch.object(self.m, "send_console_command", side_effect=RuntimeError("no console")):
            self.run_task({"kind": "command", "commands": ["save"]})
        self.assertEqual([t[0] for t in self.told], ["task_failed"])
        self.assertIn("no console", self.told[0][3])

    def test_a_change_that_works_tells_nobody(self):
        with mock.patch.object(settings_switch, "apply", return_value={"saved": 2, "failed": []}):
            r = self.run_task(BOOST_OFF)
        self.assertTrue(r["ran"])
        self.assertEqual(self.told, [])

    def test_no_alerts_given(self):
        with mock.patch.object(settings_switch, "apply", side_effect=OSError("x")):
            r = schedule_runner.run_task(self.m, self.e.api, "a", BOOST_OFF, log=lambda s: None)
        self.assertFalse(r["ran"])

    def test_it_can_be_picked(self):
        self.assertIn("task_failed", alerts.ALL_EVENTS)
        self.assertIn("task_failed", alerts.EVENT_LABELS)
        self.assertIn("task_failed", alerts.COOLDOWN)


if __name__ == "__main__":
    unittest.main()
