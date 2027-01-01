"""Only one Tofu window runs servers itself (found in a review on Jan 1: the installer opens a new
window while the old one is open, and with the Watchdog off both started servers and Discord bots)."""

import subprocess
import sys
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core import single_instance  # noqa: E402


class OneWindowTests(unittest.TestCase):
    def test_a_second_process_cant_take_the_window_lock(self):
        import tempfile
        base = tempfile.mkdtemp()
        self.assertTrue(single_instance.acquire(base, "window"))
        code = textwrap.dedent("""
            import sys; sys.path.insert(0, %r)
            from core import single_instance
            print(single_instance.acquire(%r, "window"))
        """ % (str(ROOT), base))
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30).stdout
        self.assertEqual(out.strip(), "False")
        single_instance.release(base, "window")
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30).stdout
        self.assertEqual(out.strip(), "True")

    def test_the_window_runs_no_servers_when_another_does(self):
        src = (ROOT / "app.py").read_text(encoding="utf-8")
        i = src.index("if not self._take_local_mode():")
        self.assertLess(i, src.index("self._auto_start_eligible_servers(skip=set(adopted))"))
        self.assertLess(i, src.index("self._start_discord_here()\n        self._show_status"))


if __name__ == "__main__":
    unittest.main()
