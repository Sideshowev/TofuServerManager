"""SteamCMD's own words decide whether an install worked, not its exit code (found in a review on
Jan 1: on Windows it often ends with 7 after a good install, which Tofu called a failure)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server_manager import steamcmd_ok  # noqa: E402


class SteamCmdResultTests(unittest.TestCase):
    def test_success_line_wins_over_the_exit_code(self):
        self.assertTrue(steamcmd_ok(7, "Update state (0x61) downloading...\nSuccess! App '294420' fully installed.\n", "294420"))
        self.assertTrue(steamcmd_ok(0, "Success! App '294420' already up to date.", 294420))

    def test_an_error_line_fails_even_with_zero(self):
        self.assertFalse(steamcmd_ok(0, "Error! App '294420' state is 0x602 after update job.\n", "294420"))
        self.assertFalse(steamcmd_ok(0, "ERROR! Failed to install app '294420' (Disk write failure)", "294420"))

    def test_another_apps_success_doesnt_count(self):
        self.assertFalse(steamcmd_ok(8, "Success! App '1007' fully installed.", "294420"))

    def test_nothing_said_goes_by_the_code(self):
        self.assertTrue(steamcmd_ok(0, "", "1"))
        self.assertFalse(steamcmd_ok(8, "", "1"))


if __name__ == "__main__":
    unittest.main()
