"""Two parts of Tofu can change a server's record at once without undoing each other."""

import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import safe_write  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class ServerRecordTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.file = self.m._registry_path("a").name

    def held(self, times):
        """Patch Path.read_text to raise PermissionError for the first `times` calls."""
        real = Path.read_text
        count = [0]

        def busy(path, *a, **k):
            if path.name == self.file:
                if count[0] < times:
                    count[0] += 1
                    raise PermissionError(13, "in use")
            return real(path, *a, **k)

        return mock.patch.object(Path, "read_text", busy)

    def test_two_changes_at_once_both_stay(self):
        for n in range(20):
            go = threading.Barrier(2)

            def change(barrier=go, **fields):
                barrier.wait(5)
                self.m._write_registry("a", **fields)

            t1 = threading.Thread(target=change, kwargs={"pid": n})
            t2 = threading.Thread(target=change, kwargs={"players": n})
            t1.start()
            t2.start()
            t1.join()
            t2.join()

            rec = self.m._read_registry("a")
            self.assertEqual((rec.get("pid"), rec.get("players")), (n, n))

    def test_a_file_held_for_a_moment_keeps_the_process_number(self):
        self.m._write_registry("a", pid=4242)
        with self.held(1):
            self.m._write_registry("a", players=4)
        rec = self.m._read_registry("a")
        self.assertEqual(rec.get("pid"), 4242)
        self.assertEqual(rec.get("players"), 4)

    def test_a_file_that_stays_held_is_not_overwritten(self):
        self.m._write_registry("a", pid=4242)
        with self.held(99), mock.patch.object(safe_write, "WAITS", ()):
            self.m._write_registry("a", players=4)
        rec = self.m._read_registry("a")
        self.assertEqual(rec.get("pid"), 4242)
        self.assertNotIn("players", rec)

    def test_a_damaged_record_is_made_again(self):
        self.m._registry_path("a").write_text("{broken", encoding="utf-8")
        self.m._write_registry("a", pid=7)
        rec = self.m._read_registry("a")
        self.assertEqual(rec.get("pid"), 7)

    def test_the_first_record(self):
        self.m._write_registry("new", pid=7)
        self.assertEqual(self.m._read_registry("new")["pid"], 7)

    def test_the_window_and_the_watchdog_both_keep_their_changes(self):
        code = (
            "import sys, time\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import server_manager\n"
            "m = server_manager.ServerManager(sys.argv[2])\n"
            "while time.time() < float(sys.argv[4]):\n"
            "    pass\n"
            "for n in range(60):\n"
            "    m._write_registry('a', **{sys.argv[3]: n})\n"
        )
        root = str(Path(__file__).resolve().parents[1])
        at = str(time.time() + 3)
        programs = [
            subprocess.Popen(
                [sys.executable, "-c", code, root, str(self.m.config_path), key, at],
                stdout=subprocess.DEVNULL,
            )
            for key in ("pid", "players")
        ]
        for p in programs:
            self.assertEqual(p.wait(60), 0)
        rec = self.m._read_registry("a")
        self.assertEqual((rec.get("pid"), rec.get("players")), (59, 59))


if __name__ == "__main__":
    unittest.main()
