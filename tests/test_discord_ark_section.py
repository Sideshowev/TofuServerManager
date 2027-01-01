"""The Discord panel keeps the ARK cluster in a block of its own, apart from the other servers.

Asked for on Dec 24: "separate in the buttons the ark section to start and the rest of the servers ...
on the discord end to keep clutter down". Before, every map had a button between the other servers'.
"""

from __future__ import annotations

import asyncio
import importlib
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))


def st(sid, name, running=False, players=None, state=None):
    out = {"id": sid, "name": name, "isRunning": running, "state": state or ("running" if running else "stopped")}
    if players is not None:
        out.update(playerCount=players, maxPlayers=70)
    return out


class LogicTests(unittest.TestCase):
    def setUp(self):
        from core import discord_logic
        self.L = discord_logic
        self.maps = [st("i", "ARK - The Island", True, 3), st("c", "ARK - The Center"),
                     st("r", "ARK - Ragnarok", state="starting"), st("a", "ARK - Aberration", state="crashed")]

    def test_groups_keep_the_list_order_inside_each_group(self):
        cl = {"i": "Tofu", "c": "Tofu", "e": "Event"}
        g = self.L.panel_groups([st("v", "Valheim"), st("i", "I"), st("e", "E"), st("z", "Zomboid"), st("c", "C")],
                                lambda s: cl.get(s["id"]))
        self.assertEqual([s["id"] for s in g["others"]], ["v", "z"])
        self.assertEqual([(cid, [s["id"] for s in maps]) for cid, maps in g["clusters"]],
                         [("Tofu", ["i", "c"]), ("Event", ["e"])])

    def test_one_line_sums_the_cluster_up(self):
        self.assertEqual(self.L.ark_summary(self.maps), "**ARK cluster** · 1 of 4 maps up · 1 getting ready · 3 playing")
        self.assertEqual(self.L.ark_summary([st("c", "ARK - The Center")]), "**ARK cluster** · 0 of 1 map up")
        self.assertIn("**ARK cluster** · Event ·", self.L.ark_summary(self.maps, "Event", many=True))

    def test_maps_that_are_simply_off_get_no_line(self):
        self.assertEqual([m["id"] for m in self.L.ark_listed(self.maps)], ["i", "r", "a"])

    def test_menu_entries_say_how_each_map_is(self):
        opts = [self.L.map_option(m) for m in self.maps]
        self.assertEqual(opts[0][:2], ("The Island", "Running · 3/70 playing"))
        self.assertEqual(opts[1][:2], ("The Center", "Off - pick it to start it"))
        self.assertEqual(opts[2][:2], ("Ragnarok", "Starting..."))
        self.assertEqual(opts[3][:2], ("Aberration", "Crashed - pick it to start it again"))
        self.assertEqual(len({o[2] for o in opts}), 4)                         # four different dots
        self.assertEqual(self.L.map_name(st("x", "My own server")), "My own server")
        self.assertEqual(self.L.ark_menu_hint(self.maps, 0, 1), "Pick a map to start it or see who's on · 1 of 4 up")

    def test_more_than_25_maps_need_a_second_menu(self):
        many = [st("m%d" % n, "ARK - Map %d" % n) for n in range(30)]
        menus = self.L.ark_menus(many)
        self.assertEqual([len(m) for m in menus], [25, 5])
        self.assertIn("(2 of 2)", self.L.ark_menu_hint(menus[1], 1, 2))

    def test_the_two_buttons(self):
        b = self.L.ark_buttons(self.maps)
        self.assertEqual(b["start"], ("\u25B6 Start ARK (2 maps)", True))       # one is starting: wait for it
        self.assertEqual(b["stop"], ("\u23F9 Stop ARK (1 running)", False))
        off = [st("a", "A"), st("b", "B")]
        self.assertEqual(self.L.ark_buttons(off)["start"], ("\u25B6 Start ARK (2 maps)", False))
        self.assertEqual(self.L.ark_buttons(off)["stop"], ("\u23F9 Stop ARK", True))
        up = [st("a", "A", True)]
        self.assertEqual(self.L.ark_buttons(up)["start"], ("\u25B6 Start ARK", True))

    def test_the_running_limit_counts_for_the_whole_cluster(self):
        off = [st("a", "A"), st("b", "B"), st("c", "C")]
        everything = off + [st("v", "V", True)]
        self.assertEqual(self.L.ark_start_refusal(off, everything, 0), "")       # no limit set
        self.assertEqual(self.L.ark_start_refusal(off, everything, 4), "")
        self.assertIn("past the limit of 3", self.L.ark_start_refusal(off, everything, 3))

    def test_layout_names(self):
        self.assertEqual(self.L.ark_mode(None), "compact")
        self.assertEqual(self.L.ark_mode("Buttons"), "buttons")
        self.assertEqual(self.L.ark_mode("nonsense"), "compact")
        self.assertEqual(set(self.L.ARK_MODE_WORDS), set(self.L.ARK_MODES))


