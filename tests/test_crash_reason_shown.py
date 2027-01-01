"""A crashed server never shows as crashed without its reason."""
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env  # noqa: E402

HELP = [{"title": "The port is in use", "fix": "Pick another port."}]


class CrashReasonTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.m._set_state("a", "running")
        self.seen = []

    def look(self):
        st = self.m.get_all_statuses()[0]
        self.seen.append((st["state"], bool(st.get("crashHelp"))))

    def crash(self):
        self.m._set_state("a", "crashed", pid=None, exit_code=1, crash_help=HELP)

    def test_looking_while_the_crash_is_saved(self):
        real = self.m._write_registry

        def write(*a, **k):
            self.look()
            real(*a, **k)
            self.look()

        with mock.patch.object(self.m, "_write_registry", write):
            self.crash()
        self.look()
        self.assertEqual(len(self.seen), 3)
        self.assertNotIn(("crashed", False), self.seen)
        self.assertEqual(self.seen[-1], ("crashed", True))

    def test_a_crash_right_after_the_record_was_read(self):
        real = self.m._read_registry
        done = []

        def read(sid):
            rec = real(sid)
            if not done:
                done.append(1)
                self.crash()
            return rec

        with mock.patch.object(self.m, "_read_registry", read):
            self.look()
        self.assertEqual(done, [1])
        self.assertNotIn(("crashed", False), self.seen)
        self.look()
        self.assertEqual(self.seen[-1], ("crashed", True))

    def test_other_states_show_at_once(self):
        shown = []
        real = self.m._write_registry

        def write(*a, **k):
            shown.append(self.m._states.get("a"))
            real(*a, **k)

        with mock.patch.object(self.m, "_write_registry", write):
            self.m._set_state("a", "starting")
        self.assertEqual(shown, ["starting"])

    def test_a_start_while_the_crash_is_saved_still_shows_as_starting(self):
        real = self.m._write_registry

        def write(*a, **k):
            real(*a, **k)
            self.m._states["a"] = "starting"

        with mock.patch.object(self.m, "_write_registry", write):
            self.crash()
        self.assertEqual(self.m._states["a"], "starting")


if __name__ == "__main__":
    unittest.main()
