"""Scheduled tasks and "keep this one" marks survive two changes at once and a file that is in use."""

import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import backup_notes, safe_write, schedules  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

TASK = {"kind": "backup", "enabled": True, "mode": "daily", "times": ["04:30"]}


def together(*jobs):
    """Run the jobs at the same moment."""
    go = threading.Barrier(len(jobs))

    def run(job):
        go.wait(5)
        job()
    threads = [threading.Thread(target=run, args=(job,)) for job in jobs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()


def held(times):
    """The notes file is in use the first ``times`` times it is read."""
    real, count = Path.read_text, [0]

    def busy(path, *a, **k):
        if path.name == backup_notes.FILE and count[0] < times:
            count[0] += 1
            raise PermissionError(13, "in use")
        return real(path, *a, **k)
    return mock.patch.object(Path, "read_text", busy)


class SharedNotesTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.base = Path(self.m.config_path).parent
        self.dir = backup_notes.folder(self.m, "a")
        self.dir.mkdir(parents=True, exist_ok=True)
        for name in ("old.zip", "new.zip"):
            (self.dir / name).write_bytes(b"x")
        backup_notes.set_note(self.m, "a", "old.zip", note="before the big build", keep=True)

    def test_two_tasks_saved_at_once_both_stay(self):
        for n in range(10):
            one, two = "s%d" % n, "t%d" % n
            together(
                lambda o=one: schedules.save(self.base, o, TASK),
                lambda t=two: schedules.save(self.base, t, TASK),
            )
        self.assertEqual(len(schedules.load_state(self.base)["schedules"]), 20)

    def test_a_new_backup_keeps_the_marks_when_the_notes_are_in_use(self):
        with held(1):
            backup_notes.record(self.dir, "new.zip", "scheduled")
        self.assertEqual(backup_notes.kept(self.dir), {"old.zip"})
        self.assertEqual(backup_notes.read(self.dir)["old.zip"]["note"], "before the big build")
        self.assertEqual(backup_notes.read(self.dir)["new.zip"]["reason"], "scheduled")

    def test_two_notes_at_once_both_stay(self):
        for n in range(10):
            together(
                lambda i=n: backup_notes.set_note(self.m, "a", "old.zip", note="n%d" % i),
                lambda i=n: backup_notes.record(self.dir, "new.zip", "r%d" % i),
            )
            self.assertEqual(backup_notes.read(self.dir)["old.zip"]["note"], "n%d" % n)
            self.assertEqual(backup_notes.read(self.dir)["new.zip"]["reason"], "r%d" % n)

    def test_marks_that_cannot_be_read_are_not_taken_for_none(self):
        with held(99), mock.patch.object(safe_write, "WAITS", ()):
            with self.assertRaises(OSError):
                backup_notes.kept(self.dir)

    def test_nothing_is_cleaned_up_while_the_marks_cannot_be_read(self):
        with held(99), mock.patch.object(safe_write, "WAITS", ()), mock.patch.object(
            self.m, "_prune_backups"
        ) as prune:
            self.m._after_backup("a", self.dir, self.dir / "new.zip", 1, 1, 1, "scheduled")
            prune.assert_not_called()
        self.assertTrue((self.dir / "old.zip").exists())

    def test_a_kept_backup_survives_the_clean_up(self):
        self.m._after_backup("a", self.dir, self.dir / "new.zip", 1, 1, 1, "scheduled")
        self.assertTrue((self.dir / "old.zip").exists())


if __name__ == "__main__":
    unittest.main()
