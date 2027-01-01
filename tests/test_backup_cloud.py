"""Round 146: upload backups to cloud storage through rclone (faked here - no network)."""

import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env  # noqa: E402
from core import backup_cloud as C  # noqa: E402


class FakeRclone:
    """Plays rclone: a remote called "gdrive:" kept in a dict of {path: size}."""

    def __init__(self):
        self.files, self.calls, self.fail_upload, self.down = {}, [], False, False

    def __call__(self, cmd, **kw):
        self.calls.append(list(cmd[1:]))
        self.kw = kw
        args = cmd[1:]
        ok = lambda out="": subprocess.CompletedProcess(cmd, 0, out, "")
        bad = lambda err: subprocess.CompletedProcess(cmd, 1, "", err)
        if args[0] == "listremotes":
            return ok("gdrive:\nb2:\n")
        if self.down:
            return bad("2026/12/14 10:00:00 ERROR : Failed to lsf: couldn't connect token=abc123secret\n")
        if args[0] == "mkdir":
            return ok()
        if args[0] == "lsf":
            root = args[-1].split(":", 1)[1].strip("/")
            rows = ["%d|%s" % (s, p[len(root) + 1:] if root else p) for p, s in self.files.items()
                    if not root or p.startswith(root + "/")]
            return ok("\n".join(rows) + "\n")
        if args[0] == "copyto":
            if self.fail_upload:
                return bad("ERROR : quota exceeded")
            self.files[args[2].split(":", 1)[1]] = os.path.getsize(args[1])
            return ok()
        if args[0] == "deletefile":
            self.files.pop(args[1].split(":", 1)[1], None)
            return ok()
        return bad("unknown command")


