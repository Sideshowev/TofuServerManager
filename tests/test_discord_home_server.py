"""The Discord bot works for one Discord server only (found in a review on Jan 1: the owner, or anyone
with Manage Server, of ANY Discord server the bot was in counted as a Tofu admin - a public bot
could be added to a stranger's server and stop or restore the owner's game servers from there)."""

import asyncio
import sys
import types
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import discord_extras as X  # noqa: E402
import discord_bot as B  # noqa: E402


def member(uid, guild_id, owner=None, manage=False, roles=()):
    guild = types.SimpleNamespace(id=guild_id, owner_id=owner if owner is not None else uid)
    perms = types.SimpleNamespace(manage_guild=manage, administrator=False)
    return types.SimpleNamespace(id=uid, guild=guild, guild_permissions=perms,
                                 roles=[types.SimpleNamespace(id=r) for r in roles])


class HomeServerTests(unittest.TestCase):
    def setUp(self):
        self.saved = (B._home_guild_id, B._admin_ids, B._admin_role_ids, B._start_role_ids)
        B._admin_ids, B._admin_role_ids, B._start_role_ids = {111}, set(), {333}

    def tearDown(self):
        B._home_guild_id, B._admin_ids, B._admin_role_ids, B._start_role_ids = self.saved

    def test_which_server_is_home(self):
        self.assertEqual(X.home_guild("42", 7, [1, 2]), 42)
        self.assertEqual(X.home_guild(None, 7, [1, 2]), 7)
        self.assertEqual(X.home_guild("", None, [5]), 5)
        self.assertIsNone(X.home_guild(None, None, [1, 2]))

    def test_a_stranger_owning_another_server_is_nobody(self):
        B._home_guild_id = 42
        stranger = member(999, guild_id=7)                 # owns Discord server 7, where the bot also is
        self.assertFalse(B._is_admin(stranger))
        self.assertFalse(B._can_start(stranger))
        owner_here = member(500, guild_id=42)
        self.assertTrue(B._is_admin(owner_here))
        listed_elsewhere = member(111, guild_id=7, owner=1)  # even a listed admin, from another server
        self.assertFalse(B._is_admin(listed_elsewhere))
        self.assertTrue(B._can_start(member(600, 42, owner=1, roles=(333,))))

    def test_slash_commands_from_another_server_are_refused(self):
        B._home_guild_id = 42
        said = []

        async def send(text, ephemeral=False):
            said.append(text)
        inter = types.SimpleNamespace(guild_id=7, response=types.SimpleNamespace(send_message=send))
        tree = B._HomeTree.__new__(B._HomeTree)
        self.assertFalse(asyncio.run(B._HomeTree.interaction_check(tree, inter)))
        self.assertIn("another Discord server", said[0])
        inter.guild_id = 42
        self.assertTrue(asyncio.run(B._HomeTree.interaction_check(tree, inter)))


if __name__ == "__main__":
    unittest.main()
