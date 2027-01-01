"""Test handling of folders with odd characters in their names."""

import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import server_manager  # noqa: E402
from core import backup_check  # noqa: E402
from core.paths import sqlite_read_only  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

NAMES = ("plain", "Server #1", "100% vanilla", "50%23 off")


def make_world(path):
    conn = sqlite3.connect(path)
    cur = conn.cursor()
    cur.execute("CREATE TABLE chunks (data TEXT)")
    for _ in range(50):
        cur.execute("INSERT INTO chunks (data) VALUES (?)", ("x" * 900,))
    conn.commit()
    conn.close()


def rows(path):
    conn = sqlite3.connect(path)
    try:
        cur = conn.cursor()
        cur.execute("SELECT COUNT(*) FROM chunks")
        return cur.fetchone()[0]
    finally:
        conn.close()


class OddFolderNameTests(unittest.TestCase):
    def test_the_safe_copy_holds_the_world(self):
        for name in NAMES:
            with self.subTest(name=name):
                tmp = tempfile.mkdtemp()
                folder = os.path.join(tmp, name)
                os.makedirs(folder)
                world = os.path.join(folder, "world.vcdbs")
                make_world(world)
                copy = server_manager.sqlite_snapshot(str(world))
                self.assertIsNotNone(copy)
                self.assertEqual(rows(copy), 50)
                os.unlink(copy)
                self.assertEqual(os.listdir(tmp), [name])

    def test_network_folders_get_an_address_sqlite_takes(self):
        if os.name != "nt":
            self.skipTest("Windows network paths")
        self.assertEqual(sqlite_read_only(r"\\nas\games\Server #1\w.db"), "file:////nas/games/Server%20%231/w.db?mode=ro")
        self.assertEqual(sqlite_read_only(r"Z:\w.db"), "file:///Z:/w.db?mode=ro")

    def test_the_backup_check_opens_it(self):
        for name in NAMES:
            with self.subTest(name=name):
                tmp = tempfile.mkdtemp()
                folder = os.path.join(tmp, name)
                os.makedirs(folder)
                world = os.path.join(folder, "world.vcdbs")
                make_world(world)
                self.assertIs(backup_check._sqlite_ok(str(world)), True)

    def test_a_whole_backup_holds_the_world(self):
        tmp = make_env([{"id": "a", "name": "A", "_dir": "Server #1"}])
        m = engine(tmp).manager
        saves = os.path.join(m.get_server("a")["directory"], "Saves")
        os.makedirs(saves)
        world = os.path.join(saves, "world.vcdbs")
        make_world(world)
        b = m.backup_server_world("a")
        extract_dir = tempfile.mkdtemp()
        with zipfile.ZipFile(b["zip_path"], "r") as zf:
            zf.extract("Saves/world.vcdbs", extract_dir)
        extracted = os.path.join(extract_dir, "Saves", "world.vcdbs")
        self.assertEqual(rows(extracted), 50)


if __name__ == "__main__":
    unittest.main()
