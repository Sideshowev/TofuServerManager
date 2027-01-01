"""Round 143: signing in to the web panel without Discord (name, password, authenticator app)."""

import io
import json
import sys
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import web_users as wu  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

PW = "correct horse battery"


class FakeHandler:
    """Just enough of BaseHTTPRequestHandler for WebPanel._route."""

    def __init__(self, path, method="GET", body=b"", cookie=None, ip="100.64.0.5", headers=None):
        self.path = path
        self.client_address = (ip, 50000)
        self.headers = {"Content-Length": str(len(body))}
        if cookie:
            self.headers["Cookie"] = "bb_session=" + cookie
        self.headers.update(headers or {})
        self.rfile = io.BytesIO(body)
        self.wfile = io.BytesIO()
        self.code, self.sent = None, {}
        self.close_connection = False

    def send_response(self, code):
        self.code = code

    def send_header(self, k, v):
        self.sent[k] = v

    def end_headers(self):
        pass

    @property
    def text(self):
        return self.wfile.getvalue().decode("utf-8", "replace")


class Base(unittest.TestCase):
    def setUp(self):
        p = mock.patch.object(wu, "ITERATIONS", 1000)
        p.start()
        self.addCleanup(p.stop)
        wu._fails.clear()
        wu._used_codes.clear()
        self.tmp = make_env([{"id": "a", "name": "A"}])
        self.e = engine(self.tmp)
        self.mgr = self.e.manager


class AccountTests(Base):
    def test_totp_matches_the_rfc_6238_vectors(self):
        import base64
        secret = base64.b32encode(b"12345678901234567890").decode()
        self.assertEqual(wu.totp(secret, at=59), "287082")
        self.assertEqual(wu.totp(secret, at=1111111109), "081804")
        self.assertEqual(wu.totp(secret, at=2000000000), "279037")

    def test_password_is_only_kept_as_a_hash(self):
        wu.create(self.mgr, "Kit", PW, "admin", by="test")
        raw = (Path(self.mgr.config_path).parent / "web_users.json").read_text()
        self.assertNotIn(PW, raw)
        self.assertIn("pbkdf2", raw.lower())
        self.assertEqual(wu.listing(self.mgr)[0]["role"], "admin")
        self.assertNotIn("hash", wu.listing(self.mgr)[0])

    def test_weak_or_odd_input_is_refused_in_plain_words(self):
        for name, pw in (("Kit", "short"), ("Kit", "kit12345678"), ("Kit", "aaaaaaaaaaaa"), ("<x>", PW), ("K", PW)):
            with self.assertRaises(ValueError):
                wu.create(self.mgr, name, pw)
        wu.create(self.mgr, "Kit", PW)
        with self.assertRaises(ValueError):
            wu.create(self.mgr, "kit", PW)          # same name, other case
        with self.assertRaises(ValueError):
            wu.create(self.mgr, "Sam", PW, role="owner")

    def test_sign_in_never_says_which_part_was_wrong(self):
        wu.create(self.mgr, "Kit", PW)
        msgs = set()
        for name, pw in (("Kit", "wrong password!"), ("Nobody", PW)):
            with self.assertRaises(PermissionError) as c:
                wu.sign_in(self.mgr, name, pw, ip="1.1.1.1")
            msgs.add(str(c.exception))
        self.assertEqual(msgs, {"Wrong name, password or code."})
        self.assertEqual(wu.sign_in(self.mgr, "kit", PW, ip="1.1.1.1")["name"], "Kit")

    def test_five_wrong_tries_lock_the_name_for_ten_minutes(self):
        wu.create(self.mgr, "Kit", PW)
        for _ in range(5):
            with self.assertRaises(PermissionError):
                wu.sign_in(self.mgr, "Kit", "not the password", ip="1.1.1.%d" % _, now=1000)
        with self.assertRaises(PermissionError) as c:
            wu.sign_in(self.mgr, "Kit", PW, ip="2.2.2.2", now=1001)
        self.assertIn("Too many", str(c.exception))
        self.assertEqual(wu.sign_in(self.mgr, "Kit", PW, ip="2.2.2.2", now=1000 + 601)["name"], "Kit")

    def test_authenticator_code_is_needed_and_works_only_once(self):
        wu.create(self.mgr, "Kit", PW, "admin")
        secret, link = wu.start_two_step(self.mgr, "Kit")
        self.assertTrue(link.startswith("otpauth://totp/"))
        self.assertNotIn(secret, (Path(self.mgr.config_path).parent / "web_users.json").read_text())
        with self.assertRaises(ValueError):
            wu.confirm_two_step(self.mgr, "Kit", "000000" if wu.totp(secret, 5000) != "000000" else "111111", now=5000)
        wu.confirm_two_step(self.mgr, "Kit", wu.totp(secret, 5000), now=5000)
        with self.assertRaises(PermissionError):
            wu.sign_in(self.mgr, "Kit", PW, "", now=9000)
        code = wu.totp(secret, 9000)
        self.assertEqual(wu.sign_in(self.mgr, "Kit", PW, code, now=9000)["role"], "admin")
        with self.assertRaises(PermissionError):
            wu.sign_in(self.mgr, "Kit", PW, code, now=9005)      # the same code again

    def test_admins_can_be_made_to_use_an_authenticator(self):
        wu.create(self.mgr, "Kit", PW, "admin")
        wu.create(self.mgr, "Sam", PW, "operator")
        with self.assertRaises(PermissionError) as c:
            wu.sign_in(self.mgr, "Kit", PW, need_two_step_for_admin=True)
        self.assertIn("authenticator", str(c.exception))
        self.assertEqual(wu.sign_in(self.mgr, "Sam", PW, need_two_step_for_admin=True)["role"], "operator")

    def test_changing_a_password_or_role_or_deleting_ends_old_sessions(self):
        wu.create(self.mgr, "Kit", PW, "admin")
        v = wu.sign_in(self.mgr, "Kit", PW)["version"]
        self.assertEqual(wu.still_valid(self.mgr, "Kit", v), "admin")
        wu.set_password(self.mgr, "Kit", PW + "!")
        self.assertIsNone(wu.still_valid(self.mgr, "Kit", v))
        v = wu.sign_in(self.mgr, "Kit", PW + "!")["version"]
        wu.set_role(self.mgr, "Kit", "operator")
        self.assertIsNone(wu.still_valid(self.mgr, "Kit", v))
        v = wu.sign_in(self.mgr, "Kit", PW + "!")["version"]
        wu.delete(self.mgr, "Kit")
        self.assertIsNone(wu.still_valid(self.mgr, "Kit", v))


