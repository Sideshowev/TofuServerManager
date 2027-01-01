import unittest

from core import steamcmd_errors


class SteamGuardHintTests(unittest.TestCase):
    def test_names_the_copy_tofu_uses(self):
        text = steamcmd_errors.login_steps(r"C:\Tofu\SteamCMD\steamcmd.exe", "serverbuddy")
        self.assertIn(r"C:\Tofu\SteamCMD\steamcmd.exe", text)
        self.assertIn("login serverbuddy", text)
        self.assertIn("Steam Guard", text)

    def test_no_name_saved(self):
        self.assertIn("<your Steam user name>", steamcmd_errors.login_steps("x/steamcmd.exe", ""))

    def test_nothing_without_a_path(self):
        self.assertEqual(steamcmd_errors.login_steps("", "a"), "")

    def test_the_update_error_says_it(self):
        import server_manager
        self.assertIn("login_steps(self._steamcmd_path(download=False)",
                      open(server_manager.__file__, encoding="utf-8").read())


if __name__ == "__main__":
    unittest.main()
