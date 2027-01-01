"""A Discord bot that can't sign in is shown in Checkup and told another way, not only logged."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import discord_bot  # noqa: E402
from core import alerts, checkup  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


@unittest.skipIf(discord_bot.discord is None, "discord.py isn't installed")
class DiscordBotOffTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.told = []
        self.a = alerts.AlertCenter(self.m, log=lambda s: None)
        self.a.notify = lambda kind, sid, title, text="", **k: self.told.append((kind, title, text))
        self.m.add_listener(lambda event, sid, info: self.a.on_event(event, sid, info))

    def start(self, error=None, token="x.y.z"):
        client = mock.Mock()

        def run(*a, **k):
            if error is not None:
                raise error
            discord_bot._stop.set()        # it ran until someone stopped it

        client.run.side_effect = run
        discord_bot._stop.clear()
        with mock.patch.object(discord_bot, "_make_client", return_value=client), \
             mock.patch.object(discord_bot, "_load_config", return_value={}), \
             mock.patch.object(discord_bot, "get_server_manager", return_value=self.m), \
             mock.patch.object(discord_bot, "_apply_config"), \
             mock.patch.object(discord_bot, "_listener_added", new=True), \
             mock.patch("core.secrets.bot_token", return_value=token):
            discord_bot.start_bot()
            if token:
                discord_bot._thread.join(10)
                self.assertFalse(discord_bot._thread.is_alive())
        self.addCleanup(discord_bot._stop.clear)

    def shown(self):
        items = checkup.run(self.m, firewall=False, force=True)["items"]
        return [i["fix"] for i in items if "Discord bot" in i["title"]]

    def test_a_refused_token(self):
        refused = discord_bot.discord.LoginFailure("Improper token has been passed.")
        self.start(refused)
        shown = self.shown()
        self.assertEqual(len(shown), 1)
        self.assertIn("Settings > Discord bot", shown[0])
        self.assertEqual(len(self.told), 1)
        self.assertEqual(self.told[0][0], "discord_off")
        self.assertIn("token", self.told[0][2])
        self.assertNotIn("x.y.z", str(self.told) + str(shown))

    def test_it_goes_away_once_it_works(self):
        refused = discord_bot.discord.LoginFailure("Improper token has been passed.")
        self.start(refused)
        self.start()
        self.assertEqual(self.shown(), [])

    def test_it_goes_away_when_the_bot_is_not_used_any_more(self):
        refused = discord_bot.discord.LoginFailure("Improper token has been passed.")
        self.start(refused)
        self.start(token="")
        self.assertEqual(self.shown(), [])

    def test_a_working_bot_shows_nothing(self):
        self.start()
        self.assertEqual(self.shown(), [])
        self.assertEqual(self.told, [])

    def test_a_repaired_bot_does_not_say_that_it_is_off(self):
        refused = discord_bot.discord.LoginFailure("Improper token has been passed.")
        self.start(refused)
        self.a._waiting[("discord_off", None)] = {"title": "x", "text": "", "color": 0, "at": 0}     # nobody got it yet
        self.start()
        self.assertEqual(self.a._waiting, {})

    def test_it_can_be_picked(self):
        self.assertIn("discord_off", alerts.ALL_EVENTS)
        self.assertIn("discord_off", alerts.EVENT_LABELS)
        self.assertIn("discord_off", alerts.COOLDOWN)


if __name__ == "__main__":
    unittest.main()
