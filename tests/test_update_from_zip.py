"""update.bat: one step from a downloaded zip to an installed Tofu.

The build and the installer are Windows programs, so here they are stand-ins that note
what was run. Everything before them (finding the zip, checking it, copying it in
without touching the owner's files) runs for real.
"""
import os
import time
import unittest
import zipfile
from unittest import mock
import tempfile
from pathlib import Path

from tools import update_from_zip as up

ROOT = Path(__file__).resolve().parent.parent


def _folder(tmp: Path, version: str = "1.1.5") -> Path:
    f = tmp / "Tofu"
    (f / "core").mkdir(parents=True)
    (f / "core" / "version.py").write_text('"""v"""\nVERSION = "%s"      # note\n' % version)
    (f / "app.py").write_text("old app")
    (f / "build_installer.bat").write_text("@echo off")
    (f / "servers.json").write_text('{"mine": true}')
    (f / "settings.json").write_text('{"mine": true}')
    (f / "backups").mkdir()
    (f / "backups" / "world.zip").write_text("my backup")
    return f


def _zip(path: Path, version: str, extra: dict = None, prefix: str = "TofuServerManager/", when: float = None):
    files = {"app.py": "new app %s" % version, "tofusm_agent.py": "agent", "build_installer.bat": "@echo new",
             "core/version.py": 'VERSION = "%s"\n' % version, "core/new_module.py": "x = 1",
             "update.bat": "@echo off", "tools/update_from_zip.py": "# new updater"}
    files.update(extra or {})
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name if name.startswith(("/", "..")) else prefix + name, text)
    if when:
        os.utime(path, (when, when))
    return path


class Runner:
    """Stands in for cmd and the installer."""

    def __init__(self, build_ok=True, install_code=0, make_installer=True):
        self.calls, self.build_ok, self.install_code, self.make_installer = [], build_ok, install_code, make_installer

    def __call__(self, cmd, cwd):
        self.calls.append([str(c) for c in cmd])
        if cmd[0] == "cmd":
            if self.build_ok and self.make_installer:
                version = up.folder_version(Path(cwd))
                out = Path(cwd) / "build" / "installer"
                out.mkdir(parents=True, exist_ok=True)
                (out / ("TofuSM-Setup-%s.exe" % version)).write_text("installer")
            return 0 if self.build_ok else 1
        return self.install_code


class UpdateFromZipTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.folder = _folder(self.tmp)
        self.downloads = self.tmp / "Downloads"
        self.downloads.mkdir()
        self.said = []

    def go(self, runner=None, **kw):
        runner = runner or Runner()
        self.runner = runner
        return up.update(self.folder, downloads=self.downloads, run=runner, say=self.said.append, **kw)

    def test_newest_zip_from_downloads_is_copied_built_and_installed(self):
        now = time.time()
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.6", when=now - 3600)
        _zip(self.downloads / "TofuServerManager-latest (1).zip", "1.1.7", when=now)
        _zip(self.downloads / "tofu-bot-v2026-12-24-logfix.zip", "9.9.9", when=now + 60)     # the bot's: not ours
        res = self.go()
        self.assertEqual(res["version"], "1.1.7")
        self.assertTrue(res["installed"])
        self.assertEqual((self.folder / "app.py").read_text(), "new app 1.1.7")
        self.assertTrue((self.folder / "core" / "new_module.py").is_file())
        installer = str(self.folder / "build" / "installer" / "TofuSM-Setup-1.1.7.exe")
        self.assertEqual(self.runner.calls, [["cmd", "/c", "build_installer.bat", "/nopause"],
                                             [installer, "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART"]])
        self.assertTrue(any("Done: Tofu 1.1.7 is installed." in s for s in self.said), self.said)

    def test_a_zip_next_to_update_bat_counts_too(self):
        _zip(self.folder / "TofuServerManager-latest.zip", "1.1.6")
        self.assertEqual(self.go()["version"], "1.1.6")

    def test_the_owners_files_are_never_written(self):
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.6", extra={
            "servers.json": "{}", "settings.json": "{}", "backups/world.zip": "theirs", "build/out/TofuSM.exe": "x",
            "logs/build.log": "x", "dist/TofuSM.exe": "x", "core/__pycache__/a.pyc": "x", "TofuSM.exe": "x",
            "presets.json": "ok to update"})
        self.go()
        self.assertEqual((self.folder / "servers.json").read_text(), '{"mine": true}')
        self.assertEqual((self.folder / "settings.json").read_text(), '{"mine": true}')
        self.assertEqual((self.folder / "backups" / "world.zip").read_text(), "my backup")
        for gone in ("build/out/TofuSM.exe", "logs/build.log", "dist/TofuSM.exe", "core/__pycache__/a.pyc",
                     "TofuSM.exe"):
            self.assertFalse((self.folder / gone).exists(), gone)
        self.assertEqual((self.folder / "presets.json").read_text(), "ok to update")
        self.assertFalse(list(self.folder.rglob("*.tofu-new")))

    def test_a_file_an_older_version_left_behind_is_cleared_but_only_the_named_ones(self):
        (self.folder / "core" / "bulk_power.py").write_text("old")
        (self.folder / "core" / "my_own_notes.py").write_text("mine")
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.8")
        self.go()
        self.assertFalse((self.folder / "core" / "bulk_power.py").exists())
        self.assertTrue((self.folder / "core" / "my_own_notes.py").exists())
        self.assertTrue(any("Removed" in s and "bulk_power.py" in s for s in self.said), self.said)

    def test_a_named_file_stays_when_the_zip_still_ships_it(self):
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.7", extra={"core/bulk_power.py": "shipped"})
        self.go()
        self.assertEqual((self.folder / "core" / "bulk_power.py").read_text(), "shipped")

    def test_nothing_lands_outside_the_folder(self):
        z = self.downloads / "TofuServerManager-latest.zip"
        _zip(z, "1.1.6", extra={"../escaped.txt": "x", "core/../../escaped2.txt": "x"})
        with zipfile.ZipFile(z, "a") as zf:
            zf.writestr("TofuServerManager/../escaped3.txt", "x")
            zf.writestr("TofuServerManager/C:/escaped4.txt", "x")
        self.go()
        self.assertEqual([p.name for p in self.tmp.rglob("escaped*")], [])

    def test_a_zip_that_is_not_tofu_changes_nothing(self):
        with zipfile.ZipFile(self.downloads / "TofuServerManager-notes.zip", "w") as z:
            z.writestr("readme.txt", "hello")
        with self.assertRaises(up.Stop) as cm:
            self.go()
        self.assertIn("doesn't look like a Tofu Server Manager zip", str(cm.exception))
        self.assertEqual(self.runner.calls, [])
        (self.downloads / "TofuServerManager-notes.zip").write_text("not a zip at all")
        with self.assertRaises(up.Stop) as cm:
            self.go()
        self.assertIn("can't be opened as a zip", str(cm.exception))

    def test_an_older_zip_is_refused_unless_forced(self):
        old = _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.4")
        with self.assertRaises(up.Stop) as cm:
            self.go(zip_path=old)
        self.assertIn("older than the 1.1.5 in this folder", str(cm.exception))
        self.assertEqual((self.folder / "app.py").read_text(), "old app")
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.go(force=True)["version"], "1.1.4")

    def test_an_older_zip_found_by_itself_is_left_and_this_folder_built(self):
        # he unzipped 1.1.5 by hand and the old 1.1.4 download is still in Downloads
        _zip(self.downloads / "TofuServerManager-1.1.4.zip", "1.1.4")
        res = self.go()
        self.assertEqual(res["version"], "1.1.5")
        self.assertIsNone(res["zip"])
        self.assertEqual((self.folder / "app.py").read_text(), "old app")
        self.assertTrue(any("older than this folder's Tofu 1.1.5" in s for s in self.said))

    def test_a_locked_file_changes_nothing_or_finishes_on_the_next_run(self):
        z = _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.6")
        real = up._replace
        calls = []

        def locked(tmp, dest, tries=8, wait=0.5):
            calls.append(dest)
            if dest.name == "tofusm_agent.py":
                raise PermissionError(13, "in use")
            return real(tmp, dest, tries=1, wait=0)
        with mock.patch.object(up, "_replace", locked):
            with self.assertRaises(up.Stop) as cm:
                self.go()
        self.assertIn("run update.bat again with the same zip", str(cm.exception))
        self.assertEqual(up.folder_version(self.folder), "1.1.5")        # version.py goes last
        self.assertTrue((self.folder / up.UNFINISHED).is_file())
        self.assertEqual(calls[-1].name, "tofusm_agent.py")
        os.remove(z)
        with self.assertRaises(up.Stop) as cm:                          # no zip: won't build a mix
            self.go()
        self.assertIn("didn't finish", str(cm.exception))
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.6")
        self.assertEqual(self.go()["version"], "1.1.6")
        self.assertFalse((self.folder / up.UNFINISHED).exists())
        self.assertFalse(list(self.folder.rglob("*.tofu-new")))

    def test_the_old_baobun_program_still_running_is_said(self):
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.6")
        res = self.go(old_running=lambda: True)
        self.assertTrue(res["old_program"])
        text = "\n".join(self.said)
        self.assertIn("BaoBunCP.exe) is still running", text)
        self.assertNotIn("moves to the new version by itself", text)
        self.assertNotIn("old_program", self.go(old_running=lambda: False))

    def test_a_program_the_antivirus_took_away_is_not_called_installed(self):
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.6")
        with self.assertRaises(up.Stop) as cm:
            self.go(exe_missing=lambda: True)
        self.assertIn("TofuSM.exe isn't in Tofu's program folder", str(cm.exception))
        self.assertFalse(any(s.startswith("Done") for s in self.said))

    def test_schedules_and_web_sign_ins_are_never_written(self):
        (self.folder / "agent_state.json").write_text("mine")
        (self.folder / "web_users.json").write_text("mine")
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.6",
             extra={"agent_state.json": "theirs", "web_users.json": "theirs", "servers.json.bak": "theirs"})
        self.go()
        self.assertEqual((self.folder / "agent_state.json").read_text(), "mine")
        self.assertEqual((self.folder / "web_users.json").read_text(), "mine")
        self.assertFalse((self.folder / "servers.json.bak").exists())

    def test_the_same_version_is_copied_and_built_again(self):
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.5")
        res = self.go()
        self.assertEqual((self.folder / "app.py").read_text(), "new app 1.1.5")
        self.assertTrue(res["installed"])

    def test_with_no_zip_it_builds_and_installs_this_folder(self):
        res = self.go()
        self.assertIsNone(res["zip"])
        self.assertEqual(res["version"], "1.1.5")
        self.assertEqual(len(self.runner.calls), 2)
        self.assertTrue(any("building what is in this folder" in s for s in self.said))

    def test_a_failed_build_installs_nothing(self):
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.6")
        for runner in (Runner(build_ok=False), Runner(make_installer=False)):
            with self.assertRaises(up.Stop) as cm:
                self.go(runner)
            self.assertIn("nothing was installed", str(cm.exception))
            self.assertEqual(len(runner.calls), 1)

    def test_an_installer_that_stops_is_reported(self):
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.6")
        with self.assertRaises(up.Stop) as cm:
            self.go(Runner(install_code=5))
        self.assertIn("The installer stopped (code 5)", str(cm.exception))

    def test_build_only_when_asked(self):
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.6")
        res = self.go(install=False)
        self.assertFalse(res["installed"])
        self.assertEqual(len(self.runner.calls), 1)

    def test_a_named_zip_wins_over_downloads_and_a_missing_one_stops(self):
        _zip(self.downloads / "TofuServerManager-latest.zip", "1.1.9")
        mine = _zip(self.tmp / "picked.zip", "1.1.6")
        self.assertEqual(self.go(zip_path=mine)["version"], "1.1.6")
        with self.assertRaises(up.Stop):
            self.go(zip_path=self.tmp / "nope.zip")

    def test_the_highest_version_wins_over_a_newer_file_and_broken_downloads_are_passed_over(self):
        folder = self.folder
        (folder / "core" / "version.py").write_text('VERSION = "1.1.9"\n')
        now = time.time()
        _zip(self.downloads / "TofuServerManager-1.2.0.zip", "1.2.0", when=now - 3600)
        _zip(self.downloads / "TofuServerManager-1.1.8.zip", "1.1.8", when=now - 60)      # downloaded again later
        (self.downloads / "TofuServerManager-latest.zip").write_bytes(b"PK\x03\x04 cut off")   # newest, broken
        self.assertEqual(up.find_zip(folder, self.downloads).name, "TofuServerManager-1.2.0.zip")
        r = up.update(folder, downloads=self.downloads, run=Runner(), say=lambda *a: None)
        self.assertEqual(r["version"], "1.2.0")

    def test_only_a_broken_zip_is_named_in_plain_words(self):
        folder = self.folder
        (self.downloads / "TofuServerManager-latest.zip").write_bytes(b"not a zip")
        with self.assertRaisesRegex(up.Stop, "can't be opened as a zip"):
            up.update(folder, downloads=self.downloads, run=Runner(), say=lambda *a: None)

    def test_it_must_sit_in_the_tofu_folder(self):
        with self.assertRaises(up.Stop) as cm:
            up.update(self.tmp / "Downloads", downloads=self.downloads, run=Runner(), say=self.said.append)
        self.assertIn("next to build_installer.bat", str(cm.exception))

    def test_versions_compare_by_number(self):
        self.assertTrue(up.older("1.1.9", "1.1.10"))
        self.assertFalse(up.older("1.2", "1.1.10"))
        self.assertFalse(up.older("1.1.5", "1.1.5"))


