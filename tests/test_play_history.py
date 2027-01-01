"""The play history survives a file that is in use when Tofu starts."""

import builtins
import json
import sys
import unittest
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from activity_tracker import ActivityTracker  # noqa: E402
from core import safe_write  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


@contextmanager
def held(times):
    """The history file is in use the first ``times`` times it is opened for reading."""
    real_open, real_read, count = builtins.open, Path.read_text, [0]

    def check(path):
        if Path(str(path)).name == "servers_activity.json" and count[0] < times:
            count[0] += 1
            raise PermissionError(13, "in use")

    def open_(path, mode="r", *a, **k):
        if "r" in mode:
            check(path)
        return real_open(path, mode, *a, **k)

    def read_text(path, *a, **k):
        check(path)
        return real_read(path, *a, **k)
    with mock.patch.object(builtins, "open", open_), mock.patch.object(Path, "read_text", read_text):
        yield


class PlayHistoryTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.file = Path(self.m.config_path).parent / "servers_activity.json"
        days = {(date.today() - timedelta(days=n)).isoformat(): {"active": True, "players_seen": 3} for n in range(5)}
        self.file.write_text(json.dumps({"servers": {"a": days}, "_offsets": {}}), encoding="utf-8")

    def tracker(self):
        return ActivityTracker(str(self.m.config_path), manager=self.m)

    def saved(self):
        return len(json.loads(self.file.read_text(encoding="utf-8"))["servers"].get("a", {}))

    def test_a_short_wait_reads_the_history(self):
        with held(1):
            t = self.tracker()
        self.assertTrue(t.has_history("a"))
        t.poll_once()
        self.assertEqual(self.saved(), 5)

    def test_nothing_is_saved_over_a_history_that_cannot_be_read(self):
        with held(99), mock.patch.object(safe_write, "WAITS", ()):
            t = self.tracker()
            self.assertFalse(t.poll_once())
        self.assertEqual(self.saved(), 5)

    def test_the_history_comes_back_at_the_next_look(self):
        with held(99), mock.patch.object(safe_write, "WAITS", ()):
            t = self.tracker()
        self.assertFalse(t.has_history("a"))
        t.poll_once()
        self.assertTrue(t.has_history("a"))
        self.assertEqual(self.saved(), 5)

    def test_a_first_start_without_a_file(self):
        self.file.unlink()
        t = self.tracker()
        t.poll_once()
        self.assertTrue(self.file.exists())


if __name__ == "__main__":
    unittest.main()