def env():
    tmp = make_env([{"id": "a", "name": "A", "savePaths": ["w"]}])
    (tmp / "a" / "w").mkdir()
    m = engine(tmp).manager
    m.set_setting("backup_keep", 2)
    zips = []
    for i in range(3):
        (tmp / "a" / "w" / "x.dat").write_text("x" * (50 + i))
        z = Path(m.backup_server_world("a")["zip_path"])
        t = time.time() - 3600 * (3 - i)
        os.utime(z, (t, t))
        zips.append(z)
    m.set_setting("backup_cloud_remote", "gdrive:Tofu")
    fake = FakeRclone()
    p1 = mock.patch.object(C.subprocess, "run", fake)
    p2 = mock.patch.object(C, "rclone_path", lambda mgr: "/x/rclone")
    p1.start()
    p2.start()
    return m, fake, zips, (p1, p2)


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.m, self.fake, self.zips, self.patches = env()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def test_remote_names_are_checked(self):
        self.assertEqual(C.clean_remote(" gdrive:Tofu backups/ "), "gdrive:Tofu backups")
        self.assertEqual(C.clean_remote("b2:bucket\\sub//dir"), "b2:bucket/sub/dir")
        self.assertEqual(C.clean_remote(""), "")
        for bad in ("no colon", "-x:y", "g:../up", "g:a;rm", "g:a|b", "g:\"q\"", ":x"):
            self.assertIsNone(C.clean_remote(bad), bad)

    def test_uploads_only_the_backups_tofu_keeps_newest_first(self):
        r = C.catch_up(self.m, log=lambda *a: None)
        self.assertEqual((r["copied"], r["left"], r["failed"]), (2, 0, 0))
        names = [c[1] for c in self.fake.calls if c[0] == "copyto"]
        self.assertEqual([Path(n).name for n in names], [self.zips[2].name, self.zips[1].name])
        self.assertEqual(set(self.fake.files), {"Tofu/a/" + z.name for z in self.zips[1:]})
        self.assertEqual(C.text(C.status(self.m)), "Every backup is in the cloud")
        again = C.catch_up(self.m, log=lambda *a: None)
        self.assertEqual(again["copied"], 0)          # nothing uploaded twice

    def test_a_half_upload_is_sent_again(self):
        C.catch_up(self.m, log=lambda *a: None)
        self.fake.files["Tofu/a/" + self.zips[2].name] = 3
        self.assertEqual(C.missing(self.m)["missing"], {"a": [self.zips[2].name]})

    def test_old_ones_there_are_removed_only_when_turned_on(self):
        C.catch_up(self.m, log=lambda *a: None)
        self.fake.files["Tofu/a/" + self.zips[0].name] = 50          # older than Tofu keeps
        self.fake.files["Tofu/a/notes.txt"] = 5                     # not a backup
        self.fake.files["Tofu/other-pc/old.zip"] = 5                # not this PC's server
        self.assertEqual(C.catch_up(self.m, log=lambda *a: None)["removed"], 0)
        self.assertIn("Tofu/a/" + self.zips[0].name, self.fake.files)
        self.m.set_setting("backup_cloud_prune", True)
        self.assertEqual(C.catch_up(self.m, log=lambda *a: None)["removed"], 1)
        self.assertNotIn("Tofu/a/" + self.zips[0].name, self.fake.files)
        self.assertIn("Tofu/a/notes.txt", self.fake.files)
        self.assertIn("Tofu/other-pc/old.zip", self.fake.files)

    def test_an_empty_backups_folder_here_never_empties_the_cloud(self):
        import shutil
        C.catch_up(self.m, log=lambda *a: None)
        self.m.set_setting("backup_cloud_prune", True)
        before = dict(self.fake.files)
        shutil.rmtree(self.zips[0].parent)                                  # this PC's backups are gone
        r = C.catch_up(self.m, log=lambda *a: None)
        self.assertEqual(r["removed"], 0)
        self.assertEqual(self.fake.files, before)

    def test_nothing_is_removed_while_a_kept_backup_is_not_in_the_cloud_yet(self):
        C.catch_up(self.m, log=lambda *a: None)
        self.m.set_setting("backup_cloud_prune", True)
        self.fake.files["Tofu/a/" + self.zips[0].name] = 50
        del self.fake.files["Tofu/a/" + self.zips[2].name]
        self.fake.fail_upload = True
        r = C.catch_up(self.m, log=lambda *a: None)
        self.assertEqual(r["removed"], 0)
        self.assertIn("Tofu/a/" + self.zips[0].name, self.fake.files)

    def test_a_failed_upload_waits_alerts_after_a_day_and_says_when_caught_up(self):
        self.fake.fail_upload = True
        said = []
        now = time.time()
        r = C.catch_up(self.m, notify=lambda t, x: said.append(t), log=lambda *a: None, now=now)
        self.assertEqual((r["copied"], r["failed"], r["left"]), (0, 1, 2))
        self.assertIn("quota", r["error"])
        self.assertTrue(C.due(self.m, now + C.RETRY_SECONDS))
        self.assertFalse(C.due(self.m, now + 60))
        C.catch_up(self.m, notify=lambda t, x: said.append(t), log=lambda *a: None, now=now + C.ALERT_AFTER)
        self.assertEqual(len(said), 1)
        self.fake.fail_upload = False
        C.catch_up(self.m, notify=lambda t, x: said.append(t), log=lambda *a: None, now=now + C.ALERT_AFTER + 1)
        self.assertEqual(len(said), 2)
        self.assertIn("caught up", said[1])
        self.assertTrue(C.due(self.m, now + C.ALERT_AFTER + C.CHECK_SECONDS + 2))

    def test_errors_are_short_and_hide_secrets(self):
        self.fake.down = True
        r = C.catch_up(self.m, log=lambda *a: None)
        self.assertIn("couldn't connect", r["error"])
        self.assertNotIn("abc123secret", r["error"])
        self.assertNotIn("2026/12/14", r["error"])

    def test_test_button_checks_the_remote_exists(self):
        self.assertTrue(C.test(self.m, "gdrive:Tofu")["ok"])
        r = C.test(self.m, "dropbox:Tofu")
        self.assertFalse(r["ok"])
        self.assertIn("gdrive:", r["error"])
        self.assertFalse(C.test(self.m, "nonsense")["ok"])

    def test_rclone_runs_without_a_shell_and_with_a_time_limit(self):
        C.catch_up(self.m, log=lambda *a: None)
        self.assertNotIn("shell", self.fake.kw)
        self.assertTrue(self.fake.kw.get("timeout"))

    def test_off_when_no_remote_and_missing_rclone_is_explained(self):
        self.m.set_setting("backup_cloud_remote", "")
        self.assertTrue(C.catch_up(self.m, log=lambda *a: None)["off"])
        self.assertFalse(C.due(self.m))
        self.patches[1].stop()
        with mock.patch.object(C.shutil, "which", lambda n: None):
            self.m.set_setting("rclone_path", "")
            self.assertIn("rclone.org", C.test(self.m, "gdrive:x")["error"])
        self.patches[1].start()

    def test_settings_page_api_and_roles(self):
        from core import settings_form, web_auth
        from core.api_layer import ApiLayer
        base = {"keep": "3", "max_restarts": "5", "stability": "5", "reserve": "2"}
        out, problems = settings_form.read(dict(base, cloud="gdrive:New/", cloud_prune=True))
        self.assertEqual((out["backup_cloud_remote"], out["backup_cloud_prune"], problems), ("gdrive:New", True, []))
        _, problems = settings_form.read(dict(base, cloud="bad; rm"))
        self.assertEqual([pg for pg, _ in problems], ["Backups"])
        api = ApiLayer(self.m)
        hs = api.process("host.settings", {}).data
        self.assertEqual(hs["backup_cloud_remote"], "gdrive:Tofu")
        self.assertFalse(api.process("host.settings_save", {"values": {"backup_cloud_remote": "x|y"}}).success)
        self.assertTrue(api.process("host.settings_save", {"values": {"backup_cloud_remote": "b2:bk/"}}).success)
        self.assertEqual(self.m.get_setting("backup_cloud_remote"), "b2:bk")
        r = api.process("host.cloud_catchup", {}).data
        self.assertEqual(r["copied"], 2)
        self.assertTrue(api.process("host.cloud_test", {"remote": "b2:bk"}).data["ok"])
        for a in ("host.cloud_test", "host.cloud_catchup"):
            self.assertIn(a, web_auth.MANAGE)
            self.assertNotIn(a, web_auth.OPERATE)


if __name__ == "__main__":
    unittest.main()