class UpdateBatTests(unittest.TestCase):
    def test_update_bat_survives_being_replaced_while_it_runs(self):
        lines = [ln for ln in (ROOT / "update.bat").read_text().splitlines() if ln.strip()]
        last = lines[-1]
        # cmd reads a .bat line by line from the file, so everything after the copy has to be on the line
        # that starts it
        self.assertIn(r'tools\update_from_zip.py" %*', last)
        self.assertIn("& pause & exit /b", last)
        self.assertFalse(any(ln.lstrip().startswith(":") for ln in lines), "no labels: none can move")

    def test_the_real_build_ships_the_updater_and_reads_as_a_tofu_zip(self):
        self.assertTrue((ROOT / "tools" / "update_from_zip.py").is_file())
        self.assertEqual(up.folder_version(ROOT), __import__("core.version", fromlist=["VERSION"]).VERSION)
        for name in up.MUST_HAVE:
            self.assertTrue((ROOT / name).is_file(), name)

    def test_the_updater_never_writes_what_gitignore_calls_the_owners(self):
        from pathlib import PurePosixPath
        for name in ("servers.json", "settings.json", "discord_config.json", "ark_clusters.json", "api_keys.json",
                     "data_dir.txt", "backups/x.zip", "runtime/a.json", "logs/agent.log", "SteamCMD/steamcmd.exe",
                     "build/out/TofuSM.exe", "dist/TofuSM.exe"):
            self.assertTrue(up._skip(PurePosixPath(name)), name)
        for name in ("app.py", "core/mods.py", "presets.json", "update.bat", "tools/update_from_zip.py",
                     "ui/web/index.html", "assets/icon.ico"):
            self.assertFalse(up._skip(PurePosixPath(name)), name)


if __name__ == "__main__":
    unittest.main()
