"""ARK cluster "Start all" moves on as soon as a map has loaded.

Seen on a real cluster (Dec 24): Start all sat on a map that was already up. Tofu only counted a map as
loaded once it answered over RCON, Tofu's own cluster launch lines never switched RCON on, and so every
map cost the full 15 minute wait. Now ARK's own log and the map's memory count too, and cluster maps get
RCON switched on."""

from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env


def stamp(at):
    return time.strftime("[%Y.%m.%d-%H.%M.%S:000][  0]", time.gmtime(at))


class Base(unittest.TestCase):
    def setUp(self):
        from core import ark_cluster, rcon_config
        ark_cluster.POWER.clear()
        rcon_config.forget()
        self.tmp = make_env([])
        self.inst = self.tmp / "ASA"
        (self.inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        self.logs = self.inst / "ShooterGame" / "Saved" / "Logs"
        self.logs.mkdir(parents=True)
        m = self.mgr = engine(self.tmp).manager
        made = m.setup_ark_cluster(str(self.inst), "Bao", ["The Island", "Ragnarok", "The Center"],
                                   settings={"adminPassword": "adm"})
        self.ids = [x["id"] for x in made]
        self.up, self.started, self.calls = set(), {}, []
        self.mem = {}
        m.is_running = lambda sid: sid in self.up
        m.poll_players = lambda sid: None                       # RCON never answers
        m.warn_players = lambda *a, **k: None
        real_reg = m._read_registry
        m._read_registry = lambda sid: dict(real_reg(sid) or {}, **(
            {"started_at": self.started[sid]} if sid in self.started else {}))
        m.get_all_statuses = lambda: [{"id": s, "isRunning": s in self.up, "memUsageMB": self.mem.get(s)}
                                      for s in self.ids]

        def start(sid, user="system"):
            self.calls.append(sid)
            self.up.add(sid)
            self.started[sid] = time.time()
            self.on_start(sid)
            return {"status": "started"}
        m.start_server = start
        self.on_start = lambda sid: None


class LoadedSignsTests(Base):
    def test_arks_own_log_counts_only_for_this_run(self):
        from core import ark_cluster as ac
        sid = self.ids[0]
        srv = self.mgr.get_server(sid)
        now = time.time()
        self.assertFalse(ac._ark_log_says_up(srv, now))                         # no log yet
        log = self.logs / "ShooterGame.log"
        log.write_text("Log file open\n%sServer has completed startup and is now advertising for join.\n"
                       % stamp(now - 3600), encoding="utf-8")
        self.assertFalse(ac._ark_log_says_up(srv, now - 60))                    # that line is from an earlier run
        log.write_text("%sLoading\n%sServer has completed startup and is now advertising for join.\n"
                       % (stamp(now - 50), stamp(now - 10)), encoding="utf-8")
        self.assertTrue(ac._ark_log_says_up(srv, now - 60))
        os.utime(log, (now - 7200, now - 7200))
        self.assertFalse(ac._ark_log_says_up(srv, now - 60))                    # a file nobody wrote since the start
        second = self.logs / "ShooterGame_2.log"                                # a second map of the same install
        second.write_text("%sServer has completed startup and is now advertising for join.\n" % stamp(now - 5),
                          encoding="utf-8")
        self.assertTrue(ac._ark_log_says_up(srv, now - 60))

    def test_each_sign_is_enough(self):
        from core import ark_cluster as ac
        sid = self.ids[0]
        self.up.add(sid)
        now = time.time()
        self.started[sid] = now - 30
        self.assertIsNone(ac._up_how(self.mgr, sid, []))
        self.mgr.poll_players = lambda s: 0
        self.assertEqual(ac._up_how(self.mgr, sid, []), "answered")
        self.mgr.poll_players = lambda s: None
        real = self.mgr._read_registry
        self.mgr._read_registry = lambda s: dict(real(s), ready_at=now - 5)
        self.assertEqual(ac._up_how(self.mgr, sid, []), "ready")
        self.mgr._read_registry = real
        (self.logs / "ShooterGame.log").write_text("%sServer is now advertising for join.\n" % stamp(now - 5))
        self.assertEqual(ac._up_how(self.mgr, sid, []), "log")

    def test_memory_standing_still_is_the_last_resort(self):
        from core import ark_cluster as ac
        sid = self.ids[0]
        self.up.add(sid)
        t0 = time.time()
        self.started[sid] = t0
        mem = []
        self.mem[sid] = 9000
        for dt in range(0, 400, 20):                    # flat from the start: too early to trust before 5 minutes
            how = ac._up_how(self.mgr, sid, mem, now=t0 + dt)
            self.assertEqual(how, "settled" if dt >= ac.SETTLE_AFTER else None, dt)
            if how:
                break
        mem = []
        for dt in range(0, 900, 20):                    # still climbing 15 minutes in: still loading
            self.mem[sid] = 2000 + dt * 12
            self.assertIsNone(ac._up_how(self.mgr, sid, mem, now=t0 + dt))
        self.assertLess(len(mem), 12)                   # only the last two minutes are kept
        for dt in range(900, 1100, 20):                 # then it stops climbing
            how = ac._up_how(self.mgr, sid, mem, now=t0 + dt)
        self.assertEqual(how, "settled")
        self.mem[sid] = None                            # no memory figure (psutil missing): never guessed
        self.assertIsNone(ac._up_how(self.mgr, sid, [], now=t0 + 5000))


class StartAllTests(Base):
    def test_moves_on_when_the_log_says_up_though_rcon_never_answers(self):
        from core import ark_cluster as ac

        def on_start(sid):
            n = len(self.calls)
            name = "ShooterGame.log" if n == 1 else "ShooterGame_%d.log" % n
            (self.logs / name).write_text("%sServer has completed startup and is now advertising for join.\n"
                                          % stamp(time.time()), encoding="utf-8")
        self.on_start = on_start
        t0 = time.time()
        res = ac.power(self.mgr, self.ids[0], "start", background=False, wait_ready=30, poll=0.01)
        self.assertLess(time.time() - t0, 5)
        self.assertEqual(self.calls, self.ids)
        self.assertEqual(res["slow"], [])
        job = ac.POWER["Bao"]
        self.assertEqual(set(job["how"].values()), {"log"})
        self.assertIsNone(job["phase"])

    def test_a_map_tofu_cannot_read_is_named_after_the_wait(self):
        from core import ark_cluster as ac
        res = ac.power(self.mgr, self.ids[0], "start", background=False, wait_ready=0.05, poll=0.01)
        self.assertEqual(self.calls, self.ids)                      # every map still gets started
        self.assertEqual(len(res["slow"]), 2)
        self.assertIn("couldn't tell when", res["note"])

    def test_progress_line_says_what_it_waits_for(self):
        from core import ark_cluster as ac
        pw = {"op": "start", "done": 1, "total": 3, "current": "Ragnarok", "phase": "starting"}
        self.assertEqual(ac.power_text(pw), "Starting maps: 1 of 3 done - now Ragnarok")
        pw.update(phase="loading", phase_since=time.time() - 130)
        self.assertEqual(ac.power_text(pw), "Starting maps: 1 of 3 done - now Ragnarok, waiting until it has "
                                            "loaded (2 min so far). The next map starts then.")
        ac.POWER["Bao"] = dict(pw, state="working")
        self.assertIn("waiting until it has loaded", ac.check(self.mgr, self.ids[0])["power"]["text"])


class RconOnTests(Base):
    def test_cluster_maps_are_made_with_rcon_on(self):
        from core import rcon_config
        for sid in self.ids:
            args = self.mgr.get_server(sid)["launchArgs"]
            self.assertIn("?RCONEnabled=True?ServerAdminPassword=adm ", args)
            self.assertTrue(rcon_config.info(self.mgr.get_server(sid)))

    def test_an_older_map_gets_it_at_its_next_start(self):
        from core import game_defaults as gd
        old = ("TheIsland_WP?listen?SessionName=Bao?ServerPassword=?ServerAdminPassword=adm -Port=7777 "
               "-RCONPort=32330 -clusterid=Bao")
        srv = {"id": "x", "appId": "2430930", "directory": str(self.inst), "launchArgs": old}
        args, notes = gd.required(srv)
        self.assertIn("?ServerPassword=?RCONEnabled=True?ServerAdminPassword=adm -Port=7777", args)
        self.assertTrue(any(n.startswith("RCON on") for n in notes))
        self.assertEqual(gd.required(dict(srv, launchArgs=args)), (args, []))        # once

    def test_left_alone_when_off_on_purpose_or_without_a_password(self):
        from core import game_defaults as gd, rcon_config
        from server_manager import build_ark_launch_args, merge_ark_args
        base = {"id": "x", "appId": "2430930", "directory": str(self.inst)}
        off = "TheIsland_WP?listen?RCONEnabled=False?ServerAdminPassword=adm -Port=7777 -RCONPort=32330"
        self.assertEqual(gd.required(dict(base, launchArgs=off)), (off, []))
        self.assertIsNone(rcon_config.info(dict(base, launchArgs=off)))               # off means off
        nopw = "TheIsland_WP?listen?SessionName=x -Port=7777 -RCONPort=32330"
        self.assertEqual(gd.required(dict(base, launchArgs=nopw)), (nopw, []))
        self.assertNotIn("RCONEnabled", build_ark_launch_args("TheIsland_WP", "The Island", "Bao", 0))
        new = build_ark_launch_args("TheIsland_WP", "The Island", "Bao", 0, admin_password="adm")
        kept = merge_ark_args(off, new)
        self.assertIn("?RCONEnabled=False?ServerAdminPassword=adm ", kept)            # a rebuild keeps the choice
        self.assertEqual(kept.count("RCONEnabled"), 1)
        gus = self.inst / rcon_config.GUS
        gus.write_text("[ServerSettings]\nRCONEnabled=False\n", encoding="utf-8")
        rcon_config.forget()
        plain = "TheIsland_WP?listen?ServerAdminPassword=adm -Port=7777 -RCONPort=32330"
        self.assertEqual(gd.required(dict(base, launchArgs=plain)), (plain, []))      # the settings file decides
        self.assertIsNone(rcon_config.info(dict(base, id="y", launchArgs=plain)))

    def test_health_says_when_tofu_cannot_talk_to_a_map(self):
        from core import ark_cluster as ac
        self.assertFalse([i for i in ac.check(self.mgr, self.ids[0])["issues"] if "can't talk" in i["title"]])
        servers = self.mgr.load_servers()
        for s in servers:
            if s["id"] == self.ids[1]:
                s["launchArgs"] = s["launchArgs"].replace("?RCONEnabled=True?ServerAdminPassword=adm",
                                                          "?ServerAdminPassword=")
        self.mgr.save_servers(servers)
        from core import rcon_config
        rcon_config.forget()
        found = [i for i in ac.check(self.mgr, self.ids[0])["issues"] if "can't talk" in i["title"]]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["servers"], [self.ids[1]])


if __name__ == "__main__":
    unittest.main()
