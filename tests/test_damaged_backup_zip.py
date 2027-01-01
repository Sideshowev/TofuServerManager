"""Test backup_check and restore_plan with damaged and good backups."""

import random
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import backup_check, restore_plan  # noqa: E402


def make_zip(seed, damage):
    r = random.Random(seed)
    path = Path(tempfile.mkdtemp()) / "backup.zip"
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("tofusm_backup.json", "{}")
        world_map = bytes(r.choice(b"abcdefgh") for _ in range(20000))
        zf.writestr("world/map.dat", world_map)
    if damage:
        data = bytearray(path.read_bytes())
        i = r.randrange(200, len(data) - 400)
        for j in range(20):
            if i + j < len(data):
                data[i + j] = 0xFF
        path.write_bytes(data)
    return str(path)


class DamagedBackupTests(unittest.TestCase):
    def test_the_weekly_check_reports_every_damaged_backup(self):
        for seed in range(40):
            with self.subTest(seed=seed):
                res = backup_check.verify_zip(make_zip(seed, True))
                self.assertFalse(res["ok"])
                self.assertTrue(res["problems"])

    def test_a_restore_refuses_it_in_plain_words(self):
        for seed in range(40):
            with self.subTest(seed=seed):
                self.assertRaisesRegex(
                    RuntimeError, "Nothing was changed",
                    restore_plan.check_zip, make_zip(seed, True)
                )

    def test_a_good_backup_passes(self):
        path = make_zip(1, False)
        self.assertTrue(backup_check.verify_zip(path)["ok"])
        restore_plan.check_zip(path)


if __name__ == "__main__":
    unittest.main()