class PanelTests(Base):
    def setUp(self):
        super().setUp()
        from core.web_panel import WebPanel
        self.wp = WebPanel(self.e, self.tmp, log=lambda *a: None)

    def get(self, path, cookie=None):
        h = FakeHandler(path, cookie=cookie)
        self.wp._route(h, "GET")
        return h

    def post_form(self, **fields):
        body = urllib.parse.urlencode(fields).encode()
        h = FakeHandler("/auth/local", "POST", body)
        self.wp._route(h, "POST")
        return h

    def token(self):
        page = self.get("/login").text
        return page.split("name='t' value='")[1].split("'")[0]

    def cookie_of(self, h):
        return h.sent["Set-Cookie"].split("bb_session=")[1].split(";")[0]

    def test_without_accounts_the_old_discord_flow_is_unchanged(self):
        h = self.get("/login")
        self.assertIn("isn't set up yet", h.text)
        self.assertIn("panel account", h.text)
        self.assertIn("Log in with Discord", self.get("/").text)

    def test_sign_in_with_a_panel_account_and_use_the_panel(self):
        wu.create(self.mgr, "Kit", PW, "operator")
        self.assertEqual(self.get("/").sent.get("Location"), "/login")
        page = self.get("/login").text
        self.assertIn("Account name", page)
        self.assertNotIn("Log in with Discord", page)     # Discord isn't set up here
        h = self.post_form(t=self.token(), name="kit", password=PW, code="")
        self.assertEqual((h.code, h.sent.get("Location")), (302, "/"))
        self.assertIn("HttpOnly", h.sent["Set-Cookie"])
        cookie = self.cookie_of(h)
        me = self.get("/api/me", cookie)
        data = json.loads(me.text)
        self.assertEqual((data["name"], data["role"], data["local"]), ("Kit", "operator", "Kit"))
        sess = self.wp.auth.session(cookie)
        self.assertTrue(self.wp.auth.allowed_on(sess, "server.start", "a"))
        self.assertFalse(self.wp.auth.allowed_on(sess, "files.write", "a"))
        self.assertFalse(self.wp._action(sess, "web.user_create", {"name": "Eve", "password": PW})["success"])
        # an admin deletes the account: the session ends at once
        wu.delete(self.mgr, "Kit")
        self.assertEqual(self.get("/api/me", cookie).code, 401)

    def test_the_form_token_is_needed_and_works_once(self):
        wu.create(self.mgr, "Kit", PW)
        h = self.post_form(t="made-up", name="Kit", password=PW)
        self.assertEqual(h.code, 400)
        self.assertNotIn("Set-Cookie", h.sent)
        t = self.token()
        self.assertEqual(self.post_form(t=t, name="Kit", password=PW).code, 302)
        self.assertEqual(self.post_form(t=t, name="Kit", password=PW).code, 400)

    def test_a_wrong_password_shows_the_form_again_without_a_cookie(self):
        wu.create(self.mgr, "Kit", PW)
        h = self.post_form(t=self.token(), name="Kit<b>", password="nope nope nope")
        self.assertEqual(h.code, 403)
        self.assertNotIn("Set-Cookie", h.sent)
        self.assertIn("Wrong name, password or code.", h.text)
        self.assertNotIn("Kit<b>", h.text)                 # what was typed is escaped

    def test_a_huge_form_is_refused(self):
        wu.create(self.mgr, "Kit", PW)
        h = FakeHandler("/auth/local", "POST", b"x" * 5000)
        self.wp._route(h, "POST")
        self.assertEqual(h.code, 413)

    def test_require_mfa_setting_applies_to_panel_admins(self):
        wu.create(self.mgr, "Kit", PW, "admin")
        self.mgr.set_setting("web_admin_require_mfa", True)
        h = self.post_form(t=self.token(), name="Kit", password=PW)
        self.assertEqual(h.code, 403)
        self.assertIn("authenticator", h.text)

    def test_admins_manage_accounts_and_people_set_up_their_own_app(self):
        wu.create(self.mgr, "Boss", PW, "admin")
        boss = self.wp.auth.local_session(wu.sign_in(self.mgr, "Boss", PW), "1.1.1.1")
        r = self.wp._action(boss, "web.user_create", {"name": "Sam", "password": PW, "role": "operator"})
        self.assertTrue(r["success"], r)
        self.assertEqual([u["name"] for u in self.wp._action(boss, "web.users", {})["data"]["users"]], ["Boss", "Sam"])
        self.assertFalse(self.wp._action(boss, "web.user_delete", {"name": "Boss"})["success"])
        self.assertFalse(self.wp._action(boss, "web.user_role", {"name": "Boss", "role": "operator"})["success"])
        self.assertFalse(self.wp._action(boss, "web.user_2fa_start", {"name": "Sam"})["success"])
        sam = self.wp.auth.local_session(wu.sign_in(self.mgr, "Sam", PW), "1.1.1.2")
        self.assertFalse(self.wp._action(sam, "web.user_password", {"name": "Boss", "password": PW + "x"})["success"])
        self.assertFalse(self.wp._action(sam, "web.user_password",
                                         {"name": "Sam", "current": "wrong one!", "password": PW + "x"})["success"])
        st = self.wp._action(sam, "web.user_2fa_start", {"name": "Sam"})
        self.assertTrue(st["success"], st)
        code = wu.totp(st["data"]["secret"])
        self.assertTrue(self.wp._action(sam, "web.user_2fa_confirm", {"name": "Sam", "code": code})["success"])
        self.assertTrue(wu.listing(self.mgr)[1]["two_step"])
        # access keys can't touch accounts
        key = dict(boss, key=True)
        self.assertFalse(self.wp._action(key, "web.users", {})["success"])
        rows = self.e.db.get_audit_log(limit=20) if self.e.db else []
        self.assertTrue(any(r.get("action") == "web_user_create" for r in rows) or not self.e.db)

    def test_discord_option_shows_when_discord_is_set_up(self):
        (self.tmp / "discord_config.json").write_text(json.dumps({
            "oauth_client_id": "1", "oauth_client_secret": "s", "guild_id": "42", "panel_url": "http://x:8765",
            "web_admin_role_ids": ["900"]}))
        wu.create(self.mgr, "Kit", PW)
        self.assertIn("/login/discord", self.get("/login").text)
        self.assertIn("discord.com", self.get("/login/discord").sent.get("Location", ""))


if __name__ == "__main__":
    unittest.main()
