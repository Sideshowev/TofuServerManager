"""The nightly restart's notes and the mod update notes survive a file that is in use and two changes at once."""

import builtins
import sys
import threading
import unittest
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import mod_updates, nightly, safe_write  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


@contextmanager
def held(name, times):
    """The file with this name is in use the first ``times`` times it is opened for reading."""
    real_read, real_open, count = Path.read_text, builtins.open, [0]

    def check(path):
        if Path(str(path)).name == name and count[0] < times:
            count[0] += 1
            raise PermissionError(13, "in use")

    def read_text(path, *a, **k):
        check(path)
        return real_read(path, *a, **k)

    def open_(path, mode="r", *a, **k):
        if "r" in mode:
            check(path)
        return real_open(path, mode, *a, **k)
    with mock.patch.object(Path, "read_text", read_text), mock.patch.object(builtins, "open", open_):
        yield


class NightlyNotesTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.at = datetime(2026, 11, 4, 5, 1).timestamp()
        self.m.set_setting("nightly_restart_enabled", True)
        self.m.set_setting("nightly_restart_time", "05:00")
        nightly.write_state(self.m, last_date="2026-11-04", boot_plan={"at": self.at, "bring_back": ["a"]})

    def test_a_busy_file_does_not_restart_the_pc_twice(self):
        with held("nightly.json", 1):
            nightly.write_state(self.m, phase="backing up")
        self.assertFalse(nightly.due(self.m, self.at))
        self.assertEqual(nightly.read_state(self.m)["phase"], "backing up")

    def test_the_servers_still_come_back(self):
        with held("nightly.json", 1):
            nightly.write_state(self.m, phase="backing up")
        self.assertEqual(nightly.take_boot_plan(self.m, self.at)["bring_back"], ["a"])

    def test_no_restart_while_the_notes_cannot_be_read(self):
        with held("nightly.json", 99), mock.patch.object(safe_write, "WAITS", ()):
            self.assertFalse(nightly.due(self.m, self.at))

    def test_it_still_runs_on_a_new_night(self):
        nightly.write_state(self.m, last_date="2026-11-03")
        self.assertTrue(nightly.due(self.m, self.at))

    def test_mod_notes_survive_a_busy_file(self):
        mod_updates.write_state(self.m, notified="x")
        with held("mod_updates.json", 1):
            mod_updates.write_state(self.m, checked=1)
        self.assertEqual(mod_updates.read_state(self.m), {"notified": "x", "checked": 1})

    def test_two_changes_at_once_both_stay(self):
        for module in (nightly, mod_updates):
            for n in range(10):
                go = threading.Barrier(2)

                def change(key, module=module, n=n, go=go):
                    go.wait(5)
                    module.write_state(self.m, **{key: n})

                t1 = threading.Thread(target=change, args=("one",))
                t2 = threading.Thread(target=change, args=("two",))
                t1.start()
                t2.start()
                t1.join()
                t2.join()
                st = module.read_state(self.m)
                self.assertEqual((st.get("one"), st.get("two")), (n, n))

    def test_notes_that_cannot_be_saved_do_not_leave_the_servers_off(self):
        plan = {"bring_back": ["a"], "sleeping": [], "reasons": {"a": "played lately"}}
        real = nightly.write_state
        for phase in ("backing up", "updating games", "rebooting", "done"):
            with self.subTest(phase=phase):
                started = []

                def write(mgr, _bad=phase, **fields):
                    if fields.get("phase") == _bad:
                        raise PermissionError(13, "in use")
                    return real(mgr, **fields)

                with mock.patch.object(nightly, "write_state", write), \
                     mock.patch.object(nightly, "plan", return_value=plan), \
                     mock.patch.object(self.m, "is_running", return_value=False), \
                     mock.patch.object(self.m, "stop_all"), \
                     mock.patch.object(self.m, "backup_server_world", return_value={}):
                    nightly.run(self.m, reboot=lambda: False, start=started.append,
                                log=lambda text: None)
                self.assertEqual(started, ["a"])


if __name__ == "__main__":
    unittest.main()