class FakeMessage:
    def __init__(self, mid, content=None, view=None, embed=None):
        self.id, self.content, self.view, self.embed, self.edits = mid, content, view, embed, 0

    async def edit(self, **kw):
        self.edits += 1
        for k, v in kw.items():
            setattr(self, k, v)


class FakeChannel:
    def __init__(self):
        self.id, self.sent, self.purges = 77, [], 0

    async def send(self, content=None, view=None, embed=None, **kw):
        msg = FakeMessage(1000 + len(self.sent), content, view, embed)
        self.sent.append(msg)
        return msg

    async def fetch_message(self, mid):
        return next(m for m in self.sent if m.id == mid)

    async def purge(self, **kw):
        self.purges += 1
        return []


class Mgr:
    clusters = {"i": "Tofu", "c": "Tofu", "r": "Tofu"}

    def __init__(self):
        self.sts = [st("v", "Valheim"), st("i", "ARK - The Island", True, 2), st("z", "Zomboid", True, 1),
                    st("c", "ARK - The Center"), st("r", "ARK - Ragnarok")]

    def get_all_statuses(self):
        return [dict(s) for s in self.sts]

    def get_server(self, sid):
        return {"id": sid, "clusterId": self.clusters.get(sid)}


class BotTests(unittest.TestCase):
    def setUp(self):
        import fake_discord
        fake_discord.install()
        import discord_bot
        self.bot = importlib.reload(discord_bot)
        self.mgr = Mgr()
        self.bot._app_instance = types.SimpleNamespace(manager=self.mgr)
        self.bot._apply_config({"admin_ids": [1], "notify_ready": False})
        self.bot.status_lines = lambda mgr, statuses, show=False: ["line " + s["id"] for s in statuses]
        self.tmp = Path(tempfile.mkdtemp())
        self.bot._panel_file = lambda: self.tmp / "discord_panel.json"
        self.logs = []

        async def log(client, text=None, embed=None):
            self.logs.append(text)
            return True
        self.bot._send_log = log
        self.powers = []
        from core import ark_cluster

        def power(mgr, sid, op, user="system", **kw):
            self.powers.append((mgr, sid, op, user))
            return {"note": "x", "maps": 2 if op == "start" else 1}
        self._real_power, ark_cluster.power = ark_cluster.power, power
        self.addCleanup(lambda: setattr(ark_cluster, "power", self._real_power))

    def inter(self, uid, message=None):
        user = types.SimpleNamespace(id=uid, roles=[], mention="<@%d>" % uid)
        return types.SimpleNamespace(user=user, client=types.SimpleNamespace(), channel=None, message=message,
                                     data={})

    def run_(self, coro):
        return asyncio.run(coro)

    def parts(self):
        return self.bot._panel_parts(self.mgr, self.mgr.get_all_statuses())

    def test_the_cluster_is_one_block_after_the_other_servers(self):
        parts = self.parts()
        self.assertEqual([(p["kind"], p["label"], [s["id"] for s in p["servers"]]) for p in parts],
                         [("grid", None, ["v", "z"]), ("ark", "**ARK cluster**", ["i", "c", "r"])])
        grid = self.bot._part_view(parts[0])
        self.assertEqual([b.custom_id for b in grid.children], ["tofu:toggle:v", "tofu:toggle:z"])
        ark = self.bot._part_view(parts[1])
        menu, start, stop = ark.children
        self.assertEqual(menu.custom_id, "tofu:arkpick:Tofu:0")
        self.assertEqual([(o.label, o.value) for o in menu.options],
                         [("The Island", "i"), ("The Center", "c"), ("Ragnarok", "r")])
        self.assertEqual(menu.placeholder, "Pick a map to start it or see who's on · 1 of 3 up")
        self.assertEqual((start.custom_id, start.label, start.disabled, start.row),
                         ("tofu:arkstart:Tofu", "\u25B6 Start ARK (2 maps)", False, 1))
        self.assertEqual((stop.custom_id, stop.label, stop.disabled, stop.row),
                         ("tofu:arkstop:Tofu", "\u23F9 Stop ARK (1 running)", False, 1))
        self.assertEqual(menu.row, 0)

    def test_the_status_list_gives_the_cluster_one_heading_and_only_the_maps_that_are_up(self):
        lines, has_ark = self.bot._status_lines(self.mgr, self.mgr.get_all_statuses())
        self.assertEqual(lines, ["line v", "line z", "", "**ARK cluster** · 1 of 3 maps up · 2 playing", "line i"])
        self.assertTrue(has_ark)
        self.assertIn("pick an ARK map from its menu", self.bot._status_embed(self.mgr, self.mgr.get_all_statuses()).footer)

    def test_a_button_for_every_map_in_their_own_block(self):
        self.bot._apply_config({"ark_section": "buttons"})
        parts = self.parts()
        self.assertEqual([(p["kind"], p["label"], [s["id"] for s in p["servers"]]) for p in parts],
                         [("grid", None, ["v", "z"]), ("grid", "**ARK cluster**", ["i", "c", "r"])])
        self.assertEqual([b.custom_id for b in self.bot._part_view(parts[1]).children],
                         ["tofu:toggle:i", "tofu:toggle:c", "tofu:toggle:r"])
        lines, _ = self.bot._status_lines(self.mgr, self.mgr.get_all_statuses())
        self.assertEqual(lines[-3:], ["line i", "line c", "line r"])               # every map keeps its line

    def test_mixed_is_how_it_was(self):
        self.bot._apply_config({"ark_section": "mixed"})
        parts = self.parts()
        self.assertEqual([(p["kind"], p["label"], [s["id"] for s in p["servers"]]) for p in parts],
                         [("grid", None, ["v", "i", "z", "c", "r"])])
        lines, has_ark = self.bot._status_lines(self.mgr, self.mgr.get_all_statuses())
        self.assertEqual(lines, ["line v", "line i", "line z", "line c", "line r"])
        self.assertFalse(has_ark)
        self.assertEqual(self.bot._status_embed(self.mgr, self.mgr.get_all_statuses()).footer,
                         "Press a button to start a server · /help for commands")

    def test_without_a_cluster_nothing_changes(self):
        self.mgr.clusters = {}
        parts = self.parts()
        self.assertEqual([(p["kind"], p["label"]) for p in parts], [("grid", None)])
        self.assertEqual(len(parts[0]["servers"]), 5)

    def test_two_clusters_get_a_block_each_with_its_name(self):
        self.mgr.clusters = {"i": "Tofu", "c": "Tofu", "r": "Event"}
        self.assertEqual([(p["kind"], p["label"]) for p in self.parts()],
                         [("grid", None), ("ark", "**ARK cluster** · Tofu"), ("ark", "**ARK cluster** · Event")])

    def test_the_panel_is_posted_block_by_block_and_then_reused(self):
        ch = FakeChannel()
        client = types.SimpleNamespace(user="bot")
        self.run_(self.bot._build_control_panel(client, ch, self.mgr))
        self.assertEqual(ch.purges, 1)
        self.assertEqual([m.content for m in ch.sent], [None, None, "**ARK cluster**"])     # status, servers, ARK
        self.assertEqual(list(self.bot._grid_messages.values()), [["v", "z"], ["i", "c", "r"]])
        self.assertEqual([p["kind"] for p in self.bot._msg_parts.values()], ["grid", "ark"])
        saved = json.loads((self.tmp / "discord_panel.json").read_text())
        self.assertEqual([g[2:] for g in saved["grids"]], [["grid", None, None], ["ark", "Tofu", "**ARK cluster**"]])
        # what the 20 second refresh compares: the panel's own order, so it doesn't post the panel again
        shown = [i for ids in self.bot._grid_messages.values() for i in ids]
        self.assertEqual(shown, [s["id"] for p in self.parts() for s in p["servers"]])
        # a restart: the same messages are edited, nothing is deleted or posted
        self.bot._grid_messages.clear()
        self.bot._msg_parts.clear()
        self.run_(self.bot._build_control_panel(client, ch, self.mgr))
        self.assertEqual((ch.purges, len(ch.sent)), (1, 3))
        self.assertEqual([p["kind"] for p in self.bot._msg_parts.values()], ["grid", "ark"])

    def test_moving_the_panel_clears_the_old_one_and_the_refresh_follows_it(self):
        old, new = FakeChannel(), FakeChannel()
        new.id = 88
        client = types.SimpleNamespace(user="bot")
        self.run_(self.bot._build_control_panel(client, old, self.mgr))
        self.assertIs(self.bot._panel_channel, old)
        self.run_(self.bot._build_control_panel(client, new, self.mgr))     # /tofu-setup channel:
        self.assertIs(self.bot._panel_channel, new)                         # what _keep_fresh uses now
        self.assertEqual(old.purges, 2)                                      # the old copy went
        self.assertEqual(json.loads((self.tmp / "discord_panel.json").read_text())["channel"], 88)

    def test_a_deleted_panel_channel_is_said_once_not_retried(self):
        ch = FakeChannel()
        import discord

        async def gone(*a, **k):
            raise discord.NotFound("Unknown Channel")
        ch.send = gone
        client = types.SimpleNamespace(user="bot")
        self.run_(self.bot._build_control_panel(client, ch, self.mgr))
        self.assertTrue(self.bot._panel_broken)
        self.run_(self.bot._build_control_panel(client, ch, self.mgr))
        self.assertEqual(len([l for l in self.logs if "can't post the control panel" in l]), 1)
        self.assertEqual(self.bot._grid_messages, {})

    def test_a_panel_from_an_older_version_is_put_up_again_once(self):
        ch = FakeChannel()
        client = types.SimpleNamespace(user="bot")
        for n in range(3):
            self.run_(ch.send())
        (self.tmp / "discord_panel.json").write_text(json.dumps(
            {"channel": 77, "header": 1000, "grids": [[1001, ["v", "i", "z", "c"]], [1002, ["r"]]]}))
        self.run_(self.bot._build_control_panel(client, ch, self.mgr))
        self.assertEqual(ch.purges, 1)
        self.assertEqual([m.content for m in ch.sent[3:]], [None, None, "**ARK cluster**"])

    def test_a_refresh_keeps_the_ark_block_an_ark_block(self):
        ch = FakeChannel()
        self.run_(self.bot._build_control_panel(types.SimpleNamespace(user="bot"), ch, self.mgr))
        ark_msg = ch.sent[2]
        self.mgr.sts[3].update(isRunning=True, state="running")                 # The Center came up
        self.run_(self.bot._refresh_message(ark_msg, self.mgr))
        menu, start, stop = ark_msg.view.children
        self.assertEqual(menu.placeholder, "Pick a map to start it or see who's on · 2 of 3 up")
        self.assertEqual(start.label, "\u25B6 Start ARK (1 map)")
        self.run_(self.bot._refresh_message(ch.sent[1], self.mgr))
        self.assertEqual([b.custom_id for b in ch.sent[1].view.children], ["tofu:toggle:v", "tofu:toggle:z"])

    def test_picking_a_map_does_what_its_button_did(self):
        seen = []

        async def on_button(interaction, sid):
            seen.append(("button", sid))

        async def refresh(message, mgr):
            seen.append(("refresh", message))
        self.bot._on_button, self.bot._refresh_message = on_button, refresh
        menu = self.bot._part_view(self.parts()[1]).children[0]
        menu.values = ["c"]
        self.run_(menu.callback(self.inter(5, message="the ark message")))
        self.assertEqual(seen, [("button", "c"), ("refresh", "the ark message")])
        seen.clear()
        menu.values = []
        self.run_(menu.callback(self.inter(5)))
        self.assertEqual(seen, [])

    def test_start_ark_starts_the_cluster_one_at_a_time(self):
        text = self.run_(self.bot._ark_start(self.inter(5), "Tofu"))
        self.assertEqual(len(self.powers), 1)
        mgr, sid, op, user = self.powers[0]
        self.assertIs(mgr, self.mgr)
        self.assertEqual((sid, op), ("i", "start"))
        self.assertTrue(user.startswith("discord:"))
        self.assertIn("Starting 2 ARK maps, one at a time", text)
        self.assertIn("started the ARK cluster (2 maps, one at a time)", self.logs[0])

    def test_start_ark_keeps_to_the_start_role_the_limit_and_the_cooldown(self):
        self.bot._apply_config({"admin_ids": [1], "start_role_ids": [42], "max_running": 3})
        self.assertIn("don't have a role", self.run_(self.bot._ark_start(self.inter(5), "Tofu")))
        self.bot._apply_config({"admin_ids": [1], "max_running": 3})
        self.assertIn("past the limit of 3", self.run_(self.bot._ark_start(self.inter(5), "Tofu")))
        self.assertEqual(self.powers, [])
        self.assertIn("Starting 2 ARK maps", self.run_(self.bot._ark_start(self.inter(1), "Tofu")))    # an admin may
        self.bot._apply_config({"admin_ids": [1]})
        self.run_(self.bot._ark_start(self.inter(5), "Tofu"))
        self.assertIn("more seconds", self.run_(self.bot._ark_start(self.inter(5), "Tofu")))
        for s in self.mgr.sts:
            s.update(isRunning=True, state="running")
        self.assertIn("already running", self.run_(self.bot._ark_start(self.inter(6), "Tofu")))
        self.assertIn("no longer exists", self.run_(self.bot._ark_start(self.inter(7), "Gone")))

    def test_stop_ark_is_for_admins(self):
        self.assertIn("Only admins", self.run_(self.bot._ark_stop(self.inter(5), "Tofu")))
        self.assertEqual(self.powers, [])
        text = self.run_(self.bot._ark_stop(self.inter(1), "Tofu"))
        self.assertEqual(self.powers[0][1:3], ("i", "stop"))
        self.assertIn("stopping 1 ARK map.", text)
        self.assertIn("stopped the ARK cluster (1 map)", self.logs[0])
        self.mgr.sts[1].update(isRunning=False, state="stopped")
        self.assertEqual(self.run_(self.bot._ark_stop(self.inter(1), "Tofu")), "No ARK map is running.")

    def test_a_failed_start_says_why(self):
        from core import ark_cluster

        def boom(*a, **k):
            raise ValueError("The cluster is already being started - wait for that to finish")
        ark_cluster.power = boom
        self.assertIn("Couldn't start the ARK maps: The cluster is already being started",
                      self.run_(self.bot._ark_start(self.inter(1), "Tofu")))

    def test_the_layout_is_a_setup_choice(self):
        from core import discord_extras as X

        class Settings:
            def __init__(self):
                self.v = {}

            def get_setting(self, k, d=None):
                return self.v.get(k, d)

            def set_setting(self, k, v):
                self.v[k] = v
        m = Settings()
        saved = X.save_setup(m, ark_section="buttons")
        self.assertEqual(saved["ark_section"], "buttons")
        cfg = X.merged_config({"channel_id": 5}, saved)
        self.assertEqual(cfg["ark_section"], "buttons")
        self.assertIn("ARK cluster on the panel: a button for every map, in an ARK block of their own",
                      X.setup_summary(cfg))
        self.assertIn("ARK cluster on the panel: one ARK block", X.setup_summary({}))
        self.assertIn("tofu-setup", self.bot._setup_commands(types.SimpleNamespace()).commands)


if __name__ == "__main__":
    unittest.main()
