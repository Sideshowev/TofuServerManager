"""A backup isn't called broken because this PC has no room to test-open it."""
import os
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import backup_check  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

FULL = OSError(28, "No space left on device")


class CheckWithoutRoomTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.zip = str(self.dir / "b.zip")

    def make(self, world):
        with zipfile.ZipFile(self.zip, "w") as zf:
            zf.writestr("tofusm_backup.json", "{}")
            zf.writestr("world/w.db", world)

    def good_world(self):
        tmp = Path(tempfile.mkdtemp())
        db = tmp / "good.db"
        conn = sqlite3.connect(db)
        conn.execute("CREATE TABLE t (c)")
        conn.commit()
        conn.close()
        return db.read_bytes()

    def test_a_good_backup_is_not_called_broken_when_the_drive_is_full(self):
        self.make(self.good_world())
        with mock.patch.object(backup_check, "_unpack", return_value="No space left on device"):
            r = backup_check.verify_zip(self.zip)
        self.assertTrue(r["ok"])
        self.assertEqual(r["problems"], [])
        self.assertIn("No space", r["unchecked"])

    def test_no_temporary_folder_is_the_same(self):
        self.make(self.good_world())
        with mock.patch.object(backup_check.tempfile, "mkdtemp", side_effect=FULL):
            r = backup_check.verify_zip(self.zip)
        self.assertTrue(r["ok"])
        self.assertIn("No space", r["unchecked"])

    def test_a_broken_world_is_still_reported(self):
        self.make(b"SQLite format 3\x00" + b"\xff" * 5000)
        r = backup_check.verify_zip(self.zip)
        self.assertFalse(r["ok"])
        self.assertIn("won't open cleanly", r["problems"][0])

    def test_with_room_everything_is_checked(self):
        self.make(self.good_world())
        r = backup_check.verify_zip(self.zip)
        self.assertTrue(r["ok"])
        self.assertEqual(r["unchecked"], "")

    def test_only_a_write_error_is_about_this_pc(self):
        self.make(self.good_world())
        with zipfile.ZipFile(self.zip) as z:
            info = z.getinfo("world/w.db")
            self.assertEqual(backup_check._unpack(z, info, str(self.dir / "out.db")), "")
            self.assertEqual((self.dir / "out.db").read_bytes(), z.read(info))
            self.assertTrue(backup_check._unpack(z, info, str(self.dir / "missing" / "out.db")))
            bad = mock.MagicMock()
            bad.__enter__.return_value.read.side_effect = OSError(5, "Input/output error")
            bad.__exit__.return_value = False
            with mock.patch.object(z, "open", return_value=bad), self.assertRaises(OSError):
                backup_check._unpack(z, info, str(self.dir / "out2.db"))
        os.remove(self.dir / "out2.db")      # closed again, or Windows would refuse

    def test_the_owner_sees_what_was_not_checked_and_gets_no_alarm(self):
        m = engine(make_env([{"id": "a", "name": "A"}])).manager
        folder = Path(m.get_server("a")["directory"])
        (folder / "world.db").write_bytes(self.good_world())
        m.backup_server_world("a")
        told = []
        with mock.patch.object(backup_check, "_unpack", return_value="No space left on device"):
            backup_check.check_all(m, notify=lambda *a: told.append(a), log=lambda s: None)
        self.assertEqual(told, [])
        s = backup_check.summary(m, "a")
        self.assertTrue(s["ok"])
        self.assertIn("No space", s["text"])
        self.assertNotIn("it restores", s["text"])
        self.assertNotIn("last_good", backup_check.results(m)["a"])


if __name__ == "__main__":
    unittest.main()
