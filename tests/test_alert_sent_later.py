"""An alert that reaches nobody (no internet yet after a power cut) is kept and sent later."""

import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import alerts  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

REAL_LOOP = alerts.AlertCenter._retry_loop


class AlertSentLaterTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(
            make_env([{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Beta"}])
        ).manager
        self.log = []
        self.online = False
        self.got = []
        self.a = alerts.AlertCenter(self.m, log=self.log.append, bot_sender=self.bot)

        # Patch _retry_loop so nothing is sent in the background
        patcher = mock.patch.object(
            alerts.AlertCenter, "_retry_loop", lambda s: None
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def bot(self, title, text, color, **k):
        if self.online:
            self.got.append((title, text))
        return self.online

    def lose(self, sid="a", error="port taken"):
        self.a.on_event(
            "start_failed", sid, {"name": sid, "error": error, "when": "boot"}
        )
        # Wait up to 5 seconds until the alert is stored
        for _ in range(500):
            if ("start_failed", sid) in self.a._waiting:
                break
            time.sleep(0.01)
        self.assertIn(("start_failed", sid), self.a._waiting)

    def test_it_arrives_once_the_internet_is_back(self):
        self.lose()
        self.assertEqual(self.a._send_waiting(), 1)
        self.assertEqual(self.got, [])
        self.online = True
        self.assertEqual(self.a._send_waiting(), 0)
        self.assertEqual(len(self.got), 1)
        self.assertIn("port taken", self.got[0][1])
        self.assertIn("This happened at", self.got[0][1])
        self.assertEqual(self.a._send_waiting(), 0)
        self.assertEqual(len(self.got), 1)

    def test_it_keeps_trying_by_itself_and_then_stops(self):
        with mock.patch.object(alerts, "RETRY_STEPS", (0.02,)), \
                mock.patch.object(alerts.AlertCenter, "_retry_loop", REAL_LOOP):
            self.lose()
            time.sleep(0.1)                     # some tries without internet
            self.assertEqual(self.got, [])
            self.online = True
            for _ in range(500):
                if self.a._retry_thread is None:
                    break
                time.sleep(0.01)
        self.assertEqual(len(self.got), 1)
        self.assertIsNone(self.a._retry_thread)
        self.assertEqual(self.a._waiting, {})

    def test_each_server_keeps_its_own_alert(self):
        self.lose("a")
        self.lose("b")
        self.online = True
        self.assertEqual(self.a._send_waiting(), 0)
        self.assertEqual(len(self.got), 2)

    def test_it_gives_up_after_hours(self):
        self.lose()
        self.online = True
        self.assertEqual(
            self.a._send_waiting(now=time.time() + alerts.KEEP_TRYING + 60), 0
        )
        self.assertEqual(self.got, [])
        self.assertTrue(any("never delivered" in x for x in self.log))

    def test_the_newest_one_counts(self):
        at = time.time()
        self.a._keep(("disk", None), "old", "", 1, at)
        self.a._keep(("disk", None), "new", "", 1, at)
        self.online = True
        self.a._send_waiting()
        self.assertEqual([t for t, _ in self.got], ["new"])

    def test_the_list_stays_short(self):
        for n in range(alerts.MAX_WAITING + 5):
            self.a._keep(("crash", str(n)), "t%d" % n, "", 1, time.time())
        self.assertEqual(len(self.a._waiting), alerts.MAX_WAITING)
        self.assertNotIn(("crash", "0"), self.a._waiting)

    def test_an_alert_that_arrives_is_not_kept(self):
        self.online = True
        self.a.notify("crash", "a", "x")
        # Wait up to 5 seconds until we have received the alert
        for _ in range(500):
            if self.got:
                break
            time.sleep(0.01)
        time.sleep(0.05)
        self.assertEqual(self.a._waiting, {})

    def test_without_anywhere_to_send_nothing_is_kept(self):
        self.a.bot_sender = None
        self.a.notify("crash", "a", "x")
        # Wait up to 5 seconds until the log shows an alert entry
        for _ in range(500):
            if any("[ALERT]" in x for x in self.log):
                break
            time.sleep(0.01)
        time.sleep(0.05)
        self.assertEqual(self.a._waiting, {})


if __name__ == "__main__":
    unittest.main()
