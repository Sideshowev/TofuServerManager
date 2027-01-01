"""Round 139: keep one backup a day, a week and a month going back, under a size limit per server.
Temporary folders only."""
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

import server_manager as SM
from core import backup_retention as R
from core import settings_form

DAY = 86400


def _local_noon(days_ago, now):
    t = time.localtime(now - days_ago * DAY)
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, 12, 0, 0, 0, 0, -1))


class ChooseTests(unittest.TestCase):
    def setUp(self):
        self.now = _local_noon(0, time.time()) + 3600      # 1 PM today, so every noon is in the past
        # two backups a day for 90 days, 1 MB each
        self.items = []
        for d in range(90):
            noon = _local_noon(d, self.now)
            self.items.append(("d%02d-a.zip" % d, noon, 1024 ** 2))
            self.items.append(("d%02d-b.zip" % d, noon - 3600, 1024 ** 2))

    def test_newest_only_is_the_old_behaviour(self):
        keep = R.choose(self.items, 3, now=self.now)
        self.assertEqual(keep, {"d00-a.zip", "d00-b.zip", "d01-a.zip"})

    def test_one_a_day_keeps_the_newest_of_each_day(self):
        keep = R.choose(self.items, 1, daily=7, now=self.now)
        self.assertEqual(keep, {"d%02d-a.zip" % d for d in range(7)})

    def test_weeks_and_months_reach_further_back(self):
        keep = R.choose(self.items, 1, daily=3, weekly=4, monthly=3, now=self.now)
        days = sorted(int(n[1:3]) for n in keep)
        months = {time.strftime("%Y-%m", time.localtime(self.now - d * DAY)) for d in days}
        self.assertEqual(len(months), 3, days)           # this month and the two before
        self.assertLessEqual(len(keep), 1 + 3 + 4 + 3)
        self.assertTrue(all(n.endswith("-a.zip") for n in keep))   # the newest of each period

    def test_days_without_backups_do_not_use_up_slots(self):
        sparse = [i for i in self.items if int(i[0][1:3]) % 10 == 0]   # a backup every 10 days
        keep = R.choose(sparse, 1, daily=3, now=self.now)
        self.assertEqual(keep, {"d00-a.zip", "d10-a.zip", "d20-a.zip"})

    def test_size_limit_drops_the_oldest_but_never_the_newest(self):
        keep = R.choose(self.items, 1, daily=30, max_gb=10 / 1024, now=self.now)   # 10 MB
        self.assertEqual(len(keep), 10)
        self.assertIn("d00-a.zip", keep)
        self.assertNotIn("d29-a.zip", keep)
        keep = R.choose(self.items, 5, max_gb=0.0001, now=self.now)
        self.assertEqual(keep, {"d00-a.zip"})
        # backups marked keep count toward the limit
        keep = R.choose(self.items, 10, max_gb=10 / 1024, protected_bytes=6 * 1024 ** 2, now=self.now)
        self.assertEqual(len(keep), 4)

    def test_future_dated_backup_counts_as_oldest(self):
        items = [("future.zip", self.now + 300 * DAY, 1), ("new.zip", self.now, 1), ("old.zip", self.now - DAY, 1)]
        self.assertEqual(R.choose(items, 2, now=self.now), {"new.zip", "old.zip"})

    def test_describe(self):
        self.assertEqual(R.describe({"keep": 10}), "Keeps the newest 10.")
        self.assertEqual(R.describe({"keep": 5, "daily": 7, "monthly": 1, "max_gb": 50}),
                         "Keeps the newest 5, one a day for 7 days and one a month for 1 month, "
                         "using at most 50 GB per server.")


class PruneFolderTests(unittest.TestCase):
    def setUp(self):
        self.d = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_folder_keeps_daily_backups_and_marked_ones(self):
        now = time.time()
        for d in range(20):
            p = self.d / ("b%02d.zip" % d)
            p.write_bytes(b"PK" * 10)
            when = now - d * DAY
            os.utime(p, (when, when))
        (self.d / "pre_restore_x.zip").write_bytes(b"PK")
        removed = SM.ServerManager._prune_backups(self.d, 2, protect={"b19.zip"},
                                                  tiers={"daily": 5, "weekly": 0, "monthly": 0, "max_gb": 0})
        left = sorted(p.name for p in self.d.glob("*.zip"))
        self.assertEqual(left, ["b00.zip", "b01.zip", "b02.zip", "b03.zip", "b04.zip", "b19.zip",
                                "pre_restore_x.zip"])
        self.assertEqual(removed, 14)

    def test_without_tiers_nothing_changes(self):
        now = time.time()
        for d in range(4):
            p = self.d / ("b%d.zip" % d)
            p.write_bytes(b"PK")
            os.utime(p, (now - d * DAY, now - d * DAY))
        SM.ServerManager._prune_backups(self.d, 2)
        self.assertEqual(sorted(p.name for p in self.d.glob("*.zip")), ["b0.zip", "b1.zip"])


class SettingsTests(unittest.TestCase):
    def test_settings_window_reads_the_new_boxes(self):
        out, problems = settings_form.read({"max_restarts": "5", "stability": "10", "keep": "10", "reserve": "2", "keep_daily": "7", "keep_weekly": "4",
                                            "keep_monthly": "6", "max_gb": "25.5"})
        self.assertEqual(problems, [])
        self.assertEqual((out["backup_keep_daily"], out["backup_keep_weekly"], out["backup_keep_monthly"],
                          out["backup_max_gb"]), (7, 4, 6, 25.5))
        out, problems = settings_form.read({"keep": "10", "reserve": "2", "keep_daily": "lots"})
        self.assertTrue(problems)

    def test_tiers_from_settings(self):
        class M:
            s = {"backup_keep": 3, "backup_keep_daily": 7, "backup_max_gb": "12"}

            def get_setting(self, k, d=None):
                return self.s.get(k, d)
        self.assertEqual(R.tiers(M()), {"keep": 3, "daily": 7, "weekly": 0, "monthly": 0, "max_gb": 12.0})


if __name__ == "__main__":
    unittest.main()
