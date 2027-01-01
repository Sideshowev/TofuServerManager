"""Waiting settings are put in once, and one saved meanwhile isn't lost."""

import os
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import config_forms, mods_common, safe_write  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class WaitingSettingsTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.ini = Path(self.m.get_server("a")["directory"]) / "Game.ini"
        self.ini.parent.mkdir(exist_ok=True)
        self.ini.write_text("[S]\nRate=1\nOther=1\n", encoding="utf-8")

    def queue(self, **values):
        config_forms.queue_ini(self.m, "a", str(self.ini), "S", values)

    def start(self):
        return config_forms.apply_pending(self.m, "a")

    def lines(self):
        return self.ini.read_text(encoding="utf-8").split()

    def busy_list(self, times):
        real = os.remove
        left = [times]

        def remove(p, *a, **k):
            if str(p).endswith("a.json") and left[0] > 0:
                left[0] -= 1
                raise PermissionError(13, "in use")
            return real(p, *a, **k)

        return mock.patch.object(os, "remove", remove)

    def test_a_busy_list_does_not_bring_old_settings_back(self):
        self.queue(Rate="2")
        with self.busy_list(1):
            self.start()
        self.assertIn("Rate=2", self.lines())
        self.ini.write_text("[S]\nRate=9\nOther=1\n", encoding="utf-8")
        self.assertEqual(self.start(), [])
        self.assertIn("Rate=9", self.lines())

    def test_a_change_saved_meanwhile_is_kept(self):
        self.queue(Rate="2")
        real = mods_common.ini_set
        done = []

        def slow(*a, **k):
            if not done:
                done.append(1)
                self.queue(Other="5", Rate="3")
            return real(*a, **k)

        with mock.patch.object(mods_common, "ini_set", slow):
            self.start()
        self.assertIn("Rate=2", self.lines())
        self.start()
        self.assertIn("Other=5", self.lines())
        self.assertIn("Rate=3", self.lines())
        self.assertEqual(config_forms.pending(self.m, "a"), {})

    def test_a_list_that_stays_busy_is_said(self):
        self.queue(Rate="2")
        with self.busy_list(99), mock.patch.object(safe_write, "WAITS", ()):
            notes = self.start()
        self.assertIn("couldn't clear the list", " ".join(notes))

    def test_a_change_that_could_not_be_written_waits_on(self):
        self.queue(Rate="2")
        with mock.patch.object(mods_common, "ini_set", side_effect=PermissionError(13, "in use")):
            self.start()
        self.assertIn("Rate=1", self.lines())
        self.start()
        self.assertIn("Rate=2", self.lines())
        self.assertEqual(config_forms.pending(self.m, "a"), {})

    def test_a_change_saved_as_the_list_is_cleared_is_kept(self):
        """The list is only removed while nobody else can add to it."""
        from core import file_lock
        self.queue(Rate="2")
        path = config_forms._pending_path(self.m, "a")
        real, free = os.remove, []

        def remove(p, *a, **k):
            if str(p) == path:
                def other():
                    with file_lock.held(path, wait=0.1) as got:
                        free.append(got)
                t = threading.Thread(target=other)
                t.start()
                t.join()
            return real(p, *a, **k)

        with mock.patch.object(os, "remove", remove):
            self.start()
        self.assertEqual(free, [False])


if __name__ == "__main__":
    unittest.main()
