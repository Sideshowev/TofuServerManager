"""Adding something while its file is in use keeps what was saved before."""

import builtins
import sys
import time
import unittest
from contextlib import contextmanager
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import config_forms, safe_write, settings_templates  # noqa: E402
from core.discord_events import EventStore  # noqa: E402
from core.discord_extras import Subscriptions  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


@contextmanager
def held(name, times=1):
    """The file with this name is in use the first ``times`` times it is opened for reading."""
    real_open, real_read, count = builtins.open, Path.read_text, [0]

    def check(path):
        if Path(str(path)).name == name and count[0] < times:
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


class KeptWhileInUseTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.dir = Path(self.m.config_path).parent / "runtime"
        self.dir.mkdir(exist_ok=True)

    def test_settings_waiting_for_the_next_start(self):
        config_forms._queue(self.m, "a", "one.ini", {"x": "1"})
        with held("a.json"):
            config_forms._queue(self.m, "a", "two.ini", {"y": "2"})
        self.assertEqual(config_forms.pending(self.m, "a"), {"one.ini": {"x": "1"}, "two.ini": {"y": "2"}})

    def test_taking_one_back_keeps_the_others(self):
        config_forms._queue(self.m, "a", "one.ini", {"x": "1"})
        config_forms._queue(self.m, "a", "two.ini", {"y": "2"})
        with held("a.json"):
            config_forms._unqueue(self.m, "a", "two.ini", ["y"])
        self.assertEqual(config_forms.pending(self.m, "a"), {"one.ini": {"x": "1"}})

    def test_discord_events(self):
        store = EventStore(str(self.dir / "events.json"))
        store.create("First", time.time() + 7200, 1, "Ann")
        with held("events.json"):
            store.create("Second", time.time() + 7200, 1, "Ann")
        self.assertEqual(sorted(e["title"] for e in store.all().values()), ["First", "Second"])

    def test_discord_sign_ups(self):
        subs = Subscriptions(str(self.dir / "subs.json"))
        subs.set("a", 1, "up")
        with held("subs.json"):
            subs.set("b", 2, "join")
        self.assertEqual(subs.who("a", "up"), [1])
        self.assertEqual(subs.who("b", "join"), [2])

    def test_templates(self):
        settings_templates._save(self.m, [{"id": "t1", "name": "Mine"}])
        with held("settings_templates.json"):
            rows = settings_templates._load(self.m)
        self.assertEqual([t["id"] for t in rows], ["t1"])

    def test_a_file_that_stays_in_use_is_left_alone(self):
        subs = Subscriptions(str(self.dir / "subs.json"))
        subs.set("a", 1, "up")
        with held("subs.json", 99), mock.patch.object(safe_write, "WAITS", ()):
            with self.assertRaises(OSError):
                subs.set("b", 2, "join")
            self.assertEqual(subs.who("a", "up"), [])
        self.assertEqual(subs.who("a", "up"), [1])


if __name__ == "__main__":
    unittest.main()
