"""Round 140: alerts by email (any mail server) and Telegram."""

import json
import smtplib
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import alert_email as ae  # noqa: E402
from core import alert_targets as at  # noqa: E402

TOKEN = "123456789:AAH-fake_token_for_tests_only_xyz"
TG = "https://api.telegram.org/bot%s/sendMessage?chat_id=-1001234567" % TOKEN


class FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.calls, self.sent = host, port, [], []
        self.fail_login = False
        FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.calls.append("quit")

    def ehlo(self):
        self.calls.append("ehlo")

    def starttls(self, context=None):
        self.calls.append("starttls")

    def login(self, user, pw):
        self.calls.append(("login", user))
        if pw == "wrong":
            raise smtplib.SMTPAuthenticationError(535, b"bad")

    def send_message(self, msg):
        self.sent.append(msg)


class FakeModule:
    SMTP = FakeSMTP
    SMTP_SSL = FakeSMTP


def cfg(**kw):
    c = {"alert_email_to": "me@example.com", "alert_smtp_host": "smtp.example.com", "alert_smtp_port": "",
         "alert_smtp_security": "", "alert_smtp_user": "bot@example.com",
         "alert_smtp_password": "s3cret-pw", "alert_smtp_from": ""}
    c.update(kw)
    return c


class TelegramTests(unittest.TestCase):
    def test_a_telegram_address_is_recognised_and_checked(self):
        self.assertEqual(at.kind(TG), "telegram")
        self.assertEqual(at.check(TG), TG)
        with self.assertRaisesRegex(ValueError, "chat id"):
            at.check("https://api.telegram.org/bot%s/sendMessage" % TOKEN)
        with self.assertRaisesRegex(ValueError, "Telegram address"):
            at.check("https://api.telegram.org/sendMessage?chat_id=5")
        self.assertEqual(at.check(TG.replace("-1001234567", "@my_tofu_channel")).count("@"), 1)

    def test_the_message_goes_to_the_bot_address_with_the_chat_in_the_body(self):
        addr, body, headers = at.request_for(TG, "**Rag** crashed <1>", "Why: port & stuff")
        self.assertNotIn("?", addr)
        self.assertTrue(addr.endswith("/sendMessage"))
        b = json.loads(body)
        self.assertEqual(b["chat_id"], "-1001234567")
        self.assertEqual(b["parse_mode"], "HTML")
        self.assertEqual(b["text"], "<b>Rag crashed &lt;1&gt;</b>\nWhy: port &amp; stuff")

    def test_the_bot_token_is_never_shown(self):
        self.assertNotIn(TOKEN.split(":")[1], at.describe(TG))
        self.assertEqual(at.describe(TG), "Telegram at api.telegram.org")
        logged = []
        with mock.patch("urllib.request.urlopen", side_effect=OSError("network down")):
            self.assertFalse(at.send(TG, "t", "x", log=logged.append))
        self.assertNotIn(TOKEN.split(":")[1], " ".join(logged))


class EmailTests(unittest.TestCase):
    def setUp(self):
        FakeSMTP.instances.clear()

    def test_not_set_up_until_there_is_an_address_and_a_server(self):
        self.assertIsNone(ae.read(lambda k, d: ""))
        self.assertIsNone(ae.read(cfg(alert_smtp_host="").get))
        self.assertIsNotNone(ae.read(cfg().get))

    def test_settings_are_checked_in_plain_words(self):
        c = ae.check(cfg())
        self.assertEqual((c["port"], c["security"], c["from"]), (587, "starttls", "bot@example.com"))
        self.assertEqual(ae.check(cfg(alert_smtp_security="SSL"))["port"], 465)
        self.assertEqual(ae.check(cfg(alert_email_to="a@x.com, b@y.org;a@x.com"))["to"], ["a@x.com", "b@y.org"])
        for bad, words in ((cfg(alert_email_to="nope"), "email address"),
                           (cfg(alert_smtp_host="smtp gmail"), "mail server"),
                           (cfg(alert_smtp_port="abc"), "number"),
                           (cfg(alert_smtp_port="70000"), "between"),
                           (cfg(alert_smtp_security="tls13"), "STARTTLS"),
                           (cfg(alert_smtp_user="", alert_smtp_from=""), "sender")):
            with self.assertRaisesRegex(ValueError, words):
                ae.check(bad)

    def test_starttls_signs_in_and_sends_one_mail(self):
        self.assertTrue(ae.send(cfg(), "Rag crashed", "**Why:** port in use", server="Rag", smtp=FakeModule))
        s = FakeSMTP.instances[0]
        self.assertEqual((s.host, s.port), ("smtp.example.com", 587))
        self.assertEqual(s.calls[:4], ["ehlo", "starttls", "ehlo", ("login", "bot@example.com")])
        msg = s.sent[0]
        self.assertEqual(msg["To"], "me@example.com")
        self.assertIn("Rag crashed", msg["Subject"])
        self.assertIn("Why: port in use", msg.get_content())
        self.assertNotIn("**", msg.get_content())

    def test_ssl_uses_its_own_port_and_no_starttls(self):
        self.assertTrue(ae.send(cfg(alert_smtp_security="ssl"), "t", "x", smtp=FakeModule))
        s = FakeSMTP.instances[0]
        self.assertEqual(s.port, 465)
        self.assertNotIn("starttls", s.calls)

    def test_a_wrong_password_fails_without_showing_it(self):
        logged = []
        self.assertFalse(ae.send(cfg(alert_smtp_password="wrong"), "t", "x", log=logged.append, smtp=FakeModule))
        self.assertIn("app password", logged[0])
        self.assertNotIn("wrong", logged[0].replace("didn't", ""))

    def test_other_errors_never_echo_the_password(self):
        class Boom(FakeSMTP):
            def send_message(self, msg):
                raise smtplib.SMTPException("server said s3cret-pw is odd")

        class M:
            SMTP = Boom
            SMTP_SSL = Boom
        logged = []
        self.assertFalse(ae.send(cfg(), "t", "x", log=logged.append, smtp=M))
        self.assertNotIn("s3cret-pw", logged[0])

    def test_a_subject_cannot_carry_extra_mail_headers(self):
        msg = ae.build(ae.check(cfg()), "Rag\r\nBcc: evil@x.com", "x")
        self.assertNotIn("\n", msg["Subject"])
        self.assertIsNone(msg["Bcc"])


class AlertCenterEmailTests(unittest.TestCase):
    def test_alerts_also_go_by_email_and_the_password_is_stored_encrypted(self):
        from test_engine import engine, make_env
        from core.alerts import AlertCenter
        tmp = make_env([{"id": "a", "name": "Rag"}])
        m = engine(tmp).manager
        for k, v in cfg().items():
            m.set_setting(k, v)
        self.assertNotIn("s3cret-pw", (tmp / "settings.json").read_text())
        self.assertEqual(m.get_setting("alert_smtp_password"), "s3cret-pw")
        a = AlertCenter(m, log=lambda *x: None)
        self.assertTrue(a._has_target())
        sent = []
        with mock.patch.object(ae, "send", side_effect=lambda c, t, x, **kw: sent.append((t, kw)) or True):
            self.assertTrue(a._deliver("Rag crashed", "why", 0xEF4444, server_id="a", kind="crash"))
            r = a.test()
        self.assertEqual(sent[0], ("Rag crashed", {"level": "error", "server": "Rag", "log": a.log}))
        self.assertTrue(r["sent"])
        self.assertEqual(r["places"], [{"place": "Email to me@example.com", "sent": True}])
        self.assertNotIn("s3cret-pw", json.dumps(r))


if __name__ == "__main__":
    unittest.main()
