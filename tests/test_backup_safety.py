"""Backups and restores that can't quietly lose a world (found in a review on Jan 1)."""

import os
import sqlite3
import sys
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import server_manager as SM  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class BackupSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_env([{"id": "a", "name": "A", "savePaths": ["w"]}])
        self.w = self.tmp / "a" / "w"
        self.w.mkdir()
        (self.w / "world.sav").write_text("v1" * 100)
        self.m = engine(self.tmp).manager

    def test_a_restore_never_deletes_a_script_it_wont_write_back(self):
        z = self.m.backup_server_world("a")["zip_path"]
        scripts = self.w / "behavior_packs" / "pack" / "scripts"
        scripts.mkdir(parents=True)
        (scripts / "main.js").write_text("code")               # made after the backup
        self.m.restore_server_world("a", z)
        self.assertTrue((scripts / "main.js").is_file())

    def test_a_file_that_fails_partway_stops_the_backup(self):
        real = SM.shutil.copyfileobj

        def broken(src, dst, length=0):
            dst.write(src.read(10))
            raise OSError(5, "I/O error")
        before = set(os.listdir(self.m.config_path.parent / "backups" / "a")) if \
            (self.m.config_path.parent / "backups" / "a").exists() else set()
        with mock.patch.object(SM.shutil, "copyfileobj", broken):
            with self.assertRaisesRegex(OSError, "couldn't be read to the end"):
                self.m.backup_server_world("a")
        after = set(os.listdir(self.m.config_path.parent / "backups" / "a"))
        self.assertEqual({n for n in after - before if n.endswith(".zip")}, set())     # no cut-short backup left
        self.assertIs(SM.shutil.copyfileobj, real)

    def test_a_locked_file_is_named_and_the_backup_does_not_count(self):
        self.m.set_setting("backup_keep", 1)
        first = self.m.backup_server_world("a")["zip_path"]
        time.sleep(1.05)
        real_open = open

        def fake_open(path, *a, **k):
            if str(path).endswith("world.sav") and "rb" in (a[0] if a else k.get("mode", "")):
                raise PermissionError(13, "The process cannot access the file")
            return real_open(path, *a, **k)
        with mock.patch("builtins.open", fake_open):
            r = self.m.backup_server_world("a")
        self.assertIn("missing 1 file", r["warning"])
        self.assertIn("world.sav", r["warning"])
        self.assertTrue(os.path.isfile(first))          # the last whole backup is still there
        self.assertEqual(r["skipped"][0]["file"], "w/world.sav")

    def test_a_missing_save_folder_is_said(self):
        servers = self.m.load_servers()
        servers[0]["savePaths"] = ["w", "Saves/World1"]
        self.m.save_servers(servers)
        r = self.m.backup_server_world("a")
        self.assertIn("Saves/World1 this save folder doesn't exist", r["warning"])

    def test_a_database_whose_copy_fails_keeps_its_recent_changes(self):
        db = self.w / "world.db"
        con = sqlite3.connect(db)
        con.execute("create table t(x)")
        con.commit()
        con.close()
        (self.w / "world.db-wal").write_text("recent changes")
        z = self.m.backup_server_world("a")["zip_path"]
        self.assertNotIn("w/world.db-wal", zipfile.ZipFile(z).namelist())      # folded into the copy
        with mock.patch.object(SM, "sqlite_snapshot", lambda p: None):
            z2 = self.m.backup_server_world("a")["zip_path"]
        self.assertIn("w/world.db-wal", zipfile.ZipFile(z2).namelist())

    def test_a_kept_safety_backup_is_never_pruned(self):
        from core import backup_notes
        z = self.m.backup_server_world("a")["zip_path"]
        self.m.restore_server_world("a", z)
        folder = self.m.config_path.parent / "backups" / "a"
        first_pre = sorted(p.name for p in folder.glob("pre_restore_*.zip"))[0]
        backup_notes.set_note(self.m, "a", first_pre, keep=True)
        for _ in range(6):
            time.sleep(1.05)
            self.m.restore_server_world("a", z)
        self.m.backup_server_world("a")
        self.assertTrue((folder / first_pre).is_file())
        for i in range(25):                                # one-file safety copies are counted apart
            (folder / ("pre_restore_one_%02d_x.arkprofile.zip" % i)).write_bytes(b"PK")
        self.m.backup_server_world("a")
        self.assertEqual(len(list(folder.glob("pre_restore_one_*.zip"))), 20)
        whole = [p for p in folder.glob("pre_restore_*.zip") if not p.name.startswith("pre_restore_one_")]
        self.assertEqual(len(whole), 6)                    # 5 newest + the kept one


class ArkSharedInstallRestoreTests(unittest.TestCase):
    def setUp(self):
        tmp = make_env([])
        inst = tmp / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        self.m = engine(tmp).manager
        made = self.m.setup_ark_cluster(str(inst), "C", ["The Island", "Ragnarok"], settings={"adminPassword": "a"})
        self.isl, self.rag = made[0]["id"], made[1]["id"]
        self.saved = inst / "ShooterGame" / "Saved" / "SavedArks"
        for alt, mid in (("TheIsland", "TheIsland_WP"), ("Ragnarok", "Ragnarok_WP")):
            d = self.saved / alt / mid
            d.mkdir(parents=True)
            (d / (mid + ".ark")).write_text(alt + " v1")

    def test_restoring_one_map_leaves_the_other_maps_saves_alone(self):
        z = self.m.backup_server_world(self.isl)["zip_path"]
        isl = self.saved / "TheIsland" / "TheIsland_WP" / "TheIsland_WP.ark"
        rag = self.saved / "Ragnarok" / "Ragnarok_WP" / "Ragnarok_WP.ark"
        isl.write_text("TheIsland v2")
        rag.write_text("Ragnarok v2")
        new_player = rag.parent / "123.arkprofile"
        new_player.write_text("joined later")
        self.m.restore_server_world(self.isl, z)
        self.assertEqual(isl.read_text(), "TheIsland v1")
        self.assertEqual(rag.read_text(), "Ragnarok v2")
        self.assertTrue(new_player.is_file())

    def test_a_running_map_in_the_same_install_blocks_the_restore(self):
        z = self.m.backup_server_world(self.isl)["zip_path"]
        self.m.is_running = lambda sid: sid == self.rag
        with self.assertRaisesRegex(RuntimeError, "Stop ARK - Ragnarok too"):
            self.m.restore_server_world(self.isl, z)


if __name__ == "__main__":
    unittest.main()
