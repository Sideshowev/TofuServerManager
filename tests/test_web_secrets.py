"""Passwords in launch options are hidden from the web panel in every game's style, and saving
the Settings form puts them back instead of writing *** (found in a review on Jan 1)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.api_layer import redact, restore_masked  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

ARGS = ("-name Vale -password Hx81kq -port 2456 -adminpassword Tq7xK2pL9m +rcon_password s3cr3t "
        "-PSW=joinpw -adminpsw=adminpw -passive 1 TheIsland_WP?listen?ServerAdminPassword=adm")


class WebSecretTests(unittest.TestCase):
    def test_every_style_is_hidden(self):
        out = redact(ARGS)
        for secret in ("Hx81kq", "Tq7xK2pL9m", "s3cr3t", "joinpw", "adminpw", "=adm"):
            self.assertNotIn(secret, out)
        self.assertIn("-passive 1", out)
        self.assertIn("-port 2456", out)

    def test_saving_the_hidden_form_keeps_the_passwords(self):
        self.assertEqual(restore_masked(redact(ARGS), ARGS), ARGS)
        changed = redact(ARGS).replace("-port 2456", "-port 2460").replace("-password ***", "-password newpw")
        back = restore_masked(changed, ARGS)
        self.assertIn("-port 2460", back)
        self.assertIn("-password newpw", back)
        self.assertIn("+rcon_password s3cr3t", back)

    def test_through_the_api(self):
        e = engine(make_env([{"id": "v", "name": "Vale", "launchArgs": ARGS}]))
        shown = e.api.process("server.get", {"server_id": "v"}).data["server"]["launchArgs"]
        self.assertNotIn("Hx81kq", shown)
        r = e.api.process("server.update_settings", {"server_id": "v", "changes": {"launchArgs": shown}})
        self.assertTrue(r.success, r.error)
        self.assertEqual(e.manager.get_server("v")["launchArgs"], ARGS)


if __name__ == "__main__":
    unittest.main()
