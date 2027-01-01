"""The nightly restart says which backups failed and which servers really came back."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import tofusm_agent  # noqa: E402
from core import nightly  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class NightlyTellsTheTruthTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Beta"}])).manager
        self.told = []
        self.agent = object.__new__(tofusm_agent.TofuSMAgent)
        self.agent.mgr = self.m
        self.agent.alerts = None

    def night(self, bad_backup=(), bad_start=(), start=None, reboot=False):
        def backup(sid, **k):
            if sid in bad_backup:
                raise RuntimeError("the drive is full")

        def start_server(sid, **k):
            if sid in bad_start:
                raise RuntimeError("port taken")

        plan = {"bring_back": ["a", "b"], "sleeping": [], "reasons": {"a": "", "b": ""}}
        with mock.patch.object(tofusm_agent, "agent_log"), \
             mock.patch.object(self.m, "is_running", return_value=True), \
             mock.patch.object(self.m, "stop_all"), \
             mock.patch.object(self.m, "warn_players"), \
             mock.patch.object(self.m, "backup_server_world", side_effect=backup), \
             mock.patch.object(self.m, "start_server", side_effect=start_server), \
             mock.patch.object(nightly, "config", return_value={"days": 2, "warn": [], "backup": True}), \
             mock.patch.object(nightly, "plan", return_value=plan):
            return nightly.run(self.m, notify=lambda title, text: self.told.append((title, text)),
                               log=lambda s: None, reboot=lambda: reboot, start=start)

    def text(self, part):
        return "\n".join(x for t, x in self.told if part in t)

    def test_a_failed_backup_is_told(self):
        s = self.night(bad_backup=("a",), reboot=True)
        self.assertIn("Alpha: the drive is full", self.text("backup failed"))
        self.assertNotIn("Beta", self.text("backup failed"))
        self.assertEqual(s["backed_up"], ["b"])

    def test_good_backups_say_nothing(self):
        self.night(reboot=True)
        self.assertEqual(self.text("backup failed"), "")

    def test_a_server_that_did_not_start_is_not_called_back_up(self):
        s = self.night(bad_start=("a",), start=self.agent._safe_start_now)
        self.assertEqual(s["start_failed"], ["a"])
        self.assertIn("Back up: Beta.", self.text("done"))
        self.assertIn("Couldn't start: Alpha", self.text("done"))

    def test_the_normal_start_still_counts(self):
        s = self.night(bad_start=("b",))
        self.assertEqual(s["start_failed"], ["b"])
        self.assertIn("Back up: Alpha.", self.text("done"))

    def test_all_back(self):
        s = self.night(start=self.agent._safe_start_now)
        self.assertEqual(s["start_failed"], [])
        self.assertIn("Back up: Alpha, Beta.", self.text("done"))


if __name__ == "__main__":
    unittest.main()
