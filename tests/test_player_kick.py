"""Round 144: kick and ban an online player straight from the player list."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import player_access, player_kick, rcon_config  # noqa: E402
from core.players import merge_since  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

EOS = "0002a1b2c3d4e5f60718293a4b5c6d7e"
STEAM = "76561198000000001"


class Base(unittest.TestCase):
    servers = []

    def setUp(self):
        self.tmp = make_env([dict(s) for s in self.servers])
        self.e = engine(self.tmp)
        self.mgr = self.e.manager
        self.sent = []
        self.mgr.is_running = lambda sid: True
        self.mgr.send_console_command = lambda sid, cmd, user="system": (
            self.sent.append((sid, cmd, user)) or {"status": "sent"})


class ParseTests(unittest.TestCase):
    def test_ark_and_palworld_lists_keep_the_player_id(self):
        self.assertEqual(rcon_config.parse_player_rows("2430930", "0. Bob Smith, %s\n1. Ann, %s" % (EOS, STEAM)),
                         [{"name": "Bob Smith", "id": EOS}, {"name": "Ann", "id": STEAM}])
        self.assertEqual(rcon_config.parse_players("2430930", "0. Bob Smith, %s" % EOS), ["Bob Smith"])
        pal = "name,playeruid,steamid\nKit,1234567890,%s\nNoId,999,\n" % STEAM
        self.assertEqual(rcon_config.parse_player_rows("2394010", pal),
                         [{"name": "Kit", "id": STEAM}, {"name": "NoId"}])
        self.assertEqual(rcon_config.parse_players("2394010", pal), ["Kit", "NoId"])

    def test_the_ark_plugin_keeps_ids_and_merging_keeps_them(self):
        from plugins.ark.main import ArkPlugin
        plug = ArkPlugin.__new__(ArkPlugin)
        plug._rcon_text = lambda srv, cmd, quiet=False: "0. Bob Smith, %s\n1. Ann\n" % EOS
        got = plug.query_players({"launchArgs": "?MaxPlayers=20"})
        self.assertEqual(got["names"], [{"name": "Bob Smith", "id": EOS}, {"name": "Ann"}])
        rows = merge_since([], [{"name": "Bob", "id": EOS}, {"name": "Ann"}])
        self.assertEqual(rows[0]["id"], EOS)
        self.assertNotIn("id", rows[1])
        again = merge_since(rows, [{"name": "Bob", "id": EOS}])
        self.assertEqual((again[0]["since"], again[0]["id"]), (rows[0]["since"], EOS))


class ArkTests(Base):
    servers = [{"id": "ark", "name": "Island", "appId": "2430930"}]

    def test_kick_uses_the_eos_id(self):
        self.assertEqual(player_kick.options(self.mgr, self.mgr.get_server("ark")),
                         {"kick": True, "ban": True, "by": "id"})
        r = player_kick.kick(self.mgr, "ark", name="Bob", pid=EOS, by="web:Kit")
        self.assertEqual(self.sent, [("ark", "KickPlayer " + EOS, "web:Kit")])
        self.assertIn("Bob was kicked", r["text"])

    def test_no_id_means_no_guessing(self):
        with self.assertRaises(player_kick.KickError) as c:
            player_kick.kick(self.mgr, "ark", name="Bob", pid="")
        self.assertIn("ID", str(c.exception))
        with self.assertRaises(player_kick.KickError):
            player_kick.kick(self.mgr, "ark", name="Bob", pid=EOS + "; DoExit")
        self.assertEqual(self.sent, [])

    def test_ban_goes_through_the_banned_list(self):
        r = player_kick.ban(self.mgr, "ark", name="Bob", pid=EOS, reason="griefing")
        self.assertEqual(self.sent[-1][1], "BanPlayer " + EOS)
        self.assertIn("Bob", r["text"])
        bans = player_access.overview(self.mgr, "ark")["data"]["ban"]
        self.assertEqual([(b["id"], b["reason"]) for b in bans], [(EOS, "griefing")])

    def test_a_stopped_server_says_so(self):
        self.mgr.is_running = lambda sid: False
        with self.assertRaises(player_kick.KickError) as c:
            player_kick.kick(self.mgr, "ark", name="Bob", pid=EOS)
        self.assertIn("isn't running", str(c.exception))


class PalworldTests(Base):
    servers = [{"id": "pal", "name": "Pals", "appId": "2394010"}]

    def test_kick_and_ban_by_steam_id(self):
        player_kick.kick(self.mgr, "pal", name="Kit", pid=STEAM)
        player_kick.ban(self.mgr, "pal", name="Kit", pid=STEAM)
        self.assertEqual([c for _, c, _ in self.sent], ["KickPlayer " + STEAM, "BanPlayer " + STEAM])
        ov = player_access.overview(self.mgr, "pal")
        self.assertEqual(ov["id_kind"], "steamid")
        self.assertEqual(ov["data"]["ban"][0]["id"], STEAM)
        with self.assertRaises(player_access.AccessError):
            player_access.change(self.mgr, "pal", "ban", "add", "Kit")      # a name isn't enough


class ByNameTests(Base):
    servers = [{"id": "mc", "name": "Craft", "type": "minecraft"},
               {"id": "sd", "name": "Seven", "appId": "294420"},
               {"id": "x", "name": "Other", "appId": "999999"}]

    def setUp(self):
        super().setUp()
        import core.quick_commands as qc
        self._mc = qc._is_mc
        qc._is_mc = lambda srv: srv.get("type") == "minecraft"
        self.addCleanup(setattr, qc, "_is_mc", self._mc)
        from core import game_installers as gi
        kind = gi.kind
        self.addCleanup(setattr, gi, "kind", kind)
        gi.kind = lambda srv: "minecraft" if srv.get("type") == "minecraft" else kind(srv)

    def test_minecraft_kick_passes_the_reason_and_strips_quotes(self):
        player_kick.kick(self.mgr, "mc", name='Steve"', reason="be nice\nplease")
        self.assertEqual(self.sent[-1][1], "kick Steve be nice please")

    def test_a_game_with_a_kick_command_but_no_bans(self):
        o = player_kick.options(self.mgr, self.mgr.get_server("sd"))
        self.assertEqual((o["kick"], o["ban"]), (True, False))
        player_kick.kick(self.mgr, "sd", name="Zed")
        self.assertEqual(self.sent[-1][1], 'kick "Zed"')
        with self.assertRaises(player_kick.KickError):
            player_kick.ban(self.mgr, "sd", name="Zed")
        self.assertEqual(player_access.overview(self.mgr, "sd")["online_actions"]["kick"], True)

    def test_unknown_game_offers_nothing(self):
        self.assertEqual(player_kick.options(self.mgr, self.mgr.get_server("x")),
                         {"kick": False, "ban": False, "by": "name"})
        with self.assertRaises(player_kick.KickError):
            player_kick.kick(self.mgr, "x", name="Zed")

    def test_api_and_web_roles(self):
        r = self.e.api.process("players.kick", {"server_id": "mc", "name": "Steve", "user": "web:Kit"}).to_dict()
        self.assertTrue(r["success"], r)
        from core.web_auth import ROLE_PERMS
        self.assertIn("players.kick", ROLE_PERMS["operator"])
        self.assertNotIn("players.ban_online", ROLE_PERMS["operator"])
        self.assertIn("players.ban_online", ROLE_PERMS["admin"])
        from core import server_access
        self.assertIn("players.kick", server_access.SCOPED)


if __name__ == "__main__":
    unittest.main()
