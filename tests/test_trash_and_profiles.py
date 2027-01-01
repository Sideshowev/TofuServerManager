"""Deleted files can always be put back, and boost profiles stay, when their list is in use or
changed twice at once."""
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import safe_write, server_files  # noqa: E402
from test_engine import engine, make_env  # noqa: E402
from test_kept_while_in_use import held  # noqa: E402


class TrashAndProfilesTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.dir = Path(self.m.get_server("a")["directory"])
        self.dir.mkdir(exist_ok=True)

    def delete(self, name):
        (self.dir / name).write_text("x", encoding="utf-8")
        server_files._to_trash(server_files.Box(self.m, "a"), str(self.dir / name), "me")

    def trash(self):
        return sorted(i["path"] for i in server_files.trash_list(self.m, "a")["items"])

    def test_a_busy_list_keeps_what_was_deleted_before(self):
        self.delete("one.txt")
        with held("index.json"):
            self.delete("two.txt")
        self.assertEqual(self.trash(), ["one.txt", "two.txt"])

    def test_two_deletes_at_once_can_both_be_put_back(self):
        for n in range(10):
            go = threading.Barrier(2)

            def job(name, go=go):
                go.wait(5)
                self.delete(name)

            t1 = threading.Thread(target=job, args=("a%d.txt" % n,))
            t2 = threading.Thread(target=job, args=("b%d.txt" % n,))
            t1.start()
            t2.start()
            t1.join()
            t2.join()
        self.assertEqual(len(self.trash()), 20)

    def test_nothing_is_deleted_while_the_list_cannot_be_read(self):
        self.delete("one.txt")
        with held("index.json", 99), mock.patch.object(safe_write, "WAITS", ()):
            with self.assertRaisesRegex(server_files.FileError, "in use"):
                self.delete("two.txt")
        self.assertTrue((self.dir / "two.txt").exists())
        self.assertEqual(self.trash(), ["one.txt"])

    def test_a_list_that_cannot_be_saved_leaves_the_file(self):
        with mock.patch.object(server_files, "_save_trash_index", side_effect=PermissionError(13, "in use")):
            with self.assertRaisesRegex(server_files.FileError, "left where it is"):
                self.delete("one.txt")
        self.assertTrue((self.dir / "one.txt").exists())

    def test_putting_one_back_keeps_the_other(self):
        self.delete("one.txt")
        self.delete("two.txt")
        item = next(i for i in server_files.trash_list(self.m, "a")["items"] if i["path"] == "one.txt")
        server_files.trash_restore(self.m, "a", item["id"])
        self.assertEqual(self.trash(), ["two.txt"])
        self.assertTrue((self.dir / "one.txt").exists())

    def test_the_folder_still_opens_while_the_list_is_in_use(self):
        self.delete("one.txt")
        (self.dir / "here.txt").write_text("x", encoding="utf-8")
        with held("index.json", 99), mock.patch.object(safe_write, "WAITS", ()):
            shown = server_files.list_dir(self.m, "a", "")
        self.assertIn("here.txt", [e["name"] for e in shown["entries"]])

    def test_no_lock_file_is_left_in_the_servers_folder(self):
        self.delete("one.txt")
        self.assertEqual([p.name for p in self.dir.rglob("*.lock")], [])

    def test_boost_profiles(self):
        self.m.save_boost_profile("Mine", {"XPMultiplier": "7"})
        with held("boost_profiles.json"):
            self.m.save_boost_profile("Second", {"XPMultiplier": "8"})
        names = [p["name"] for p in self.m.list_boost_profiles()]
        self.assertTrue("Mine" in names and "Second" in names and "Vanilla (1x)" in names)
        with held("boost_profiles.json"):
            self.m.delete_boost_profile("Second")
        names = [p["name"] for p in self.m.list_boost_profiles()]
        self.assertTrue("Mine" in names and "Second" not in names)


if __name__ == "__main__":
    unittest.main()
