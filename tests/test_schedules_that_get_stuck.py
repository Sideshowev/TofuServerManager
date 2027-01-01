"""A backup schedule that never gets to run is pointed out, and one stuck map doesn't hold up the others."""

import os
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import checkup, schedule_runner, schedules, settings_switch  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

DAY = 86400


class BackupScheduleNeverRunsTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.base = self.m.config_path.parent
        self.world = Path(self.m.get_server("a")["directory"]) / "world.db"
        self.world.write_bytes(b"x" * 5000)

    def backup(self, days_old):
        zip_path = self.m.backup_server_world("a")["zip_path"]
        at = time.time() - days_old * DAY
        os.utime(zip_path, (at, at))

    def schedule(self, set_days_ago, **cfg):
        return_value = time.time() - set_days_ago * DAY
        with mock.patch.object(schedules.time, "time", return_value=return_value):
            schedules.save(self.base, "a", dict(
                {"kind": "backup", "enabled": True, "mode": "daily", "times": ["04:00"]}, **cfg))

    def found(self):
        items = checkup.run(self.m, firewall=False, force=True)["items"]
        return [i for i in items if "backup schedule" in i["title"].lower()]

    def test_an_old_backup_with_a_schedule_is_pointed_out(self):
        self.backup(30)
        self.schedule(60)
        f = self.found()
        self.assertEqual(len(f), 1)
        self.assertIn("30 days", f[0]["fix"])
        self.assertIn("Every day at 04:00", f[0]["fix"])

    def test_a_schedule_that_never_made_one(self):
        self.schedule(10)
        self.assertEqual(len(self.found()), 1)

    def test_a_fresh_backup_is_fine(self):
        self.backup(1)
        self.schedule(60)
        self.assertEqual(self.found(), [])

    def test_a_new_schedule_gets_its_chance(self):
        self.backup(30)
        self.schedule(0)
        self.assertEqual(self.found(), [])

    def test_a_weekly_schedule_waits_a_week(self):
        self.backup(7)
        self.schedule(60, days=[0])
        self.assertEqual(self.found(), [])

    def test_a_weekly_schedule_that_is_late(self):
        self.backup(12)
        self.schedule(60, days=[0])
        self.assertEqual(len(self.found()), 1)


class BackupWaitTests(unittest.TestCase):
    def w(self, *cfgs):
        return schedules.backup_wait({"backup:%d" % n: dict({"kind": "backup", "enabled": True}, **c)
                                      for n, c in enumerate(cfgs)})

    def test_daily_without_days_is_day(self):
        self.assertEqual(self.w({"mode": "daily"}), DAY)

    def test_daily_with_days(self):
        self.assertEqual(self.w({"mode": "daily", "days": [0, 2]}), 5 * DAY)

    def test_daily_with_single_day(self):
        self.assertEqual(self.w({"mode": "daily", "days": [3]}), 7 * DAY)

    def test_interval_hours(self):
        self.assertEqual(self.w({"mode": "interval", "hours": 6}), 6 * 3600)

    def test_smallest_of_two_counts(self):
        self.assertEqual(self.w({"mode": "interval", "hours": 6}, {"mode": "interval", "hours": 3}), 3 * 3600)

    def test_event_mode_is_none(self):
        self.assertIsNone(self.w({"mode": "event"}))

    def test_disabled_schedule_is_none(self):
        self.assertIsNone(self.w({"mode": "daily", "enabled": False}))

    def test_backup_wait_none(self):
        self.assertIsNone(schedules.backup_wait(None))


class OneMapCannotRestartTests(unittest.TestCase):
    def run_it(self, bad):
        e = engine(make_env([{"id": i, "name": i.upper(), "clusterId": "c"} for i in "xyz"]))
        m = e.manager
        done = []

        def restart(sid, user=None):
            done.append(sid)
            if sid in bad:
                raise RuntimeError("port taken")

        with mock.patch.object(m, "restart_server", side_effect=restart), \
             mock.patch.object(m, "is_running", return_value=True), \
             mock.patch.object(m, "warn_players"), \
             mock.patch.object(settings_switch, "apply", return_value={"saved": 2}), \
             mock.patch.object(settings_switch, "_is_ark", return_value=True):
            r = schedule_runner.run_task(m, e.api, "x", {"kind": "settings", "restart": True}, log=lambda s: None)
        return done, r

    def test_one_bad_map_others_restart(self):
        done, r = self.run_it("x")
        self.assertEqual(done, ["x", "y", "z"])
        self.assertTrue(r["ran"])
        self.assertIn("X (port taken)", r["note"])

    def test_all_bad_maps_no_run(self):
        _, r = self.run_it("xyz")
        self.assertFalse(r["ran"])

    def test_no_bad_maps_restart_succeeds(self):
        done, r = self.run_it("")
        self.assertTrue(r["ran"])
        self.assertEqual(r["note"], "Changed 2 setting(s) and restarted.")


if __name__ == "__main__":
    unittest.main()
