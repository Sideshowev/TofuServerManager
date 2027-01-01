"""The web panel's Discord sign-in only finishes in the browser that started it; sign-out needs its button."""
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_web_users import Base, FakeHandler  # noqa: E402


class SignInBrowserTests(Base):
    def setUp(self):
        super().setUp()
        from core.web_panel import WebPanel
        self.wp = WebPanel(self.e, self.tmp, log=lambda *a: None)

    def _start(self):
        h = FakeHandler("/login/discord")
        with mock.patch.object(self.wp.auth, "problems", return_value=[]), \
                mock.patch.object(self.wp.auth, "login_url", return_value="https://discord.test/a?state=ST123"):
            self.wp._route(h, "GET")
        return h

    def test_the_start_remembers_the_sign_in_in_this_browser(self):
        h = self._start()
        self.assertIn("bb_oauth=ST123", h.sent.get("Set-Cookie", ""))

    def test_a_callback_from_another_browser_is_refused(self):
        h = FakeHandler("/auth/callback?code=c&state=ST123")
        with mock.patch.object(self.wp.auth, "complete_login") as done:
            self.wp._route(h, "GET")
        self.assertEqual(h.code, 403)
        done.assert_not_called()

    def test_the_same_browser_goes_on(self):
        h = FakeHandler("/auth/callback?code=c&state=ST123", headers={"Cookie": "bb_oauth=ST123"})
        sess = {"name": "Kit", "role": "admin", "token": "tok"}
        with mock.patch.object(self.wp.auth, "complete_login", return_value=sess) as done:
            self.wp._route(h, "GET")
        done.assert_called_once_with("c", "ST123")
        self.assertIn("bb_session=tok", h.sent.get("Set-Cookie", ""))

    def test_sign_out_needs_a_post(self):
        with mock.patch.object(self.wp.auth, "logout") as out:
            h = FakeHandler("/logout", cookie="tok")
            self.wp._route(h, "GET")
            out.assert_not_called()
            self.assertIn("Sign out?", h.text)
            h = FakeHandler("/logout", "POST", cookie="tok")
            self.wp._route(h, "POST")
            out.assert_called_once()


if __name__ == "__main__":
    unittest.main()
