"""After a reboot a new program can get the pid of the Tofu that wrote "updating": that state is
stale, not busy. A stop Windows refuses isn't reported as stopped (found in a review on Jan 1)."""

import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import server_manager as SM  # noqa: E402
from test_engine import engine, make_env, wait_for  # noqa: E402


class StuckStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = make_env([{"id": "s", "name": "S"}])
        self.m = engine(self.tmp).manager
        self.m.agent_available = lambda: False

    def test_a_reused_pid_is_not_the_tofu_that_wrote_the_state(self):
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
        try:
            time.sleep(0.2)
            self.m._write_registry("s", state="updating", owner_pid=other.pid,
                                   owner_created=(SM.process_create_time(other.pid) or 0) - 3600)
            self.assertFalse(self.m._owner_alive(self.m._read_registry("s")))
            self.assertIsNone(self.m._busy_state("s"))
            self.m._write_registry("s", owner_created=SM.process_create_time(other.pid))
            self.assertTrue(self.m._owner_alive(self.m._read_registry("s")))
        finally:
            other.kill()
            other.wait()

    def test_an_old_entry_without_a_start_time_and_a_newer_program(self):
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
        try:
            time.sleep(0.2)
            rec = {"state": "updating", "owner_pid": other.pid, "updated": time.time() - 3600}
            self.assertFalse(SM._owner_pid_alive(rec))        # started long after the entry was written
            rec["updated"] = time.time()
            self.assertTrue(SM._owner_pid_alive(rec))
        finally:
            other.kill()
            other.wait()

    def test_a_stop_windows_refuses_says_so(self):
        self.m.start_server("s")
        self.assertTrue(wait_for(lambda: self.m.is_running("s"), 10))
        info = self.m.processes["s"]
        with mock.patch.object(SM, "kill_tree", lambda pid, timeout=10: False), \
                mock.patch.object(self.m, "_request_graceful_stop", lambda srv, i: False):
            with self.assertRaisesRegex(RuntimeError, "didn't stop: Windows wouldn't let Tofu end it"):
                self.m.stop_server("s", timeout=0.2)
        self.assertTrue(self.m.is_running("s"))
        self.assertEqual(self.m._read_registry("s").get("pid"), info.pid)
        self.m.stop_server("s", timeout=1)
        self.assertFalse(self.m.is_running("s"))


if __name__ == "__main__":
    unittest.main()
