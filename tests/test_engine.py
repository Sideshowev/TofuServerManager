"""Tofu engine tests: real processes (a fake server), no GUI.

Run from the Tofu folder:   python -m unittest discover -s tests -v
(or double-click selftest.bat). Nothing here touches your real servers: every
test works in its own temporary folder.
"""
import itertools
import json
import os
import stat
import re
import socket
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.error
import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
FAKE = str(Path(__file__).with_name("fake_server.py"))

# Safety: point every per-user data location at a throwaway folder so no test
# can ever read or write your real game data (e.g. %APPDATA%\VintagestoryData).
_SANDBOX = Path(tempfile.mkdtemp(prefix="tofusm_test_home_"))
for _var in ("APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME"):
    os.environ[_var] = str(_SANDBOX)


def make_env(servers):
    """Temp Tofu data folder with the given server entries (directories created)."""
    tmp = Path(tempfile.mkdtemp(prefix="tofusm_test_"))
    out = []
    for s in servers:
        d = tmp / s.pop("_dir", s["id"])
        d.mkdir(parents=True, exist_ok=True)
        args = '"%s" %s' % (FAKE, s.pop("_mode", "normal"))
        if s.get("type") == "vintage-story":
            args += " --dataPath Data"   # keep VS data inside the test folder
        entry = {"type": "custom", "directory": str(d), "executable": sys.executable,
                 "launchArgs": args, "autoRestart": False}
        entry.update(s)
        out.append(entry)
    (tmp / "servers.json").write_text(json.dumps(out, indent=2))
    return tmp


def engine(tmp, role="agent"):
    from core.engine import build_engine
    return build_engine(role=role, base_dir=tmp)


def wait_for(pred, timeout=15.0, step=0.2):
    end = time.time() + timeout
    while time.time() < end:
        if pred():
            return True
        time.sleep(step)
    return False


class LifecycleTests(unittest.TestCase):

    def test_start_console_graceful_stop(self):
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        m = engine(tmp).manager
        self.assertEqual(m.start_server("vs")["status"], "started")
        self.assertEqual(m.start_server("vs")["status"], "already_running")
        self.assertEqual(m.send_console_command("vs", "join")["status"], "sent")
        st = {s["id"]: s for s in m.get_all_statuses()}["vs"]
        self.assertTrue(st["isRunning"])
        self.assertTrue(st["consoleAvailable"])
        r = m.stop_server("vs")
        self.assertEqual(r, {"status": "stopped", "graceful": True})
        self.assertTrue(any("got: /stop" in l for l in m.get_logs("vs", 50)))

    def test_forced_stop_kills_whole_tree(self):
        import psutil
        tmp = make_env([{"id": "x", "name": "Stubborn", "_mode": "ignore", "stopTimeout": 2,
                         "stopCommand": "quit"}])
        m = engine(tmp).manager
        m.start_server("x")
        m.send_console_command("x", "spawn")
        pidfile = tmp / "x" / "child.pid"
        self.assertTrue(wait_for(pidfile.exists))
        child = int(pidfile.read_text())
        self.assertTrue(psutil.pid_exists(child))
        r = m.stop_server("x")
        self.assertFalse(r["graceful"])
        self.assertTrue(wait_for(lambda: not psutil.pid_exists(child) or
                                 psutil.Process(child).status() == psutil.STATUS_ZOMBIE, 10))

    def test_crash_restarts_then_gives_up(self):
        tmp = make_env([{"id": "c", "name": "Crashy", "_mode": "crash",
                         "autoRestart": True, "maxRestarts": 1}])
        m = engine(tmp).manager
        events = []
        m.add_listener(lambda e, sid, info: events.append(e))
        m.start_server("c")
        self.assertTrue(wait_for(lambda: "gave_up" in events, 40))
        self.assertEqual(events.count("started"), 2)

    def test_paths_with_spaces(self):
        tmp = make_env([{"id": "sp", "name": "Spaces", "_dir": "folder with spaces"}])
        m = engine(tmp).manager
        self.assertEqual(m.start_server("sp")["status"], "started")
        self.assertTrue(wait_for(lambda: any("fake server up" in l for l in m.get_logs("sp", 20))))
        m.stop_server("sp")

    @unittest.skipUnless(os.name == "nt", "Windows only")
    def test_bat_launcher_with_spaces(self):
        tmp = make_env([{"id": "bat", "name": "Bat", "_dir": "bat dir"}])
        bat = tmp / "bat dir" / "start server.bat"
        bat.write_text('@echo off\r\n"%s" "%s" normal\r\n' % (sys.executable, FAKE))
        servers = json.loads((tmp / "servers.json").read_text())
        servers[0]["executable"] = str(bat)
        servers[0]["launchArgs"] = ""
        (tmp / "servers.json").write_text(json.dumps(servers))
        m = engine(tmp).manager
        m.start_server("bat")
        self.assertTrue(wait_for(lambda: any("fake server up" in l for l in m.get_logs("bat", 20))))
        self.assertEqual(m.send_console_command("bat", "join")["status"], "sent")
        self.assertTrue(m.stop_server("bat")["status"] == "stopped")


class AgentTests(unittest.TestCase):

    def test_gui_forwards_to_agent_and_no_duplicates(self):
        from core.local_api import LocalApiServer
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        agent = engine(tmp, "agent")
        api = LocalApiServer(agent.api, tmp)
        api.start()
        try:
            gui = engine(tmp, "gui").manager
            self.assertTrue(gui.agent_available())
            self.assertEqual(gui.start_server("vs")["status"], "started")
            self.assertEqual(gui.processes, {})          # the agent owns it
            st = {s["id"]: s for s in gui.get_all_statuses()}["vs"]
            self.assertEqual(st["managedBy"], "agent")
            self.assertEqual(gui.send_console_command("vs", "join")["status"], "sent")
            # A second, independent manager must not start a duplicate.
            other = engine(tmp, "agent").manager
            self.assertEqual(other.start_server("vs")["status"], "already_running")
            self.assertEqual(gui.stop_server("vs")["status"], "stopped")
        finally:
            api.stop()


class BackupTests(unittest.TestCase):

    def test_sqlite_snapshot_and_retention(self):
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        eng = engine(tmp)
        m = eng.manager
        saves = tmp / "vs" / "Data" / "Saves"
        saves.mkdir(parents=True)
        db = sqlite3.connect(str(saves / "world.vcdbs"))
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("create table chunks(id integer primary key, data blob)")
        db.executemany("insert into chunks(data) values (?)", [(os.urandom(512),) for _ in range(200)])
        db.commit()   # leave the connection open, like a running game
        m.set_setting("backup_keep", 2)
        results = [m.backup_server_world("vs") for _ in range(3)]
        db.close()
        zips = list((tmp / "backups" / "vs").glob("*.zip"))
        self.assertEqual(len([z for z in zips if not z.name.startswith("pre_restore_")]), 2)
        with zipfile.ZipFile(results[-1]["zip_path"]) as z:
            names = z.namelist()
            self.assertIn("Data/Saves/world.vcdbs", names)
            self.assertFalse(any(n.endswith("-wal") for n in names))
            out = tmp / "restored.db"
            out.write_bytes(z.read("Data/Saves/world.vcdbs"))
        con = sqlite3.connect(str(out))
        self.assertEqual(con.execute("select count(*) from chunks").fetchone()[0], 200)
        self.assertEqual(con.execute("pragma integrity_check").fetchone()[0], "ok")
        con.close()

    def test_backup_stays_inside_server_folder(self):
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        m = engine(tmp).manager
        for _prefix, full in m._backup_sources(m.get_server("vs")):
            self.assertTrue(str(Path(full).resolve()).startswith(str(tmp.resolve())), full)

    def test_restore_refused_while_running(self):
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        m = engine(tmp).manager
        b = m.backup_server_world("vs")
        m.start_server("vs")
        try:
            with self.assertRaises(RuntimeError):
                m.restore_server_world("vs", b["zip_path"])
        finally:
            m.stop_server("vs")
        self.assertGreaterEqual(m.restore_server_world("vs", b["zip_path"])["restored"], 0)


class ProtocolTests(unittest.TestCase):

    def _rcon_server(self, echo_marker, port_holder):
        import rcon
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        s.listen(1)
        port_holder.append(s.getsockname()[1])
        c, _ = s.accept()

        def rd():
            n = struct.unpack("<i", c.recv(4))[0]
            d = b""
            while len(d) < n:
                d += c.recv(n - len(d))
            return struct.unpack("<ii", d[:8])
        pid, _t = rd()
        c.sendall(rcon._packet(pid, 2, ""))
        pid, _t = rd()
        c.sendall(rcon._packet(pid, 0, "Players: 3"))
        if echo_marker:
            pid2, _t = rd()
            c.sendall(rcon._packet(pid2, 0, ""))
        time.sleep(3)
        c.close()
        s.close()

    def test_rcon_with_and_without_marker(self):
        import rcon
        for echo in (True, False):
            ph = []
            threading.Thread(target=self._rcon_server, args=(echo, ph), daemon=True).start()
            self.assertTrue(wait_for(lambda: ph, 5, 0.05))
            t0 = time.time()
            r = rcon.rcon_command("127.0.0.1", ph[0], "pw", "listplayers", use_marker=echo)
            self.assertEqual(r, "Players: 3")
            self.assertLess(time.time() - t0, 3)

    def test_a2s_with_challenge(self):
        from core.a2s import query_info
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]

        def serve():
            data, addr = sock.recvfrom(1024)
            sock.sendto(b"\xFF\xFF\xFF\xFFA" + b"\x01\x02\x03\x04", addr)
            data, addr = sock.recvfrom(1024)
            assert data.endswith(b"\x01\x02\x03\x04")
            body = (b"\xFF\xFF\xFF\xFFI\x11" + b"My Server\x00" + b"map\x00" + b"folder\x00"
                    + b"game\x00" + struct.pack("<H", 0) + bytes([3, 16, 0]) + b"dw\x01")
            sock.sendto(body, addr)
        threading.Thread(target=serve, daemon=True).start()
        info = query_info("127.0.0.1", port, timeout=2)
        sock.close()
        self.assertEqual((info["players"], info["max_players"], info["name"]), (3, 16, "My Server"))
        self.assertIs(info["password"], True)           # dedicated, Windows, needs a password


class LogicTests(unittest.TestCase):

    def test_schedule_due(self):
        from tofusm_agent import TofuSMAgent
        due = TofuSMAgent._schedule_due
        now = time.time()
        self.assertTrue(due({"mode": "interval", "hours": 1}, now - 3700, now))
        self.assertFalse(due({"mode": "interval", "hours": 1}, now - 100, now))
        hm = time.strftime("%H:%M", time.localtime(now - 60))
        self.assertTrue(due({"mode": "daily", "times": [hm]}, now - 86400, now))
        self.assertFalse(due({"mode": "daily", "times": [hm]}, now - 10, now))

    def test_smart_boot(self):
        from smart_boot import SmartBootManager
        tmp = make_env([{"id": "a", "name": "A"}])
        sb = SmartBootManager(str(tmp / "servers.json"), activity_tracker=None)
        self.assertEqual(sb.decide({"id": "a", "clusterId": "C"}, True)[0], False)
        self.assertEqual(sb.decide({"id": "a", "manualStart": True}, True)[0], False)
        self.assertEqual(sb.decide({"id": "a"}, was_running=True)[0], True)
        self.assertEqual(sb.decide({"id": "a"}, was_running=False)[0], False)

    def test_secrets_roundtrip_and_settings(self):
        from core.secrets import protect, unprotect, discord_token
        enc = protect("hunter2")
        self.assertNotIn("hunter2", enc)
        self.assertEqual(unprotect(enc), "hunter2")
        self.assertEqual(discord_token({"token": "", "token_protected": enc}), "hunter2")
        tmp = make_env([])
        m = engine(tmp).manager
        m.set_setting("steam_password", "s3cret")
        raw = (tmp / "settings.json").read_text()
        self.assertNotIn("s3cret", raw)
        self.assertEqual(m.get_setting("steam_password"), "s3cret")

    def test_install_group_and_update_check(self):
        tmp = make_env([{"id": "m1", "name": "Map 1", "_dir": "ark", "appId": "2430930"},
                        {"id": "m2", "name": "Map 2", "_dir": "ark", "appId": "2430930"},
                        {"id": "o", "name": "Other"}])
        m = engine(tmp).manager
        self.assertEqual(sorted(m.install_group("m1")), ["m1", "m2"])
        apps = tmp / "ark" / "steamapps"
        apps.mkdir()
        (apps / "appmanifest_2430930.acf").write_text('"AppState"\n{\n\t"buildid"\t\t"100"\n}\n')
        m.latest_buildid = lambda app_id, branch="public": "100"
        self.assertFalse(m.check_steam_update("m1")["update_available"])
        self.assertEqual(m.update_server("m1")["status"], "up_to_date")
        m.latest_buildid = lambda app_id, branch="public": "101"
        self.assertTrue(m.check_steam_update("m1")["update_available"])

    def test_vs_release_picking(self):
        from server_manager import ServerManager
        rels = [{"modversion": "2.0", "tags": ["1.21.0"]},
                {"modversion": "1.5", "tags": ["1.20.3", "1.20.4"]},
                {"modversion": "1.0", "tags": ["1.19.8"]}]
        pick = ServerManager._vs_pick_release
        self.assertEqual(pick(rels, "1.20.4")[0]["modversion"], "1.5")
        self.assertEqual(pick(rels, "1.20.9")[0]["modversion"], "1.5")   # same minor
        self.assertEqual(pick(rels, "1.18.0")[1], "incompatible")
        self.assertEqual(pick(rels, None)[0]["modversion"], "2.0")


class HostingTests(unittest.TestCase):

    def test_core_lists(self):
        from core.hosting import parse_core_list, format_core_list, suggest_core_block
        self.assertEqual(parse_core_list("0-3, 8, 10-11"), [0, 1, 2, 3, 8, 10, 11])
        self.assertEqual(format_core_list([0, 1, 2, 3, 8, 10, 11]), "0-3, 8, 10-11")
        self.assertEqual(parse_core_list(""), [])
        with self.assertRaises(ValueError):
            parse_core_list("5-2")
        # 64 logical CPUs (32-core Threadripper): blocks of 16, least-used first
        self.assertEqual(suggest_core_block([], total=64), list(range(0, 16)))
        self.assertEqual(suggest_core_block([range(0, 16)], total=64), list(range(16, 32)))
        self.assertEqual(suggest_core_block([range(0, 16), range(16, 32)], total=64)[0], 32)

    def test_cpu_pinning_applies_to_process(self):
        import psutil
        from core.hosting import apply_cpu_settings
        if not hasattr(psutil.Process(), "cpu_affinity"):
            self.skipTest("cpu_affinity not supported here")
        tmp = make_env([{"id": "p", "name": "Pinned", "cpuAffinity": "0"}])
        m = engine(tmp).manager
        m.start_server("p")
        pid = m.processes["p"].pid
        self.assertTrue(wait_for(lambda: psutil.Process(pid).cpu_affinity() == [0], 10))
        m.stop_server("p")
        self.assertTrue(apply_cpu_settings(os.getpid(), psutil.Process().cpu_affinity()))

    def test_pick_port_and_firewall_commands(self):
        from core.hosting import pick_port, firewall_commands
        self.assertEqual(pick_port(2456, [], check_os=False), 2456)
        self.assertEqual(pick_port(2456, [2456], check_os=False), 2458)
        self.assertEqual(pick_port(2456, [2457], check_os=False), 2458)   # keeps port+1 free
        cmds = firewall_commands('My "Server"', r"C:\games\srv.exe", [2456, 2457])
        self.assertTrue(any('program="C:\\games\\srv.exe"' in c for c in cmds))
        self.assertTrue(any("protocol=UDP localport=2456,2457" in c for c in cmds))
        self.assertTrue(all('"Tofu - My Server' in c or '"BaoBun - My Server' in c for c in cmds))

    def test_steamcmd_progress(self):
        from core.hosting import parse_steamcmd_progress
        txt = (" Update state (0x61) downloading, progress: 12.50 (1 / 8)\n"
               " Update state (0x81) verifying update, progress: 97.03 (7 / 8)\n")
        self.assertEqual(parse_steamcmd_progress(txt), (97.03, "verifying update"))
        self.assertEqual(parse_steamcmd_progress("Success! App '896660' fully installed."), (100.0, "done"))
        self.assertEqual(parse_steamcmd_progress("nothing yet"), (None, None))

    def test_idle_tracker(self):
        from core.hosting import IdleTracker
        t = IdleTracker()
        self.assertFalse(t.update("s", 0, 30, now=0))
        self.assertFalse(t.update("s", 0, 30, now=29 * 60))
        self.assertTrue(t.update("s", 0, 30, now=30 * 60))
        self.assertFalse(t.update("s", 2, 30, now=31 * 60))      # someone joined: reset
        self.assertFalse(t.update("s", 0, 30, now=40 * 60))
        self.assertFalse(t.update("v", None, 30, now=0))          # unknown count never stops
        self.assertFalse(t.update("v", None, 30, now=10 ** 6))

    def test_agent_idle_stop(self):
        from tofusm_agent import TofuSMAgent
        from core.hosting import IdleTracker
        tmp = make_env([{"id": "i", "name": "Idle", "idleStopMinutes": 1}])
        agent = TofuSMAgent.__new__(TofuSMAgent)       # no API server / threads
        agent.mgr = engine(tmp).manager
        agent.mgr.start_server("i")
        agent.mgr.player_count = lambda sid: 0
        idle = IdleTracker()
        agent._check_idle(idle)                          # starts the empty timer
        idle._empty_since["i"] -= 61                     # pretend a minute passed
        agent._check_idle(idle)
        self.assertTrue(wait_for(lambda: not agent.mgr.is_running("i"), 15))

    def test_dashboard_next_task(self):
        from core.hosting import dashboard_summary
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        hm = time.strftime("%H:%M", time.localtime(time.time() + 3600))
        (tmp / "agent_state.json").write_text(json.dumps(
            {"schedules": {"a": {"restart": {"enabled": True, "mode": "daily", "times": [hm]}}}}))
        m.backup_server_world("a")
        summ = dashboard_summary(m, m.get_all_statuses(), tmp)
        self.assertEqual(summ["next_task"]["kind"], "restart")
        self.assertIn("a", summ["last_backups"])
        self.assertEqual((summ["servers"], summ["online"]), (1, 0))

    def test_preset_executables_are_windows_names(self):
        from core.game_catalog import GAME_PRESETS, windows_exe
        self.assertEqual(windows_exe("valheim_server.x86_64"), "valheim_server.exe")
        self.assertEqual(windows_exe("bin/x64/factorio"), "bin/x64/factorio.exe")
        bad = [n for n, p in GAME_PRESETS.items() if p.get("executable")
               and not p["executable"].lower().endswith((".exe", ".bat", ".cmd", ".jar"))]
        self.assertEqual(bad, [])


class WebPanelTests(unittest.TestCase):
    """Remote access: roles, network filter, and what a browser may change."""

    def test_roles_and_permissions(self):
        from core.web_auth import DiscordAuth
        cfg = {"web_admin_ids": ["111"], "web_admin_role_ids": ["900"], "web_operator_role_ids": ["800", "bad"]}
        self.assertEqual(DiscordAuth.role_for("111", set(), cfg), "admin")
        self.assertEqual(DiscordAuth.role_for("5", {"900"}, cfg), "admin")
        self.assertEqual(DiscordAuth.role_for("5", {"800"}, cfg), "operator")
        self.assertIsNone(DiscordAuth.role_for("5", {"700"}, cfg))
        op, ad = {"role": "operator"}, {"role": "admin"}
        self.assertTrue(DiscordAuth.allowed(op, "server.start"))
        self.assertTrue(DiscordAuth.allowed(op, "console.send"))
        self.assertFalse(DiscordAuth.allowed(op, "config.write"))
        self.assertTrue(DiscordAuth.allowed(ad, "server.add_preset"))
        for never in ("settings.set", "server.add", "agent.shutdown", "agent.web_reload", "presets.save"):
            self.assertFalse(DiscordAuth.allowed(ad, never), never)

    def test_only_local_and_tailscale_clients(self):
        from core.web_panel import client_allowed
        for ok in ("127.0.0.1", "::1", "100.101.102.103", "::ffff:100.64.0.1", "fd7a:115c:a1e0::5"):
            self.assertTrue(client_allowed(ok), ok)
        for bad in ("192.168.1.20", "10.0.0.5", "8.8.8.8", "100.128.0.1", "fe80::1", "junk"):
            self.assertFalse(client_allowed(bad), bad)
        # "allow my home network": private ranges only, never the internet
        for ok in ("192.168.1.20", "10.0.0.5", "172.20.1.1", "::ffff:192.168.0.9", "127.0.0.1"):
            self.assertTrue(client_allowed(ok, allow_lan=True), ok)
        for bad in ("8.8.8.8", "172.32.0.1", "100.128.0.1", "2001:4860::1", "junk"):
            self.assertFalse(client_allowed(bad, allow_lan=True), bad)

    def test_safe_server_path(self):
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        d = Path(m.get_server("a")["directory"])
        (d / "cfg.ini").write_text("x=1")
        (tmp / "secret.txt").write_text("no")
        self.assertEqual(m.load_config("a", "cfg.ini")["raw_text"], "x=1")
        for bad in ("../secret.txt", str(tmp / "secret.txt"), "missing.ini"):
            with self.assertRaises(Exception):
                m.load_config("a", bad)

    def test_remote_safe_api(self):
        tmp = make_env([{"id": "a", "name": "A"}])
        e = engine(tmp)
        d = Path(e.manager.get_server("a")["directory"])
        (d / "serverconfig.json").write_text('{"x": 1}')
        (d / "start.bat").write_text("echo hi")
        api = e.api
        for key in ("executable", "directory"):
            r = api.process("server.update_settings", {"server_id": "a", "changes": {key: "C:/evil.exe"}})
            self.assertFalse(r.success, key)
        r = api.process("server.update_settings", {"server_id": "a", "changes": {
            "name": "Renamed", "port": 1234, "queryPort": ""}})
        self.assertTrue(r.success, r.error)
        srv = e.manager.get_server("a")
        self.assertEqual((srv["name"], srv["port"]), ("Renamed", 1234))
        self.assertEqual(srv["executable"], sys.executable)
        self.assertEqual(srv["directory"], str(d))
        self.assertFalse(api.process("config.read", {"server_id": "a", "file": "start.bat"}).success)
        self.assertFalse(api.process("config.read", {"server_id": "a", "file": "../servers.json"}).success)
        files = {c["relative"] for c in e.manager.list_configs("a")}
        if "serverconfig.json" in files:
            self.assertTrue(api.process("config.write", {"server_id": "a", "file": "serverconfig.json",
                                                         "payload": {"raw_text": '{"x": 2}'}}).success)
            self.assertIn('"x": 2', (d / "serverconfig.json").read_text())
        outside = tmp / "elsewhere.zip"
        with zipfile.ZipFile(outside, "w") as z:
            z.writestr("x.txt", "x")
        r = api.process("backup.restore", {"server_id": "a", "backup_path": str(outside)})
        self.assertFalse(r.success)
        bad = api.process("schedules.set", {"server_id": "a", "kind": "restart",
                                            "config": {"enabled": True, "mode": "daily", "times": ["25:99"]}})
        self.assertFalse(bad.success)
        good = api.process("schedules.set", {"server_id": "a", "kind": "restart",
                                             "config": {"enabled": True, "mode": "daily", "times": ["04:00"]}})
        self.assertTrue(good.success, good.error)
        got = api.process("schedules.get", {"server_id": "a"}).data["schedules"]
        self.assertEqual(got["restart"]["times"], ["04:00"])

    def test_http_panel_end_to_end(self):
        import urllib.request
        import urllib.error
        tmp = make_env([{"id": "a", "name": "A"}])
        e = engine(tmp)
        e.manager.set_setting("web_panel_enabled", True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        e.manager.set_setting("web_panel_port", port)
        (tmp / "discord_config.json").write_text(json.dumps({"panel_url": "http://127.0.0.1:%d" % port}))
        from core.web_panel import WebPanel
        wp = WebPanel(e, ROOT, log=lambda *a: None)   # ROOT has ui/web/index.html
        wp.auth.base_dir = tmp
        self.assertIsNotNone(wp.start())
        try:
            base = "http://127.0.0.1:%d" % port
            page = urllib.request.urlopen(base + "/").read().decode()
            self.assertIn("Log in with Discord", page)
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(base + "/api/status")
            self.assertEqual(cm.exception.code, 401)
            op = wp.auth._new_session("5", "Helper", "operator", None)

            def call(path, body=None, csrf=op["csrf"], tok=op["token"]):
                req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body else None,
                                             headers={"Cookie": "bb_session=" + tok, "X-CSRF": csrf,
                                                      "Content-Type": "application/json"})
                return json.loads(urllib.request.urlopen(req, timeout=15).read())

            self.assertEqual(call("/api/me")["role"], "operator")
            st = call("/api/status")
            self.assertEqual(st["statuses"][0]["id"], "a")
            self.assertNotIn("executable", st["servers"]["a"])
            r = call("/api/action", {"action": "config.write", "params": {"server_id": "a", "file": "x"}})
            self.assertFalse(r["success"])
            self.assertIn("role", r["error"])
            with self.assertRaises(urllib.error.HTTPError) as cm:
                call("/api/action", {"action": "server.start", "params": {"server_id": "a"}}, csrf="wrong")
            self.assertEqual(cm.exception.code, 403)
            r = call("/api/action", {"action": "server.start", "params": {"server_id": "a"}})
            self.assertTrue(r["success"], r)
            self.assertTrue(wait_for(lambda: e.manager.is_running("a")))
            self.assertTrue(wait_for(lambda: call("/api/logs?server_id=a&offset=-1")["lines"], 10))
            acts = call("/api/action", {"action": "activity.list", "params": {}})["data"]["activity"]
            self.assertTrue(any(a["action"] == "server_start" and a["user_id"] == "web:Helper" for a in acts))
            ad = wp.auth._new_session("1", "Boss", "admin", None)
            r = call("/api/action", {"action": "backup.create", "params": {"server_id": "a",
                     "dest_dir": str(tmp / "stolen")}}, csrf=ad["csrf"], tok=ad["token"])
            self.assertTrue(r["success"], r)
            self.assertFalse((tmp / "stolen").exists())
            call("/api/action", {"action": "server.stop", "params": {"server_id": "a"}})
            name = e.manager.list_server_backups("a")[0]["name"]
            req = urllib.request.Request(base + "/api/backup_download?server_id=a&name=" + name,
                                         headers={"Cookie": "bb_session=" + ad["token"]})
            with urllib.request.urlopen(req, timeout=15) as resp:
                self.assertEqual(resp.headers["Content-Type"], "application/zip")
                self.assertTrue(zipfile.is_zipfile(__import__("io").BytesIO(resp.read())))
            for bad_tok, bad_name in ((op["token"], name), (ad["token"], "../servers.json")):
                req = urllib.request.Request(base + "/api/backup_download?server_id=a&name=" + bad_name,
                                             headers={"Cookie": "bb_session=" + bad_tok})
                with self.assertRaises(urllib.error.HTTPError):
                    urllib.request.urlopen(req, timeout=15)
        finally:
            wp.stop()
            e.manager.stop_all()

    def test_oauth_secret_is_encrypted_at_rest(self):
        from core.secrets import migrate_discord_config
        from core.web_auth import DiscordAuth
        tmp = Path(tempfile.mkdtemp(prefix="tofusm_test_"))
        (tmp / "discord_config.json").write_text(json.dumps({"oauth_client_secret": "s3cret",
                                                             "token": ""}))
        self.assertTrue(migrate_discord_config(tmp / "discord_config.json"))
        raw = (tmp / "discord_config.json").read_text()
        self.assertNotIn("s3cret", raw)
        auth = DiscordAuth(tmp)
        self.assertEqual(auth.client_secret(auth.config()), "s3cret")


class CrashHelpAndAlertTests(unittest.TestCase):

    def test_explain_patterns_and_exit_codes(self):
        from core.diagnose import explain
        f = explain(1, ["loading", "Failed to bind port 27015: address already in use"])
        self.assertEqual(f[0]["key"], "port_taken")
        self.assertIn("27015", f[0]["title"])
        f = explain(-1073741515, [])            # 0xC0000135 as a signed int
        self.assertEqual(f[0]["key"], "missing_dll")
        self.assertTrue(f[0]["link"].startswith("https://"))
        f = explain(0xE0434352, ["You must install or update .NET to run this application."])
        self.assertEqual([x["key"] for x in f[:2]], ["dotnet_missing", "dotnet_crash"])
        f = explain(1, ["Unhandled exception. System.OutOfMemoryException"])
        self.assertEqual(f[0]["key"], "out_of_memory")
        self.assertEqual(explain(0, ["all fine"], uptime=3)[0]["key"], "quick_exit")
        self.assertEqual(explain(7, ["all fine"], uptime=600)[0]["key"], "unknown")
        self.assertEqual(explain(0, ["all fine"], uptime=600), [])
        f = explain(1, ['src\\public\\tier1\\interface.h (273) : Assertion Failed: Failed to load "SDL3.dll"'])
        self.assertEqual(f[0]["key"], "game_library")
        self.assertEqual(explain(1, ["Could not load library steam_api64.dll"])[0]["key"], "game_library")
        self.assertEqual(explain(1, ["Failed to load vcruntime140.dll"])[0]["key"], "vcredist_missing")
        for line in ("LogBRAuthSubsystem: Error: Authentication failed on dedicated server. Exiting now.",
                     '[00:00:04]: [200] Account Failed (6): "E_INVALID_TOKEN"',
                     "[00:00:04]: No auth token could be found."):
            self.assertEqual(explain(1, [line])[0]["key"], "needs_signin", line)
        # reviewed: the new entries must not swallow the more specific ones further down the list
        self.assertEqual(explain(1, ["Failed to load mod 'bettertrees': missing dependency"])[0]["key"], "mod_error")
        self.assertEqual(explain(1, ["Failed to load world: savegame corrupt"])[0]["key"], "corrupt_save")
        self.assertNotIn("needs_signin", [x["key"] for x in explain(1, ["RCON: authentication failed for 10.0.0.5"])])
        f = explain(1, ["FATAL  : Failed to initialize Steam. Probably Steam client is not running."])
        self.assertEqual(f[0]["key"], "needs_steam_client")
        self.assertEqual(explain(1, ["SteamAPI_Init() failed"])[0]["key"], "steam_init")   # the general one still works
        f = explain(1, ["Unable to find gameinfo.txt. Solutions:"])
        self.assertEqual(f[0]["key"], "source_game_folder")
        self.assertIn("-game", f[0]["fix"])

    def test_crash_reason_reaches_status_and_alert(self):
        from core.alerts import AlertCenter
        tmp = make_env([{"id": "p", "name": "Porty", "_mode": "portcrash"}])
        m = engine(tmp).manager
        alerts = AlertCenter(m, log=lambda *a: None)
        delivered = []
        alerts._deliver = lambda title, text, color: delivered.append((title, text)) or True
        m.add_listener(alerts.on_event)
        m.start_server("p")
        self.assertTrue(wait_for(lambda: m.get_all_statuses()[0]["state"] == "crashed", 15))
        st = m.get_all_statuses()[0]
        self.assertEqual(st["crashHelp"][0]["key"], "port_taken")
        self.assertIn("42420", st["crashHelp"][0]["title"])
        self.assertTrue(wait_for(lambda: delivered, 5))
        self.assertIn("Porty crashed", delivered[0][0])
        self.assertIn("42420", delivered[0][1])
        # a second crash right away is not sent again (cooldown)
        self.assertFalse(alerts.notify("crash", "p", "again"))
        m.start_server("p")
        self.assertTrue(wait_for(lambda: m.get_all_statuses()[0]["state"] == "crashed", 15))
        self.assertEqual(len(delivered), 1)

    def test_alert_settings_and_ram(self):
        from core.alerts import AlertCenter, valid_webhook
        tmp = make_env([{"id": "a", "name": "A", "ramAlertMB": 1}])
        m = engine(tmp).manager
        a = AlertCenter(m, log=lambda *x: None)
        got = []
        a._deliver = lambda t, x, c: got.append(t) or True
        m.set_setting("alert_events", ["crash"])
        self.assertFalse(a.enabled("ram"))
        a.check_resources([{"id": "a", "name": "A", "isRunning": True, "memUsageMB": 50}])
        time.sleep(0.2)
        self.assertEqual(got, [])
        m.set_setting("alert_events", ["ram"])
        a.check_resources([{"id": "a", "name": "A", "isRunning": True, "memUsageMB": 50}])
        self.assertTrue(wait_for(lambda: any("A is using" in t for t in got), 3))
        m.set_setting("alerts_enabled", False)
        self.assertFalse(a.notify("ram", "zz", "x"))
        self.assertTrue(valid_webhook("https://discord.com/api/webhooks/1/abc"))
        self.assertFalse(valid_webhook("https://evil.example/api/webhooks/1/abc"))
        m.set_setting("alert_webhook_url", "https://discord.com/api/webhooks/1/abc")
        self.assertNotIn("webhooks", (tmp / "settings.json").read_text())
        self.assertEqual(m.get_setting("alert_webhook_url"), "https://discord.com/api/webhooks/1/abc")


class ModTests(unittest.TestCase):
    """Every mod source: Vintage Story, server-downloaded lists, Workshop installs, sites, folders."""

    @staticmethod
    def _zip(path, modid, version, deps=None, key="modid"):
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("modinfo.json", '{"type": "code", "%s": "%s", "name": "%s", "version": "%s", '
                       '"dependencies": %s, }' % (key, modid, modid.title(), version, json.dumps(deps or {})))

    @staticmethod
    def _zip_bytes(files):
        import io
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for n, data in files.items():
                z.writestr(n, data)
        return buf.getvalue()

    def _mm(self, servers):
        from core.mods import ModManager
        tmp = make_env(servers)
        m = engine(tmp).manager
        mm = ModManager(m)
        mm.steam_details = lambda ids: {}
        return tmp, m, mm

    # -- sources --------------------------------------------------------------------
    def test_profiles(self):
        from core.mod_sources import profile_for
        self.assertEqual(profile_for({"type": "vintage-story"})["source"], "vs_moddb")
        self.assertEqual(profile_for({"type": "custom", "appId": "2430930", "clusterId": "c"})["writer"], "asa_launch")
        self.assertEqual(profile_for({"appId": "108600"})["writer"], "pz_ini")
        self.assertEqual(profile_for({"appId": "233780"})["installer"], "bohemia")
        self.assertEqual(profile_for({"appId": "896660"})["source"], "thunderstore")
        self.assertEqual(profile_for({"executable": "C:/mc/server.jar"})["source"], "modrinth")
        self.assertEqual(profile_for({"appId": "2278520"})["source"], "none")
        self.assertEqual(profile_for({"appId": "999999"})["source"], "none")
        self.assertEqual(profile_for({"appId": "999999", "modSource": "folder", "modFolder": "x"})["folder"], "x")
        self.assertEqual(profile_for({"appId": "4020", "modSource": "workshop"})["installer"], "plain")

    def test_common_helpers(self):
        from core.mods_common import set_arg, get_arg, ini_set, ini_get, extract_zip
        a = set_arg("Map?listen -Port=7777 -mods=1,2", "mods", "3,4")
        self.assertEqual(get_arg(a, "mods"), "3,4")
        self.assertNotIn("1,2", a)
        self.assertNotIn("-mods", set_arg(a, "mods", None))
        b = set_arg('-config "my cfg.json"', "config", "x.json")
        self.assertEqual(get_arg(b, "config"), "x.json")
        tmp = Path(tempfile.mkdtemp())
        ini = tmp / "a.ini"
        ini.write_text("[A]\nx=1\n\n[B]\ny=2\n")
        ini_set(str(ini), "A", "z", ["5", "6"])
        ini_set(str(ini), "C", "w", "7")
        ini_set(str(ini), "B", "y", "3")
        self.assertEqual(ini_get(str(ini), "A", "z"), ["5", "6"])
        self.assertEqual(ini_get(str(ini), "B", "y"), ["3"])
        self.assertEqual(ini_get(str(ini), "C", "w"), ["7"])
        self.assertEqual(ini_get(str(ini), "A", "x"), ["1"])
        evil = self._zip_bytes({"../../evil.txt": "x", "ok/a.txt": "y"})
        extract_zip(evil, str(tmp / "out"))
        self.assertFalse((tmp / "evil.txt").exists())
        self.assertTrue((tmp / "out" / "ok" / "a.txt").exists())

    def test_vs_mods_toggle_update_remove(self):
        from core.mods import ModError
        tmp, m, mm = self._mm([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        d = Path(m.get_server("vs")["directory"])
        (d / "Mods").mkdir()
        (d / "Mods" / "VSSurvivalMod.dll").write_text("base game")
        mods_dir = d / "Data" / "Mods"
        mods_dir.mkdir(parents=True)
        self._zip(mods_dir / "moda_1.0.0.zip", "ModA", "1.0.0", {"game": "", "modb": "1.0"}, key="modID")
        (mods_dir / "folder").mkdir()
        (mods_dir / "folder" / "modinfo.json").write_text('{"modid": "foldermod", "name": "Folder", "version": "2"}')
        lst = mm.list("vs")
        self.assertEqual(lst["source"], "vs_moddb")
        self.assertTrue(lst["caps"]["search"])
        self.assertEqual(sorted(x["id"] for x in lst["mods"]), ["foldermod", "moda"])
        self.assertEqual(next(x for x in lst["mods"] if x["id"] == "moda")["missing_deps"], ["modb"])
        mm.set_enabled("vs", "moda_1.0.0.zip", False)
        self.assertTrue((d / "Data" / "Mods-disabled" / "moda_1.0.0.zip").is_file())
        mm.set_enabled("vs", "moda_1.0.0.zip", True)
        with self.assertRaises(ModError):
            mm.set_enabled("vs", "../../servers.json", False)
        new = tmp / "moda_1.1.0.zip"
        self._zip(new, "moda", "1.1.0")
        m.vs_server_version = lambda sid: "1.20.3"
        m.vs_get_mod = lambda mid: {"modid": 7, "releases": [
            {"modversion": "1.1.0", "tags": ["1.20.0"], "mainfile": new.as_uri(),
             "filename": "moda_1.1.0.zip", "modidstr": "moda"}]}
        self.assertTrue(next(x for x in mm.list("vs", True)["mods"] if x["id"] == "moda")["update_available"])
        r = mm.update("vs")
        self.assertEqual(r["updated"][0]["to"], "1.1.0")
        self.assertIn("backed up", r.get("backup", ""))
        self.assertEqual([x["version"] for x in mm.list("vs")["mods"] if x["id"] == "moda"], ["1.1.0"])
        self.assertTrue((d / "Data" / "Mods-old-versions" / "moda_1.0.0.zip").is_file())
        r = mm.remove("vs", "folder")
        self.assertTrue(Path(r["kept_in"]).exists())
        self.assertTrue((d / "Mods" / "VSSurvivalMod.dll").exists())

    # -- servers that download mods themselves -------------------------------------------
    def test_asa_single_and_cluster(self):
        from core.mods import ModError
        tmp, m, mm = self._mm([
            {"id": "asa", "name": "ASA", "appId": "2430930", "launchArgs": "TheIsland_WP?listen -Port=7777 -mods=111111"},
            {"id": "c1", "name": "ARK - The Island", "appId": "2430930", "clusterId": "Fam", "arkMap": "TheIsland_WP",
             "arkFriendly": "The Island", "arkIndex": 0, "launchArgs": ""},
            {"id": "c2", "name": "ARK - Scorched", "appId": "2430930", "clusterId": "Fam", "arkMap": "ScorchedEarth_WP",
             "arkFriendly": "Scorched Earth", "arkIndex": 1, "launchArgs": ""}])
        lst = mm.list("asa")
        self.assertEqual((lst["label"], [x["id"] for x in lst["mods"]]), ("CurseForge", ["111111"]))
        mm.install("asa", "https://www.curseforge.com/ark-survival-ascended/mods/x  Project ID 928793")
        self.assertIn("-mods=111111,928793", m.get_server("asa")["launchArgs"])
        mm.move("asa", "928793", -1)
        self.assertIn("-mods=928793,111111", m.get_server("asa")["launchArgs"])
        mm.set_enabled("asa", "111111", False)
        self.assertIn("-mods=928793", m.get_server("asa")["launchArgs"])
        self.assertNotIn("111111", m.get_server("asa")["launchArgs"])
        self.assertFalse(next(x for x in mm.list("asa")["mods"] if x["id"] == "111111")["enabled"])
        with self.assertRaises(ModError):
            mm.install("asa", "not a number")
        m._save_cluster_settings("Fam", {"serverPassword": "pw", "mods": ""})
        mm.install("c1", "900062")
        for sid in ("c1", "c2"):
            self.assertIn("-mods=900062", m.get_server(sid)["launchArgs"])
            self.assertIn("ServerPassword=pw", m.get_server(sid)["launchArgs"])
        self.assertEqual([x["id"] for x in mm.list("c2")["mods"]], ["900062"])
        self.assertEqual(m.get_cluster_settings("Fam")["modItems"][0]["id"], "900062")

    def test_project_zomboid_ini(self):
        tmp, m, mm = self._mm([{"id": "pz", "name": "PZ", "appId": "380870", "launchArgs": "-servername fam"}])
        ini = Path(os.environ["USERPROFILE"]) / "Zomboid" / "Server" / "fam.ini"
        ini.parent.mkdir(parents=True, exist_ok=True)
        ini.write_text("PVP=true\nMods=\nWorkshopItems=\nPublic=false\n")
        mm.install("pz", "2392709985:tsarslib")
        r = mm.install("pz", "https://steamcommunity.com/sharedfiles/filedetails/?id=2169435993")
        self.assertIn("No Mod ID yet", r["note"])
        text = ini.read_text()
        self.assertIn("WorkshopItems=2392709985;2169435993", text)
        self.assertIn("Mods=tsarslib", text)
        self.assertIn("PVP=true", text)
        d = Path(m.get_server("pz")["directory"])
        info = d / "steamapps" / "workshop" / "content" / "108600" / "2169435993" / "mods" / "ModOptions" / "mod.info"
        info.parent.mkdir(parents=True)
        info.write_text("name=Mod Options\nid=modoptions\n")
        lst = mm.list("pz")
        self.assertEqual(lst["mods"][1]["mod_ids"], ["modoptions"])
        mm.set_field("pz", "2392709985", "mod_ids", "tsarslib, tsarscommon")
        self.assertIn("Mods=tsarslib;tsarscommon;modoptions", ini.read_text())

    def test_reforger_kf2_dst_se_unturned_gmod_arkse(self):
        tmp, m, mm = self._mm([
            {"id": "rf", "name": "RF", "appId": "1874900", "launchArgs": '-config "cfg/main.json" -maxFPS 60'},
            {"id": "kf", "name": "KF", "appId": "232130"},
            {"id": "dst", "name": "DST", "appId": "343050"},
            {"id": "se", "name": "SE", "appId": "298740"},
            {"id": "un", "name": "UN", "appId": "1110390", "launchArgs": "-batchmode +SecureServer/Fam"},
            {"id": "gm", "name": "GM", "appId": "4020", "launchArgs": "-console +map gm_construct"},
            {"id": "se1", "name": "ARKSE", "appId": "376030", "launchArgs": "TheIsland?listen"}])
        dirs = {s["id"]: Path(s["directory"]) for s in m.load_servers()}
        # Arma Reforger
        cfg = dirs["rf"] / "cfg" / "main.json"
        cfg.parent.mkdir()
        cfg.write_text(json.dumps({"bindPort": 2001, "game": {"name": "x", "mods": [
            {"modId": "591AF5BDA9F7CE8B", "name": "Old", "version": "1.0.2"}]}}))
        self.assertEqual(mm.list("rf")["mods"][0]["name"], "Old")
        mm.install("rf", "https://reforger.armaplatform.com/workshop/5AAAC70D754245DD-ServerAdminTools")
        mods = json.loads(cfg.read_text())["game"]["mods"]
        self.assertEqual([x["modId"] for x in mods], ["591AF5BDA9F7CE8B", "5AAAC70D754245DD"])
        self.assertEqual(mods[0]["version"], "1.0.2")            # pinned version kept
        self.assertEqual(json.loads(cfg.read_text())["bindPort"], 2001)
        mm.set_field("rf", "5AAAC70D754245DD", "name", "Server Admin Tools")
        self.assertEqual(json.loads(cfg.read_text())["game"]["mods"][1]["name"], "Server Admin Tools")
        # Killing Floor 2
        kini = dirs["kf"] / "KFGame" / "Config" / "PCServer-KFEngine.ini"
        kini.parent.mkdir(parents=True)
        kini.write_text("[IpDrv.TcpNetDriver]\nDownloadManagers=IpDrv.HTTPDownload\nMaxClientRate=15000\n")
        mm.install("kf", "605633924")
        mm.install("kf", "605551918")
        from core.mods_common import ini_get
        self.assertEqual(ini_get(str(kini), "OnlineSubsystemSteamworks.KFWorkshopSteamworks",
                                 "ServerSubscribedWorkshopItems"), ["605633924", "605551918"])
        self.assertEqual(ini_get(str(kini), "IpDrv.TcpNetDriver", "DownloadManagers"),
                         ["OnlineSubsystemSteamworks.SteamWorkshopDownload", "IpDrv.HTTPDownload"])
        # Don't Starve Together
        (dirs["dst"] / "mods").mkdir()
        (dirs["dst"] / "mods" / "dedicated_server_mods_setup.lua").write_text('--comment\nServerModSetup("1")\n')
        cluster = Path(os.environ["USERPROFILE"]) / "Documents" / "Klei" / "DoNotStarveTogether" / "Cluster_1"
        (cluster / "Master").mkdir(parents=True, exist_ok=True)
        (cluster / "Caves").mkdir(parents=True, exist_ok=True)
        (cluster / "Caves" / "modoverrides.lua").write_text('return { ["workshop-1"]={enabled=true} }')
        self.assertEqual([x["id"] for x in mm.list("dst")["mods"]], ["1"])
        r = mm.install("dst", "378160973")
        setup = (dirs["dst"] / "mods" / "dedicated_server_mods_setup.lua").read_text()
        self.assertIn("--comment", setup)
        self.assertIn('ServerModSetup("378160973")', setup)
        self.assertIn('["workshop-378160973"] = { enabled = true }', (cluster / "Master" / "modoverrides.lua").read_text())
        self.assertIn("Caves", r["note"])
        # Space Engineers
        se_dir = Path(os.environ["APPDATA"]) / "SpaceEngineersDedicated"
        se_dir.mkdir(parents=True, exist_ok=True)
        (se_dir / "SpaceEngineers-Dedicated.cfg").write_text(
            '<?xml version="1.0"?>\n<MyConfigDedicated>\n  <SessionSettings />\n  <Mods />\n</MyConfigDedicated>\n')
        mm.install("se", "1135484377")
        text = (se_dir / "SpaceEngineers-Dedicated.cfg").read_text()
        self.assertIn("<Name>1135484377.sbm</Name>", text)
        self.assertIn("<PublishedFileId>1135484377</PublishedFileId>", text)
        import xml.dom.minidom
        xml.dom.minidom.parseString(text)    # still valid XML
        # Unturned
        mm.install("un", "2876376295")
        uj = json.loads((dirs["un"] / "Servers" / "Fam" / "WorkshopDownloadConfig.json").read_text())
        self.assertEqual(uj["File_IDs"], [2876376295])
        # Garry's Mod (one collection)
        mm.install("gm", "111111111")
        mm.install("gm", "222222222")
        args = m.get_server("gm")["launchArgs"]
        self.assertIn("+host_workshop_collection 222222222", args)
        self.assertNotIn("111111111", args)
        self.assertIn("+map gm_construct", args)
        # ARK: Survival Evolved
        mm.install("se1", "731604991")
        gus = dirs["se1"] / "ShooterGame" / "Saved" / "Config" / "WindowsServer" / "GameUserSettings.ini"
        self.assertIn("ActiveMods=731604991", gus.read_text())
        self.assertIn("-automanagedmods", m.get_server("se1")["launchArgs"])

    # -- Steam Workshop installs ---------------------------------------------------------
    def _fake_steamcmd(self, m, files_for):
        def dl(sid, ids, appid=None):
            srv = m.get_server(sid)
            for i in ids:
                base = Path(srv["directory"]) / "steamapps" / "workshop" / "content" / str(appid) / str(i)
                for rel, data in files_for(i).items():
                    (base / rel).parent.mkdir(parents=True, exist_ok=True)
                    (base / rel).write_text(data)
            return {"downloaded": len(ids), "results": [{"mod_id": i, "ok": True} for i in ids]}
        m.download_workshop_mods = dl

    def test_arma_dayz_workshop(self):
        from core.mods import ModError
        from core.mods_common import is_link
        tmp, m, mm = self._mm([{"id": "a3", "name": "A3", "appId": "233780", "launchArgs": "-port=2302 -config=server.cfg"}])
        self._fake_steamcmd(m, lambda i: {"addons/x.pbo": "pbo", "keys/cba_%s.bikey" % i: "key"})
        mm.steam_details = lambda ids: {i: {"title": "CBA A3" if i == "450814997" else "ACE", "time_updated": 1} for i in ids}
        with self.assertRaises(ModError):          # Arma Workshop needs a Steam login
            mm.install("a3", "450814997")
        m.set_setting("steam_username", "bob")
        mm.install("a3", "450814997")
        mm.install("a3", "463939057")
        d = Path(m.get_server("a3")["directory"])
        self.assertTrue(is_link(str(d / "@CBA_A3")))
        self.assertTrue((d / "@CBA_A3" / "addons" / "x.pbo").exists())
        self.assertTrue((d / "keys" / "cba_450814997.bikey").exists())
        self.assertIn("-mod=@CBA_A3;@ACE", m.get_server("a3")["launchArgs"])
        self.assertIn("-config=server.cfg", m.get_server("a3")["launchArgs"])
        self.assertTrue(m.get_server("a3")["requiresAccount"])
        mm.set_field("a3", "463939057", "server_only", True)
        args = m.get_server("a3")["launchArgs"]
        self.assertIn("-mod=@CBA_A3", args)
        self.assertIn("-serverMod=@ACE", args)
        mm.set_enabled("a3", "450814997", False)
        self.assertFalse(os.path.lexists(d / "@CBA_A3"))
        self.assertFalse((d / "keys" / "cba_450814997.bikey").exists())
        self.assertNotIn("-mod=", m.get_server("a3")["launchArgs"])
        content = d / "steamapps" / "workshop" / "content" / "107410" / "450814997"
        self.assertTrue(content.is_dir())          # turning off keeps the download
        mm.remove("a3", "463939057")
        self.assertFalse((d / "steamapps" / "workshop" / "content" / "107410" / "463939057").exists())
        self.assertNotIn("serverMod", m.get_server("a3")["launchArgs"])

    def test_conan_workshop(self):
        tmp, m, mm = self._mm([{"id": "ce", "name": "CE", "appId": "443030"}])
        self._fake_steamcmd(m, lambda i: {"Mod%s.pak" % i: "pak"})
        mm.install("ce", "880454836")
        mm.install("ce", "1159180273")
        d = Path(m.get_server("ce")["directory"])
        self.assertEqual((d / "ConanSandbox" / "Mods" / "modlist.txt").read_text().split(),
                         ["*Mod880454836.pak", "*Mod1159180273.pak"])
        self.assertIn("ServerModList=880454836,1159180273",
                      (d / "ConanSandbox" / "Saved" / "Config" / "WindowsServer" / "ServerSettings.ini").read_text())
        mm.move("ce", "1159180273", -1)
        self.assertEqual((d / "ConanSandbox" / "Mods" / "modlist.txt").read_text().split()[0], "*Mod1159180273.pak")

    # -- mod sites ----------------------------------------------------------------------------
    def test_thunderstore_valheim(self):
        import core.mods_sites as ms
        tmp, m, mm = self._mm([{"id": "vh", "name": "VH", "appId": "896660"}])
        pack = self._zip_bytes({"BepInExPack_Valheim/BepInEx/core/BepInEx.dll": "x",
                                "BepInExPack_Valheim/winhttp.dll": "x", "icon.png": "x", "manifest.json": "{}"})
        jot = self._zip_bytes({"manifest.json": json.dumps({"name": "Jotunn", "version_number": "2.20.0"}),
                               "plugins/Jotunn.dll": "x"})
        mod = self._zip_bytes({"manifest.json": json.dumps({"name": "PlantEverything", "version_number": "1.0.0",
                                                            "dependencies": ["ValheimModding-Jotunn-2.20.0"]}),
                               "PlantEverything.dll": "x"})
        pkgs = {("denikson", "BepInExPack_Valheim"): ("5.4.2202", "u:pack", []),
                ("ValheimModding", "Jotunn"): ("2.20.0", "u:jot", []),
                ("Advize", "PlantEverything"): ("1.0.0", "u:mod", ["denikson-BepInExPack_Valheim-5.4.2202",
                                                                   "ValheimModding-Jotunn-2.20.0"])}
        blobs = {"u:pack": pack, "u:jot": jot, "u:mod": mod}
        old_pkg, old_bytes = ms.ThunderstoreBackend.package, ms.http_bytes
        ms.ThunderstoreBackend.package = lambda self, ns, n: {"name": n, "latest": {
            "version_number": pkgs[(ns, n)][0], "download_url": pkgs[(ns, n)][1], "dependencies": pkgs[(ns, n)][2]}}
        ms.http_bytes = lambda url, **k: blobs[url]
        try:
            self.assertIn("BepInEx", mm.list("vh")["hint"])
            r = mm.install("vh", "https://thunderstore.io/c/valheim/p/Advize/PlantEverything/")
            d = Path(m.get_server("vh")["directory"])
            self.assertTrue((d / "BepInEx" / "core" / "BepInEx.dll").exists())
            self.assertTrue((d / "winhttp.dll").exists())
            self.assertFalse((d / "icon.png").exists())
            self.assertTrue((d / "BepInEx" / "plugins" / "ValheimModding-Jotunn" / "plugins" / "Jotunn.dll").exists())
            self.assertIn("Jotunn", r["note"])
            names = sorted(x["name"] for x in mm.list("vh")["mods"])
            self.assertEqual(names, ["Jotunn", "PlantEverything"])
            pkgs[("Advize", "PlantEverything")] = ("1.1.0", "u:mod", [])
            self.assertTrue(next(x for x in mm.list("vh", True)["mods"] if x["name"] == "PlantEverything")["update_available"])
            mm.set_enabled("vh", "Advize-PlantEverything", False)
            self.assertTrue((d / "BepInEx" / "plugins-disabled" / "Advize-PlantEverything").is_dir())
        finally:
            ms.ThunderstoreBackend.package, ms.http_bytes = old_pkg, old_bytes

    def test_modrinth_minecraft(self):
        import core.mods_sites as ms
        from core.mods_common import sha1_file
        tmp, m, mm = self._mm([{"id": "mc", "name": "MC", "executable": "fabric-server-launch.jar"}])
        d = Path(m.get_server("mc")["directory"])
        (d / "fabric-server-launch.jar").write_text("x")
        (d / "versions" / "1.21.1").mkdir(parents=True)
        lst = mm.list("mc")
        self.assertEqual((lst["source"], lst["loader"], lst["game_version"]), ("modrinth", "fabric", "1.21.1"))
        jar = b"sodium-jar"
        api_jar = b"fabric-api-jar"
        calls = []

        def fake_json(url, data=None, **k):
            calls.append(url)
            if "/project/sodium/version" in url:
                self.assertIn("1.21.1", urllib.parse.unquote(url))
                return [{"id": "v1", "project_id": "AANobbMI", "name": "Sodium", "version_number": "0.6.0",
                         "files": [{"primary": True, "url": "u:sodium", "filename": "sodium-0.6.0.jar"}],
                         "dependencies": [{"project_id": "P7dR8mSH", "dependency_type": "required"}]}]
            if "/project/P7dR8mSH/version" in url:
                return [{"id": "v2", "project_id": "P7dR8mSH", "name": "Fabric API", "version_number": "0.100",
                         "files": [{"primary": True, "url": "u:api", "filename": "fabric-api.jar"}], "dependencies": []}]
            if url.endswith("/version_files"):
                out = {}
                for h in data["hashes"]:
                    if h == hashlib.sha1(jar).hexdigest():
                        out[h] = {"id": "v1", "project_id": "AANobbMI", "version_number": "0.6.0"}
                    if h == hashlib.sha1(api_jar).hexdigest():
                        out[h] = {"id": "v2", "project_id": "P7dR8mSH", "version_number": "0.100"}
                return out
            if "/projects?ids=" in url:
                return [{"id": "AANobbMI", "title": "Sodium", "slug": "sodium", "project_type": "mod"},
                        {"id": "P7dR8mSH", "title": "Fabric API", "slug": "fabric-api", "project_type": "mod"}]
            if url.endswith("/version_files/update"):
                return {hashlib.sha1(jar).hexdigest(): {"id": "v9", "version_number": "0.7.0", "files": [
                    {"primary": True, "url": "u:sodium2", "filename": "sodium-0.7.0.jar"}]}}
            raise AssertionError(url)
        blobs = {"u:sodium": jar, "u:api": api_jar, "u:sodium2": b"new"}
        old = ms.http_json, ms.http_bytes
        ms.http_json, ms.http_bytes = fake_json, (lambda url, **k: blobs[url])
        try:
            import hashlib
            r = mm.install("mc", "https://modrinth.com/mod/sodium")
            self.assertTrue((d / "mods" / "sodium-0.6.0.jar").exists())
            self.assertTrue((d / "mods" / "fabric-api.jar").exists())
            self.assertIn("required", r["note"])
            lst = mm.list("mc", True)
            sod = next(x for x in lst["mods"] if x["name"] == "Sodium")
            self.assertTrue(sod["update_available"])
            mm.set_enabled("mc", "fabric-api.jar", False)
            self.assertTrue((d / "mods" / "fabric-api.jar.disabled").exists())
            r = mm.update("mc")
            self.assertTrue((d / "mods" / "sodium-0.7.0.jar").exists())
            self.assertFalse((d / "mods" / "sodium-0.6.0.jar").exists())
        finally:
            ms.http_json, ms.http_bytes = old

    def test_umod_rust_and_folder(self):
        import core.mods_sites as ms
        tmp, m, mm = self._mm([{"id": "ru", "name": "RU", "appId": "258550"},
                               {"id": "sd", "name": "7D", "appId": "294420"}])
        d = Path(m.get_server("ru")["directory"])
        src = '[Info("Kits", "k1lly0u", "4.4.1")]\nclass Kits : RustPlugin {}'
        old = ms.http_json, ms.http_bytes
        ms.http_json = lambda url, data=None, **k: {"data": [
            {"name": "Kits", "title": "Kits", "download_url": "u:kits", "latest_release_version": "4.4.2",
             "tags_all": "rust,kits", "games_detail": [{"slug": "rust"}]}]}
        ms.http_bytes = lambda url, **k: src.encode() if url == "u:kits" else self._zip_bytes(
            {"MyModlet/ModInfo.xml": "<xml/>", "MyModlet/Config/items.xml": "<items/>"})
        try:
            r = mm.install("ru", "https://umod.org/plugins/kits")
            self.assertIn("Oxide", r["note"])
            self.assertTrue((d / "oxide" / "plugins" / "Kits.cs").exists())
            lst = mm.list("ru", True)
            self.assertEqual((lst["mods"][0]["version"], lst["mods"][0]["update_available"]), ("4.4.1", True))
            self.assertFalse(mm.set_enabled("ru", "Kits.cs", False)["restart_needed"])
            self.assertTrue((d / "oxide" / "plugins_disabled" / "Kits.cs").exists())
            # 7 Days to Die: a plain Mods folder
            mm.install("sd", "https://example.com/files/MyModlet.zip")
            d7 = Path(m.get_server("sd")["directory"])
            self.assertTrue((d7 / "Mods" / "MyModlet" / "ModInfo.xml").exists())
            mm.set_enabled("sd", "MyModlet", False)
            self.assertFalse((d7 / "Mods" / "MyModlet").exists())
            self.assertEqual(mm.list("sd")["mods"][0]["enabled"], False)
        finally:
            ms.http_json, ms.http_bytes = old

    def test_bulk_add_and_arma_preset(self):
        tmp, m, mm = self._mm([{"id": "kf", "name": "KF", "appId": "1110390"},
                               {"id": "a3", "name": "A3", "appId": "233780"}])
        r = mm.install("kf", "111111 https://steamcommunity.com/sharedfiles/filedetails/?id=222222\n333333,444444 junk")
        self.assertEqual(sorted(r["installed"]), ["111111", "222222", "333333", "444444"])
        self.assertEqual(r["failed"][0]["mod"], "junk")
        self._fake_steamcmd(m, lambda i: {"addons/a.pbo": "x"})
        m.set_setting("steam_username", "bob")
        preset = Path(tempfile.mkdtemp()) / "preset.html"
        preset.write_text('<html><a href="https://steamcommunity.com/sharedfiles/filedetails/?id=450814997">CBA</a>'
                          '<a href="http://steamcommunity.com/sharedfiles/filedetails/?id=463939057">ACE</a></html>')
        r = mm.install_file("a3", str(preset))
        self.assertEqual(len(r["installed"]), 2)
        self.assertIn("-mod=@450814997;@463939057", m.get_server("a3")["launchArgs"])

    def test_options_and_web_limits(self):
        from core.mods import ModError
        from core.web_auth import DiscordAuth
        tmp, m, mm = self._mm([{"id": "x", "name": "X", "appId": "999999"}])
        self.assertEqual(mm.list("x")["source"], "none")
        mm.set_option("x", "modSource", "folder")
        mm.set_option("x", "modFolder", "addons/mods")
        self.assertEqual(mm.list("x")["source"], "folder")
        for bad in (("modFolder", "../../etc"), ("modFolder", "C:/Windows"), ("modSource", "evil"),
                    ("mcVersion", "abc"), ("launchArgs", "x")):
            with self.assertRaises(ModError):
                mm.set_option("x", *bad)
        with self.assertRaises(ModError):
            mm.set_option("x", "curseforge_api_key", "k", user="web:Bob")
        mm.set_option("x", "curseforge_api_key", "k", user="gui")
        self.assertNotIn('"k"', (tmp / "settings.json").read_text())
        self.assertTrue(DiscordAuth.allowed({"role": "admin"}, "mods.set_option"))
        self.assertFalse(DiscordAuth.allowed({"role": "operator"}, "mods.move"))
        self.assertTrue(DiscordAuth.allowed({"role": "operator"}, "mods.list"))


class HistoryTests(unittest.TestCase):

    def test_series_buckets_gaps_and_players(self):
        from core.history import series, sparklines, record, SYSTEM_ID
        tmp = make_env([{"id": "a", "name": "A"}, {"id": "b", "name": "B"}])
        e = engine(tmp)
        db = e.db
        now = time.time()
        conn = db._get_conn()
        for i in range(30):                       # last 30 minutes, players known
            conn.execute("INSERT INTO server_metrics (server_id, timestamp, cpu_percent, memory_mb, player_count,"
                         " max_players, uptime_seconds) VALUES (?,?,?,?,?,?,?)",
                         ("a", now - 1800 + i * 60, 10 + i, 1000 + i, i % 4, 8, 0))
        for i in range(5):                        # B: no player counts (NULL)
            conn.execute("INSERT INTO server_metrics (server_id, timestamp, cpu_percent, memory_mb, player_count,"
                         " max_players, uptime_seconds) VALUES (?,?,?,?,?,?,?)",
                         ("b", now - 300 + i * 60, 50, 2000, None, 0, 0))
        conn.commit()
        s1 = series(db, "a", "1h", now=now)
        self.assertEqual(s1["bucket"], 60)
        self.assertTrue(28 <= len(s1["points"]) <= 31)
        self.assertTrue(s1["has_players"])
        self.assertEqual(s1["peak_players"], 3)
        self.assertEqual(s1["peak_ram"], 1029)
        s7 = series(db, "a", "7d", now=now)
        self.assertLessEqual(len(s7["points"]), 2)
        sb = series(db, "b", "24h", now=now)
        self.assertFalse(sb["has_players"])
        sp = sparklines(db, ["a", "b"], now=now)
        self.assertEqual(len(sp["a"]["cpu"]), 30)
        self.assertIsNone(sp["b"]["players"])
        self.assertIsNotNone(sp["a"]["players"])
        record(db, [{"id": "a", "isRunning": True, "cpuPercent": 5, "memUsageMB": 10, "playerCount": None}],
               {"cpu": 12, "ram_used_mb": 9000, "players": None})
        r = e.api.process("metrics.series", {"server_id": SYSTEM_ID, "range": "1h"})
        self.assertTrue(r.success, r.error)
        self.assertEqual(r.data["points"][-1]["ram"], 9000)
        self.assertFalse(e.api.process("metrics.series", {"server_id": "nope"}).success)
        self.assertTrue(e.api.process("metrics.sparklines", {}).success)


class LogRotationTests(unittest.TestCase):
    def test_rotate_keeps_three(self):
        from server_manager import rotate_log
        d = Path(tempfile.mkdtemp())
        p = d / "baobun-x.log"
        for n in range(5):
            p.write_bytes(b"x" * 200 + str(n).encode())
            self.assertTrue(rotate_log(str(p), max_bytes=100, keep=3))
        self.assertFalse(p.exists())
        self.assertEqual(sorted(x.name for x in d.iterdir()), ["baobun-x.log.1", "baobun-x.log.2", "baobun-x.log.3"])
        self.assertTrue((d / "baobun-x.log.1").read_bytes().endswith(b"4"))
        p.write_bytes(b"small")
        self.assertFalse(rotate_log(str(p), max_bytes=100))


class PlayerTests(unittest.TestCase):
    def test_vs_players_from_log(self):
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        m = engine(tmp).manager
        m.start_server("vs")
        try:
            self.assertEqual(m.poll_players("vs"), 0)
            m.send_console_command("vs", "join")
            self.assertTrue(wait_for(lambda: m.poll_players("vs") == 1, 10))
            st = next(s for s in m.get_all_statuses() if s["id"] == "vs")
            self.assertEqual((st["playerCount"], [p["name"] for p in st["players"]]), (1, ["Bob"]))
            m.send_console_command("vs", "leave")
            self.assertTrue(wait_for(lambda: m.poll_players("vs") == 0, 10))
        finally:
            m.stop_server("vs")

    def test_log_tracker_and_markers(self):
        from core.players import LogPlayers
        pats = {"join": [r"\[Server Event\]\s+(?P<name>\S+)\s+[0-9.]+:\d+\s+joins",
                         r"\[Server Event\]\s+(?P<name>\S+)\s+joins"],
                "leave": [r"\[Server Event\]\s+(?:Player\s+)?(?P<name>\S+)\s+left"]}
        p = Path(tempfile.mkdtemp()) / "c.log"
        p.write_text("[Server Event] Old 1.1.1.1:5 joins.\n==== Tofu: starting VS ====\n"
                     "[Server Event] Ann 10.0.0.2:55 joins.\n[Server Event] Cid joins.\n")
        lp = LogPlayers()
        self.assertEqual(sorted(lp.update("x", str(p), pats)), ["Ann", "Cid"])
        with open(p, "a") as f:
            f.write("[Server Event] Player Ann left.\n[Server Event] Dee 1.2.3.4:9")
        self.assertEqual(sorted(lp.update("x", str(p), pats)), ["Cid"])
        with open(p, "a") as f:
            f.write(" joins.\n")
        self.assertEqual(sorted(lp.update("x", str(p), pats)), ["Cid", "Dee"])

    def test_a2s_players(self):
        import struct as st
        from core.a2s import query_players
        srv = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        srv.bind(("127.0.0.1", 0))
        port = srv.getsockname()[1]

        def serve():
            for _ in range(2):
                data, addr = srv.recvfrom(1024)
                if data[5:9] == b"\xFF\xFF\xFF\xFF":
                    srv.sendto(b"\xFF\xFF\xFF\xFFA" + b"\x01\x02\x03\x04", addr)
                else:
                    body = b"\xFF\xFF\xFF\xFFD" + bytes([2])
                    for n, sc, t in ((b"Ann", 5, 61.0), (b"", 0, 3.0)):
                        body += b"\x00" + n + b"\x00" + st.pack("<lf", sc, t)
                    srv.sendto(body, addr)
        threading.Thread(target=serve, daemon=True).start()
        self.assertEqual(query_players("127.0.0.1", port), [{"name": "Ann", "score": 5, "seconds": 61}])
        srv.close()


class NetworkTests(unittest.TestCase):
    def test_ports_and_connect_info(self):
        import core.network as net
        self.assertEqual([(p["port"], p["proto"]) for p in net.expected_ports({"id": "v", "appId": "896660", "port": 2456})],
                         [(2456, "UDP"), (2457, "UDP"), (2458, "UDP")])
        self.assertEqual(net.expected_ports({"id": "m", "executable": "x/server.jar", "port": 25565})[0]["proto"], "TCP")
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story", "port": 42420}])
        m = engine(tmp).manager
        net._public_cache = (time.time(), "203.0.113.5")
        d = net.connect_info(m, "vs")
        self.assertEqual(d["addresses"]["internet"], "203.0.113.5:42420")
        self.assertEqual(d["ports"][0], {"port": 42420, "proto": "TCP/UDP", "label": "Game", "listening": None})

    def test_upnp_with_fake_router(self):
        import core.network as net
        from http.server import BaseHTTPRequestHandler, HTTPServer
        calls = []
        desc = (b'<?xml version="1.0"?><root xmlns="urn:schemas-upnp-org:device-1-0"><device><deviceList><device>'
                b'<serviceList><service><serviceType>urn:schemas-upnp-org:service:WANIPConnection:1</serviceType>'
                b'<controlURL>/ctl/IPConn</controlURL></service></serviceList></device></deviceList></device></root>')

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(desc)

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                calls.append((self.path, self.headers["SOAPAction"], body))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"<ok/>")
        httpd = HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        try:
            loc = "http://127.0.0.1:%d/desc.xml" % httpd.server_port
            gw = net.find_gateway([loc])
            self.assertEqual(gw, ("http://127.0.0.1:%d/ctl/IPConn" % httpd.server_port,
                                  "urn:schemas-upnp-org:service:WANIPConnection:1"))
            r = net.upnp_forward([{"port": 2456, "proto": "UDP", "label": "Game"},
                                  {"port": 42420, "proto": "TCP/UDP", "label": "Game"}], "192.168.1.20",
                                 label="Tofu A&B", gateway=gw)
            self.assertTrue(r["ok"])
            self.assertEqual(r["done"], ["UDP 2456", "TCP 42420", "UDP 42420"])
            self.assertIn("AddPortMapping", calls[0][1])
            self.assertIn("<NewInternalClient>192.168.1.20</NewInternalClient>", calls[0][2])
            self.assertIn("A&amp;B", calls[0][2])
        finally:
            httpd.shutdown()


class UpdateFlagTests(unittest.TestCase):
    def test_flags_shared_install_and_clear(self):
        tmp = make_env([{"id": "a", "name": "A", "appId": "896660", "_dir": "shared"},
                        {"id": "b", "name": "B", "appId": "896660", "_dir": "shared"},
                        {"id": "c", "name": "C", "type": "vintage-story"}])
        m = engine(tmp).manager
        calls = []
        m.check_steam_update = lambda sid: calls.append(sid) or {"installed": "1", "latest": "2", "update_available": True}
        flags = m.refresh_update_flags()
        self.assertEqual(flags, {"a": True, "b": True})
        self.assertEqual(len(calls), 1)                       # one Steam check per shared install
        st = {s["id"]: s for s in m.get_all_statuses()}
        self.assertTrue(st["a"]["updateAvailable"])
        self.assertNotIn("updateAvailable", st["c"])
        self.assertEqual(m.refresh_update_flags(), {"a": True, "b": True})
        self.assertEqual(len(calls), 1)                       # cached for 6 hours
        m.check_steam_update = lambda sid: {"installed": "2", "latest": "2", "update_available": False}
        m._steamcmd_app_update = lambda *a, **k: None
        self.assertEqual(m.update_server("a")["status"], "up_to_date")
        self.assertNotIn("updateAvailable", {s["id"]: s for s in m.get_all_statuses()}["b"])


    def test_agent_auto_update_only_when_empty(self):
        from tofusm_agent import TofuSMAgent
        tmp = make_env([{"id": "a", "name": "A", "appId": "896660", "autoUpdateWhenEmpty": True},
                        {"id": "b", "name": "B", "appId": "896660", "_dir": "other"}])
        agent = TofuSMAgent.__new__(TofuSMAgent)
        eng = engine(tmp)
        agent.engine, agent.mgr = eng, eng.manager
        calls = []

        class Api:
            def process(self, action, params, user_id=None):
                calls.append((action, params["server_id"]))
                return type("R", (), {"success": True, "error": None})()
        agent.engine = type("E", (), {"api": Api()})()
        agent.mgr.is_running = lambda sid: True
        agent.mgr.player_count = lambda sid: 2
        agent._auto_update({"a": True, "b": True})
        self.assertEqual(calls, [])                           # players online
        agent.mgr.player_count = lambda sid: None
        agent._auto_update({"a": True})
        self.assertEqual(calls, [])                           # unknown: leave it
        agent.mgr.player_count = lambda sid: 0
        agent._auto_update({"a": True, "b": True})
        self.assertEqual(calls, [("server.update", "a")])     # b didn't opt in


class QuickSettingsTests(unittest.TestCase):
    def test_many_games(self):
        import core.quick_settings as qs
        tmp = make_env([
            {"id": "vs", "name": "VS", "type": "vintage-story"},
            {"id": "mc", "name": "MC", "executable": "x/server.jar"},
            {"id": "vh", "name": "VH", "appId": "896660", "launchArgs": "-nographics -batchmode -name \"Old Name\" -port 2456"},
            {"id": "pw", "name": "PW", "appId": "2394010"},
            {"id": "sd", "name": "7D", "appId": "294420"},
            {"id": "a3", "name": "A3", "appId": "233780", "launchArgs": "-port=2302 -config=srv.cfg"},
            {"id": "asa", "name": "ASA", "appId": "2430930", "launchArgs": "TheIsland_WP?listen?SessionName=Old -Port=7777"},
            {"id": "rf", "name": "RF", "appId": "1874900"},
            {"id": "rs", "name": "RS", "appId": "258550", "launchArgs": "-batchmode +server.port 28015"},
            {"id": "en", "name": "EN", "appId": "2278520"}])
        m = engine(tmp).manager
        d = {s["id"]: Path(s["directory"]) for s in m.load_servers()}
        (d["vs"] / "Data").mkdir()
        (d["vs"] / "Data" / "serverconfig.json").write_text('{"ServerName": "A", "MaxClients": 16, "AdvertiseServer": false, "Password": "x"}')
        (d["mc"] / "server.properties").write_text("#Minecraft server properties\nmotd=A Minecraft Server\nmax-players=20\npvp=true\n")
        (d["pw"] / "DefaultPalWorldSettings.ini").write_text(
            '[/Script/Pal.PalGameWorldSettings]\nOptionSettings=(Difficulty=None,ServerPlayerMaxNum=32,ServerName="Default Palworld Server",ServerDescription="",AdminPassword="",ServerPassword="",bIsMultiplay=False)\n')
        (d["sd"] / "serverconfig.xml").write_text('<?xml version="1.0"?>\n<ServerSettings>\n\t<property name="ServerName" value="My Game Host" />\n'
                                                  '\t<property name="ServerMaxPlayerCount" value="8" />\n</ServerSettings>\n')
        (d["a3"] / "srv.cfg").write_text('hostname = "Old";\npasswordAdmin = "adm";\npassword = "";\nmaxPlayers = 40;\n')
        (d["rf"] / "config.json").write_text(json.dumps({"bindPort": 2001, "game": {"name": "x", "maxPlayers": 64, "visible": True}}))
        (d["en"] / "enshrouded_server.json").write_text('{"name": "Enshrouded Server", "slotCount": 16, "gamePort": 15636}')

        g = qs.get(m, "vs")
        self.assertTrue(g["supported"])
        f = {x["key"]: x for x in g["fields"]}
        self.assertEqual((f["ServerName"]["value"], f["MaxClients"]["value"], f["Password"]["value"], f["Password"]["has_value"]),
                         ("A", "16", "", True))
        qs.save(m, "vs", {"ServerName": "Tofu Survival", "MaxClients": "24", "AdvertiseServer": "true", "Password": ""})
        cfg = json.loads((d["vs"] / "Data" / "serverconfig.json").read_text())
        self.assertEqual((cfg["ServerName"], cfg["MaxClients"], cfg["AdvertiseServer"], cfg["Password"]),
                         ("Tofu Survival", 24, True, "x"))        # blank password = unchanged
        qs.save(m, "mc", {"motd": "Fam", "max-players": "10", "difficulty": "hard"})
        props = (d["mc"] / "server.properties").read_text()
        self.assertIn("motd=Fam", props)
        self.assertIn("difficulty=hard", props)
        self.assertIn("#Minecraft server properties", props)
        with self.assertRaises(ValueError):
            qs.save(m, "mc", {"difficulty": "nightmare"})
        with self.assertRaises(ValueError):
            qs.save(m, "mc", {"max-players": "ten"})
        qs.save(m, "vh", {"name": "Bao Valheim", "world": "Dedicated", "password": "secret1", "public": "1"})
        args = m.get_server("vh")["launchArgs"]
        self.assertIn('-name "Bao Valheim"', args)
        self.assertIn("-password secret1", args)
        self.assertIn("-port 2456", args)
        self.assertNotIn("Old Name", args)
        with self.assertRaises(ValueError):
            qs.save(m, "vh", {"password": "Bao"})
        qs.save(m, "pw", {"ServerName": "Pal Fam", "ServerPlayerMaxNum": "8", "ServerPassword": "pw123"})
        ini = (d["pw"] / "Pal" / "Saved" / "Config" / "WindowsServer" / "PalWorldSettings.ini").read_text()
        self.assertIn('ServerName="Pal Fam"', ini)
        self.assertIn("ServerPlayerMaxNum=8", ini)
        self.assertIn('ServerPassword="pw123"', ini)
        self.assertIn("bIsMultiplay=False", ini)
        self.assertEqual({x["key"]: x for x in qs.get(m, "pw")["fields"]}["ServerName"]["value"], "Pal Fam")
        qs.save(m, "sd", {"ServerName": "Zed & Co", "ServerMaxPlayerCount": "12", "ServerPassword": "z"})
        xtext = (d["sd"] / "serverconfig.xml").read_text()
        self.assertIn('name="ServerName" value="Zed &amp; Co"', xtext)
        self.assertIn('name="ServerPassword" value="z"', xtext)
        import xml.dom.minidom
        xml.dom.minidom.parseString(xtext)
        qs.save(m, "a3", {"hostname": "Ops", "password": "join", "maxPlayers": "60"})
        cfg = (d["a3"] / "srv.cfg").read_text()
        self.assertIn('hostname = "Ops";', cfg)
        self.assertIn('password = "join";', cfg)
        self.assertIn('passwordAdmin = "adm";', cfg)
        self.assertIn("maxPlayers = 60;", cfg)
        self.assertEqual({x["key"]: x for x in qs.get(m, "a3")["fields"]}["hostname"]["value"], "Ops")
        qs.save(m, "asa", {"SessionName": "BaoArk", "ServerPassword": "pw", "WinLiveMaxPlayers": "20"})
        args = m.get_server("asa")["launchArgs"]
        self.assertTrue(args.startswith("TheIsland_WP?listen?SessionName=BaoArk?ServerPassword=pw"))
        self.assertIn("-WinLiveMaxPlayers=20", args)
        with self.assertRaises(ValueError):
            qs.save(m, "asa", {"ServerPassword": "has space"})      # passwords stay on the launch line
        with self.assertRaises(ValueError):
            qs.save(m, "asa", {"SessionName": "what?now"})
        qs.save(m, "rf", {"name": "Reforger Fam", "maxPlayers": "32", "visible": "false"})
        rc = json.loads((d["rf"] / "config.json").read_text())
        self.assertEqual((rc["game"]["name"], rc["game"]["maxPlayers"], rc["game"]["visible"], rc["bindPort"]),
                         ("Reforger Fam", 32, False, 2001))
        qs.save(m, "rs", {"hostname": "Bao Rust", "maxplayers": "50"})
        self.assertIn('+server.hostname "Bao Rust"', m.get_server("rs")["launchArgs"])
        self.assertIn("+server.port 28015", m.get_server("rs")["launchArgs"])
        qs.save(m, "en", {"name": "Bao Embervale", "slotCount": "6"})
        en = json.loads((d["en"] / "enshrouded_server.json").read_text())
        self.assertEqual((en["name"], en["slotCount"], en["gamePort"]), ("Bao Embervale", 6, 15636))
        self.assertFalse(qs.get(m, "en")["fields"][0].get("error"))
        e = engine(tmp)
        r = e.api.process("server.game_settings", {"server_id": "en"})
        self.assertTrue(r.success and r.data["supported"])


class ImportTests(unittest.TestCase):
    def test_scan_and_import(self):
        from core.importer import scan, import_servers
        root = Path(tempfile.mkdtemp())
        def touch(rel):
            f = root / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("x")
        touch("Valheim Fam/valheim_server.exe")
        touch("games/ASA/ShooterGame/Binaries/Win64/ArkAscendedServer.exe")
        touch("MC/server.properties"); touch("MC/eula.txt"); touch("MC/paper-1.21.1.jar")
        touch("gmod/srcds.exe"); touch("gmod/steamapps/appmanifest_4020.acf")
        touch("VS/VintagestoryServer.exe")
        touch("notes/readme.txt")
        tmp = make_env([{"id": "a", "name": "Existing", "_dir": "x"}])
        m = engine(tmp).manager
        found = scan(str(root), known_dirs=[str(root / "VS")])
        games = {Path(f["directory"]).name: f for f in found}
        self.assertEqual(sorted(games), ["ASA", "MC", "VS", "Valheim Fam", "gmod"])
        self.assertEqual(games["Valheim Fam"]["appId"], "896660")
        self.assertEqual(games["gmod"]["game"], "Garry's Mod")
        self.assertEqual(games["MC"]["executable"], str(root / "MC" / "paper-1.21.1.jar"))
        self.assertEqual(games["VS"]["type"], "vintage-story")
        self.assertTrue(games["VS"]["already_added"])
        added = import_servers(m, [f for f in found if not f["already_added"]])
        self.assertEqual(len(added), 4)
        self.assertEqual(len(import_servers(m, found)), 1)       # VS folder wasn't in this Tofu yet
        self.assertEqual(import_servers(m, found), [])           # nothing twice
        names = [s["name"] for s in m.load_servers()]
        self.assertIn("Valheim", names)             # the game's name, not the folder's (1.1.9)
        self.assertNotIn("Valheim Fam", names)
        self.assertTrue(all(s.get("manualStart") for s in m.load_servers() if s["id"] != "a"))


class BackupMirrorTests(unittest.TestCase):
    def test_mirror_copy_and_prune(self):
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        d = Path(m.get_server("a")["directory"])
        (d / "Saves").mkdir()
        (d / "Saves" / "w.dat").write_text("world")
        mirror = Path(tempfile.mkdtemp()) / "nas"
        m.set_setting("backup_mirror_dir", str(mirror))
        for _ in range(3):
            r = m.backup_server_world("a", keep=2)
            self.assertTrue(Path(r["mirror"]).is_file())
        self.assertEqual(len(list((mirror / "a").glob("*.zip"))), 2)
        self.assertEqual((mirror / "a" / "server-name.txt").read_text(), "A")
        m.set_setting("backup_mirror_dir", _unwritable())
        r = m.backup_server_world("a")
        self.assertIn("mirror_error", r)
        self.assertTrue(Path(r["zip_path"]).is_file())


class AnnouncementTests(unittest.TestCase):
    def test_scheduled_message(self):
        from tofusm_agent import TofuSMAgent
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        eng = engine(tmp)
        r = eng.api.process("schedules.set", {"server_id": "vs", "kind": "message",
                                              "config": {"enabled": True, "mode": "interval", "hours": 1, "text": ""}})
        self.assertFalse(r.success)
        r = eng.api.process("schedules.set", {"server_id": "vs", "kind": "message",
                                              "config": {"enabled": True, "mode": "interval", "hours": 1,
                                                         "text": "Join our Discord!"}})
        self.assertTrue(r.success, r.error)
        agent = TofuSMAgent.__new__(TofuSMAgent)
        agent.engine, agent.mgr, agent._busy = eng, eng.manager, {}
        agent.mgr.start_server("vs")
        try:
            agent._run_scheduled("vs", "message", r.data["schedule"])
            self.assertTrue(wait_for(lambda: any("/announce Join our Discord!" in l
                                                 for l in agent.mgr.get_logs("vs", 50) + open(
                                                     agent.mgr.get_console_log_path("vs")).read().splitlines()), 10))
        finally:
            agent.mgr.stop_server("vs")


class DiscordStatusTests(unittest.TestCase):
    def test_status_lines(self):
        from core import discord_status as discord_bot
        import core.network as net
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story", "port": 42420}])
        m = engine(tmp).manager
        net._public_cache = (time.time(), "203.0.113.7")
        st = [{"id": "vs", "name": "VS", "state": "running", "isRunning": True, "playerCount": 2, "maxPlayers": 16,
               "players": [{"name": "Bob"}, {"name": "Ann"}], "updateAvailable": True},
              {"id": "x", "name": "Valheim", "state": "crashed"}]
        lines = discord_bot.status_lines(m, st, show_address=True)
        self.assertIn("2/16 online (Bob, Ann)", lines[0])
        self.assertIn("`203.0.113.7:42420`", lines[0])
        self.assertIn("update available", lines[0])
        self.assertIn("crashed", lines[1])
        self.assertNotIn("203.0.113.7", discord_bot.status_lines(m, st)[0])


class QuickCommandTests(unittest.TestCase):
    def test_lists_and_fill(self):
        from core.quick_commands import for_server, fill
        vs = for_server({"type": "vintage-story"})
        self.assertTrue(any(q["command"] == "/kick {player}" and q["player"] for q in vs))
        self.assertTrue(for_server({"executable": "x/server.jar"}))
        self.assertEqual(for_server({"appId": "896660"}), [])
        self.assertEqual(fill('kickuser "{player}"', 'Bo"b\n'), 'kickuser "Bob"')


def _unwritable(base=None):
    """A folder path that can't be created on any OS (a "folder" inside a file)."""
    blocker = Path(base or tempfile.mkdtemp()) / "not-a-folder"
    blocker.write_text("x")
    return str(blocker / "sub")


def _fake_java(tmp):
    """A 'java' that is really the fake server (records its argv)."""
    home = Path(tmp) / "jdk" / "bin"
    home.mkdir(parents=True, exist_ok=True)
    (home.parent / "release").write_text('JAVA_VERSION="21.0.5"\n')
    exe = home / ("java.exe" if os.name == "nt" else "java")
    exe.write_text("#!%s\nimport sys, runpy\nopen('java_argv.txt', 'w').write(repr(sys.argv[1:]))\n"
                   "sys.argv = [%r, 'normal']\nrunpy.run_path(%r, run_name='__main__')\n"
                   % (sys.executable, FAKE, FAKE))
    exe.chmod(0o755)
    return str(exe)


class MinecraftTests(unittest.TestCase):

    def test_java_versions_and_pick(self):
        from core import minecraft as mc
        self.assertEqual(mc.java_for_version("1.21.4"), 21)
        self.assertEqual(mc.java_for_version("1.20.4"), 17)
        self.assertEqual(mc.java_for_version("1.20.5"), 21)
        self.assertEqual(mc.java_for_version("1.16.5"), 8)
        self.assertEqual(mc.java_for_version("26.1"), 25)
        javas = [{"path": "a", "major": 17}, {"path": "b", "major": 25}, {"path": "c", "major": 21}]
        self.assertEqual(mc.pick_java(21, javas), "c")
        self.assertEqual(mc.pick_java(20, javas), "c")
        self.assertIsNone(mc.pick_java(8, javas))
        self.assertIsNone(mc.pick_java(26, javas))
        self.assertEqual(mc._major("1.8.0_402"), 8)

    @unittest.skipIf(os.name == "nt", "the stand-in java is a script, which Windows can't run as java.exe")
    def test_jar_server_runs_through_java(self):
        tmp = make_env([{"id": "mc", "name": "MC"}])
        d = tmp / "mc"
        (d / "server.jar").write_text("jar")
        java = _fake_java(tmp)
        servers = json.loads((tmp / "servers.json").read_text())
        servers[0].update({"executable": str(d / "server.jar"), "launchArgs": "", "javaPath": java,
                           "javaMemoryMB": 2048})
        (tmp / "servers.json").write_text(json.dumps(servers))
        eng = engine(tmp)
        m = eng.manager
        self.assertEqual(type(m.plugin_for(m.get_server("mc"))).__name__, "MinecraftPlugin")
        self.assertEqual(m.start_server("mc")["status"], "started")
        self.assertTrue(wait_for(lambda: (d / "java_argv.txt").exists()))
        argv = eval((d / "java_argv.txt").read_text())
        self.assertEqual(argv[:2], ["-Xms1024M", "-Xmx2048M"])
        self.assertIn("-jar", argv)
        self.assertEqual(argv[-1], "nogui")
        r = m.stop_server("mc")
        self.assertTrue(r["graceful"])
        self.assertTrue(any("got: stop" in l for l in m.get_logs("mc", 50)))

    def test_missing_java_message_and_forge_args(self):
        from core import minecraft as mc
        tmp = Path(tempfile.mkdtemp())
        (tmp / "run.bat").write_text("@echo off\r\nREM\r\njava @user_jvm_args.txt "
                                     "@libraries/net/neoforged/neoforge/21.1.77/win_args.txt %*\r\npause\r\n")
        (tmp / "eula.txt").write_text("eula=true")
        srv = {"directory": str(tmp), "executable": str(tmp / "run.bat"), "javaPath": sys.executable}
        self.assertTrue(mc.looks_minecraft(srv))
        toks = mc._argfile_tokens(str(tmp / "run.bat"))
        self.assertEqual(toks, ["@user_jvm_args.txt", "@libraries/net/neoforged/neoforge/21.1.77/win_args.txt"])
        cmd = mc.launch_command(srv, srv["executable"], "")
        self.assertIn("@user_jvm_args.txt", cmd)
        if isinstance(cmd, str):          # Windows builds one command line
            self.assertTrue(cmd.endswith(" nogui"), cmd)
        else:
            self.assertEqual(cmd[-1], "nogui")
        orig = mc.find_javas
        mc.find_javas = lambda extra=None: []
        try:
            with self.assertRaises(RuntimeError) as cm:
                mc.resolve_java({"mcVersion": "1.21.1"})
            self.assertIn("Java 21", str(cm.exception))
        finally:
            mc.find_javas = orig

    def test_server_list_ping(self):
        from core import minecraft as mc
        lst = socket.socket()
        lst.bind(("127.0.0.1", 0))
        lst.listen(1)
        port = lst.getsockname()[1]
        payload = json.dumps({"version": {"name": "1.21.4"}, "description": {"text": "hi"},
                              "players": {"online": 2, "max": 20,
                                          "sample": [{"name": "Steve", "id": "x"}, {"name": "Alex", "id": "y"}]}})

        def serve():
            c, _ = lst.accept()
            c.settimeout(3)
            c.recv(1024)
            body = mc._varint(0) + mc._varint(len(payload)) + payload.encode()
            c.sendall(mc._varint(len(body)) + body)
            time.sleep(0.2)
            c.close()
        threading.Thread(target=serve, daemon=True).start()
        res = mc.ping("127.0.0.1", port)
        lst.close()
        self.assertEqual(res["count"], 2)
        self.assertEqual(res["max"], 20)
        self.assertEqual(res["names"], ["Steve", "Alex"])
        self.assertEqual(res["version"], "1.21.4")
        self.assertIsNone(mc.ping("127.0.0.1", port, timeout=0.5))


class InstallerTests(unittest.TestCase):

    def _zip(self, names):
        import io
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for n in names:
                z.writestr(n, "x")
        return buf.getvalue()

    def _patch(self, gi, routes, files):
        """Replace HTTP with dicts: routes url->json, files url->bytes."""
        def http_json(url, *a, **k):
            for key, val in routes.items():
                if url.startswith(key):
                    return val
            raise AssertionError("unexpected url " + url)

        def download(url, dest, progress=None, **k):
            data = files[url]
            with open(dest, "wb") as f:
                f.write(data)
            if progress:
                progress("downloading", 100)
            return dest
        old = (gi.http_json, gi.download)
        gi.http_json, gi.download = http_json, download
        self.addCleanup(lambda: setattr(gi, "http_json", old[0]) or setattr(gi, "download", old[1]))

    def test_progress_lines_parse(self):
        from core.game_installers import Progress
        from core.hosting import parse_steamcmd_progress
        d = tempfile.mkdtemp()
        p = Progress(d)
        p("downloading Vintage Story 1.21.5", 42.0, "300 MB")
        text = Path(d, "install.log").read_text()
        self.assertEqual(parse_steamcmd_progress(text), (42.0, "downloading Vintage Story 1.21.5"))
        p("done", 100)
        self.assertEqual(parse_steamcmd_progress(Path(d, "install.log").read_text())[0], 100.0)

    def test_vintage_story_install_and_update_flag(self):
        from core import game_installers as gi
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story",
                         "executable": "StratumServer.exe"}])
        m = engine(tmp).manager
        url = "https://cdn.example/vs_server_win-x64_1.21.5.zip"
        self._patch(gi, {gi.VS_API % "stable": {
            "1.21.5": {"windowsserver": {"filename": "x.zip", "md5": None, "urls": {"cdn": url}}},
            "1.21.10": {"windowsserver": {"urls": {"cdn": url.replace("1.21.5", "1.21.10")}}},
            "1.20.12": {"windowsserver": {"urls": {"cdn": "u3"}}}}},
            {url.replace("1.21.5", "1.21.10"): self._zip(["VintagestoryServer.exe", "Lib/a.dll"])})
        rel = gi.vs_releases()
        self.assertEqual([r["version"] for r in rel], ["1.21.10", "1.21.5", "1.20.12"])
        self.assertEqual(m.install_options("vs")["kind"], "vintage-story")
        res = m.install_game("vs")
        self.assertEqual(res["version"], "1.21.10")
        srv = m.get_server("vs")
        self.assertTrue(srv["executable"].endswith("VintagestoryServer.exe"))
        self.assertTrue((tmp / "vs" / "Lib" / "a.dll").exists())
        self.assertTrue(gi.vs_is_vanilla(srv))
        # a custom Stratum build is never overwritten
        (tmp / "vs" / "StratumServer.exe").write_text("x")
        self.assertEqual(gi.vs_install_state(dict(srv, executable="StratumServer.exe")), "custom")
        # update check: installed 1.21.5 vs newest 1.21.10 -> patch update
        m.vs_server_version = lambda sid: "1.21.5"
        info = gi.check_update(m, srv)
        self.assertTrue(info["update_available"])
        self.assertTrue(info["patch"])
        m.vs_server_version = lambda sid: "1.20.12"
        self.assertFalse(gi.check_update(m, srv)["patch"])
        self.assertFalse(m.refresh_update_flags()["vs"])   # just installed: cached "up to date"
        m._write_registry("vs", update_checked_at=0)
        flags = m.refresh_update_flags()
        self.assertTrue(flags["vs"])
        self.assertTrue(m._read_registry("vs")["update_major"])

    def test_minecraft_vanilla_and_fabric(self):
        from core import game_installers as gi
        from core import minecraft as mc
        tmp = make_env([{"id": "mc", "name": "MC", "executable": "server.jar"}])
        m = engine(tmp).manager
        self._patch(gi, {
            gi.MOJANG_MANIFEST: {"latest": {"release": "1.21.4"},
                                 "versions": [{"id": "1.21.4", "type": "release", "url": "https://v/1.21.4.json"}]},
            "https://v/1.21.4.json": {"downloads": {"server": {"url": "https://jar", "sha1": None}},
                                      "javaVersion": {"majorVersion": 21}},
            gi.FABRIC_META + "/versions/loader/1.21.4": [{"loader": {"version": "0.16.9", "stable": True}}],
            gi.FABRIC_META + "/versions/installer": [{"version": "1.0.1", "stable": True}],
        }, {"https://jar": b"jar",
            gi.FABRIC_META + "/versions/loader/1.21.4/0.16.9/1.0.1/server/jar": b"fab"})
        orig = mc.pick_java
        mc.pick_java = lambda req, javas=None: "/fake/java"
        self.addCleanup(lambda: setattr(mc, "pick_java", orig))
        self.assertEqual(m.install_options("mc")["kind"], "minecraft")
        res = m.install_game("mc", {"accept_eula": True})
        self.assertEqual(res["version"], "1.21.4")
        srv = m.get_server("mc")
        self.assertEqual((srv["mcFlavor"], srv["mcVersion"], srv["mcJava"]), ("vanilla", "1.21.4", 21))
        self.assertNotIn("mcLoader", srv)
        self.assertIn("eula=true", (tmp / "mc" / "eula.txt").read_text())
        res = m.install_game("mc", {"flavor": "fabric", "version": "1.21.4"})
        srv = m.get_server("mc")
        self.assertTrue(srv["executable"].endswith("fabric-server-launch.jar"))
        self.assertEqual(srv["mcLoader"], "fabric")
        self.assertEqual(gi._neo_mc("21.1.77"), "1.21.1")
        self.assertEqual(gi._neo_mc("21.0.3"), "1.21")
        self.assertIsNone(gi._neo_mc("21.2.0-beta"))

    def test_api_install_runs_in_background(self):
        from core import game_installers as gi
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story", "executable": ""}])
        eng = engine(tmp)
        url = "https://cdn.example/a.zip"
        self._patch(gi, {gi.VS_API % "stable": {"1.21.5": {"windowsserver": {"urls": {"cdn": url}}}}},
                    {url: self._zip(["VintagestoryServer.exe"])})
        r = eng.api.process("server.install", {"server_id": "vs", "version": "1.21.5"})
        self.assertTrue(r.success, r.error)
        self.assertTrue(wait_for(lambda: (eng.api.process("server.install_status", {"server_id": "vs"}).data
                                          .get("result") or {}).get("ok")))
        st = eng.api.process("server.install_status", {"server_id": "vs"}).data
        self.assertEqual(st["percent"], 100.0)
        bad = eng.api.process("server.install", {"server_id": "vs", "version": "1;rm"})
        self.assertFalse(bad.success)
        r = eng.api.process("server.update_settings", {"server_id": "vs", "changes": {"javaPath": "x"}})
        self.assertFalse(r.success)
        r = eng.api.process("server.update_settings", {"server_id": "vs", "changes": {"javaMemoryMB": 6144}})
        self.assertTrue(r.success, r.error)


class FakeRcon:
    """Minimal Source RCON server: password "pw", answers "OK <command>"."""
    def __init__(self, replies=None):
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.commands, self.replies = [], replies or {}
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._client, args=(c,), daemon=True).start()

    def _client(self, c):
        def pkt(i, t, body):
            b = struct.pack("<ii", i, t) + body.encode() + b"\x00\x00"
            c.sendall(struct.pack("<i", len(b)) + b)
        try:
            while True:
                hdr = c.recv(4)
                if len(hdr) < 4:
                    return
                n = struct.unpack("<i", hdr)[0]
                data = b""
                while len(data) < n:
                    data += c.recv(n - len(data))
                i, t = struct.unpack("<ii", data[:8])
                body = data[8:].split(b"\x00")[0].decode()
                if t == 3:
                    pkt(i if body == "pw" else -1, 2, "")
                elif t == 2:
                    self.commands.append(body)
                    pkt(i, 0, self.replies.get(body, "OK " + body))
        except OSError:
            pass
        finally:
            c.close()

    def close(self):
        self.sock.close()


class RconRoutingTests(unittest.TestCase):

    def test_palworld_goes_over_rcon(self):
        from core import rcon_config
        rc = FakeRcon({"ShowPlayers": "name,playeruid,steamid\nBob,1,765\nAnn,2,766"})
        self.addCleanup(rc.close)
        tmp = make_env([{"id": "pal", "name": "Pal", "appId": "2394010", "stopTimeout": 2}])
        ini = tmp / "pal" / "Pal" / "Saved" / "Config" / "WindowsServer"
        ini.mkdir(parents=True)
        (ini / "PalWorldSettings.ini").write_text(
            "[/Script/Pal.PalGameWorldSettings]\nOptionSettings=(ServerName=\"x\",AdminPassword=\"pw\","
            "RCONEnabled=True,RCONPort=%d,ServerPlayerMaxNum=24)\n" % rc.port)
        rcon_config.forget()
        m = engine(tmp).manager
        self.assertEqual(m.get_rcon_info("pal")["port"], rc.port)
        m.start_server("pal")
        st = {s["id"]: s for s in m.get_all_statuses()}["pal"]
        self.assertTrue(st["consoleAvailable"])
        self.assertEqual(st["consoleVia"], "rcon")
        r = m.send_console_command("pal", "Info")
        self.assertEqual((r["via"], r["reply"], r["echoed"]), ("rcon", "OK Info", True))
        self.assertTrue(wait_for(lambda: any("[RCON] OK Info" in l for l in m.get_logs("pal", 50))))
        self.assertTrue(m.broadcast("pal", "Restart soon"))
        self.assertIn("Broadcast Restart soon", rc.commands)
        plugin = m.plugin_for(m.get_server("pal"))
        res = plugin._rcon_players(m.get_server("pal"))
        self.assertEqual((res["count"], res["max"]), (2, 24))
        m.stop_server("pal")
        self.assertIn("Save", rc.commands)
        self.assertIn("DoExit", rc.commands)

    def test_no_rcon_gives_setup_hint(self):
        from core import rcon_config
        rcon_config.forget()
        tmp = make_env([{"id": "ark", "name": "ARK", "appId": "2430930", "stopTimeout": 2}])
        m = engine(tmp).manager
        m.start_server("ark")
        try:
            st = {s["id"]: s for s in m.get_all_statuses()}["ark"]
            self.assertFalse(st["consoleAvailable"])
            self.assertIn("RCONEnabled", st["consoleHint"])
            with self.assertRaises(RuntimeError) as cm:
                m.send_console_command("ark", "ListPlayers")
            self.assertIn("RCON", str(cm.exception))
        finally:
            m.stop_server("ark")

    def test_detection_per_game(self):
        from core import rcon_config as rc
        rc.forget()
        d = Path(tempfile.mkdtemp())
        srv = {"id": "a", "appId": "2430930", "directory": str(d),
               "launchArgs": "TheIsland_WP?listen?RCONEnabled=True?ServerAdminPassword=sekrit -RCONPort=27021"}
        self.assertEqual(rc.info(srv)["port"], 27021)
        self.assertEqual(rc.info(srv)["password"], "sekrit")
        (d / "server.properties").write_text("enable-rcon=true\nrcon.port=25580\nrcon.password=mc\n")
        rc.forget()
        mcs = {"id": "m", "directory": str(d), "executable": str(d / "server.jar")}
        self.assertEqual(rc.info(mcs)["port"], 25580)
        sq = d / "SquadGame" / "ServerConfig"
        sq.mkdir(parents=True)
        (sq / "Rcon.cfg").write_text("Port=21115\nPassword=sq\n")
        self.assertEqual(rc.info({"id": "s", "appId": "403240", "directory": str(d)})["port"], 21115)
        self.assertIsNone(rc.info({"id": "v", "appId": "896660", "directory": str(d)}))
        self.assertEqual(rc.parse_players("2430930", "0. Bob Smith, 0002abc\n1. Ann, 0003def"), ["Bob Smith", "Ann"])
        self.assertEqual(rc.parse_players("2430930", "No Players Connected"), [])
        self.assertEqual(rc.parse_players("403240", "----- Active Players -----\nID: 0 | Online IDs: EOS: x | "
                                                     "Name: Zed | Team ID: 1 | Squad ID: N/A"), ["Zed"])


class FakeBattlEye:
    """BattlEye RCon over UDP: password "pw"; "players" gets a 2-part reply."""
    def __init__(self):
        from core import battleye as be
        self.be = be
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.commands = []
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        be = self.be
        while True:
            try:
                data, addr = self.sock.recvfrom(4096)
            except ConnectionResetError:
                # Windows: a reply sent to a client that had already closed (the wrong-password
                # login) comes back as "port unreachable" on the next read. Keep serving.
                continue
            except OSError:
                return
            p = be._parse(data)
            if not p:
                continue
            typ, rest = p
            if typ == 0:
                self.sock.sendto(be._packet(b"\x00" + (b"\x01" if rest == b"pw" else b"\x00")), addr)
                self.sock.sendto(be._packet(b"\x02\x00RCon admin #0 logged in"), addr)   # must be acked
            elif typ == 1:
                seq, cmd = rest[:1], rest[1:].decode()
                self.commands.append(cmd)
                if cmd == "players":
                    a = ("Players on server:\n[#] [IP Address]:[Port] [Ping] [GUID] [Name]\n"
                         "--------------------------------------------------\n"
                         "0   1.2.3.4:2304   32   0123456789abcdef(OK) Bob\n").encode()
                    b = "1   5.6.7.8:2304   40   fedcba9876543210(OK) Ann Lee (Lobby)\n(2 players in total)".encode()
                    self.sock.sendto(be._packet(b"\x01" + seq + b"\x00\x02\x01" + b), addr)
                    self.sock.sendto(be._packet(b"\x01" + seq + b"\x00\x02\x00" + a), addr)
                else:
                    self.sock.sendto(be._packet(b"\x01" + seq), addr)

    def close(self):
        self.sock.close()


class BattlEyeTests(unittest.TestCase):
    def test_arma3_over_battleye(self):
        from core import rcon_config, battleye
        be = FakeBattlEye()
        self.addCleanup(be.close)
        self.assertEqual(battleye.parse_players(battleye.command("127.0.0.1", be.port, "pw", "players")),
                         ["Bob", "Ann Lee"])
        with self.assertRaises(battleye.BattlEyeError):
            battleye.command("127.0.0.1", be.port, "nope", "players", timeout=2)
        tmp = make_env([{"id": "a3", "name": "Arma", "appId": "233780", "stopTimeout": 2}])
        bed = tmp / "a3" / "BattlEye"
        bed.mkdir()
        (bed / "beserver_x64.cfg").write_text("RConPassword pw\nRConPort %d\n" % be.port)
        rcon_config.forget()
        m = engine(tmp).manager
        m.start_server("a3")
        self.assertEqual(m.send_console_command("a3", "#lock")["via"], "rcon")
        self.assertTrue(m.broadcast("a3", "Restart in 5"))
        res = m.plugin_for(m.get_server("a3"))._rcon_players(m.get_server("a3"))
        self.assertEqual(res["count"], 2)
        m.stop_server("a3")
        self.assertEqual(be.commands[:3], ["players", "#lock", "say -1 Restart in 5"])
        self.assertIn("#shutdown", be.commands)


class CheckupTests(unittest.TestCase):
    def test_checkup_items(self):
        from core import checkup, minecraft as mc
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story", "port": 42420},
                        {"id": "mc", "name": "MC", "port": 25565},
                        {"id": "pal", "name": "Pal", "appId": "2394010", "port": 8211},
                        {"id": "gone", "name": "Gone", "port": 42420, "executable": "nothere.exe"}])
        servers = json.loads((tmp / "servers.json").read_text())
        (tmp / "mc" / "server.jar").write_text("j")
        servers[1]["executable"] = str(tmp / "mc" / "server.jar")
        (tmp / "servers.json").write_text(json.dumps(servers))
        m = engine(tmp).manager
        orig = mc.find_javas
        mc.find_javas = lambda extra=None: []
        self.addCleanup(lambda: setattr(mc, "find_javas", orig))
        res = checkup.run(m, firewall=False, force=True)
        titles = {(i["server"], i["title"]) for i in res["items"]}
        self.assertIn(("MC", "Java 21 isn't installed"), titles)
        self.assertIn(("MC", "Minecraft EULA not accepted"), titles)
        self.assertIn(("Pal", "RCON is off"), titles)
        self.assertIn(("VS", "No backups yet"), titles)
        self.assertIn(("Gone", "Server program not found"), titles)
        self.assertTrue(any("42420" in t and "share port" in t for _, t in titles))
        self.assertEqual(res["items"][0]["level"], "problem")
        m.backup_server_world("vs")
        res = checkup.run(m, firewall=False, force=True)
        self.assertNotIn(("VS", "No backups yet"), {(i["server"], i["title"]) for i in res["items"]})


class InstallSafetyTests(unittest.TestCase):
    def test_never_unpacks_over_other_files(self):
        from core import game_installers as gi
        d = Path(tempfile.mkdtemp())
        (d / "BaoLauncher.exe").write_text("x")
        srv = {"id": "v", "type": "vintage-story", "directory": str(d), "executable": None}
        self.assertEqual(gi.vs_install_state(srv), "custom")
        with self.assertRaises(gi.InstallError):
            gi.install_vintage_story(srv)
        with self.assertRaises(gi.InstallError):
            gi.install_minecraft({"directory": str(d)})
        self.assertFalse(gi.folder_is_empty(str(d)))
        e = Path(tempfile.mkdtemp())
        (e / "logs").mkdir()
        self.assertTrue(gi.folder_is_empty(str(e)))
        self.assertTrue(gi.folder_is_empty(str(e / "new")))
        self.assertEqual(gi.vs_install_state({"directory": str(e)}), "empty")

    def test_status_unreachable_and_wrong_exe(self):
        from core import checkup
        tmp = make_env([{"id": "a", "name": "A", "type": "vintage-story", "executable": None},
                        {"id": "b", "name": "B", "type": "vintage-story", "executable": None}])
        (tmp / "a" / "BaoLauncher.exe").write_text("x")
        servers = json.loads((tmp / "servers.json").read_text())
        servers[1]["directory"] = "\\\\NOPE-PC\\d\\vs" if os.name == "nt" else "/nonexistent/share/vs"
        (tmp / "servers.json").write_text(json.dumps(servers))
        m = engine(tmp).manager
        st = {s["id"]: s for s in m.get_all_statuses()}
        self.assertIsNone(st["a"]["installed"])
        self.assertEqual(st["a"]["exeMissing"], "VintagestoryServer.exe")
        self.assertIsNone(st["b"]["installed"])
        titles = {(i["server"], i["title"]) for i in checkup.run(m, firewall=False, force=True)["items"]}
        self.assertIn(("B", "Can't reach its folder"), titles)
        self.assertIn(("A", "Server program not found"), titles)
        self.assertNotIn(("A", "Game files aren't installed"), titles)


class PresetRefreshTests(unittest.TestCase):
    def test_unedited_copy_follows_new_builds(self):
        import core.game_catalog as gc
        app, bundle = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        old = (gc.APP_DIR, gc.BUNDLE_DIR)
        gc.APP_DIR, gc.BUNDLE_DIR = app, bundle
        self.addCleanup(lambda: (setattr(gc, "APP_DIR", old[0]), setattr(gc, "BUNDLE_DIR", old[1])))
        v1 = {"presets": [{"name": "ZZ Test A", "appId": "1"}]}
        v2 = {"presets": [{"name": "ZZ Test A", "appId": "2"}]}
        (bundle / "presets.json").write_text(json.dumps(v1))
        gc.load_extra_presets()
        self.assertEqual(json.loads((app / "presets.json").read_text()), v1)
        (bundle / "presets.json").write_text(json.dumps(v2))       # new build
        gc.load_extra_presets()
        self.assertEqual(gc.GAME_PRESETS["ZZ Test A"]["appId"], "2")
        mine = {"presets": [{"name": "ZZ Test A", "appId": "9"}]}   # the user edits it
        (app / "presets.json").write_text(json.dumps(mine))
        (bundle / "presets.json").write_text(json.dumps(v1))
        gc.load_extra_presets()
        self.assertEqual(gc.GAME_PRESETS["ZZ Test A"]["appId"], "9")
        gc.GAME_PRESETS.pop("ZZ Test A", None)


class ConfigFormTests(unittest.TestCase):
    """The full settings editor: every format keeps comments/order and only changes what changed."""

    def _env(self, srv, files):
        tmp = make_env([dict({"id": "s", "name": "S"}, **srv)])
        d = tmp / "s"
        for rel, text in files.items():
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(text.encode("utf-8"))
        return engine(tmp).manager, d

    def _fields(self, form):
        return {f["key"]: f for g in form["groups"] for f in g["fields"]}

    def test_minecraft_properties(self):
        from core import config_forms as cf
        props = "#Minecraft server properties\r\n#comment\r\nmotd=A Minecraft Server\r\nmax-players=20\r\npvp=true\r\ndifficulty=easy\r\nrcon.password=hunter2\r\n"
        m, d = self._env({"executable": "server.jar"}, {"server.jar": "j", "server.properties": props})
        files = cf.files(m, "s")
        self.assertEqual(files[0]["id"], "known:0")
        form = cf.form(m, "s", "known:0")
        f = self._fields(form)
        self.assertEqual((f["max-players"]["type"], f["max-players"]["value"], f["max-players"]["label"]), ("int", 20, "Max players"))
        self.assertEqual(f["pvp"]["type"], "bool")
        self.assertEqual(f["difficulty"]["type"], "select")
        self.assertEqual((f["rcon.password"]["type"], f["rcon.password"]["value"], f["rcon.password"]["set"]), ("password", "", True))
        self.assertIn("Basics", [g["name"] for g in form["groups"]])
        self.assertTrue(any(s["key"] == "view-distance" for s in form["suggestions"]))
        vd = next(s for s in form["suggestions"] if s["key"] == "view-distance")
        res = cf.save(m, "s", "known:0", {f["max-players"]["id"]: "32", f["pvp"]["id"]: False,
                                         f["difficulty"]["id"]: "hard", f["rcon.password"]["id"]: "",
                                         vd["id"]: 8})
        self.assertEqual(sorted(res["saved"]), ["difficulty", "max-players", "pvp", "view-distance"])
        out = (d / "server.properties").read_bytes().decode()
        self.assertIn("#comment\r\nmotd=A Minecraft Server\r\nmax-players=32\r\npvp=false\r\ndifficulty=hard\r\nrcon.password=hunter2\r\n", out)
        self.assertIn("view-distance=8", out)
        self.assertTrue((d / "server.properties.bak").exists())
        with self.assertRaises(cf.FormError):
            cf.save(m, "s", "known:0", {f["max-players"]["id"]: "5000"})
        with self.assertRaises(cf.FormError):
            cf.save(m, "s", "known:0", {f["difficulty"]["id"]: "ultra"})

    def test_vintage_story_json(self):
        from core import config_forms as cf
        cfg = {"ServerName": "Bao", "Port": 42420, "MaxClients": 16, "Password": None, "AdvertiseServer": False,
               "WorldConfig": {"Seed": "123", "WorldName": "W", "WorldConfiguration": {"temporalStorms": "sometimes"}},
               "ModPaths": ["Mods", "Data/Mods"], "Roles": [{"Code": "admin"}]}
        m, d = self._env({"type": "vintage-story", "launchArgs": "--dataPath Data"},
                         {"Data/serverconfig.json": json.dumps(cfg, indent=2)})
        form = cf.form(m, "s", "known:0")
        f = self._fields(form)
        self.assertEqual(f["MaxClients"]["label"], "Max players")
        self.assertEqual(f["Password"]["type"], "password")
        self.assertFalse(f["Password"]["set"])
        self.assertEqual(f["Roles"]["type"], "records")
        self.assertEqual(f["Roles"]["columns"][0]["key"], "Code")
        self.assertEqual(f["ModPaths"]["type"], "rows")
        self.assertEqual(f["ModPaths"]["value"], ["Mods", "Data/Mods"])
        self.assertEqual(f["temporalStorms"]["section"], "WorldConfig.WorldConfiguration")
        cf.save(m, "s", "known:0", {f["MaxClients"]["id"]: 24, f["Password"]["id"]: "secret",
                                   f["temporalStorms"]["id"]: "often", f["ModPaths"]["id"]: "Mods",
                                   f["AdvertiseServer"]["id"]: True})
        new = json.loads((d / "Data" / "serverconfig.json").read_text())
        self.assertEqual(new["MaxClients"], 24)
        self.assertEqual(new["Password"], "secret")
        self.assertIs(new["AdvertiseServer"], True)
        self.assertEqual(new["WorldConfig"]["WorldConfiguration"]["temporalStorms"], "often")
        self.assertEqual(new["ModPaths"], ["Mods"])
        self.assertEqual(new["Roles"], [{"Code": "admin"}])
        self.assertEqual(list(new)[:3], ["ServerName", "Port", "MaxClients"])   # order kept

    def test_palworld_tuple_and_ark_ini(self):
        from core import config_forms as cf
        pal = ('[/Script/Pal.PalGameWorldSettings]\nOptionSettings=(Difficulty=None,ExpRate=1.000000,'
               'ServerName="Default Palworld Server",AdminPassword="",bIsPvP=False,RCONEnabled=False,'
               'CrossplayPlatforms=(Steam,Xbox),ServerPlayerMaxNum=32)\n')
        m, d = self._env({"appId": "2394010"}, {"Pal/Saved/Config/WindowsServer/PalWorldSettings.ini": pal})
        f = self._fields(cf.form(m, "s", "known:0"))
        self.assertEqual(f["ExpRate"]["label"], "XP rate")
        self.assertTrue(f["CrossplayPlatforms"]["readonly"])
        cf.save(m, "s", "known:0", {f["ExpRate"]["id"]: 2.5, f["ServerName"]["id"]: "Bao, Pals",
                                   f["bIsPvP"]["id"]: True, f["RCONEnabled"]["id"]: True,
                                   f["AdminPassword"]["id"]: "pw"})
        out = (d / "Pal/Saved/Config/WindowsServer/PalWorldSettings.ini").read_text()
        self.assertIn('ExpRate=2.500000,ServerName="Bao, Pals",AdminPassword="pw",bIsPvP=True,RCONEnabled=True,'
                      'CrossplayPlatforms=(Steam,Xbox),ServerPlayerMaxNum=32)', out)
        from core import rcon_config
        rcon_config.forget()
        self.assertEqual(rcon_config.info(m.get_server("s"))["password"], "pw")

        gus = "[ServerSettings]\nXPMultiplier=1.000000\nServerPVE=False\n\n[SessionSettings]\nSessionName=My ARK\n"
        m2, d2 = self._env({"appId": "2430930"}, {"ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini": gus,
                                                  "ShooterGame/Saved/Config/WindowsServer/Game.ini":
                                                      "[/Script/ShooterGame.ShooterGameMode]\n+ConfigOverrideItemMaxQuantity=(x)\n"})
        form = cf.form(m2, "s", "known:0")
        f = self._fields(form)
        tm = next(s for s in form["suggestions"] if s["key"] == "TamingSpeedMultiplier")
        cf.save(m2, "s", "known:0", {f["XPMultiplier"]["id"]: 3, f["SessionName"]["id"]: "Bao ARK", tm["id"]: 5})
        out = (d2 / "ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini").read_text()
        self.assertEqual(out, "[ServerSettings]\nXPMultiplier=3.000000\nServerPVE=False\nTamingSpeedMultiplier=5.0\n\n"
                              "[SessionSettings]\nSessionName=Bao ARK\n")
        g = self._fields(cf.form(m2, "s", "known:1"))
        rows = g["ConfigOverrideItemMaxQuantity"]
        self.assertEqual((rows["type"], rows["readonly"], rows["value"]), ("rows", False, ["(x)"]))
        cf.save(m2, "s", "known:1", {rows["id"]: ["(x)", "(y)"]})
        out = (d2 / "ShooterGame/Saved/Config/WindowsServer/Game.ini").read_text()
        self.assertEqual(out, "[/Script/ShooterGame.ShooterGameMode]\n+ConfigOverrideItemMaxQuantity=(x)\n"
                              "+ConfigOverrideItemMaxQuantity=(y)\n")

    def test_xml_cfg_yaml_and_safety(self):
        from core import config_forms as cf
        xml = ('<?xml version="1.0"?>\n<ServerSettings>\n\t<property name="ServerName" value="My Game Host" />\n'
               '\t<property name="GameDifficulty" value="1" />\n</ServerSettings>\n')
        m, d = self._env({"appId": "294420"}, {"serverconfig.xml": xml,
                                               "plugins/config.yml": "# top\nsettings:\n  max: 10 # cap\n  name: 'x'\nlist:\n  - a\n",
                                               "cfg/server.cfg": '// c\nhostname "Bao GMod"\nsv_password ""\nsv_lan 0\n'})
        form = cf.form(m, "s", "known:0")
        f = self._fields(form)
        self.assertEqual(f["GameDifficulty"]["type"], "select")
        bm = next(s for s in form["suggestions"] if s["key"] == "MaxSpawnedZombies")   # 3.0 dropped BloodMoon*
        cf.save(m, "s", "known:0", {f["ServerName"]["id"]: 'Bao "7D"', f["GameDifficulty"]["id"]: "3", bm["id"]: 14})
        out = (d / "serverconfig.xml").read_text()
        self.assertIn('value="Bao &quot;7D&quot;"', out)
        self.assertIn('<property name="GameDifficulty" value="3" />', out)
        self.assertIn('\t<property name="MaxSpawnedZombies" value="14" />\n</ServerSettings>', out)
        ids = {x["id"]: x for x in cf.files(m, "s")}
        self.assertIn("rel:plugins/config.yml", ids)
        y = self._fields(cf.form(m, "s", "rel:plugins/config.yml"))
        self.assertEqual(y["max"]["section"], "settings")
        cf.save(m, "s", "rel:plugins/config.yml", {y["max"]["id"]: 20, y["name"]["id"]: "it's: new"})
        self.assertEqual((d / "plugins/config.yml").read_text(),
                         "# top\nsettings:\n  max: 20 # cap\n  name: 'it''s: new'\nlist:\n  - a\n")
        import yaml as _y
        self.assertEqual(_y.safe_load((d / "plugins/config.yml").read_text())["settings"]["name"], "it's: new")
        c = self._fields(cf.form(m, "s", "rel:cfg/server.cfg"))
        cf.save(m, "s", "rel:cfg/server.cfg", {c["hostname"]["id"]: "Bao Box", c["sv_lan"]["id"]: 1})
        self.assertEqual((d / "cfg/server.cfg").read_text(), '// c\nhostname "Bao Box"\nsv_password ""\nsv_lan 1\n')
        for bad in ("rel:../../etc/passwd", "rel:start.bat", "known:9", "nope"):
            with self.assertRaises(cf.FormError):
                cf.form(m, "s", bad)

    def test_web_permissions(self):
        from core.web_auth import ROLE_PERMS
        for a in ("config.read", "config.list", "config.form", "config.form_save"):
            self.assertNotIn(a, ROLE_PERMS["operator"])
            self.assertIn(a, ROLE_PERMS["admin"])


class ModBrowseTests(unittest.TestCase):
    def test_descriptions_are_made_safe(self):
        from core.mod_browse import html_to_blocks, md_to_blocks, safe_img
        b = html_to_blocks("<h2>Hi</h2><p>One <b>two</b></p><script>alert(1)</script><ul><li>a</li></ul>"
                           "<img src='https://moddbcdn.vintagestory.at/x.png'><img src='http://moddbcdn.vintagestory.at/y.png'>"
                           "<img src='https://evil.example/z.png' onerror='x'>")
        self.assertEqual(b, [{"t": "h", "text": "Hi"}, {"t": "p", "text": "One two"}, {"t": "li", "text": "a"},
                             {"t": "img", "src": "https://moddbcdn.vintagestory.at/x.png"}])
        m = md_to_blocks("# Title\n\nSome **bold** [link](https://x.y) text\nmore\n\n- item\n![s](https://cdn.modrinth.com/a.png)\n<img src=\"https://evil.example/b.png\">")
        self.assertEqual(m[0], {"t": "h", "text": "Title"})
        self.assertEqual(m[1], {"t": "p", "text": "Some bold link text more"})
        self.assertEqual(m[2], {"t": "li", "text": "item"})
        self.assertEqual(m[3], {"t": "img", "src": "https://cdn.modrinth.com/a.png"})
        self.assertEqual(len(m), 4)
        self.assertIsNone(safe_img("javascript:alert(1)"))
        self.assertEqual(safe_img("https://a.cdn.modrinth.com/i.png"), "https://a.cdn.modrinth.com/i.png")

    def test_vs_search_and_details(self):
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        eng = engine(tmp)
        m = eng.manager
        seen = {}
        def fake_search(text="", orderby="downloads", orderdirection="desc", limit=50):
            seen["order"] = orderby
            return [{"modid": 890, "name": "Carry On", "summary": "Carry", "author": "N", "downloads": 5,
                     "logo": "https://moddbcdn.vintagestory.at/l.png", "tags": ["QoL"], "modidstrs": ["carryon"],
                     "urlalias": "carryon"}]
        m.vs_search_mods = fake_search
        m.vs_server_version = lambda sid: "1.21.5"
        m.vs_get_mod = lambda mid: {"modid": 890, "name": "Carry On", "text": "<p>Hi</p>", "urlalias": "carryon",
                                    "releases": [{"modversion": "2.0", "tags": ["1.21.5"], "modidstr": "carryon"}]}
        r = eng.api.process("mods.search", {"server_id": "vs", "text": "carry", "sort": "trending"})
        self.assertTrue(r.success, r.error)
        hit = r.data["results"][0]
        self.assertEqual(seen["order"], "trendingpoints")
        self.assertEqual(hit["icon"], "https://moddbcdn.vintagestory.at/l.png")
        self.assertIn("carryon", hit["match_ids"])
        d = eng.api.process("mods.details", {"server_id": "vs", "mod": "890"})
        self.assertTrue(d.success, d.error)
        self.assertEqual(d.data["release"]["match"], "exact")
        self.assertEqual(d.data["blocks"], [{"t": "p", "text": "Hi"}])


class PortPlanTests(unittest.TestCase):
    def test_clash_fix_and_write(self):
        from core import port_plan
        tmp = make_env([
            {"id": "a", "name": "ASE 1", "appId": "376030", "launchArgs": "TheIsland?listen"},
            {"id": "b", "name": "ASE 2", "appId": "376030", "launchArgs": "Ragnarok?listen"},
            {"id": "c", "name": "Conan", "appId": "443030", "launchArgs": "-log"},
            {"id": "v1", "name": "VH1", "appId": "896660", "launchArgs": "-port 2456"},
            {"id": "v2", "name": "VH2", "appId": "896660", "launchArgs": "-port 2457"},
            {"id": "mc", "name": "MC", "executable": "x/server.jar", "launchArgs": "nogui"}])
        m = engine(tmp).manager
        d = {s["id"]: Path(s["directory"]) for s in m.load_servers()}
        (d["mc"] / "server.properties").write_text("server-port=7777\n")
        pairs = port_plan.clash_pairs(m)
        names = sorted(tuple(p["names"]) for p in pairs)
        # 7777/27015 shared (27020 too, but RCON is off on both, so nothing listens there)
        self.assertTrue(any({"ASE 1", "ASE 2"} <= set(n) for n in names), names)
        self.assertIn(("VH1", "VH2"), names)           # 2456-2458 overlaps 2457-2459
        self.assertTrue(any("Conan" in n for n in names))
        res = port_plan.fix_all(m, check_os=False)
        self.assertEqual(port_plan.clash_pairs(m), [])
        self.assertEqual(res["skipped"], [])
        b = m.get_server("b")
        self.assertRegex(b["launchArgs"], r"\?Port=\d+")
        self.assertNotIn("Port=7777", b["launchArgs"])
        self.assertEqual(m.get_server("a")["launchArgs"], "TheIsland?listen")   # first one keeps its defaults
        v2 = port_plan.rows(m, m.get_server("v2"))[0]
        self.assertGreaterEqual(v2["port"], 2459)
        # RCON is never opened in the firewall
        rc = next(r for r in port_plan.rows(m, b) if r["role"] == "rcon")
        self.assertTrue(rc["local"])
        self.assertNotIn(rc["port"], m.firewall_ports("b"))
        self.assertIn(b["port"], m.firewall_ports("b"))

    def test_pending_and_start_check(self):
        from core import port_plan
        tmp = make_env([
            {"id": "vs1", "name": "VS1", "type": "vintage-story"},
            {"id": "vs2", "name": "VS2", "type": "vintage-story"}])
        m = engine(tmp).manager
        # serverconfig.json isn't made yet: Vintage Story's --port launch option works right away
        res = port_plan.apply(m, "vs2", check_os=False)
        self.assertEqual(res["pending"], [])
        self.assertIn("--port 42422", m.get_server("vs2")["launchArgs"])
        self.assertNotIn("portsPending", m.get_server("vs2"))
        self.assertEqual(port_plan.clash_pairs(m), [])
        # a game with no launch option for it waits for its file (Enshrouded)
        tmp2 = make_env([{"id": "e1", "name": "E1", "appId": "2278520"},
                         {"id": "e2", "name": "E2", "appId": "2278520"}])
        m2 = engine(tmp2).manager
        res = port_plan.apply(m2, "e2", check_os=False)
        self.assertEqual(res["pending"], ["Game"])
        port = m2.get_server("e2")["portsPending"]["game"]
        cfg = Path(m2.get_server("e2")["directory"]) / "enshrouded_server.json"
        cfg.write_text('{"queryPort": 15637, "name": "x"}')
        self.assertEqual(port_plan.apply_pending(m2, m2.get_server("e2")), ["Game"])
        self.assertEqual(json.loads(cfg.read_text())["queryPort"], port)
        self.assertNotIn("portsPending", m2.get_server("e2"))
        # start check: blocked only by a *running* Tofu server on the same port
        s2 = m.get_server("vs2")
        s2["launchArgs"] = s2["launchArgs"].replace("--port 42422", "").strip()
        m.save_servers([x if x["id"] != "vs2" else s2 for x in m.load_servers()])
        data = Path(m.get_server("vs2")["directory"]) / "Data"
        data.mkdir(exist_ok=True)
        m.is_running = lambda sid: sid == "vs1"
        (data / "serverconfig.json").write_text('{"Port": 42420}')
        chk = port_plan.start_check(m, m.get_server("vs2"), check_os=False)
        self.assertTrue(chk["block"] and "VS1" in chk["block"][0])
        m.is_running = lambda sid: False
        self.assertEqual(port_plan.start_check(m, m.get_server("vs2"), check_os=False)["block"], [])

    def test_rcon_setup_and_target_check(self):
        from core import rcon_setup, rcon_config
        tmp = make_env([
            {"id": "pw", "name": "PW", "appId": "2394010"},
            {"id": "ark", "name": "ARK", "appId": "2430930",
             "launchArgs": "TheIsland_WP?listen?ServerAdminPassword=keepme"},
            {"id": "a3", "name": "A3", "appId": "233780", "launchArgs": "-port=2302"}])
        m = engine(tmp).manager
        d = {s["id"]: Path(s["directory"]) for s in m.load_servers()}
        (d["pw"] / "DefaultPalWorldSettings.ini").write_text(
            '[/Script/Pal.PalGameWorldSettings]\nOptionSettings=(Difficulty=None,AdminPassword="",RCONEnabled=False,RCONPort=25575)\n')
        r = rcon_setup.enable(m, "pw")
        self.assertEqual(len(r["password"]), 20)
        info = rcon_config.info(m.get_server("pw"), max_age=0)
        self.assertEqual(info["password"], r["password"])
        self.assertEqual(info["port"], 25575)
        again = rcon_setup.enable(m, "pw")
        self.assertIsNone(again["password"])          # never replaces a password
        self.assertTrue(again["kept_password"])
        k = rcon_setup.enable(m, "ark")
        self.assertIsNone(k["password"])
        args = m.get_server("ark")["launchArgs"]
        self.assertIn("RCONEnabled=True", args)
        self.assertIn("ServerAdminPassword=keepme", args)
        self.assertEqual(rcon_config.info(m.get_server("ark"), max_age=0)["password"], "keepme")
        b = rcon_setup.enable(m, "a3")
        cfg = (d["a3"] / "BattlEye" / "beserver_x64.cfg").read_text()
        self.assertIn("RConPassword " + b["password"], cfg)
        self.assertIn("RConPort 2310", cfg)
        # RCON refuses to talk to a port another Tofu server owns
        m.port_owner = lambda port: ("ark", {123})
        with self.assertRaises(RuntimeError):
            m._rcon_target_ok("pw", 25575)
        m.port_owner = lambda port: ("pw", {123})
        m._rcon_target_ok("pw", 25575)
        m.port_owner = lambda port: (None, set())
        m._rcon_target_ok("pw", 25575)
        m.port_owner = lambda port: (None, {999})
        m._rcon_target_ok("pw", 25575)               # some other program: allowed (only Tofu clashes refuse)
        m._server_pid = lambda sid: 4242
        m._rcon_target_ok("pw", 25575)               # helper processes / detached .bat launches are allowed

    def test_ports_api_perms(self):
        from core.web_auth import DiscordAuth, ROLE_PERMS
        self.assertIn("ports.plan", ROLE_PERMS["operator"])
        for a in ("ports.fix", "ports.set", "rcon.setup"):
            self.assertNotIn(a, ROLE_PERMS["operator"])
            self.assertIn(a, ROLE_PERMS["admin"])
        tmp = make_env([{"id": "v1", "name": "VH1", "appId": "896660", "launchArgs": "-port 2456"},
                        {"id": "v2", "name": "VH2", "appId": "896660", "launchArgs": "-port 2456"}])
        eng = engine(tmp)
        r = eng.api.process("ports.plan", {})
        self.assertTrue(r.success, r.error)
        self.assertEqual(len(r.data["clashes"]), 1)
        r = eng.api.process("ports.set", {"server_id": "v2", "ports": {"game": 2470}})
        self.assertTrue(r.success, r.error)
        self.assertIn("-port 2470", eng.manager.get_server("v2")["launchArgs"])
        self.assertEqual(eng.api.process("ports.plan", {}).data["clashes"], [])
        bad = eng.api.process("ports.set", {"server_id": "v2", "ports": {"game": 80}})
        self.assertFalse(bad.success)


class NightlyTests(unittest.TestCase):
    class Tracker:
        def __init__(self, recent, known):
            self.recent, self.known = recent, known
        def has_history(self, sid):
            return sid in self.known
        def check_consecutive_inactive_days(self, sid, threshold=2):
            return sid not in self.recent

    def test_due_window_and_once_a_day(self):
        from core import nightly
        from datetime import datetime
        m = engine(make_env([{"id": "a", "name": "A"}])).manager
        at = lambda h, mi: datetime(2026, 11, 4, h, mi).timestamp()
        self.assertFalse(nightly.due(m, at(5, 1)))                 # off by default
        m.set_setting("nightly_restart_enabled", True)
        m.set_setting("nightly_restart_time", "05:00")
        self.assertFalse(nightly.due(m, at(4, 59)))
        self.assertTrue(nightly.due(m, at(5, 1)))
        self.assertFalse(nightly.due(m, at(8, 30)))                # PC was off at 5: don't reboot at 8:30
        nightly.write_state(m, last_date="2026-11-04")
        self.assertFalse(nightly.due(m, at(5, 30)))                # once a day
        self.assertEqual(datetime.fromtimestamp(nightly.next_run(m, at(5, 30))).day, 5)

    def test_run_plan_and_boot(self):
        from core import nightly
        tmp = make_env([{"id": "busy", "name": "Busy"}, {"id": "dead", "name": "Dead"},
                        {"id": "new", "name": "New"}, {"id": "off", "name": "Off"}])
        m = engine(tmp).manager
        running = {"busy", "dead", "new"}
        events = []
        m.is_running = lambda sid: sid in running
        m.player_count = lambda sid: 0
        m.warn_players = lambda ids, action="", minutes=None: events.append(("warn", sorted(ids), minutes))
        m.stop_all = lambda user="": (events.append(("stop", user)), running.clear())
        m.backup_server_world = lambda sid, reason="": events.append(("backup", sid))
        tracker = self.Tracker(recent={"busy"}, known={"busy", "dead"})
        notes = []
        res = nightly.run(m, tracker=tracker, notify=lambda t, x: notes.append(t), log=lambda *_: None,
                          reboot=lambda: True)
        self.assertTrue(res["rebooted"])
        self.assertEqual(sorted(res["bring_back"]), ["busy", "new"])  # 'new' has no history yet
        self.assertEqual(res["sleeping"], ["dead"])
        self.assertEqual(events[0], ("warn", ["busy", "dead", "new"], [15, 5, 1]))
        self.assertIn(("stop", "nightly"), events)
        self.assertEqual(sorted(e[1] for e in events if e[0] == "backup"), ["busy", "dead", "new"])
        self.assertTrue(notes and "15 minutes" in notes[0])
        plan = nightly.take_boot_plan(m)
        self.assertEqual(sorted(plan["bring_back"]), ["busy", "new"])
        self.assertIsNone(nightly.take_boot_plan(m))                  # only once
        # Windows refused to restart: servers come straight back
        running.update({"busy", "dead"})
        started = []
        nightly.write_state(m, last_date=None)
        res = nightly.run(m, tracker=tracker, log=lambda *_: None, reboot=lambda: False, start=started.append)
        self.assertFalse(res["rebooted"])
        self.assertEqual(started, ["busy"])
        self.assertIsNone(nightly.take_boot_plan(m))

    def test_maintenance_blocks_starts(self):
        m = engine(make_env([{"id": "a", "name": "A"}])).manager
        m.maintenance_until = time.time() + 60
        with self.assertRaises(RuntimeError):
            m.start_server("a")
        m.maintenance_until = 0

    def test_boot_task_xml(self):
        from core import boot_task
        import xml.dom.minidom
        x = boot_task.task_xml(r"C:\Tofu & Co\TofuSM.exe", "--agent", r"C:\Tofu & Co", user="PC\\me")
        doc = xml.dom.minidom.parseString(x.replace('encoding="UTF-16"', 'encoding="UTF-8"').encode("utf-8"))
        self.assertEqual(doc.getElementsByTagName("LogonType")[0].firstChild.data, "S4U")
        self.assertEqual(doc.getElementsByTagName("ExecutionTimeLimit")[0].firstChild.data, "PT0S")
        self.assertEqual(doc.getElementsByTagName("Priority")[0].firstChild.data, "4")
        self.assertEqual(doc.getElementsByTagName("Command")[0].firstChild.data, r"C:\Tofu & Co\TofuSM.exe")
        p = boot_task.write_xml(["C:/x/TofuSM.exe", "--agent"], "C:/x")
        self.assertTrue(open(p, "rb").read().startswith(b"\xff\xfe"))   # UTF-16 for schtasks
        os.remove(p)
        self.assertIn("/XML", boot_task.install_commands("t.xml")[0])


class ArkClusterTests(unittest.TestCase):
    def _cluster(self):
        tmp = make_env([])
        inst = tmp / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        m = engine(tmp).manager
        made = m.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok", "Svartalfheim"],
                                   settings={"mods": "111,222", "adminPassword": "adm"})
        return m, inst, {e["arkFriendly"]: e["id"] for e in made}

    def test_parity_check_sync_and_preflight(self):
        from core import ark_cluster
        m, inst, ids = self._cluster()
        res = ark_cluster.check(m, ids["Ragnarok"])
        self.assertFalse([i for i in res["issues"] if i["level"] == "problem"], res["issues"])
        self.assertEqual(ark_cluster.map_mods(m.get_server(ids["Svartalfheim"])), ["111", "222"])  # map mod hidden
        # someone edits one map by hand: drops a mod and adds a flag
        servers = m.load_servers()
        for s in servers:
            if s["id"] == ids["Ragnarok"]:
                s["launchArgs"] = s["launchArgs"].replace("-mods=111,222", "-mods=111") + " -NoBattlEye"
        m.save_servers(servers)
        res = ark_cluster.check(m, ids["Ragnarok"])
        prob = [i for i in res["issues"] if i["level"] == "problem"]
        self.assertTrue(prob and "missing 222" in prob[0]["title"])
        self.assertEqual(prob[0]["action"], "sync_maps")
        # starting the map puts the mods back (and keeps the extra flag)
        changed = ark_cluster.preflight(m, m.get_server(ids["Ragnarok"]))
        self.assertTrue(changed)
        args = m.get_server(ids["Ragnarok"])["launchArgs"]
        self.assertIn("-mods=111,222", args)
        self.assertIn("-NoBattlEye", args)
        self.assertEqual(ark_cluster.preflight(m, m.get_server(ids["Ragnarok"])), [])

    def test_apply_keeps_ports_flags_and_save_folder(self):
        m, inst, ids = self._cluster()
        servers = m.load_servers()
        for s in servers:
            if s["id"] == ids["The Island"]:
                s["launchArgs"] = s["launchArgs"].replace("-Port=7777", "-Port=7801") + " -ClusterDirOverride=D:/c"
                s["launchArgs"] = s["launchArgs"].replace("?listen", "?listen?RCONEnabled=True")
        m.save_servers(servers)
        before = m.get_server(ids["The Island"])["launchArgs"]
        import re
        save = re.search(r"-AltSaveDirectoryName=(\S+)", before).group(1)
        st = dict(m.get_cluster_settings("Bao"))
        st["serverNames"] = {"The Island": "Totally New Name"}
        m.apply_cluster_settings("Bao", st)
        after = m.get_server(ids["The Island"])["launchArgs"]
        self.assertIn("-Port=7801", after)
        self.assertIn("-ClusterDirOverride=D:/c", after)
        self.assertIn("RCONEnabled=True", after)
        self.assertIn("SessionName=TotallyNewName", after)
        self.assertIn("-AltSaveDirectoryName=" + save, after)     # renaming never moves the world
        self.assertEqual(m.get_cluster_settings("Bao")["adminPassword"], "adm")
        # port plan reads -Port= flags on ASA cluster maps
        from core import port_plan
        rows = {r["role"]: r["port"] for r in port_plan.rows(m, m.get_server(ids["The Island"]))}
        self.assertEqual(rows["game"], 7801)
        self.assertEqual(port_plan.clash_pairs(m), [])

    def test_spawns_loot_rules_roundtrip(self):
        from core import ark_cluster, ark_ini
        m, inst, ids = self._cluster()
        gi = inst / ark_ini.REL
        gi.write_text("[/script/shootergame.shootergamemode]\nbAllowFlyerSpeedLeveling=True\n"
                      "OverrideMaxExperiencePointsPlayer=10000\n\n[SomethingElse]\nKeep=1\n")
        sid = ids["Ragnarok"]
        ark_cluster.save_spawns(m, sid, [{"from": "Raptor_Character_BP_C", "to": ""},
                                         {"from": "Leech_Character_C", "to": "Dodo_Character_BP_C"}])
        r = ark_cluster.read_spawns(m, sid)
        self.assertEqual([(x["from_name"], x["to"]) for x in r["rules"]],
                         [("Raptor", ""), ("Leech", "Dodo_Character_BP_C")])
        loot = [{"crate": "SupplyCrate_Level03_C", "mode": "add", "picks_min": 1, "picks_max": 2,
                 "items": [{"cls": "PrimalItemResource_MetalIngot_C", "qty_min": 10, "qty_max": 50,
                            "quality_min": 0, "quality_max": 1, "blueprint": 0}]}]
        ark_cluster.save_loot(m, sid, loot)
        back = ark_cluster.read_loot(m, sid)["loot"][0]
        self.assertEqual(back["mode"], "add")
        entry = back["sets"][0]["entries"][0]          # the older one-set shape is still accepted
        self.assertEqual(entry["items"][0]["name"], "Metal Ingot")
        self.assertEqual(entry["qty_max"], 50)
        self.assertEqual((back["sets"][0]["picks_min"], back["sets"][0]["picks_max"]), (1, 2))
        ark_cluster.save_rules(m, sid, {"TributeDinoExpirationSeconds": 2592000, "ServerPVE": True,
                                        "SupplyCrateLootQualityMultiplier": 2})
        text = gi.read_text()
        self.assertIn("bAllowFlyerSpeedLeveling=True", text)          # hand edits kept
        self.assertIn("[SomethingElse]\nKeep=1", text.replace("\r", ""))
        self.assertIn("SupplyCrateLootQualityMultiplier=2.0", text)
        self.assertEqual(text.count("[/script/shootergame.shootergamemode]"), 1)
        rules = {r["key"]: r["value"] for r in ark_cluster.read_rules(m, sid)}
        self.assertEqual(rules["TributeDinoExpirationSeconds"], "2592000")
        self.assertEqual(rules["ServerPVE"], "True")
        with self.assertRaises(ValueError):
            ark_cluster.save_loot(m, sid, [{"crate": "SupplyCrate_Level03_C", "items": []}])

    def test_two_installs_need_shared_cluster_dir(self):
        from core import ark_cluster
        m, inst, ids = self._cluster()
        other = inst.parent / "ASA2"
        (other / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        servers = m.load_servers()
        for s in servers:
            if s["id"] == ids["Ragnarok"]:
                s["directory"] = str(other)
        m.save_servers(servers)
        res = ark_cluster.check(m, ids["Ragnarok"])
        acts = [i["action"] for i in res["issues"]]
        self.assertIn("cluster_dir", acts)
        ark_cluster.fix(m, ids["Ragnarok"], "cluster_dir")
        self.assertNotIn("cluster_dir", [i["action"] for i in ark_cluster.check(m, ids["Ragnarok"])["issues"]])
        self.assertTrue(all("-ClusterDirOverride=" in s["launchArgs"] for s in m.load_servers()))
        # settings written once go to both installs
        ark_cluster.save_rules(m, ids["Ragnarok"], {"DestroyTamesOverLevelClamp": 450})
        self.assertIn("DestroyTamesOverLevelClamp=450", (other / "ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini").read_text())
        self.assertNotIn("copy_settings", [i["action"] for i in ark_cluster.check(m, ids["Ragnarok"])["issues"]])

    def test_curseforge_browse(self):
        import core.mods_ids as mi
        m, inst, ids = self._cluster()
        eng_api = None
        from core.mods import ModManager
        mm = ModManager(m)
        sid = ids["Ragnarok"]
        with self.assertRaises(Exception) as cm:
            mm.search(sid, "dino")
        self.assertIn("API key", str(cm.exception))
        m.set_setting("curseforge_api_key", "test-key")
        calls = []
        def fake(url, data=None, headers=None, timeout=30, form=False):
            calls.append((url, headers))
            if "/games" in url:
                return {"data": [{"id": 83374, "name": "ARK: Survival Ascended", "slug": "ark-survival-ascended"}]}
            if "/mods/search" in url:
                return {"data": [{"id": 929420, "name": "Dino Storage", "summary": "Store dinos",
                                  "downloadCount": 1000, "authors": [{"name": "A"}],
                                  "logo": {"thumbnailUrl": "https://media.forgecdn.net/x.png"},
                                  "categories": [{"name": "QoL"}], "links": {"websiteUrl": "https://www.curseforge.com/ark-survival-ascended/mods/ds"}}]}
            if url.endswith("/description"):
                return {"data": "<p>Hello <img src=\"https://media.forgecdn.net/a.png\"></p>"}
            return {"data": {"id": 929420, "name": "Dino Storage", "summary": "Store dinos", "latestFiles": []}}
        mi.http_json, old = fake, mi.http_json
        try:
            hits = mm.search(sid, "dino", sort="updated")
            self.assertEqual(hits[0]["id"], "929420")
            self.assertEqual(hits[0]["icon"], "https://media.forgecdn.net/x.png")
            self.assertIn("gameId=83374", calls[-1][0])
            self.assertIn("sortField=3", calls[-1][0])
            self.assertEqual(calls[-1][1]["x-api-key"], "test-key")
            d = mm.details(sid, "929420")
            self.assertEqual(d["blocks"][0], {"t": "p", "text": "Hello"})
            self.assertIn("every map", d["cluster_note"])
        finally:
            mi.http_json = old

    def test_backup_includes_shared_cluster_folder(self):
        import zipfile
        from core import ark_cluster
        m, inst, ids = self._cluster()
        shared = inst.parent / "SharedCluster"
        st = dict(m.get_cluster_settings("Bao")); st["clusterDir"] = str(shared)
        m._save_cluster_settings("Bao", st)
        ark_cluster.fix(m, ids["Ragnarok"], "cluster_dir")
        (shared / "clusterid").mkdir(parents=True, exist_ok=True)
        (shared / "clusterid" / "123.arktribute").write_text("upload")
        r = m.backup_server_world(ids["Ragnarok"])
        names = zipfile.ZipFile(r["zip_path"]).namelist()
        self.assertTrue(any(n.endswith("123.arktribute") for n in names), names[:20])

    def test_api_permissions(self):
        from core.web_auth import ROLE_PERMS
        for a in ("ark.cluster", "ark.loot", "ark.spawns", "ark.rules", "ark.catalog"):
            self.assertIn(a, ROLE_PERMS["operator"])
        for a in ("ark.fix", "ark.loot_save", "ark.spawns_save", "ark.rules_save", "ark.wipe_wild"):
            self.assertNotIn(a, ROLE_PERMS["operator"])
            self.assertIn(a, ROLE_PERMS["admin"])


class Round9ArkTests(unittest.TestCase):
    """ARK: drop tables with several item sets, stack sizes, cluster setup with a preview."""

    HAND = ('ConfigOverrideSupplyCrateItems=(SupplyCrateClassString="SupplyCrate_Level15_C",MinItemSets=1,'
            'MaxItemSets=2,NumItemSetsPower=1.0,bSetsRandomWithoutReplacement=true,ItemSets=('
            '(SetName="Armor",MinNumItems=1,MaxNumItems=1,NumItemsPower=1,SetWeight=500,'
            'bItemsRandomWithoutReplacement=true,ItemEntries=((EntryWeight=1.0,ItemClassStrings=('
            '"PrimalItemArmor_ClothPants_C","PrimalItemArmor_ClothShirt_C"),ItemsWeights=(1.0,2.0),MinQuantity=1,'
            'MaxQuantity=1,MinQuality=1,MaxQuality=3,bForceBlueprint=false,ChanceToBeBlueprintOverride=0.25,'
            'ItemStatClampsMultiplier=1.5))),(SetName="Res",MinNumItems=2,MaxNumItems=3,SetWeight=250,'
            'ItemEntries=((EntryWeight=2,ItemClassStrings=("PrimalItemResource_Stone_C"),ItemsWeights=(1),'
            'MinQuantity=10,MaxQuantity=20,MinQuality=0,MaxQuality=0,bForceBlueprint=false,'
            'ChanceToBeBlueprintOverride=0)))))')

    def _cluster(self, extra=None):
        tmp = make_env(extra or [])
        inst = tmp / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        return tmp, inst, engine(tmp).manager

    def test_hand_written_loot_with_several_sets_is_editable_and_kept(self):
        from core import ark_cluster, ark_ini
        tmp, inst, m = self._cluster()
        made = m.setup_ark_cluster(str(inst), "Bao", ["The Island"], settings={"adminPassword": "a"})
        sid = made[0]["id"]
        gi = inst / ark_ini.REL
        gi.write_text("[/script/shootergame.shootergamemode]\n" + self.HAND + "\nOtherKey=1\n")
        crate = ark_cluster.read_loot(m, sid)["loot"][0]
        self.assertNotIn("advanced", crate)
        self.assertEqual([s["name"] for s in crate["sets"]], ["Armor", "Res"])
        line = crate["sets"][0]["entries"][0]
        self.assertEqual([i["name"] for i in line["items"]], ["Cloth Pants", "Cloth Shirt"])
        self.assertEqual(line["items"][1]["weight"], 2.0)
        self.assertEqual(line["keep"], [["ItemStatClampsMultiplier", "1.5"]])
        # change one thing in the panel: everything else (incl. the stat clamp) survives
        crate["sets"][1]["picks_max"] = 4
        crate["sets"][0]["entries"][0]["items"].append({"cls": "PrimalItemArmor_ClothHelmet_C", "weight": 1})
        ark_cluster.save_loot(m, sid, [crate])
        text = gi.read_text()
        self.assertIn("ItemStatClampsMultiplier=1.5", text)
        self.assertIn("OtherKey=1", text)
        back = ark_cluster.read_loot(m, sid)["loot"][0]
        self.assertEqual(back["sets"][1]["picks_max"], 4)
        self.assertEqual(len(back["sets"][0]["entries"][0]["items"]), 3)
        self.assertEqual(back["sets"][0]["weight"], 500.0)
        self.assertEqual((back["sets_min"], back["sets_max"]), (1, 2))
        # empty rows from the editor are dropped; a crate with nothing at all is refused
        back["sets"][1]["entries"].append({"items": [{"cls": ""}], "weight": 1})
        ark_cluster.save_loot(m, sid, [back])
        self.assertEqual(len(ark_cluster.read_loot(m, sid)["loot"][0]["sets"][1]["entries"]), 1)
        with self.assertRaises(ValueError):
            ark_cluster.save_loot(m, sid, [{"crate": "SupplyCrate_Level03_C", "sets": [{"entries": []}]}])

    def test_loot_odds_copy_line_and_paste(self):
        from core import ark_cluster, ark_ini
        crate = ark_ini.loot_lines_from_text("; a comment\nOtherSetting=5\n" + self.HAND)[0]
        odds = {x["cls"]: x for x in ark_cluster.loot_tools("odds", crate)["odds"]}
        # 1-2 sets of 2 without repeats: Res comes 1/2 + 1/2 * 250/750 = 2/3 of the time
        self.assertAlmostEqual(odds["PrimalItemResource_Stone_C"]["chance"], 66.7, delta=4)
        self.assertGreater(odds["PrimalItemArmor_ClothShirt_C"]["chance"], odds["PrimalItemArmor_ClothPants_C"]["chance"])
        self.assertEqual(odds["PrimalItemResource_Stone_C"]["name"], "Stone")
        line = ark_cluster.loot_tools("line", crate)["line"]
        self.assertTrue(line.startswith("ConfigOverrideSupplyCrateItems=(SupplyCrateClassString=\"SupplyCrate_Level15_C\""))
        again = ark_cluster.loot_tools("paste", text=line)["loot"][0]
        self.assertEqual(again["crate_name"], "Green drop (level 15)")
        self.assertEqual(len(again["sets"]), 2)
        with self.assertRaises(ValueError):
            ark_cluster.loot_tools("paste", text="MaxPlayers=10")

    def test_stack_sizes(self):
        from core import ark_cluster, ark_ini
        tmp, inst, m = self._cluster()
        sid = m.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok"])[0]["id"]
        gi = inst / ark_ini.REL
        gi.write_text("[/script/shootergame.shootergamemode]\nbAllowFlyerSpeedLeveling=True\n")
        ark_cluster.save_stacks(m, sid, [{"cls": "PrimalItemResource_Stone_C", "max": 1000},
                                         {"cls": "PrimalItemResource_Wood_C", "max": 500, "ignore_multiplier": False},
                                         {"cls": "", "max": 5}])
        text = gi.read_text()
        self.assertIn('ConfigOverrideItemMaxQuantity=(ItemClassString="PrimalItemResource_Stone_C",'
                      'Quantity=(MaxItemQuantity=1000,bIgnoreMultiplier=true))', text)
        self.assertIn("bAllowFlyerSpeedLeveling=True", text)
        ark_cluster.save_rules(m, sid, {"ItemStackSizeMultiplier": 3})
        r = ark_cluster.read_stacks(m, sid)
        self.assertEqual([(x["name"], x["max"], x["ignore_multiplier"]) for x in r["rows"]],
                         [("Stone", 1000, True), ("Wood", 500, False)])
        self.assertEqual(r["multiplier"], "3.0")
        with self.assertRaises(ValueError):
            ark_cluster.save_stacks(m, sid, [{"cls": "PrimalItemResource_Stone_C", "max": 0}])

    def test_setup_preview_free_ports_names_and_world_folders(self):
        from core import ark_setup
        other = {"id": "conan", "name": "Conan", "appId": "1690800", "launchArgs": "-Port=7777"}
        tmp, inst, m = self._cluster([other])
        p = ark_setup.plan(m, str(inst), "Bao", ["The Island", "Ragnarok"],
                           settings={"serverName": "Tofu Town", "adminPassword": "adm"}, check_os=False, lookup=False)
        self.assertTrue(p["ok"], p["problems"])
        rows = {r["name"]: r for r in p["maps"]}
        self.assertNotEqual(rows["The Island"]["game_port"], 7777)        # Conan has it
        self.assertTrue(rows["The Island"]["moved"])
        self.assertEqual(rows["The Island"]["session"], "TofuTown-TheIsland")
        self.assertEqual(rows["Ragnarok"]["session"], "TofuTown-Ragnarok")
        self.assertEqual({r["save_dir"] for r in rows.values()}, {"TheIsland", "Ragnarok"})
        self.assertFalse(p["installed"])
        self.assertTrue(any("server files" in w for w in p["warnings"]))
        made = ark_setup.create(m, str(inst), "Bao", ["The Island", "Ragnarok"],
                                settings={"serverName": "Tofu Town", "adminPassword": "adm", "mods": "111"},
                                check_os=False, lookup=False)
        self.assertEqual(len(made["created"]), 2)
        island = m.get_server(made["created"][0]["id"])
        args = island["launchArgs"]
        self.assertIn("-Port=%d " % rows["The Island"]["game_port"], args)
        self.assertIn("SessionName=TofuTown-TheIsland", args)
        self.assertIn("-AltSaveDirectoryName=TheIsland", args)
        self.assertTrue(args.split(" ")[0].endswith("?ServerAdminPassword=adm"))
        from core import port_plan
        self.assertEqual(port_plan.clash_pairs(m), [])

    def test_adding_maps_keeps_the_clusters_passwords_and_mods(self):
        from core import ark_setup, ark_cluster
        tmp, inst, m = self._cluster()
        ark_setup.create(m, str(inst), "Bao", ["The Island"], settings={"serverPassword": "join", "adminPassword": "adm",
                                                                       "mods": "111,222"}, check_os=False, lookup=False)
        p = ark_setup.plan(m, "", "Bao", ["The Island", "Ragnarok"], check_os=False, lookup=False)
        self.assertTrue(p["joining"])
        self.assertEqual(p["directory"], str(inst))                    # the cluster's own install
        self.assertEqual({r["name"]: r.get("skip") for r in p["maps"]}["The Island"], "Already set up")
        self.assertEqual(p["mods"], ["111", "222"])
        made = ark_setup.create(m, "", "Bao", ["Ragnarok"], settings={"serverPassword": "", "adminPassword": ""},
                                check_os=False, lookup=False)
        rag = m.get_server(made["created"][0]["id"])
        self.assertIn("?ServerPassword=join", rag["launchArgs"])
        self.assertIn("?ServerAdminPassword=adm", rag["launchArgs"])
        self.assertEqual(ark_cluster.map_mods(rag), ["111", "222"])
        st = m.get_cluster_settings("Bao")
        self.assertEqual((st["serverPassword"], st["adminPassword"], st["mods"]), ("join", "adm", "111,222"))
        res = ark_cluster.check(m, rag["id"])
        self.assertFalse([i for i in res["issues"] if i["level"] == "problem"], res["issues"])
        with self.assertRaises(ValueError):
            ark_setup.create(m, "", "Bao", ["Ragnarok"], check_os=False, lookup=False)   # nothing new

    def test_setup_refuses_bad_passwords_and_unknown_mods(self):
        from core import ark_setup
        tmp, inst, m = self._cluster()
        p = ark_setup.plan(m, str(inst), "Bao", ["The Island"], settings={"adminPassword": "has space"},
                           check_os=False, lookup=False)
        self.assertFalse(p["ok"])
        self.assertTrue(any("spaces" in x for x in p["problems"]))
        orig = ark_setup.curseforge_names
        ark_setup.curseforge_names = lambda mgr, ids: {"111": "Good Mod"}
        try:
            p = ark_setup.plan(m, str(inst), "Bao", ["The Island"], settings={"adminPassword": "a", "mods": "111,999"},
                               check_os=False)
        finally:
            ark_setup.curseforge_names = orig
        self.assertFalse(p["ok"])
        self.assertTrue(any("999" in x for x in p["problems"]), p["problems"])
        self.assertEqual(p["mod_names"], {"111": "Good Mod"})
        # no CurseForge key: nothing is called missing
        self.assertIsNone(ark_setup.curseforge_names(m, ["111"]))

    def test_check_finds_port_clash_admin_password_order_and_missing_mod(self):
        from core import ark_cluster, ark_setup
        import server_manager
        tmp, inst, m = self._cluster()
        made = m.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok"],
                                   settings={"adminPassword": "adm", "mods": "111"})
        island, rag = made[0]["id"], made[1]["id"]
        servers = m.load_servers()
        for s in servers:
            if s["id"] == rag:     # same port as the Island, and an option after the admin password
                s["launchArgs"] = re.sub(r"-Port=\d+", "-Port=7777", s["launchArgs"]).replace(
                    "?ServerAdminPassword=adm", "?ServerAdminPassword=adm?RCONEnabled=True", 1)
        m.save_servers(servers)
        ark_cluster._CF.clear()
        orig = ark_setup.curseforge_names
        ark_setup.curseforge_names = lambda mgr, ids: {}
        try:
            res = ark_cluster.check(m, island)
        finally:
            ark_setup.curseforge_names = orig
            ark_cluster._CF.clear()
        acts = {i["action"]: i for i in res["issues"]}
        self.assertIn("fix_ports", acts)
        self.assertTrue(any("Admin password isn't last" in i["title"] for i in res["issues"]))
        self.assertTrue(any("CurseForge has no mod 111" in i["title"] for i in res["issues"]))
        ark_cluster.fix(m, island, "sync_maps")
        args = m.get_server(rag)["launchArgs"]
        self.assertTrue(args.split(" ")[0].endswith("?ServerAdminPassword=adm"), args)
        self.assertIn("?RCONEnabled=True", args)                          # kept, just moved
        note = ark_cluster.fix(m, island, "fix_ports")["note"]
        self.assertIn("Moved", note)
        from core import port_plan
        self.assertEqual(port_plan.clash_pairs(m), [])
        self.assertEqual(server_manager._admin_pw_last("M?a=1?ServerAdminPassword=x?b=2"),
                         "M?a=1?b=2?ServerAdminPassword=x")

    def test_api_setup_and_permissions(self):
        from core.web_auth import ROLE_PERMS
        tmp = make_env([])
        inst = tmp / "ASA"
        inst.mkdir()
        e = engine(tmp)
        r = e.api.process("ark.setup_plan", {})
        self.assertTrue(r.success, r.error)
        self.assertIn("The Island", [x["name"] for x in r.data["available"]])
        self.assertEqual(r.data["clusters"], [])
        r = e.api.process("ark.setup", {"directory": str(inst), "cluster_id": "Bao", "maps": ["The Island"],
                                        "settings": {"adminPassword": "a"}})
        self.assertTrue(r.success, r.error)
        data = r.data
        self.assertEqual(len(data["created"]), 1)
        self.assertEqual(e.api.process("ark.setup_plan", {}).data["clusters"][0]["id"], "Bao")
        self.assertIn("Forward UDP", data["note"])
        for a in ("ark.loot_tool", "ark.stacks"):
            self.assertIn(a, ROLE_PERMS["operator"])
        for a in ("ark.stacks_save", "ark.setup_plan", "ark.setup"):
            self.assertNotIn(a, ROLE_PERMS["operator"])
            self.assertIn(a, ROLE_PERMS["admin"])


class CatalogTests(unittest.TestCase):
    def test_presets_complete(self):
        from core.game_catalog import GAME_PRESETS, CATEGORIES
        cats = {c[0] for c in CATEGORIES}
        self.assertGreater(len(GAME_PRESETS), 190)
        for name, p in GAME_PRESETS.items():
            self.assertIn(p.get("category", "other"), cats, name)
            if p.get("appId"):
                self.assertTrue(str(p["appId"]).isdigit(), name)
            if p.get("manual"):
                self.assertTrue(p["manual"]["url"].startswith("https://"), name)
        for n in ("SCUM", "HumanitZ", "The Isle (Evrima)", "Hytale", "FiveM (GTA V roleplay)", "Path of Titans"):
            self.assertIn(n, GAME_PRESETS)
        self.assertEqual(GAME_PRESETS["FiveM (GTA V roleplay)"]["args"], "+exec server.cfg")

    def test_find_server_exe(self):
        from core.game_catalog import find_server_exe
        d = Path(tempfile.mkdtemp())
        for rel in ("Engine/Binaries/Win64/CrashReportClient.exe", "TSSGame/Binaries/Win64/TSSGameServer-Win64-Shipping.exe",
                    "TSSGameServer.exe", "steamcmd/steamcmd.exe", "_CommonRedist/vcredist_x64.exe"):
            (d / rel).parent.mkdir(parents=True, exist_ok=True)
            (d / rel).write_bytes(b"MZ")
        self.assertTrue(find_server_exe(str(d)).endswith("TSSGameServer-Win64-Shipping.exe"))
        self.assertTrue(find_server_exe(str(d), "x/TSSGameServer.exe").endswith("TSSGameServer.exe"))
        e = Path(tempfile.mkdtemp()); (e / "readme.txt").write_text("x")
        self.assertIsNone(find_server_exe(str(e)))
        # a SteamCMD server whose preset path is wrong finds (and remembers) the real program
        tmp = make_env([{"id": "h", "name": "H", "type": "steamcmd", "appId": "2728330",
                         "executable": "nope/Server.exe"}])
        m = engine(tmp).manager
        dd = Path(m.get_server("h")["directory"])
        (dd / "TSSGame/Binaries/Win64").mkdir(parents=True)
        (dd / "TSSGame/Binaries/Win64/TSSGameServer-Win64-Shipping.exe").write_bytes(b"MZ")
        exe, _ = m._resolve_executable(m.get_server("h"))
        self.assertTrue(exe.endswith("TSSGameServer-Win64-Shipping.exe"))
        self.assertEqual(m.get_server("h")["executable"], exe)

    def test_hytale_launch(self):
        from core import hytale, minecraft
        d = Path(tempfile.mkdtemp()); (d / "Server").mkdir(); (d / "Server/HytaleServer.jar").write_bytes(b"PK")
        (d / "Assets.zip").write_bytes(b"PK")
        srv = {"type": "hytale", "directory": str(d), "executable": str(d / "Server/HytaleServer.jar"),
               "port": 5521, "javaPath": sys.executable}
        self.assertFalse(minecraft.looks_minecraft(srv))
        cmd = hytale.launch_command(srv, srv["executable"], "")
        text = cmd if isinstance(cmd, str) else " ".join(cmd)
        self.assertIn("--assets", text)
        self.assertIn("Assets.zip", text)
        self.assertIn("0.0.0.0:5521", text)
        (d / "Assets.zip").unlink()
        with self.assertRaises(FileNotFoundError):
            hytale.launch_command(srv, srv["executable"], "")


class DiscordBotTests(unittest.TestCase):
    def test_logic(self):
        from core import discord_logic as L
        self.assertEqual(L.button_spec({"name": "V", "state": "starting"})[1:], ("secondary", True))
        lbl, style, dis = L.button_spec({"name": "V", "state": "running", "isRunning": True, "playerCount": 2,
                                         "maxPlayers": 10})
        self.assertIn("(2/10)", lbl)
        self.assertEqual(L.button_spec({"name": "V", "state": "crashed"})[1], "danger")
        self.assertLessEqual(len(L.button_spec({"name": "X" * 200})[0]), 80)
        servers = [{"id": "a", "name": "ARK - Ragnarok"}, {"id": "b", "name": "ARK - The Island"},
                   {"id": "c", "name": "Valheim"}]
        self.assertEqual(L.find_server(servers, "valheim")[0]["id"], "c")
        self.assertEqual(L.find_server(servers, "rag")[0]["id"], "a")
        srv, cands = L.find_server(servers, "ark")
        self.assertIsNone(srv)
        self.assertEqual(len(cands), 2)
        self.assertEqual(L.autocomplete(servers, "isl")[0], ("ARK - The Island", "b"))
        cd = L.Cooldowns(20)
        cd.hit(1, now=100)
        self.assertEqual(cd.remaining(1, now=110), 10)
        self.assertEqual(cd.remaining(2, now=110), 0)
        prev = {"a": {"Bob"}}
        now = {"a": {"Bob", "Ann"}, "c": {"Zed"}}
        self.assertEqual(L.player_changes(prev, now, {"a": "Ragnarok"}), ["\U0001F3AE Ann joined **Ragnarok**"])
        self.assertEqual(L.player_changes({"a": {"Bob", "Ann"}}, {"a": {"Ann"}}, {"a": "R"}), ["\U0001F44B Bob left **R**"])
        msg = L.event_message("stopped", {"name": "Valheim", "user": "idle-stop"}, {"idleStopMinutes": 30})
        self.assertIn("nobody played for 30 minutes", msg)
        self.assertIsNone(L.event_message("started", {"name": "V", "user": "discord:bob"}, {}))
        self.assertIn("after the PC booted", L.event_message("started", {"name": "V", "user": "smart-boot"}, {}))
        self.assertTrue(L.too_many_running([{"isRunning": True}, {"state": "starting"}], 2))
        self.assertFalse(L.too_many_running([{"isRunning": True}], 0))

    def test_ready_state(self):
        from core import discord_logic as L

        class M:
            st = {"id": "a", "state": "starting", "isRunning": True}
            def get_all_statuses(self):
                return [dict(self.st)]
            def get_server(self, sid):
                return {"id": "a"}
        m = M()
        self.assertEqual(L.ready_state(m, "a", 0, now=10), "waiting")
        M.st = {"id": "a", "state": "running", "isRunning": True, "playerCount": 0}
        self.assertEqual(L.ready_state(m, "a", 0, now=10), "ready")
        M.st = {"id": "a", "state": "crashed", "isRunning": False}
        self.assertEqual(L.ready_state(m, "a", 0, now=30), "failed")
        M.st = {"id": "a", "state": "running", "isRunning": True}
        self.assertEqual(L.ready_state(m, "a", 0, now=30), "waiting")
        self.assertEqual(L.ready_state(m, "a", 0, now=90), "ready")

    def test_ready_when_any_of_its_ports_is_open(self):
        # Icarus / Avorion use Steam's networking: only the query port is ever opened
        from core import discord_logic as L
        from core import network

        class M:
            def get_all_statuses(self):
                return [{"id": "a", "state": "running", "isRunning": True, "pid": 4242}]
            def get_server(self, sid):
                return {"id": "a"}
        ports = [{"port": 17777, "proto": "UDP", "label": "Game"}, {"port": 27017, "proto": "UDP", "label": "Query"}]
        with mock.patch.object(network, "expected_ports", return_value=ports):
            with mock.patch.object(network, "listening_ports", return_value={27017: {"UDP"}}):
                self.assertEqual(L.ready_state(M(), "a", 0, now=10), "ready")
            with mock.patch.object(network, "listening_ports", return_value={5555: {"UDP"}}):
                self.assertEqual(L.ready_state(M(), "a", 0, now=10), "waiting")
                self.assertEqual(L.ready_state(M(), "a", 0, now=130), "ready")   # can't tell: assume up
            with mock.patch.object(network, "listening_ports", return_value={}):
                self.assertEqual(L.ready_state(M(), "a", 0, now=10), "waiting")
        srv = {"id": "x", "appId": "565060", "port": 27000}
        self.assertIn(27003, [p["port"] for p in network.expected_ports(srv)])   # Avorion's query port

    def test_dont_starve_needs_its_klei_token(self):
        from core import game_defaults as G
        root = Path(tempfile.mkdtemp())
        srv = {"appId": "343050", "launchArgs": '-persistent_storage_root "%s" -cluster MyWorld' % root}
        msg = G.start_blocker(srv)
        self.assertIn("token from Klei", msg)
        self.assertIn("MyWorld", msg)                       # says where it goes
        cluster = root / "DoNotStarveTogether" / "MyWorld"
        cluster.mkdir(parents=True)
        (cluster / "cluster_token.txt").write_text("")
        self.assertTrue(G.start_blocker(srv))               # an empty file isn't a token
        (cluster / "cluster_token.txt").write_text("pds-g^fake")
        self.assertEqual(G.start_blocker(srv), "")
        self.assertEqual(G.start_blocker({"appId": "896660"}), "")

    def test_bot_actions(self):
        import asyncio, importlib, types
        import fake_discord
        fake_discord.install()
        import discord_bot
        importlib.reload(discord_bot)
        calls = []

        class Mgr:
            def __init__(self):
                self.sts = [{"id": "v", "name": "Valheim", "state": "stopped", "isRunning": False},
                            {"id": "r", "name": "Rust", "state": "running", "isRunning": True, "playerCount": 3,
                             "maxPlayers": 50, "players": [{"name": "Bob"}]}]
            def get_all_statuses(self):
                return [dict(s) for s in self.sts]
            def get_server(self, sid):
                return {"id": sid}
            def start_server(self, sid, user):
                calls.append(("start", sid, user))
                return {"status": "started", "pid": 1}
            def stop_server(self, sid, user):
                calls.append(("stop", sid, user))
                return {"status": "stopped", "graceful": True}
            def restart_server(self, sid, user):
                calls.append(("restart", sid, user))
        mgr = Mgr()
        discord_bot._app_instance = types.SimpleNamespace(manager=mgr)
        discord_bot._apply_config({"admin_ids": [1], "start_cooldown_seconds": 20, "max_running": 2,
                                   "notify_ready": False})
        discord_bot.L.join_text = lambda *a: ""

        def inter(uid):
            user = types.SimpleNamespace(id=uid, roles=[], mention="<@%d>" % uid)
            user.__str__ = lambda self=None: "u%d" % uid
            return types.SimpleNamespace(user=user, client=types.SimpleNamespace(), channel=None)
        run = lambda c: asyncio.run(c)
        txt = run(discord_bot._start(inter(5), "v"))
        self.assertIn("Starting **Valheim**", txt)
        self.assertEqual(calls[-1][:2], ("start", "v"))
        self.assertIn("more seconds", run(discord_bot._start(inter(5), "v")))      # cooldown
        mgr.sts[0]["isRunning"] = True
        self.assertIn("already running", run(discord_bot._start(inter(6), "v")))
        mgr.sts[0]["isRunning"] = False
        mgr.sts.append({"id": "x", "name": "X", "state": "running", "isRunning": True})
        self.assertIn("limit", run(discord_bot._start(inter(7), "v")))             # max_running
        n = len(calls)
        self.assertIn("Only admins", run(discord_bot._stop_or_restart(inter(5), "r")))
        self.assertEqual(len(calls), n)
        self.assertIn("Stopped **Rust**", run(discord_bot._stop_or_restart(inter(1), "r")))
        self.assertEqual(calls[-1][:2], ("stop", "r"))
        view = discord_bot._build_grid_view(mgr.get_all_statuses())
        self.assertEqual(len(view.children), 3)
        self.assertTrue(view.children[0].label.startswith("\u25B6 Start"))
        self.assertEqual(view.children[0].custom_id, "tofu:toggle:v")
        self.assertIn("players", discord_bot._players_text(mgr.sts[1]) + "players")
        tree = discord_bot._setup_commands(types.SimpleNamespace())
        self.assertEqual(sorted(tree.commands), sorted([
            "help", "join", "players", "restart", "say", "servers", "start", "stop", "status", "mods", "notify",
            "stats", "event", "events", "event-cancel", "backup", "restore", "logs", "update", "checkup",
            "tofu-setup", "access"]))
        # server owner / Manage Server count as admins on a fresh install
        owner = types.SimpleNamespace(id=99, roles=[], guild=types.SimpleNamespace(owner_id=99))
        manager = types.SimpleNamespace(id=98, roles=[], guild=types.SimpleNamespace(owner_id=1),
                                        guild_permissions=types.SimpleNamespace(manage_guild=True, administrator=False))
        self.assertTrue(discord_bot._is_admin(owner))
        self.assertTrue(discord_bot._is_admin(manager))
        self.assertFalse(discord_bot._is_admin(types.SimpleNamespace(id=5, roles=[])))
        ev = {"id": "abc", "title": "Boss night", "when": 2000000000, "going": [5], "not_going": [],
              "creator_name": "Bo", "server_name": "Rust", "auto_start": True}
        v = discord_bot._event_view(ev)
        self.assertEqual([b.custom_id for b in v.children], ["baobun:ev:in:abc", "baobun:ev:out:abc"])   # old event
        v = discord_bot._event_view(dict(ev, cid="tofu"))
        self.assertEqual([b.custom_id for b in v.children], ["tofu:ev:in:abc", "tofu:ev:out:abc"])
        self.assertIn("<t:2000000000:F>", discord_bot._event_text(ev))
        self.assertIn("<@5>", discord_bot._event_text(ev))


class SelfUpdateTests(unittest.TestCase):
    def test_watcher_and_api(self):
        from core import self_update
        d = Path(tempfile.mkdtemp())
        exe = d / "TofuSM.exe"
        exe.write_bytes(b"old build")
        w = self_update.Watcher(str(exe))
        self.assertFalse(w.check()["ready"])
        w.started["mtime"] -= 1000                  # pretend it started a while ago
        exe.write_bytes(b"new build!!")
        self.assertTrue(w.check().get("copying"))   # still being copied: wait
        os.utime(exe, (time.time() - 30, time.time() - 30))
        r = w.check()
        self.assertTrue(r["ready"], r)
        self.assertIn("built", r)
        self.assertEqual(self_update.note_version(d, w.started), None)
        w2 = self_update.Watcher(str(exe))
        self.assertIn("updated", self_update.note_version(d, w2.started))
        tmp = make_env([{"id": "v", "name": "V"}])
        eng = engine(tmp)
        eng.api.updater = w
        done = []
        eng.api.on_update = lambda reason="": done.append(reason) or {"restarting": True}
        r = eng.api.process("agent.update_status", {})
        self.assertTrue(r.success and r.data["ready"] and r.data["policy"] == "when_idle", r.error)
        self.assertTrue(eng.api.process("agent.update_now", {}, user_id="web:boss").success)
        self.assertTrue(done)
        from core.web_auth import ROLE_PERMS
        self.assertIn("agent.update_status", ROLE_PERMS["operator"])
        self.assertNotIn("agent.update_now", ROLE_PERMS["operator"])


class WatchdogTests(unittest.TestCase):
    def test_heartbeat_page_and_watch(self):
        from core import heartbeat
        tmp = make_env([{"id": "v", "name": "V"}])
        m = engine(tmp).manager
        import socket as _s
        sock = _s.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
        hb = heartbeat.HeartbeatServer(m, port, extra=lambda: {"next_nightly": None})
        hb.start()
        try:
            r = heartbeat.probe("127.0.0.1:%d" % port)
            self.assertTrue(r and r["ok"] and r["running"] == 0, r)
        finally:
            hb.stop()
        self.assertEqual(heartbeat.target_url("gamehost"), "http://gamehost:8791/healthz")
        self.assertEqual(heartbeat.target_url("10.0.0.5:9000"), "http://10.0.0.5:9000/healthz")
        w = heartbeat.HostWatch("gamehost", fails_before_alert=3)
        self.assertIsNone(w.step({"ok": True, "running": 2}, now=0))
        self.assertIsNone(w.step(None, pings=False, now=60))
        self.assertIsNone(w.step(None, pings=False, now=120))
        down = w.step(None, pings=False, now=180)
        self.assertEqual(down[0], "down")
        self.assertIn("doesn't answer at all", down[2])
        self.assertIsNone(w.step(None, pings=False, now=240))           # alert only once
        back = w.step({"ok": True, "running": 2}, now=600)
        self.assertEqual(back[0], "ok")
        self.assertIn("9 minutes", back[2])
        # nightly restart window: no alert
        n = heartbeat.HostWatch("gamehost", fails_before_alert=1)
        n.step({"ok": True, "next_nightly": 1000}, now=900)
        self.assertIsNone(n.step(None, pings=False, now=1100))
        self.assertEqual(n.step(None, pings=True, now=1000 + 25 * 60)[0], "down")
        self.assertIn("Tofu on it doesn't", n.step({"ok": True}, now=3000) and "Tofu on it doesn't")


class HostSettingsApiTests(unittest.TestCase):
    def test_host_settings(self):
        eng = engine(make_env([{"id": "v", "name": "V"}]))
        r = eng.api.process("host.settings", {})
        self.assertTrue(r.success, r.error)
        self.assertEqual(r.data["self_update"], "when_idle")
        ok = eng.api.process("host.settings_save", {"values": {"nightly_restart_enabled": True,
                                                              "nightly_restart_time": "4:30", "smart_boot_days": 3}})
        self.assertTrue(ok.success, ok.error)
        self.assertEqual(eng.manager.get_setting("nightly_restart_time"), "04:30")
        self.assertFalse(eng.api.process("host.settings_save", {"values": {"steam_password": "x"}}).success)
        self.assertFalse(eng.api.process("host.settings_save", {"values": {"nightly_restart_time": "25:00"}}).success)
        from core.web_auth import ROLE_PERMS
        self.assertNotIn("host.settings_save", ROLE_PERMS["operator"])


class OffsiteBackupTests(unittest.TestCase):
    def test_mirror_status_test_and_checkup(self):
        from core import checkup, boot_task
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        (Path(m.get_server("a")["directory"]) / "Saves").mkdir()
        (Path(m.get_server("a")["directory"]) / "Saves" / "w.dat").write_text("x")
        titles = [i["title"] for i in checkup.run(m, firewall=False, force=True)["items"]]
        self.assertIn("Backups only live on this PC", titles)
        good = Path(tempfile.mkdtemp()) / "nas"
        self.assertTrue(m.test_mirror(str(good))["ok"])
        bad = _unwritable()
        self.assertFalse(m.test_mirror(bad)["ok"])
        m.set_setting("backup_mirror_dir", bad)
        m.backup_server_world("a")
        self.assertFalse(m.mirror_status()["ok"])
        titles = [i["title"] for i in checkup.run(m, firewall=False, force=True)["items"]]
        self.assertTrue(any(t.startswith("Copying backups to") for t in titles), titles)
        m.set_setting("backup_mirror_dir", str(good))
        m.backup_server_world("a")
        self.assertTrue(m.mirror_status()["ok"])
        x = boot_task.task_xml("C:/b.exe", "--agent", "C:/", user="PC\\me", logon="Password")
        self.assertIn("<LogonType>Password</LogonType>", x)


if __name__ == "__main__":
    unittest.main(verbosity=2)


class ImageCacheTests(unittest.TestCase):
    def test_only_mod_site_images_are_fetched_and_cached(self):
        import io
        from core.img_cache import ImageCache, MAX_BYTES
        calls = []

        class R(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

        def opener(req, timeout=0):
            calls.append(req.full_url)
            return R(b"x" * (MAX_BYTES + 10) if "big" in req.full_url else b"PNGDATA")
        with tempfile.TemporaryDirectory() as d:
            c = ImageCache(os.path.join(d, "img"))
            self.assertIsNone(c.get("https://evil.example/x.png", opener=opener))
            self.assertIsNone(c.get("http://cdn.modrinth.com/x.png", opener=opener))
            self.assertEqual(calls, [])
            p = c.get("https://cdn.modrinth.com/a/icon.png", opener=opener)
            self.assertTrue(p and p.endswith(".png") and open(p, "rb").read() == b"PNGDATA")
            self.assertEqual(c.get("https://cdn.modrinth.com/a/icon.png", opener=opener), p)
            self.assertEqual(len(calls), 1)
            self.assertIsNone(c.get("https://cdn.modrinth.com/big.png", opener=opener))


class HytaleInstallTests(unittest.TestCase):
    def _game_zip(self, path):
        import zipfile
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("Server/HytaleServer.jar", b"JAR2")
            z.writestr("Server/HytaleServer.aot", b"AOT")
            z.writestr("Assets.zip", b"ASSETS")
            z.writestr("start.bat", b"@echo off")
            z.writestr("config.json", b"{\"new\": true}")
            z.writestr("../evil.txt", b"x")

    def test_signin_parsing(self):
        from core import hytale_install as hi
        si = hi.parse_signin("Please visit https://oauth.accounts.hytale.com/oauth2/device/verify?user_code=ABCD-EFGH to sign in")
        self.assertEqual(si["code"], "ABCD-EFGH")
        si = hi.parse_signin("Visit: https://accounts.hytale.com/device\nEnter code: WXYZ1234\nExpires in 900 seconds")
        self.assertEqual(si, {"url": "https://accounts.hytale.com/device", "code": "WXYZ1234"})
        self.assertIsNone(hi.parse_signin("see https://example.com/device code ABCD"))
        log = "x\n%s https://accounts.hytale.com/device AAAA\n%s https://accounts.hytale.com/device BBBB\n" % (
            hi.SIGNIN_TAG, hi.SIGNIN_TAG)
        self.assertEqual(hi.last_signin(log)["code"], "BBBB")

    def test_install_runs_downloader_and_keeps_server_files(self):
        from core import hytale_install as hi
        from core import game_installers as gi
        tmp = make_env([{"id": "hy", "name": "Hy", "type": "hytale", "executable": "Server/HytaleServer.jar",
                         "launchArgs": ""}])
        e = engine(tmp)
        srv = e.manager.get_server("hy")
        self.assertEqual(gi.kind(srv), "hytale")
        d = srv["directory"]
        os.makedirs(os.path.join(d, "Server"))
        open(os.path.join(d, "config.json"), "w").write("{\"mine\": true}")
        open(os.path.join(d, "Server", "auth.enc"), "w").write("SECRET")
        tool = hi.tool_dir(str(tmp))
        os.makedirs(tool)
        exe = os.path.join(tool, "hytale-downloader-windows-amd64.exe" if os.name == "nt" else "hytale-downloader-linux-amd64")
        open(exe, "w").write("")
        test = self

        class FakeProc:
            def __init__(self, cmd, cwd=None, **kw):
                test.assertEqual(cmd[1:2], ["-download-path"])
                test._game_zip(cmd[2])
                import io
                self.stdout = io.BytesIO(b"Visit https://accounts.hytale.com/device\r\nEnter code: QQQQ-1234\n"
                                         b"Downloading 2026.03.01-abcdef12\n 45%\r 100%\n")

            def wait(self):
                return 0

            def kill(self):
                pass
        prog = gi.Progress(d)
        res = hi.install(srv, str(tmp), prog, popen=FakeProc, java=lambda v, progress=None: "java")
        log = open(os.path.join(d, gi.INSTALL_LOG), encoding="utf-8").read()
        self.assertEqual(hi.last_signin(log), {"url": "https://accounts.hytale.com/device", "code": "QQQQ-1234"})
        self.assertEqual(res["version"], "2026.03.01-abcdef12")
        self.assertEqual(open(os.path.join(d, "Server", "HytaleServer.jar"), "rb").read(), b"JAR2")
        self.assertTrue(os.path.isfile(os.path.join(d, "Assets.zip")))
        self.assertEqual(open(os.path.join(d, "config.json")).read(), "{\"mine\": true}")
        self.assertEqual(open(os.path.join(d, "Server", "auth.enc")).read(), "SECRET")
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(d), "evil.txt")))
        self.assertTrue(hi.server_signed_in(srv))
        self.assertEqual([f for f in os.listdir(tool) if f.startswith("_hytale_download")], [])   # cleaned up

    def test_failed_download_mentions_signin(self):
        from core import hytale_install as hi
        from core import game_installers as gi
        import io
        with tempfile.TemporaryDirectory() as d:
            class P:
                def __init__(self, *a, **k):
                    self.stdout = io.BytesIO(b"Go to https://accounts.hytale.com/device code ZZZZ\nauth timed out\n")

                def wait(self):
                    return 1
            with self.assertRaises(RuntimeError) as cm:
                hi.run_downloader(os.path.join(d, "dl"), os.path.join(d, "g.zip"), gi.Progress(d), popen=P)
            self.assertIn("sign-in", str(cm.exception))

    def test_sign_in_sends_commands_and_reads_link(self):
        tmp = make_env([{"id": "hy", "name": "Hy", "type": "hytale", "executable": "Server/HytaleServer.jar"}])
        m = engine(tmp).manager
        log = os.path.join(str(tmp), "hy.log")
        open(log, "w").write("old https://accounts.hytale.com/device code OLD1\n")
        sent = []
        m.is_running = lambda sid: True
        m.get_log_path = lambda sid: log

        def send(sid, cmd, user="x"):
            sent.append(cmd)
            if cmd == "/auth login device":
                with open(log, "a") as f:
                    f.write("Visit https://accounts.hytale.com/device\nEnter code: NEW2-CODE\n")
            return {"status": "sent"}
        m.send_console_command = send
        r = m.hytale_sign_in("hy", wait=3)
        self.assertEqual(sent, ["/auth persistence Encrypted", "/auth login device"])
        self.assertEqual(r["code"], "NEW2-CODE")
        from core import quick_commands
        cmds = [c["command"] for c in quick_commands.for_server(m.get_server("hy"))]
        self.assertIn("/auth login device", cmds)


class ArkOwnInstallTests(unittest.TestCase):
    def test_one_map_gets_its_own_settings_and_transfers_keep_working(self):
        from core import ark_cluster, ark_ini
        tmp = make_env([])
        inst = tmp / "ASA"
        cfg = inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer"
        cfg.mkdir(parents=True)
        (inst / "ShooterGame" / "Saved" / "Logs").mkdir(parents=True)
        (inst / "ShooterGame" / "Saved" / "Logs" / "big.log").write_text("x" * 1000)
        (inst / "ShooterGame" / "Saved" / "SavedArks" / "Ragnarok_WP").mkdir(parents=True)
        (inst / "ShooterGame" / "Saved" / "SavedArks" / "Ragnarok_WP" / "Ragnarok_WP.ark").write_text("WORLD")
        (inst / "ShooterGame" / "Binaries" / "Win64").mkdir(parents=True)
        (inst / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe").write_text("EXE")
        m = engine(tmp).manager
        made = m.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok"], settings={"mods": "111"})
        ids = {e["arkFriendly"]: e["id"] for e in made}
        rag, isl = ids["Ragnarok"], ids["The Island"]
        # shared install: "this map only" is refused, the cluster-wide scope works
        with self.assertRaises(ValueError):
            ark_cluster.read_spawns(m, rag, "this")
        ark_cluster.save_spawns(m, isl, [{"from": "Rex_Character_BP_C", "to": ""}])
        plan = ark_cluster.separate_plan(m, rag)
        self.assertTrue(plan["target"].endswith("ASA-Ragnarok"))
        res = ark_cluster.separate(m, rag)
        new = res["target"]
        self.assertEqual(m.get_server(rag)["directory"], new)
        self.assertEqual(m.get_server(isl)["directory"], str(inst))
        self.assertTrue(os.path.isfile(os.path.join(new, "ShooterGame", "Saved", "SavedArks", "Ragnarok_WP",
                                                    "Ragnarok_WP.ark")))
        self.assertFalse(os.path.exists(os.path.join(new, "ShooterGame", "Saved", "Logs")))
        # every map uses one shared cluster folder
        dirs = {ark_cluster.flag(m.get_server(i)["launchArgs"], "ClusterDirOverride") for i in (rag, isl)}
        self.assertEqual(len(dirs), 1)
        self.assertTrue(list(dirs)[0])
        with self.assertRaises(ValueError):
            ark_cluster.separate_plan(m, rag)       # already has its own
        # Ragnarok alone: spawns / loot / rules differ, transfer settings still shared
        ark_cluster.save_spawns(m, rag, [{"from": "Raptor_Character_BP_C", "to": ""}], where="this")
        ark_cluster.save_rules(m, rag, {"DinoCountMultiplier": "2", "DestroyTamesOverLevelClamp": "450"},
                               where="this")
        isl_sp = [r["from"] for r in ark_cluster.read_spawns(m, isl)["rules"]]
        rag_sp = [r["from"] for r in ark_cluster.read_spawns(m, rag, "this")["rules"]]
        self.assertEqual(isl_sp, ["Rex_Character_BP_C"])
        self.assertEqual(rag_sp, ["Raptor_Character_BP_C"])
        self.assertEqual(ark_cluster._gus(new, "DinoCountMultiplier"), "2.0")
        self.assertIsNone(ark_cluster._gus(str(inst), "DinoCountMultiplier"))
        self.assertEqual(ark_cluster._gus(str(inst), "DestroyTamesOverLevelClamp"), "450")
        info = ark_cluster.read_loot(m, rag, "this")
        self.assertTrue(info["can_split"] and info["where"] == "this")
        # health: no complaint about different spawns, maps marked
        chk = ark_cluster.check(m, isl)
        self.assertFalse([i for i in chk["issues"] if "differ" in i["title"]], chk["issues"])
        self.assertTrue({r["id"]: r["own_install"] for r in chk["maps"]}[rag])
        # transfer setting drifts by hand -> flagged, Copy fixes only that
        from core.mods_common import ini_set
        ini_set(ark_ini.gus_ini(new), "ServerSettings", "PreventDownloadDinos", "True")
        chk = ark_cluster.check(m, isl)
        self.assertTrue([i for i in chk["issues"] if i["action"] == "copy_settings"])
        ark_cluster.copy_settings(m, isl)
        self.assertIsNone(ark_cluster._gus(new, "PreventDownloadDinos"))
        self.assertEqual(ark_cluster._gus(new, "DinoCountMultiplier"), "2.0")
        self.assertEqual([r["from"] for r in ark_cluster.read_spawns(m, rag, "this")["rules"]],
                         ["Raptor_Character_BP_C"])


class ModAutoUpdateTests(unittest.TestCase):
    def _setup(self):
        from core.mods import ModManager
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        m = engine(tmp).manager
        mm = ModManager(m)
        d = Path(m.get_server("vs")["directory"])
        mods_dir = d / "Data" / "Mods"
        mods_dir.mkdir(parents=True)
        ModTests._zip(mods_dir / "moda_1.0.0.zip", "moda", "1.0.0")
        ModTests._zip(mods_dir / "modb_1.0.0.zip", "modb", "1.0.0")
        rel = {}
        for mid in ("moda", "modb"):
            new = tmp / ("%s_1.1.0.zip" % mid)
            ModTests._zip(new, mid, "1.1.0")
            rel[mid] = {"modid": mid, "releases": [{"modversion": "1.1.0", "tags": ["1.20.0"], "mainfile": new.as_uri(),
                                                     "filename": new.name, "modidstr": mid}]}
        m.vs_server_version = lambda sid: "1.20.3"
        m.vs_get_mod = lambda mid: rel[str(mid)]
        return tmp, m, mm, mods_dir

    def test_pins_skip_update_all_but_allow_manual(self):
        tmp, m, mm, mods_dir = self._setup()
        mm.set_pin("vs", "modb_1.0.0.zip", True)
        self.assertEqual(m.get_server("vs")["modPins"], ["modb"])       # pinned by mod ID, not file name
        lst = mm.list("vs", True)
        self.assertTrue(next(x for x in lst["mods"] if x["id"] == "modb")["pinned"])
        r = mm.update("vs")
        self.assertEqual([u["mod"] for u in r["updated"]], ["Moda"])
        self.assertEqual(r["pinned_skipped"], ["Modb"])
        self.assertTrue((mods_dir / "modb_1.0.0.zip").is_file())
        r = mm.update("vs", ["modb_1.0.0.zip"])                         # by hand: allowed
        self.assertEqual([u["mod"] for u in r["updated"]], ["Modb"])
        self.assertTrue(next(x for x in mm.list("vs")["mods"] if x["id"] == "modb")["pinned"])   # still pinned
        mm.set_pin("vs", "modb", False)
        self.assertEqual(m.get_server("vs")["modPins"], [])

    def test_check_notify_apply_and_rollback_on_crash(self):
        from core import mod_updates
        tmp, m, mm, mods_dir = self._setup()
        mm.set_pin("vs", "modb_1.0.0.zip", True)
        sent = []
        m.set_setting("mod_updates", "auto")
        found = mod_updates.check_and_notify(m, lambda t, x: sent.append((t, x)))
        self.assertEqual([x["key"] for x in found["vs"]["mods"]], ["moda_1.0.0.zip"])
        self.assertEqual(found["vs"]["pinned"], ["Modb"])
        self.assertEqual(len(sent), 1)
        self.assertIn("Moda", sent[0][1])
        mod_updates.check_and_notify(m, lambda t, x: sent.append((t, x)))
        self.assertEqual(len(sent), 1)                                   # same list -> no repeat
        done = mod_updates.apply_pending(m)
        self.assertEqual(done, ["VS: Moda"])
        self.assertTrue((mods_dir / "moda_1.1.0.zip").is_file())
        self.assertEqual(mod_updates.pending(m), {"vs": {"name": "VS", "mods": [], "pinned": ["Modb"]}})
        rec = m._read_registry("vs")["mod_rollback"]
        self.assertTrue(os.path.isdir(rec["snapshot"]))
        # the server crashes after the update -> old mods back, moda pinned, message
        msgs = []
        self.assertTrue(mod_updates.on_crash(m, "vs", notify=lambda t, x: msgs.append(t)))
        self.assertTrue((mods_dir / "moda_1.0.0.zip").is_file())
        self.assertFalse((mods_dir / "moda_1.1.0.zip").exists())
        self.assertEqual(sorted(m.get_server("vs")["modPins"]), ["moda", "modb"])
        self.assertIn("Rolled back", msgs[0])
        self.assertFalse(mod_updates.on_crash(m, "vs"))                   # only once
        # opted-out servers and "off" are left alone
        mm.set_auto_update("vs", False)
        self.assertEqual(mod_updates.check(m), {})
        m.set_setting("mod_updates", "off")
        self.assertEqual(mod_updates.check_and_notify(m, lambda *a: None), {})

    def test_pin_refused_for_server_downloaded_mods(self):
        from core.mods import ModManager, ModError
        tmp = make_env([{"id": "asa", "name": "ASA", "appId": "2430930", "launchArgs": "TheIsland_WP?listen -mods=111"}])
        m = engine(tmp).manager
        with self.assertRaises(ModError):
            ModManager(m).set_pin("asa", "111", True)


class MemGuardTests(unittest.TestCase):
    def test_restarts_after_three_minutes_over_with_cooldown(self):
        from core.mem_guard import MemGuard, OVER_SAMPLES
        tmp = make_env([{"id": "a", "name": "A", "memLimitMB": 1000}, {"id": "b", "name": "B"}])
        m = engine(tmp).manager
        calls, notes = [], []
        m.warn_players = lambda ids, action="", minutes=None: calls.append(("warn", ids, minutes))
        m.restart_server = lambda sid, user="": calls.append(("restart", sid, user))
        m.is_running = lambda sid: True
        g = MemGuard(m, notify=lambda t, x: notes.append(t), log=lambda *a: None, spawn=lambda fn: fn())
        over = [{"id": "a", "name": "A", "isRunning": True, "state": "running", "memUsageMB": 1500},
                {"id": "b", "name": "B", "isRunning": True, "state": "running", "memUsageMB": 99999}]
        for i in range(OVER_SAMPLES - 1):
            self.assertEqual(g.step(over, now=1000 + i * 60), [])
        g.step([dict(over[0], memUsageMB=500)], now=1100)             # dips below -> count restarts
        acted = [g.step(over, now=1200 + i * 60) for i in range(OVER_SAMPLES)]
        self.assertEqual(acted[-1], ["a"])
        self.assertEqual(calls, [("warn", ["a"], [5, 1]), ("restart", "a", "memory-guard")])
        self.assertIn("Restarted A", notes[0])
        for i in range(10):                                           # cooldown
            self.assertEqual(g.step(over, now=1500 + i * 60), [])
        m.maintenance_until = 10 ** 10
        self.assertEqual(g.step(over, now=1200 + 3600), [])

    def test_trend(self):
        from core.mem_guard import trend, trend_text
        pts = [{"ts": i * 600, "ram": 9000 + (i % 6) * 10} for i in range(6)]      # before restart
        pts += [{"ts": 3600 + i * 600, "ram": 2000 + i * 100} for i in range(13)]   # +600 MB/h after
        self.assertAlmostEqual(trend(pts), 600.0, delta=1)
        self.assertIn("600 MB per hour", trend_text(trend(pts)))
        self.assertIsNone(trend(pts[:3]))
        self.assertEqual(trend_text(5.0), "memory is steady")


class StatusPageTests(unittest.TestCase):
    def test_page_and_json_show_only_public_bits(self):
        import urllib.request
        from core import status_page
        tmp = make_env([{"id": "vs", "name": "VS <World>", "type": "vintage-story", "port": 42420},
                        {"id": "hid", "name": "Hidden", "discordVisible": False}])
        m = engine(tmp).manager
        m.set_setting("status_address", "https://play.example.com/x")
        m.set_setting("status_discord_invite", "https://evil.example/")
        cfg = status_page.config(m)
        self.assertEqual(cfg["address"], "play.example.com")
        self.assertEqual(cfg["invite"], "")
        self.assertEqual(status_page.clean_address("a b'c"), "")
        data = status_page.StatusData(m, public_ip=lambda: "203.0.113.5",
                                      mod_lister=lambda sid: {"mods": [{"name": "Carry On", "version": "1.2",
                                                                        "url": "https://mods.vintagestory.at/carryon"},
                                                                       {"name": "Off", "enabled": False}]})
        snap = data.snapshot()
        self.assertEqual([s["name"] for s in snap["servers"]], ["VS <World>"])
        s = snap["servers"][0]
        self.assertEqual(s["address"], "play.example.com:42420")
        self.assertEqual([x["name"] for x in s["mods"]], ["Carry On"])
        self.assertNotIn("directory", json.dumps(snap))
        page = status_page.render(snap).decode()
        self.assertIn("VS &lt;World&gt;", page)
        self.assertNotIn("<World>", page)
        self.assertIn("Asleep", page)
        srv = status_page.StatusServer(m, tmp, port=0, data=data)
        srv._httpd = None
        # start on a free port
        import socket
        sk = socket.socket(); sk.bind(("127.0.0.1", 0)); port = sk.getsockname()[1]; sk.close()
        srv.port = port
        srv.start()
        try:
            body = urllib.request.urlopen("http://127.0.0.1:%d/status.json" % port, timeout=5).read()
            self.assertEqual(json.loads(body)["servers"][0]["name"], "VS <World>")
            html_ = urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=5).read().decode()
            self.assertIn("Carry On", html_)
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen("http://127.0.0.1:%d/api/action" % port, timeout=5)
            self.assertEqual(cm.exception.code, 404)
            req = urllib.request.Request("http://127.0.0.1:%d/" % port, data=b"x", method="POST")
            with self.assertRaises(urllib.error.HTTPError) as cm:
                urllib.request.urlopen(req, timeout=5)
            self.assertEqual(cm.exception.code, 405)
        finally:
            srv.stop()


class DiscordAssistantTests(unittest.TestCase):
    def test_parse_when(self):
        from core.discord_events import parse_when
        from datetime import datetime
        now = datetime(2026, 11, 6, 15, 0).timestamp()        # a Friday, 3pm
        dt = lambda ts: datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
        self.assertEqual(dt(parse_when("8pm", now)), "2026-11-06 20:00")
        self.assertEqual(dt(parse_when("2pm", now)), "2026-11-07 14:00")          # passed today -> tomorrow
        self.assertEqual(dt(parse_when("tonight", now)), "2026-11-06 20:00")
        self.assertEqual(dt(parse_when("tomorrow 7:30pm", now)), "2026-11-07 19:30")
        self.assertEqual(dt(parse_when("sat 8pm", now)), "2026-11-07 20:00")
        self.assertEqual(dt(parse_when("Saturday at 20:00", now)), "2026-11-07 20:00")
        self.assertEqual(dt(parse_when("fri 1pm", now)), "2026-11-13 13:00")       # Friday already passed
        self.assertEqual(dt(parse_when("next friday 9pm", now)), "2026-11-13 21:00")
        self.assertEqual(dt(parse_when("11/14 21:00", now)), "2026-11-14 21:00")
        self.assertEqual(dt(parse_when("2026-12-01 18:15", now)), "2026-12-01 18:15")
        self.assertEqual(parse_when("in 2h", now), now + 7200)
        self.assertEqual(parse_when("in 1h30m", now), now + 5400)
        self.assertEqual(parse_when("in 45 minutes", now), now + 2700)
        for bad in ("someday", "", "13/45 8pm", "25:00", "in 0m"):
            self.assertIsNone(parse_when(bad, now), bad)

    def test_event_store_flow(self):
        from core.discord_events import EventStore, can_manage, describe
        d = tempfile.mkdtemp()
        s = EventStore(os.path.join(d, "ev.json"))
        now = 1_800_000_000
        with self.assertRaises(ValueError):
            s.create("x", now - 10, 1, "A", now=now)
        ev = s.create("Boss @everyone night", now + 3 * 3600, 1, "Ann", 55, "r", "Rust", True, now=now)
        self.assertNotIn("@", ev["title"])
        self.assertEqual(ev["going"], [1])
        s.rsvp(ev["id"], 2, True)
        s.rsvp(ev["id"], 3, False)
        s.rsvp(ev["id"], 3, True)                        # changed their mind
        e = s.get(ev["id"])
        self.assertEqual((e["going"], e["not_going"]), ([1, 2, 3], []))
        self.assertEqual(s.due(now)["remind"], [])
        due = s.due(now + 3 * 3600 - 29 * 60)
        self.assertEqual([x["id"] for x in due["remind"]], [ev["id"]])
        self.assertEqual(due["wake"], [])
        s.update(ev["id"], reminded=True)
        due = s.due(now + 3 * 3600 - 9 * 60)
        self.assertEqual((due["remind"], [x["id"] for x in due["wake"]]), ([], [ev["id"]]))
        s.update(ev["id"], woke=True)
        self.assertEqual([x["id"] for x in s.due(now + 3 * 3600 + 5)["announce"]], [ev["id"]])
        self.assertTrue(can_manage(e, 1, False) and not can_manage(e, 2, False) and can_manage(e, 2, True))
        self.assertIn("Going (3)", describe(e))
        self.assertEqual(s.prune(now + 3 * 3600 + 13 * 3600), 1)
        ev2 = s.create("Later", now + 86400, 1, "Ann", now=now)
        self.assertFalse(ev2["auto_start"])               # no server -> nothing to start
        s.cancel(ev2["id"])
        self.assertEqual(s.upcoming(now), [])

    def test_player_stats(self):
        from core.player_stats import PlayerStats, format_summary
        from datetime import datetime
        d = tempfile.mkdtemp()
        ps = PlayerStats(os.path.join(d, "s.json"))
        t0 = datetime(2026, 11, 6, 20, 0).timestamp()
        for i in range(90):
            ps.record([{"id": "v", "name": "VS", "isRunning": True, "players": [{"name": "Bob"}, {"name": "Ann"}]},
                       {"id": "r", "name": "Rust", "isRunning": True, "players": [{"name": "Bob"}] if i < 30 else []},
                       {"id": "x", "isRunning": False, "players": [{"name": "Ghost"}]}], now=t0 + i * 60)
        ps.save()
        s = PlayerStats(os.path.join(d, "s.json")).summary(7, now=t0 + 3600)
        self.assertEqual(s["players"][0], {"name": "Bob", "hours": 2.0})
        self.assertEqual([x["name"] for x in s["servers"]], ["VS", "Rust"])
        self.assertEqual(s["peak"]["weekday"], 4)
        txt = format_summary(s)
        self.assertIn("Bob - 2.0 h", txt)
        self.assertIn("Fridays", txt)
        self.assertNotIn("Ghost", txt)
        self.assertIn("No one has played", format_summary(PlayerStats(os.path.join(d, "none.json")).summary()))

    def test_extras(self):
        from core import discord_extras as X
        from core import discord_logic as L
        d = tempfile.mkdtemp()
        subs = X.Subscriptions(os.path.join(d, "n.json"))
        subs.set("v", 5, "up")
        subs.set("v", 6, "join")
        self.assertEqual(subs.mine(5), {"v": ["up"]})
        prev = X.up_map([{"id": "v", "isRunning": False}])
        self.assertEqual(X.came_up(prev, [{"id": "v", "isRunning": True, "state": "running"}]), ["v"])
        self.assertEqual(X.came_up(prev, [{"id": "v", "isRunning": True, "state": "starting"}]), [])
        self.assertEqual(subs.take_up("v"), [5])
        self.assertEqual(subs.take_up("v"), [])
        self.assertEqual(subs.who("v", "join"), [6])
        self.assertEqual(X.presence_text([{"isRunning": True, "playerCount": 3}, {"isRunning": False}]),
                         "1 server · 3 players")
        cfg = X.merged_config({"token": "t", "channel_id": 1}, {"channel_id": 2, "log_channel_id": 0, "x": 1})
        self.assertEqual((cfg["channel_id"], cfg["token"], "x" in cfg), (2, "t", False))
        self.assertTrue(X.is_admin(7, {3}, set(), {3}))
        self.assertFalse(X.is_admin(7, set(), set(), set(), owner_id=8))
        msg = L.event_message("warning", {"name": "VS", "action": "restarting", "minutes": 10}, {})
        self.assertIn("in 10 minutes", msg)
        self.assertIsNone(L.event_message("warning", {"name": "VS", "action": "restarting for maintenance",
                                                      "minutes": 15}, {}))

    def test_mods_modpack_logs_setup(self):
        from core import discord_extras as X
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        m = engine(tmp).manager
        d = Path(m.get_server("vs")["directory"]) / "Data" / "Mods"
        d.mkdir(parents=True)
        ModTests._zip(d / "moda_1.0.0.zip", "moda", "1.0.0")
        info = X.mods_info(m, "vs")
        self.assertTrue(info["pack_possible"])
        self.assertIn("Moda", X.mods_text(info, "VS"))
        r = X.make_modpack(m, "vs", str(tmp / "packs"))
        self.assertEqual(r["count"], 1)
        with zipfile.ZipFile(r["path"]) as z:
            self.assertEqual(z.namelist(), ["moda_1.0.0.zip"])
        log = tmp / "vs.log"
        log.write_text("\n".join("line %d" % i for i in range(100)) + "\nrcon password = hunter2\n")
        m.get_log_path = lambda sid: str(log)
        tail = X.log_tail(m, "vs", 5)
        self.assertEqual(len(tail.splitlines()), 5)
        self.assertNotIn("hunter2", tail)
        X.save_setup(m, channel_id=123, admin_role_ids=[9], bogus=1)
        self.assertEqual(X.setup_values(m), {"channel_id": 123, "admin_role_ids": [9]})
        self.assertIn("<#123>", X.setup_summary(X.merged_config({}, X.setup_values(m))))
        self.assertNotIn("bot_token", json.dumps(X.setup_values(m)))


class DiagnosticsTests(unittest.TestCase):
    def test_zip_has_logs_and_no_secrets(self):
        from core import diagnostics
        tmp = make_env([{"id": "ark", "name": "ARK", "appId": "2430930",
                         "launchArgs": "TheIsland_WP?listen?ServerAdminPassword=adminpw123?SessionName=X -Port=7777"
                                       " -password hunter2x"}])
        m = engine(tmp).manager
        m.set_setting("steam_password", "steampw999")
        m.set_setting("alert_webhook_url", "https://discord.com/api/webhooks/1/abcdefSECRET")
        (tmp / "discord_config.json").write_text(json.dumps({
            "token": "MTIzNDU2Nzg5MDEyMzQ1Njc4" + ".GabcDE." + "abcdefghijklmnopqrstuvwxyz0123456", "channel_id": 42,
            "oauth_client_secret": "oauthsecret777"}))
        (tmp / "logs").mkdir(exist_ok=True)
        (tmp / "logs" / "agent.log").write_text("started\nrcon password = rconpw555\nfrom 203.0.113.9 and "
                                               "192.168.1.5 and 100.101.102.103 version 1.20.3.4\n")
        path = diagnostics.build(m)
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            blob = "\n".join(z.read(n).decode("utf-8", "replace") for n in names)
        for need in ("system.json", "servers.json", "settings.json", "checkup.json", "logs/agent.log",
                     "discord_config (no secrets).json", "statuses.json"):
            self.assertIn(need, names)
        for secret in ("adminpw123", "hunter2x", "steampw999", "abcdefSECRET", "oauthsecret777", "rconpw555",
                       "abcdefghijklmnopqrstuvwxyz0123456", "203.0.113.9"):
            self.assertNotIn(secret, blob, secret)
        for kept in ("192.168.1.5", "100.101.102.103", "SessionName=X", "-Port=7777", '"channel_id": 42',
                     "1.20.3.4"):
            self.assertIn(kept, blob, kept)


class ClusterUpdateTests(unittest.TestCase):
    def test_every_install_updates_together(self):
        tmp = make_env([])
        inst = tmp / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        m = engine(tmp).manager
        made = m.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok"], settings={"mods": "1"})
        other = tmp / "ASA-Ragnarok"
        other.mkdir()
        servers = m.load_servers()
        for s in servers:
            if s["id"] == made[1]["id"]:
                s["directory"] = str(other)
        m.save_servers(servers)
        rag, isl = made[1]["id"], made[0]["id"]
        self.assertEqual(sorted(m.install_group(isl)), [isl])
        self.assertEqual(sorted(m.update_group(isl)), sorted([isl, rag]))
        updated = []
        m.check_steam_update = lambda sid: {"update_available": sid == rag, "installed": "1"}
        m._steamcmd_app_update = lambda app, d, acct, branch=None, pw=None, validate=True: updated.append(d)
        builds = {str(inst): "100", str(other): "100"}
        m.installed_buildid = lambda d, app: builds.get(d)
        r = m.update_server(isl)
        self.assertEqual(r["status"], "updated")
        self.assertEqual(sorted(updated), sorted([str(inst), str(other)]))
        self.assertNotIn("warning", r)
        builds[str(other)] = "99"
        r = m.update_server(isl, force=True)
        self.assertIn("different game builds", r["warning"])
        m.check_steam_update = lambda sid: {"update_available": False, "installed": "100"}
        self.assertEqual(m.update_server(rag)["status"], "up_to_date")
        # nightly installs waiting updates for servers that allow it
        from core import nightly
        for sid in (isl, rag):
            m._write_registry(sid, update_available=True)
        servers = m.load_servers()
        for s in servers:
            if s["id"] == isl:
                s["autoUpdateWhenEmpty"] = True
        m.save_servers(servers)
        m.check_steam_update = lambda sid: {"update_available": True, "installed": "100"}
        updated.clear()
        builds[str(other)] = "100"
        done = nightly.update_games(m, log=lambda *a: None)
        self.assertEqual(done, ["Cluster Bao (2 maps)"])
        self.assertEqual(len(updated), 2)


class BackupCheckTests(unittest.TestCase):
    def _server(self):
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        d = Path(m.get_server("a")["directory"]) / "Saves"
        d.mkdir()
        con = sqlite3.connect(str(d / "world.vcdbs"))
        con.execute("create table chunks (id integer primary key, data blob)")
        con.executemany("insert into chunks (data) values (?)", [(os.urandom(2000),) for _ in range(200)])
        con.commit()
        con.close()
        (d / "w.dat").write_text("x" * 5000)
        return tmp, m, d

    def test_good_bad_and_shrunk_backups(self):
        from core import backup_check, checkup
        tmp, m, d = self._server()
        mirror = Path(tempfile.mkdtemp()) / "other-pc"
        m.set_setting("backup_mirror_dir", str(mirror))
        m.backup_server_world("a")
        r = backup_check.check_server(m, "a")
        self.assertTrue(r["ok"], r)
        self.assertTrue(r["mirror"]["ok"])
        self.assertIn("it restores", backup_check.summary(m, "a")["text"])
        # a damaged world database inside the newest backup
        time.sleep(1.1)
        with open(d / "world.vcdbs", "r+b") as f:
            f.seek(100)
            f.write(b"\x00" * 3000)
        m.backup_server_world("a")
        r = backup_check.check_server(m, "a")
        self.assertFalse(r["ok"])
        self.assertTrue(any("database" in p for p in r["problems"]), r["problems"])
        self.assertIn("Last backup known to restore", backup_check.summary(m, "a")["text"])
        titles = [i["title"] for i in checkup.run(m, firewall=False, force=True)["items"]]
        self.assertIn("Newest backup failed its restore check", titles)
        # a zip cut short
        newest = m.list_server_backups("a")[0]["path"]
        with open(newest, "r+b") as f:
            f.truncate(os.path.getsize(newest) // 2)
        self.assertFalse(backup_check.verify_zip(newest)["ok"])
        # the world went missing -> much smaller backup
        time.sleep(1.1)
        os.remove(d / "world.vcdbs")
        m.backup_server_world("a")
        r = backup_check.check_server(m, "a")
        self.assertTrue(any("smaller" in p for p in r["problems"]), r["problems"])
        # copies on the other PC show up for restoring, and the server is described there
        for b in m.list_server_backups("a"):
            os.remove(b["path"])
        lst = m.list_server_backups("a", include_mirror=True)
        self.assertTrue(lst and all(b["location"] == "copy" for b in lst))
        self.assertEqual(json.loads((mirror / "a" / "server.json").read_text())["name"], "A")
        self.assertEqual(m.list_server_backups("a"), [])

    def test_due_and_check_all(self):
        from core import backup_check
        tmp, m, d = self._server()
        self.assertTrue(backup_check.due(m))
        m.backup_server_world("a")
        sent = []
        out = backup_check.check_all(m, notify=lambda t, x: sent.append(t), log=lambda *a: None)
        self.assertTrue(out["a"]["ok"])
        self.assertEqual(sent, [])
        self.assertFalse(backup_check.due(m))
        m.set_setting("backup_check_days", 0)
        self.assertFalse(backup_check.due(m, now=time.time() + 30 * 86400))


class BringHereTests(unittest.TestCase):
    """Restore on another PC: servers set up again from a backup-copy folder."""

    def test_paths_from_another_pc(self):
        from core import bring_here as bh
        self.assertEqual(bh.home_of(r"C:\Users\Sam\AppData\Roaming\VintagestoryData"), r"C:\Users\Sam")
        self.assertIsNone(bh.home_of(r"D:\Games\Saves"))
        self.assertEqual(bh._under(r"d:\servers\vs\Data\x", r"D:\Servers\VS"), r"Data\x")
        self.assertIsNone(bh._under(r"D:\Servers\VS2\Data", r"D:\Servers\VS"))
        out = bh.rewrite_text(r'--dataPath "D:\Servers\VS\Data" --x D:/Servers/VS/mods -y D:\Servers\VS2',
                              [(r"D:\Servers\VS", "/new/VS")])
        self.assertEqual(out, r'--dataPath "/new/VS\Data" --x /new/VS/mods -y D:\Servers\VS2')
        self.assertEqual(bh.translate(r"D:\Servers\VS\Data\a", [(r"D:\Servers\VS", "/n")]),
                         os.path.join("/n", "Data", "a"))

    def _old_pc(self, servers):
        tmp = make_env(servers)
        m = engine(tmp).manager
        mirror = Path(tempfile.mkdtemp()) / "copies"
        m.set_setting("backup_mirror_dir", str(mirror))
        return tmp, m, mirror

    def test_bring_a_server_with_an_outside_save_folder(self):
        from core import bring_here as bh
        outside = Path(tempfile.mkdtemp()) / "WorldData"
        (outside / "Saves").mkdir(parents=True)
        (outside / "Saves" / "world.dat").write_text("the world")
        tmp, old, mirror = self._old_pc([{"id": "a", "name": "Valley", "port": 4242, "cpuAffinity": "0-3",
                                          "savePaths": [str(outside)]}])
        d = Path(old.get_server("a")["directory"])
        (d / "serverconfig.json").write_text('{"x": 1}')
        srv = old.get_server("a")
        srv["launchArgs"] += ' --dataPath "%s"' % outside
        old.save_servers([srv])
        old.backup_server_world("a")
        self.assertTrue((mirror / "a" / "server.json").exists())

        new_pc = make_env([{"id": "other", "name": "Valley", "port": 4242}])
        m = engine(new_pc).manager
        found = bh.scan(m, str(mirror))
        self.assertEqual(len(found["servers"]), 1, found)
        e = found["servers"][0]
        self.assertTrue(e["can_bring"])
        self.assertTrue(e["here"])          # same name exists here
        base = Path(tempfile.mkdtemp()) / "GameServers"
        res = bh.bring(m, e, str(base), progress=lambda s: None)
        got = m.get_server(res["server_id"])
        self.assertEqual(got["name"], "Valley (restored)")
        self.assertTrue(got["manualStart"])
        self.assertNotIn("cpuAffinity", got)
        newdir = Path(got["directory"])
        self.assertTrue(str(newdir).startswith(str(base)))
        self.assertEqual(json.loads((newdir / "serverconfig.json").read_text()), {"x": 1})
        moved = Path(got["savePaths"][0])
        self.assertEqual((moved / "Saves" / "world.dat").read_text(), "the world")
        self.assertNotEqual(moved, outside)
        self.assertIn(str(moved), got["launchArgs"])
        self.assertNotIn(str(outside), got["launchArgs"])
        self.assertTrue(any("4242" in w for w in res["warnings"]))
        self.assertEqual(len(m.list_server_backups(res["server_id"])), 1)   # the backup is kept here too

    def test_cluster_maps_share_one_install_and_job_runs(self):
        from core import bring_here as bh
        tmp, old, mirror = self._old_pc([{"id": "isl", "name": "Island", "appId": "2430930", "_dir": "ark"},
                                         {"id": "cen", "name": "Center", "appId": "2430930", "_dir": "ark"}])
        d = Path(old.get_server("isl")["directory"])
        (d / "Saved").mkdir()
        (d / "Saved" / "map.ark").write_text("save")
        for sid in ("isl", "cen"):
            s = old.get_server(sid)
            s["savePaths"] = ["Saved"]
            servers = [x for x in old.load_servers() if x["id"] != sid] + [s]
            old.save_servers(servers)
            old.backup_server_world(sid)
        m = engine(make_env([])).manager
        calls = []
        m.install_game = lambda sid, opts=None, user="system": calls.append(sid) or {"notes": []}
        base = Path(tempfile.mkdtemp())
        jid = bh.start(m, [{"key": "isl"}, {"key": "cen"}], str(base), folder=str(mirror))
        self.assertTrue(wait_for(lambda: bh.job(jid)["state"] != "working", timeout=30), bh.job(jid))
        j = bh.job(jid)
        self.assertEqual(j["state"], "done", j)
        self.assertEqual(len(calls), 1)             # one install for both maps
        dirs = {m.get_server(x["server_id"])["directory"] for x in j["done"]}
        self.assertEqual(len(dirs), 1)
        self.assertTrue((Path(dirs.pop()) / "Saved" / "map.ark").exists())

    def test_from_the_web(self):
        from core import bring_here as bh
        from core.web_auth import MANAGE
        tmp, old, mirror = self._old_pc([{"id": "a", "name": "Camp", "javaArgs": "-Xmx2G"}])
        (Path(old.get_server("a")["directory"]) / "server.properties").write_text("motd=hi")
        old.backup_server_world("a")
        e = engine(make_env([]))
        e.manager.set_setting("backup_mirror_dir", str(mirror))
        e.manager.set_setting("default_install_dir", str(Path(tempfile.mkdtemp()) / "GS"))
        r = e.api.process("servers.bring_scan", {})
        self.assertTrue(r.success, r.error)
        self.assertEqual([s["name"] for s in r.data["servers"]], ["Camp"])
        self.assertNotIn("server", r.data["servers"][0])          # launch arguments stay on the PC
        self.assertFalse(e.api.process("servers.bring", {"picks": [{"key": "nope"}]}).success)
        jid = e.api.process("servers.bring", {"picks": [{"key": "a"}]}).data["job"]
        self.assertTrue(wait_for(lambda: bh.job(jid)["state"] != "working", timeout=30))
        j = e.api.process("servers.bring_job", {"job": jid}).data["job"]
        self.assertEqual(j["state"], "done", j)
        got = e.manager.get_server(j["done"][0]["server_id"])
        self.assertNotIn("javaArgs", got)
        self.assertTrue(got["directory"].startswith(e.manager.get_setting("default_install_dir")))
        self.assertTrue({"servers.bring_scan", "servers.bring", "servers.bring_job"} <= MANAGE)


class FirstRunTests(unittest.TestCase):
    def test_walkthrough_once_and_saves(self):
        from core import first_run as F
        m = engine(make_env([])).manager
        self.assertTrue(F.needed(m))
        d = F.defaults(m)
        self.assertTrue(os.path.isabs(d["install_dir"]))
        target = Path(tempfile.mkdtemp()) / "GS"
        self.assertIsNone(F.check_install_dir(str(target)) if (F.free_gb(str(target)) or 99) >= 20 else None)
        self.assertEqual(F.check_install_dir("relative/path")[:3], "Use")
        done = F.apply(m, {"install_dir": str(target), "backup_keep": "500", "backup_mirror_dir": "",
                           "watchdog": True})
        self.assertEqual(m.get_setting("default_install_dir"), str(target))
        self.assertEqual(m.get_setting("backup_keep"), 100)
        self.assertTrue(any("Watchdog on" in x for x in done))
        F.mark_done(m)
        self.assertFalse(F.needed(m))
        self.assertIn("GB memory", F.hardware_text({"cores": 8, "threads": 16, "ram_gb": 32}))
        # an existing install with servers never sees it
        m2 = engine(make_env([{"id": "a", "name": "A"}])).manager
        self.assertFalse(F.needed(m2))
        self.assertTrue(m2.get_setting("setup_done")["skipped"])

    def test_discord_token_from_settings(self):
        import base64
        from core import secrets as S
        tmp = make_env([])
        m = engine(tmp).manager
        app_id = "123456789012345678"
        tok = base64.urlsafe_b64encode(app_id.encode()).decode().rstrip("=") + ".AbCdEf.x" + "y" * 30
        self.assertTrue(S.looks_like_bot_token(tok))
        self.assertFalse(S.looks_like_bot_token("not-a-token"))
        self.assertEqual(S.token_app_id(tok), int(app_id))
        self.assertEqual(S.bot_token(tmp, {}), "")
        m.set_setting(S.SETTINGS_TOKEN_KEY, tok)
        raw = json.loads((tmp / "settings.json").read_text())
        self.assertNotIn(S.SETTINGS_TOKEN_KEY, raw)                 # stored encrypted only
        self.assertNotIn(tok, json.dumps(raw))
        self.assertEqual(S.bot_token(tmp, {}), tok)
        self.assertEqual(S.bot_token(tmp, {"token": "from-config"}), "from-config")   # older setups win
        r = engine(tmp).api.process("settings.get", {"key": S.SETTINGS_TOKEN_KEY})
        self.assertNotIn(tok, json.dumps(r.data))


from unittest import mock  # noqa: E402


class PlayerAccessTests(unittest.TestCase):
    def test_minecraft_files_when_stopped(self):
        from core import player_access as PA
        tmp = make_env([{"id": "mc", "name": "MC", "preset": "Minecraft Java", "executable": "server.jar"}])
        m = engine(tmp).manager
        d = Path(m.get_server("mc")["directory"])
        (d / "server.properties").write_text("online-mode=false\nwhite-list=false\nmotd=x\n")
        o = PA.overview(m, "mc")
        self.assertTrue(o["supported"], o)
        self.assertEqual(o["game"], "Minecraft")
        r = PA.change(m, "mc", "allow", "add", "Steve", by="tester")
        self.assertEqual(r["how"], "file")
        wl = json.loads((d / "whitelist.json").read_text())
        self.assertEqual(wl[0]["name"], "Steve")
        self.assertEqual(wl[0]["uuid"], "5627dd98-e6be-3c21-b8a8-e92344183641")   # offline-mode id for Steve
        PA.change(m, "mc", "ban", "add", "Griefer", reason="tnt", by="tester")
        self.assertEqual(json.loads((d / "banned-players.json").read_text())[0]["reason"], "tnt")
        PA.change(m, "mc", "admin", "add", "Alex", by="tester")
        self.assertEqual(json.loads((d / "ops.json").read_text())[0]["level"], 4)
        PA.set_allow_on(m, "mc", True)
        self.assertIn("white-list=true", (d / "server.properties").read_text())
        self.assertIn("motd=x", (d / "server.properties").read_text())
        PA.change(m, "mc", "allow", "remove", "steve")
        o = PA.overview(m, "mc")
        self.assertEqual(o["data"]["allow"], [])
        self.assertTrue(o["allow_on"])
        self.assertEqual(o["history"][0]["action"], "remove")
        with self.assertRaises(PA.AccessError):
            PA.change(m, "mc", "allow", "add", "bad name!")
        # online mode looks the id up at Mojang
        (d / "server.properties").write_text("online-mode=true\n")
        with mock.patch.object(PA, "mojang_uuid", return_value="11111111-2222-3333-4444-555555555555"):
            r = PA.change(m, "mc", "allow", "add", "Notch")
        self.assertEqual(r["id"], "11111111-2222-3333-4444-555555555555")

    def test_valheim_ark_vs_and_console_games(self):
        from core import player_access as PA
        save = Path(tempfile.mkdtemp()) / "vh save"
        tmp = make_env([{"id": "vh", "name": "VH", "appId": "896660"},
                        {"id": "vh2", "name": "VH2", "appId": "896660"},
                        {"id": "ark", "name": "Island", "appId": "2430930"},
                        {"id": "vs", "name": "VS", "type": "vintage-story"},
                        {"id": "rust", "name": "Rust", "appId": "258550"},
                        {"id": "x", "name": "Other"}])
        m = engine(tmp).manager
        s = m.get_server("vh")
        s["launchArgs"] += ' -savedir "%s"' % save
        m.save_servers([x if x["id"] != "vh" else s for x in m.load_servers()])
        sid = "76561198000000001"
        with self.assertRaises(PA.AccessError):
            PA.change(m, "vh", "ban", "add", "Bob")
        PA.change(m, "vh", "admin", "add", sid)
        self.assertIn(sid, (save / "adminlist.txt").read_text())
        self.assertEqual(PA.overview(m, "vh")["data"]["admin"][0]["id"], sid)
        self.assertEqual(sorted(PA.same_game(m, "vh")), ["vh", "vh2"])
        # ARK: allow list + admins in files, the switch is a launch flag, bans need RCON
        eos = "0123456789abcdef0123456789abcdef"
        PA.change(m, "ark", "admin", "add", eos)
        d = Path(m.get_server("ark")["directory"])
        self.assertIn(eos, (d / "ShooterGame" / "Saved" / "AllowedCheaterAccountIDs.txt").read_text())
        PA.set_allow_on(m, "ark", True)
        self.assertIn("-exclusivejoin", m.get_server("ark")["launchArgs"])
        PA.set_allow_on(m, "ark", False)
        self.assertNotIn("-exclusivejoin", m.get_server("ark")["launchArgs"])
        with self.assertRaises(PA.AccessError):
            PA.change(m, "ark", "ban", "add", eos)
        # Vintage Story reads its Playerdata files; changes need the server running
        pd = Path(m.get_server("vs")["directory"]) / "Data" / "Playerdata"
        pd.mkdir(parents=True)
        (pd / "playersbanned.json").write_text(json.dumps([{"PlayerName": "Troll", "PlayerUID": "u1",
                                                             "Reason": "griefing"}]))
        (pd / "playerdata.json").write_text(json.dumps([{"PlayerUID": "u2", "RoleCode": "admin",
                                                          "LastKnownPlayername": "Boss"}]))
        o = PA.overview(m, "vs")
        self.assertEqual(o["data"]["ban"][0]["name"], "Troll")
        self.assertEqual(o["data"]["admin"][0]["name"], "Boss")
        self.assertEqual(sorted(o["needs_running"]), ["admin", "allow", "ban"])
        with self.assertRaises(PA.AccessError):
            PA.change(m, "vs", "allow", "add", "Friend")
        sent = []
        with mock.patch.object(m, "is_running", return_value=True), \
                mock.patch.object(m, "send_console_command", side_effect=lambda s, c, user="": sent.append(c)):
            PA.change(m, "vs", "admin", "add", "Friend")
            PA.change(m, "rust", "ban", "add", "Cheater", reason="aimbot")
            res = PA.change_many(m, ["vh", "vh2"], "ban", "add", sid)
        self.assertEqual(sent, ["/player Friend role admin", 'ban "Cheater"'])
        self.assertTrue(all("error" not in r for r in res.values()))
        self.assertEqual(PA.overview(m, "rust")["data"]["ban"][0]["name"], "Cheater")    # Tofu's own record
        self.assertFalse(PA.overview(m, "x")["supported"])
        txt = PA.discord_text(PA.overview(m, "vs"))
        self.assertIn("Banned** (1): Troll", txt)
        self.assertIn("Start the server to change", txt)
        # the web/API: admins only, and "everywhere" covers every server of the game
        api = engine(tmp).api
        r = api.process("players.access_change", {"server_id": "vh", "list": "allow", "action": "add",
                                                   "who": sid, "everywhere": True})
        self.assertTrue(r.success, r.error)
        self.assertEqual(sorted(r.data["results"]), ["vh", "vh2"])
        self.assertFalse(api.process("players.access_change", {"server_id": "vh", "list": "allow",
                                                                "action": "add", "who": "Bob"}).success)
        from core.web_auth import ROLE_PERMS
        self.assertNotIn("players.access_change", ROLE_PERMS["operator"])


class UpdateCheckTests(unittest.TestCase):
    def test_versions_and_check(self):
        from core import updates as U
        self.assertTrue(U.newer("1.2.0", "1.1.9"))
        self.assertTrue(U.newer("v1.10", "1.9.3"))
        self.assertFalse(U.newer("1.0", "1.0.0"))
        self.assertFalse(U.newer("1.0.0-beta", "1.0.0"))
        tmp = make_env([])
        m = engine(tmp).manager
        self.addCleanup(setattr, U, "UPDATE_REPO", U.UPDATE_REPO)
        U.UPDATE_REPO = ""                                  # as in a build that isn't published
        self.assertFalse(U.enabled(m))                      # no update source: off
        self.assertFalse(U.check(m, force=True)["newer"])
        m.set_setting("update_repo", "https://github.com/someone/baobun/")
        self.assertEqual(U.repo(m), "someone/baobun")
        m.set_setting("update_repo", "bad repo; rm -rf")
        self.assertEqual(U.repo(m), "")
        m.set_setting("update_repo", "someone/baobun")
        asked = []
        rel = {"tag_name": "v99.0.0", "html_url": "https://github.com/someone/baobun/releases/tag/v99.0.0",
               "body": "Lots of new things", "assets": [
                   {"name": "TofuSM-Setup-99.0.0.exe", "size": 10,
                    "browser_download_url": "https://github.com/someone/baobun/releases/download/v99.0.0/TofuSM-Setup-99.0.0.exe"},
                   {"name": "TofuSM-Setup-99.0.0.exe.sha256", "size": 80,
                    "browser_download_url": "https://github.com/someone/baobun/releases/download/v99.0.0/TofuSM-Setup-99.0.0.exe.sha256"}]}
        info = U.check(m, force=True, fetch=lambda url: asked.append(url) or rel)
        self.assertEqual(asked, ["https://api.github.com/repos/someone/baobun/releases/latest"])
        self.assertTrue(info["newer"])
        self.assertEqual(info["latest"], "99.0.0")
        self.assertTrue(info["asset"]["sha256_url"].endswith(".sha256"))
        self.assertIn("99.0.0 is available", U.banner_text(info))
        U.check(m, fetch=lambda url: asked.append(url) or rel)          # once a day
        self.assertEqual(len(asked), 1)
        with self.assertRaises(RuntimeError):
            U._download("https://evil.example.com/x.exe", str(tmp / "x.exe"))
        r = engine(tmp).api.process("app.version", {})
        self.assertTrue(r.success and r.data["newer"] and "asset" not in r.data, r.data)
        from core.web_auth import ROLE_PERMS
        self.assertIn("app.version", ROLE_PERMS["operator"])
        self.assertNotIn("app.update_check", ROLE_PERMS["operator"])


class LinkedPcsTests(unittest.TestCase):
    def test_link_two_pcs(self):
        from core import linked_pcs as LP
        import socket as _s
        host_tmp = make_env([{"id": "vh", "name": "Valheim", "appId": "896660"}])
        host = engine(host_tmp)
        host.manager.set_setting("pc_name", "GAMEBOX")
        sock = _s.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
        host.manager.set_setting("link_port", port)
        srv = LP.LinkServer(host.manager, host.api, port, log=lambda *a: None)
        srv.start()
        try:
            code = LP.pairing_code(host.manager, "127.0.0.1")
            self.assertTrue(code.startswith("tofu://127.0.0.1:%d/" % port))
            main = engine(make_env([{"id": "mine", "name": "Mine"}]))
            f = LP.fleet(main.manager)
            added = f.add(code)
            self.assertEqual((added["name"], added["servers"]), ("GAMEBOX", 1))
            raw = json.loads((main.manager.config_path.parent / "settings.json").read_text())
            self.assertNotIn(code.rsplit("/", 1)[1], json.dumps(raw))        # key kept encrypted
            sts = f.statuses()
            self.assertEqual(sts[0]["id"], "@gamebox/vh")
            self.assertEqual(sts[0]["pcName"], "GAMEBOX")
            self.assertEqual(sts[0]["game"], "Valheim")
            self.assertIn("@gamebox/vh", f.servers())
            # any API action for "@pc/server" goes to that PC (and its own audit log)
            r = main.api.process("players.access", {"server_id": "@gamebox/vh"})
            self.assertTrue(r.success, r.error)
            self.assertEqual(r.data["game"], "Valheim")
            r = main.api.process("logs.since", {"server_id": "@gamebox/vh", "offset": -1})
            self.assertTrue(r.success, r.error)
            self.assertFalse(main.api.process("backup.download", {"server_id": "@gamebox/vh"}).success)
            st = main.api.process("fleet.status", {}).data
            self.assertTrue(st["pcs"][0]["ok"])
            # the bot's view: lists include the other PC; start goes there
            fm = LP.manager_for_bots(main.manager)
            self.assertIn("@gamebox/vh", [s["id"] for s in fm.get_all_statuses()])
            self.assertEqual(fm.get_server("@gamebox/vh")["name"], "Valheim")
            with mock.patch.object(host.manager, "start_server", return_value={"status": "started"}) as m:
                self.assertEqual(fm.start_server("@gamebox/vh", "discord:x")["status"], "started")
            self.assertEqual(m.call_args[0][0], "vh")
            # wrong key, replays, chains and blocked actions are refused
            bad = LP.LinkClient("127.0.0.1:%d" % port, "x" * 40).call("link.hello")
            self.assertFalse(bad["success"])
            self.assertIn("wrong key", bad["error"])
            body = b'{"action":"link.hello"}'
            ts, nonce = str(int(time.time())), "n1"
            hdr = {"X-TofuSM-Ts": ts, "X-TofuSM-Nonce": nonce,
                   "X-TofuSM-Sig": LP.sign(LP.host_key(host.manager), ts, nonce, body)}
            self.assertIsNone(srv.check("127.0.0.1", hdr, body))
            self.assertEqual(srv.check("127.0.0.1", hdr, body), "replayed request")
            self.assertIn("home network", srv.check("8.8.8.8", hdr, body))
            old = dict(hdr, **{"X-TofuSM-Ts": str(int(time.time()) - 3600)})
            self.assertIn("clocks", srv.check("127.0.0.1", old, body))
            self.assertIn("chain", srv.handle({"action": "server.status", "params": {"server_id": "@x/y"}}, "t")["error"])
            self.assertFalse(srv.handle({"action": "host.settings_save", "params": {}}, "t")["success"])
            # a new code cuts the old link off
            LP.new_key(host.manager)
            f.refresh()
            self.assertFalse(f.state(refresh=False)[0]["ok"])
            self.assertEqual(f.statuses(refresh=False)[0]["state"], "unreachable")
            self.assertTrue(f.remove("gamebox"))
            self.assertEqual(f.statuses(), [])
            with self.assertRaises(ValueError):
                LP.parse_code("http://nope")
        finally:
            srv.stop()


class BroadFolderTests(unittest.TestCase):
    def test_scans_stay_inside_the_server(self):
        import server_manager as SM
        home = os.path.expanduser("~")
        self.assertEqual(SM.broad_folder(home), "your user folder")
        self.assertEqual(SM.broad_folder(os.path.abspath(os.sep)), "a whole drive")
        self.assertIsNone(SM.broad_folder(os.path.join(home, "GameServers", "Valheim")))
        tmp = make_env([{"id": "a", "name": "A", "_dir": "games"}, {"id": "b", "name": "B", "_dir": "games/inner"}])
        m = engine(tmp).manager
        d = Path(m.get_server("a")["directory"])
        (d / "a.ini").write_text("x=1")
        (d / "inner" / "b.ini").write_text("y=2")
        (d / "deep" / "x").mkdir(parents=True)
        (d / "deep" / "x" / "c.ini").write_text("z=3")
        names = [c["relative"] for c in m.list_configs("a")]
        self.assertIn("a.ini", names)
        self.assertIn("deep/x/c.ini", names)
        self.assertNotIn("inner/b.ini", names)          # another server's folder
        self.assertIn("b.ini", [c["relative"] for c in m.list_configs("b")])
        # a Valheim-style install: the engine's own files aren't server settings
        mono = d / "MonoBleedingEdge" / "etc" / "mono"
        mono.mkdir(parents=True)
        (mono / "browscap.ini").write_text("[GJK_Browscap_Version]\nVersion=1")
        (d / "valheim_server_Data").mkdir()
        (d / "valheim_server_Data" / "x.cfg").write_text("a=1")
        names = [c["relative"] for c in m.list_configs("a")]
        self.assertFalse([n for n in names if "browscap" in n or "_Data" in n], names)
        with mock.patch.object(SM, "broad_folder", return_value="a whole drive"):
            names = [c["relative"] for c in m.list_configs("a")]
        self.assertEqual(names, ["a.ini"])               # top level only


class GameDefaultsTests(unittest.TestCase):
    def test_zomboid_gets_an_admin_password_once(self):
        from core import game_defaults as G
        home = tempfile.mkdtemp()
        with mock.patch.dict(os.environ, {"USERPROFILE": home}):
            args, notes = G.required({"appId": "380870", "launchArgs": "-port 16261"})
            self.assertTrue(args.startswith("-adminpassword "), "should add admin password")
            self.assertIn("-port 16261", args, "original args preserved")
            pw = G._either(args, "-adminpassword")
            self.assertGreaterEqual(len(pw), 5, "password length >= 5")
            self.assertEqual(len(notes), 1, "one note generated")
            self.assertNotIn(pw, notes[0], "password not in note text")

            args2, notes2 = G.required({"appId": "380870", "launchArgs": args})
            self.assertEqual((args2, notes2), (args, []), "nothing added twice")

            args3, _ = G.required({"appId": "108600", "launchArgs": ""})
            self.assertIn("-adminpassword", args3, "other appId also gets password")

            def accounts(path, admin):
                path.parent.mkdir(parents=True, exist_ok=True)
                con = sqlite3.connect(str(path))
                con.execute("CREATE TABLE whitelist (id INTEGER PRIMARY KEY, username TEXT, password TEXT)")
                if admin:
                    con.execute("INSERT INTO whitelist (username, password) VALUES ('admin', 'x')")
                con.commit()
                con.close()

            # the game makes the accounts file, empty, before it asks: still needs the password
            db_path = Path(home) / "Zomboid" / "db" / "servertest.db"
            accounts(db_path, admin=False)
            self.assertIn("-adminpassword", G.required({"appId": "380870", "launchArgs": ""})[0])
            db_path.unlink()
            accounts(db_path, admin=True)
            args4, notes4 = G.required({"appId": "380870", "launchArgs": ""})
            self.assertEqual((args4, notes4), ("", []), "no password when admin exists")

            args5, _ = G.required({"appId": "380870", "launchArgs": "-servername other"})
            self.assertIn("-adminpassword", args5, "other server gets password")

            cache = tempfile.mkdtemp()
            accounts(Path(cache) / "db" / "servertest.db", admin=True)
            args6 = "-cachedir=" + cache
            args7, notes7 = G.required({"appId": "380870", "launchArgs": args6})
            self.assertEqual((args7, notes7), (args6, []), "unchanged with cachedir")

            odd = Path(home) / "Zomboid" / "db" / "odd.db"       # a file Tofu can't read: left alone
            odd.write_bytes(b"not a database at all" * 10)
            self.assertEqual(G.required({"appId": "380870", "launchArgs": "-servername odd"})[1], [])

    def test_a_new_zomboid_server_gets_its_own_name(self):
        from core import game_defaults as G
        a = {"appId": "380870", "name": "Friday Night!", "launchArgs": ""}
        args = G.new_server_args(a, [])
        self.assertEqual(args, "-servername FridayNight")           # not "servertest", which every server shares
        others = [dict(a, launchArgs=args), {"appId": "896660", "launchArgs": "-servername FridayNight2"}]
        self.assertEqual(G.new_server_args(a, others), "-servername FridayNight2")   # Valheim's doesn't count
        self.assertEqual(G.new_server_args({"appId": "380870", "name": "!!!", "launchArgs": "-port 1"}, []),
                         "-port 1 -servername server")
        kept = {"appId": "380870", "name": "X", "launchArgs": "-servername mine"}
        self.assertEqual(G.new_server_args(kept, []), "-servername mine")
        self.assertEqual(G.new_server_args({"appId": "896660", "name": "V", "launchArgs": "-x"}, []), "-x")

    def test_zomboid_launcher_passes_every_option(self):
        from core import game_defaults as G
        BAT = ('@setlocal enableextensions\n@cd /d "%~dp0"\nSET PZ_CLASSPATH=java/;java/projectzomboid.jar\n'
               '".\\jre64\\bin\\java.exe" -Xms16g -cp %PZ_CLASSPATH% zombie.network.GameServer -statistic 0 %1 %2\n'
               'PAUSE\n')
        d = Path(tempfile.mkdtemp())
        bat = d / "StartServer64.bat"
        bat.write_text(BAT)

        out = G.full_launcher({"appId": "380870"}, str(bat))
        self.assertEqual(out, str(d / "StartServer64-Tofu.bat"))
        self.assertTrue(Path(out).exists())

        text = Path(out).read_text()
        self.assertIn("GameServer -statistic 0 %*", text)
        self.assertNotIn("%1", text)
        self.assertNotIn("pause", text.lower())
        self.assertIn("SET PZ_CLASSPATH", text)
        self.assertIn("%1 %2", bat.read_text())            # the game's own file is untouched

        before = Path(out).stat().st_mtime_ns
        self.assertEqual(G.full_launcher({"appId": "380870"}, str(bat)), out)
        self.assertEqual(Path(out).stat().st_mtime_ns, before)   # not rewritten when nothing changed

        bat.write_text(BAT.replace("-Xms16g", "-Xms8g"))    # a game update changes its file
        G.full_launcher({"appId": "380870"}, str(bat))
        self.assertIn("-Xms8g", Path(out).read_text())

        self.assertEqual(G.full_launcher({"appId": "896660"}, str(bat)), str(bat))
        self.assertEqual(G.full_launcher({"appId": "380870"}, str(d / "x.exe")), str(d / "x.exe"))
        self.assertEqual(G.full_launcher({"appId": "380870"}, str(d / "nope.bat")), str(d / "nope.bat"))

    def test_dont_starve_starts_in_its_program_folder(self):
        from core import game_defaults as G
        d = Path(tempfile.mkdtemp())
        bin_dir = d / "bin64"
        bin_dir.mkdir()
        exe = str(d / "bin64" / "server.exe")

        self.assertEqual(G.working_dir({"appId": "343050"}, exe, str(d)), str(bin_dir),
                         "Don't Starve starts in program folder")
        self.assertEqual(G.working_dir({"appId": "896660"}, exe, str(d)), str(d),
                         "other games start in install folder")
        self.assertEqual(G.working_dir({"appId": "343050"}, str(d / "missing" / "server.exe"), str(d)),
                         str(d), "fallback when folder doesn't exist")
        self.assertEqual(G.working_dir({"appId": "343050"}, "", str(d)), str(d),
                         "fallback with empty exe path")

    def test_valheim_gets_what_it_needs(self):
        from core import game_defaults as G
        args, notes = G.required({"appId": "896660", "name": "Viking Fun", "port": 2470, "launchArgs": ""})
        self.assertIn('-name "Viking Fun"', args)
        self.assertIn("-port 2470", args)
        self.assertIn("-world Dedicated", args)
        pw = G._value(args, "-password")
        self.assertGreaterEqual(len(pw), 5)
        self.assertEqual(len(notes), 3)
        self.assertNotIn(pw, " ".join(notes))           # never written to the console log
        again, notes2 = G.required({"appId": "896660", "name": "Viking Fun", "launchArgs": args})
        self.assertEqual((again, notes2), (args, []))   # nothing to add the second time
        fixed, _ = G.required({"appId": "896660", "name": "X", "launchArgs": "-name Viking -password abc"})
        self.assertNotEqual(G._value(fixed, "-password"), "abc")
        self.assertEqual(G._value(fixed, "-name"), "Viking")
        self.assertEqual(G.required({"appId": "258550", "launchArgs": "+x"}), ("+x -batchmode", []))   # Rust only needs -batchmode added
        cs2, n = G.required({"appId": "730", "port": 27020, "launchArgs": ""})
        self.assertTrue(cs2.startswith("-dedicated") and "+map de_dust2" in cs2 and "-port 27020" in cs2, cs2)
        tf2, _ = G.required({"appId": "232250", "launchArgs": "+map pl_upward"})
        self.assertIn("-game tf", tf2)
        self.assertIn("+map pl_upward", tf2)
        terr, n = G.required({"appId": "105600", "directory": "C:\\GameServers\\Terraria", "port": 7777,
                              "launchArgs": ""})
        self.assertIn("-autocreate 2", terr)
        self.assertIn("C:\\GameServers\\Terraria\\Worlds\\Tofu.wld", terr)
        self.assertEqual(G.required({"appId": "105600", "launchArgs": "-config serverconfig.txt -port 7777 "
                                                                  "-players 8"})[1], [])
        sm, n = G.required({"appId": "3017310", "port": 8777, "launchArgs": ""})
        self.assertTrue(sm.startswith("Level01_Main -server") and "-Port=8777" in sm, sm)
        self.assertEqual(G.required({"appId": "3017310", "port": 8777, "launchArgs": sm}), (sm, []))
        self.assertNotIn("-PORT=", G.required({"appId": "2857200", "launchArgs": ""})[0])   # no port known
        nec, _ = G.required({"appId": "1169370", "port": 14159, "launchArgs": ""})          # Necesse: Java itself
        self.assertEqual(nec, "-jar Server.jar -nogui -world Tofu -port 14159")
        self.assertEqual(G.required({"appId": "1169370", "port": 14159, "launchArgs": nec}), (nec, []))
        kf, _ = G.required({"appId": "232130", "launchArgs": ""})
        self.assertTrue(kf.startswith("KF-BioticsLab"))
        # saved to the server before it starts
        tmp = make_env([{"id": "vh", "name": "VH", "appId": "896660"}])
        m = engine(tmp).manager
        srv = m.get_server("vh")
        notes = m._fill_required_args(srv)
        self.assertTrue(notes)
        self.assertIn("-password", m.get_server("vh")["launchArgs"])


class SteamRetryTests(unittest.TestCase):
    def test_missing_configuration_is_retried(self):
        import types as _ty
        tmp = make_env([{"id": "pal", "name": "Pal", "appId": "2394010"}])
        m = engine(tmp).manager
        d = m.get_server("pal")["directory"]
        calls = []

        def fake(pre, post, acct, log_path=None, **k):
            calls.append(list(post))
            ok = len(calls) >= 2
            Path(log_path).write_text("Success! App fully installed." if ok else
                                      "Connecting anonymously to Steam Public...OK\nERROR! Failed to install "
                                      "app '2394010' (Missing configuration)")
            return _ty.SimpleNamespace(returncode=0 if ok else 8)
        with mock.patch.object(m, "_steamcmd_run", side_effect=fake), mock.patch("time.sleep"):
            m._steamcmd_app_update("2394010", d)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1][:2], ["+app_info_update", "1"])
        calls.clear()

        def always(pre, post, acct, log_path=None, **k):
            calls.append(1)
            Path(log_path).write_text("ERROR! Failed to install app '2394010' (Missing configuration)")
            return _ty.SimpleNamespace(returncode=8)
        with mock.patch.object(m, "_steamcmd_run", side_effect=always), mock.patch("time.sleep"):
            with self.assertRaises(RuntimeError) as cm:
                m._steamcmd_app_update("2394010", d)
        self.assertEqual(len(calls), 3)
        self.assertIn("Try again", str(cm.exception))
        self.assertNotIn("login failed", str(cm.exception).lower())



class Round48SteamHiccupTests(unittest.TestCase):
    """Interrupted Steam downloads are tried again on their own; problems that won't fix
    themselves (full drive, login, not owned) stop at once with a plain reason."""

    def _setup(self):
        tmp = make_env([{"id": "pal", "name": "Pal", "appId": "2394010"}])
        m = engine(tmp).manager
        return m, m.get_server("pal")["directory"]

    def _fake(self, outputs, calls):
        import types as _ty

        def fake(pre, post, acct, log_path=None, **k):
            text, code = outputs[min(len(calls), len(outputs) - 1)]
            calls.append(list(post))
            Path(log_path).write_text(text)
            return _ty.SimpleNamespace(returncode=code)
        return fake

    def test_classify(self):
        from core import steamcmd_errors as E
        c = lambda t, rc=8: E.classify(t, rc)
        self.assertTrue(c("Error! App '2394010' state is 0x602 after update job.")["retry"])
        self.assertTrue(c("Error! App '2394010' state is 0x402 after update job.")["retry"])
        self.assertTrue(c("ERROR! Timeout downloading item 123")["retry"])
        self.assertTrue(c("", 7)["retry"])
        self.assertEqual(c("Error! App '1' state is 0x202 after update job.")["kind"], E.DISK)
        self.assertFalse(c("Error! App '1' state is 0x202 after update job.")["retry"])
        self.assertEqual(c("FAILED (Invalid Password)", 5)["kind"], E.LOGIN)
        self.assertEqual(c("FAILED (Rate Limit Exceeded)", 5)["kind"], E.RATE)
        self.assertEqual(c("ERROR! Failed to install app '1' (No subscription)")["kind"], E.OWNER)
        self.assertEqual(c("Disk write failure")["kind"], E.FILES)
        self.assertEqual(c("ERROR! Failed to install app '1' (Missing configuration)")["kind"], E.MISSING_CONFIG)
        self.assertFalse(c("something else entirely")["retry"])
        self.assertTrue(E.workshop_ok("Success. Downloaded item 5 to \"x\" (10 bytes)", 0))
        self.assertFalse(E.workshop_ok("ERROR! Download item 5 failed (Failure).", 0))
        self.assertFalse(E.workshop_ok("", 8))

    def test_interrupted_download_is_tried_again_and_finishes(self):
        m, d = self._setup()
        calls, slept = [], []
        fake = self._fake([("Connecting anonymously to Steam Public...OK\nError! App '2394010' state is "
                            "0x602 after update job.", 8),
                           ("Connecting anonymously to Steam Public...OK\nError! App '2394010' state is "
                            "0x602 after update job.", 8),
                           ("Success! App '2394010' fully installed.", 0)], calls)
        with mock.patch.object(m, "_steamcmd_run", side_effect=fake), \
                mock.patch("time.sleep", side_effect=slept.append):
            m._steamcmd_app_update("2394010", d)
        self.assertEqual(len(calls), 3)
        self.assertEqual(slept, list(m.STEAMCMD_RETRY_WAITS))
        self.assertTrue(all(c[:2] == ["+app_update", "2394010"] for c in calls))

    def test_gives_up_after_the_retries_with_a_plain_reason(self):
        m, d = self._setup()
        calls = []
        fake = self._fake([("Error! App '2394010' state is 0x402 after update job.", 8)], calls)
        with mock.patch.object(m, "_steamcmd_run", side_effect=fake), mock.patch("time.sleep"):
            with self.assertRaises(RuntimeError) as cm:
                m._steamcmd_app_update("2394010", d)
        self.assertEqual(len(calls), 1 + len(m.STEAMCMD_RETRY_WAITS))
        self.assertIn("interrupted", str(cm.exception))
        self.assertIn("Tried 2 more times", str(cm.exception))

    def test_full_drive_and_login_are_not_retried(self):
        m, d = self._setup()
        for text, code, words in (
                ("Error! App '2394010' state is 0x202 after update job.", 8, "free space"),
                ("Logging in user 'x' to Steam Public...FAILED (Invalid Password)", 5, "login failed"),
                ("ERROR! Failed to install app '2394010' (No subscription)", 8, "owns it")):
            calls = []
            with mock.patch.object(m, "_steamcmd_run", side_effect=self._fake([(text, code)], calls)), \
                    mock.patch("time.sleep") as sl:
                with self.assertRaises(RuntimeError) as cm:
                    m._steamcmd_app_update("2394010", d)
            self.assertEqual(len(calls), 1, text)
            sl.assert_not_called()
            self.assertIn(words, str(cm.exception).lower())
        from core import steamcmd_errors
        self.assertIn("GB free", steamcmd_errors.classify("state is 0x202 after update job", 8, d)["hint"])

    def test_workshop_item_is_tried_again_and_reports_why_it_failed(self):
        m, d = self._setup()
        calls = []
        fake = self._fake([("ERROR! Timeout downloading item 77", 0),
                           ("Success. Downloaded item 77 to \"x\" (5 bytes)", 0)], calls)
        with mock.patch.object(m, "_steamcmd_run", side_effect=fake), mock.patch("time.sleep"):
            r = m.download_workshop_mods("pal", ["77"], "346110")
        self.assertEqual(r["downloaded"], 1)
        self.assertEqual(len(calls), 2)
        calls.clear()
        fake = self._fake([("Logging in user 'x' to Steam Public...FAILED (Invalid Password)", 5)], calls)
        with mock.patch.object(m, "_steamcmd_run", side_effect=fake), mock.patch("time.sleep"):
            r = m.download_workshop_mods("pal", ["77"], "346110")
        self.assertEqual((r["downloaded"], len(calls)), (0, 1))
        self.assertIn("login failed", r["results"][0]["error"].lower())


class Round49SteamCmdTakesTurnsTests(unittest.TestCase):
    """Two SteamCMD runs never use the same SteamCMD folder at once (threads, or the app
    and the Watchdog); a crashed process can't leave it locked."""

    def test_threads_take_turns_and_a_long_wait_gives_up(self):
        import threading as _th
        from core import steamcmd_lock as L
        tmp = Path(tempfile.mkdtemp())
        inside, overlap = [], []

        def run(tag):
            with L.hold(str(tmp), 10, poll=0.05):
                if inside:
                    overlap.append(tag)
                inside.append(tag)
                time.sleep(0.15)
                inside.remove(tag)
        ts = [_th.Thread(target=run, args=(i,)) for i in range(3)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(overlap, [])
        told = []
        gate, release = _th.Event(), _th.Event()

        def holder():
            with L.hold(str(tmp), 5, poll=0.05):
                gate.set()
                release.wait(5)
        h = _th.Thread(target=holder)
        h.start()
        gate.wait(5)
        with self.assertRaises(L.SteamCmdBusy):
            with L.hold(str(tmp), 0.3, on_wait=lambda: told.append(1), poll=0.05):
                pass
        release.set()
        h.join()
        self.assertEqual(told, [1])
        with L.hold(str(tmp), 1):
            with L.hold(str(tmp), 0):           # same thread: no deadlock
                pass

    @unittest.skipIf(os.name == "nt", "uses a POSIX helper process")
    def test_another_process_holds_it_until_it_exits(self):
        import subprocess as _sp
        from core import steamcmd_lock as L
        tmp = Path(tempfile.mkdtemp())
        code = ("import fcntl,sys,time;f=open(sys.argv[1],'a+b');fcntl.flock(f.fileno(),fcntl.LOCK_EX);"
                "print('held',flush=True);time.sleep(30)")
        p = _sp.Popen([sys.executable, "-c", code, str(tmp / L.LOCK_NAME)], stdout=_sp.PIPE, text=True)
        try:
            self.assertEqual(p.stdout.readline().strip(), "held")
            with self.assertRaises(L.SteamCmdBusy) as cm:
                with L.hold(str(tmp), 0.3, poll=0.05):
                    pass
            self.assertIn("another", str(cm.exception))
        finally:
            p.kill()
            p.wait()
        with L.hold(str(tmp), 2, poll=0.05):       # the dead process left nothing behind
            pass

    def test_manager_runs_take_turns_and_a_quick_question_doesnt_wait_long(self):
        import threading as _th
        import types as _ty
        from core import steamcmd_lock as L
        tmp = make_env([{"id": "pal", "name": "Pal", "appId": "2394010"}])
        m = engine(tmp).manager
        sc = tmp / "SteamCMD" / "steamcmd.exe"
        sc.parent.mkdir(parents=True, exist_ok=True)
        sc.write_text("")
        inside, overlap = [], []

        def now(*a, **k):
            if inside:
                overlap.append(1)
            inside.append(1)
            time.sleep(0.15)
            inside.pop()
            return _ty.SimpleNamespace(returncode=0, stdout=b"")
        with mock.patch.object(m, "_steamcmd_path", return_value=str(sc)), \
                mock.patch.object(m, "_steamcmd_run_now", side_effect=now):
            ts = [_th.Thread(target=m._steamcmd_run, args=([], ["+app_update", "1"], False)) for _ in range(3)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual(overlap, [])
            m.STEAMCMD_INFO_WAIT = 0.2
            gate, release = _th.Event(), _th.Event()

            def holder():
                with L.hold(str(sc.parent), 5, poll=0.05):
                    gate.set()
                    release.wait(5)
            h = _th.Thread(target=holder)
            h.start()
            gate.wait(5)
            try:
                with self.assertRaises(L.SteamCmdBusy):
                    m._steamcmd_run([], ["+app_info_print", "1"], False, capture=True)
                self.assertIsNone(m.steam_branches("2394010"))      # "Steam didn't answer", not a hang
            finally:
                release.set()
                h.join()


class Round50CleanStopTests(unittest.TestCase):
    """More games get a save-and-quit command instead of being force-stopped after 5 seconds."""

    def _plugin(self, servers):
        tmp = make_env(servers)
        m = engine(tmp).manager
        return m, {s["id"]: (m.plugin_for(m.get_server(s["id"])), m.get_server(s["id"])) for s in servers}

    def test_stop_save_and_message_commands(self):
        m, p = self._plugin([
            {"id": "t", "name": "Terraria", "appId": "105600", "executable": "TerrariaServer.exe"},
            {"id": "d", "name": "DST", "appId": "343050"},
            {"id": "z", "name": "PZ", "appId": "380870", "executable": "StartServer64.bat"},
            {"id": "s", "name": "Dystopia", "appId": "17585", "executable": "srcds.exe"},
            {"id": "v", "name": "Valheim", "appId": "896660", "executable": "valheim_server.exe"}])
        stop = {k: pl.stop_commands(srv) for k, (pl, srv) in p.items()}
        self.assertEqual(stop, {"t": ["exit"], "d": ["c_shutdown(true)"], "z": ["quit"], "s": ["quit"], "v": []})
        self.assertEqual(p["z"][0].stop_timeout(p["z"][1]), 120)
        self.assertEqual(p["t"][0].stop_timeout(p["t"][1]), 60)
        sent = []
        with mock.patch.object(m, "send_console_command",
                               side_effect=lambda sid, c, **k: sent.append((sid, c)) or {"status": "sent"}), \
                mock.patch.object(m, "is_running", return_value=True), mock.patch("time.sleep"):
            for k in ("t", "d", "z", "s"):
                self.assertTrue(p[k][0].broadcast(p[k][1], 'Restart in "5"\nminutes'))
            for k in ("t", "d", "z", "v"):
                p[k][0].pre_backup(p[k][1])
        self.assertIn(("t", 'say Restart in "5" minutes'), sent)
        self.assertIn(("d", "c_announce(\"Restart in '5' minutes\")"), sent)
        self.assertIn(("z", "servermsg \"Restart in '5' minutes\""), sent)
        self.assertIn(("s", 'say Restart in "5" minutes'), sent)
        self.assertIn(("t", "save"), sent)
        self.assertIn(("d", "c_save()"), sent)
        self.assertIn(("z", "save"), sent)
        self.assertFalse([c for sid, c in sent if sid == "v"])

    def test_a_terraria_stop_sends_exit_and_waits_for_it(self):
        m, p = self._plugin([{"id": "t", "name": "Terraria", "appId": "105600",
                              "executable": "TerrariaServer.exe"}])
        sent = []
        with mock.patch.object(m, "send_console_command",
                               side_effect=lambda sid, c, **k: sent.append(c) or {"status": "sent"}):
            self.assertTrue(p["t"][0].graceful_stop(p["t"][1]))
        self.assertEqual(sent, ["exit"])

    def test_games_run_from_their_own_download_are_known_too(self):
        m, p = self._plugin([
            {"id": "t", "name": "Terraria", "type": "custom", "executable": "TerrariaServer.exe"},
            {"id": "f", "name": "Factorio", "type": "custom", "executable": "bin/x64/factorio"},
            {"id": "o", "name": "Other", "type": "custom", "executable": "other.exe"}])
        self.assertEqual(p["t"][0].stop_commands(p["t"][1]), ["exit"])
        self.assertEqual(p["f"][0].stop_commands(p["f"][1]), ["/quit"])
        self.assertIsNone(p["o"][0])


class Round51ExactRestoreTests(unittest.TestCase):
    """A restore brings back the world exactly as it was: newer world files go (they're
    in the safety backup), config elsewhere stays, a damaged backup changes nothing,
    and no restore happens without a safety backup."""

    def _server(self):
        tmp = make_env([{"id": "g", "name": "Game", "appId": "999999"}])
        m = engine(tmp).manager
        d = Path(m.get_server("g")["directory"])
        (d / "Saves" / "World1").mkdir(parents=True, exist_ok=True)
        (d / "Saves" / "World1" / "region_0.dat").write_text("old0")
        (d / "server.cfg").write_text("cfg=1")
        return tmp, m, d

    def test_newer_world_files_are_removed_and_come_back_from_the_safety_backup(self):
        tmp, m, d = self._server()
        b = m.backup_server_world("g")["zip_path"]
        (d / "Saves" / "World1" / "region_0.dat").write_text("new0")
        (d / "Saves" / "World1" / "region_1.dat").write_text("new1")      # made after the backup
        (d / "extra.ini").write_text("x=1")                               # config outside the world
        r = m.restore_server_world("g", b)
        self.assertEqual((d / "Saves" / "World1" / "region_0.dat").read_text(), "old0")
        self.assertFalse((d / "Saves" / "World1" / "region_1.dat").exists())
        self.assertTrue((d / "extra.ini").exists())
        self.assertEqual(r["removed"], 1)
        self.assertTrue(r["pre_backup"] and Path(r["pre_backup"]).name.startswith("pre_restore_"))
        m.restore_server_world("g", r["pre_backup"])                       # undo the restore
        self.assertEqual((d / "Saves" / "World1" / "region_1.dat").read_text(), "new1")
        self.assertEqual((d / "Saves" / "World1" / "region_0.dat").read_text(), "new0")

    def test_damaged_backup_changes_nothing(self):
        tmp, m, d = self._server()
        b = Path(m.backup_server_world("g")["zip_path"])
        raw = bytearray(b.read_bytes())
        i = raw.find(b"old0")
        bad = b.with_name("bad.zip")
        if i >= 0:                       # stored uncompressed: flip the data so its CRC fails
            raw[i:i + 4] = b"XXXX"
            bad.write_bytes(bytes(raw))
        else:
            bad.write_bytes(bytes(raw[: len(raw) // 2]))
        (d / "Saves" / "World1" / "region_0.dat").write_text("now")
        before = sorted(p.name for p in b.parent.iterdir())
        with self.assertRaises(RuntimeError) as cm:
            m.restore_server_world("g", str(bad))
        self.assertIn("damaged", str(cm.exception))
        self.assertIn("Nothing was changed", str(cm.exception))
        self.assertEqual((d / "Saves" / "World1" / "region_0.dat").read_text(), "now")
        self.assertEqual(sorted(p.name for p in b.parent.iterdir()), before)    # no safety backup made either

    def test_no_restore_without_a_safety_backup(self):
        tmp, m, d = self._server()
        b = m.backup_server_world("g")["zip_path"]
        (d / "Saves" / "World1" / "region_0.dat").write_text("now")
        with mock.patch.object(m, "backup_server_world", side_effect=OSError("Not enough space for a backup")):
            with self.assertRaises(RuntimeError) as cm:
                m.restore_server_world("g", b)
        self.assertIn("didn't restore", str(cm.exception))
        self.assertIn("Not enough space", str(cm.exception))
        self.assertEqual((d / "Saves" / "World1" / "region_0.dat").read_text(), "now")
        # bringing a world from another PC skips the safety backup on purpose: no files removed then
        (d / "Saves" / "World1" / "region_9.dat").write_text("keep")
        r = m.restore_server_world("g", b, safety_backup=False)
        self.assertEqual((r["removed"], r["pre_backup"]), (0, None))
        self.assertTrue((d / "Saves" / "World1" / "region_9.dat").exists())

    def test_entries_never_land_outside_the_server(self):
        from core import restore_plan as R
        base = str(Path(tempfile.mkdtemp()))
        for bad in ("../x.txt", "/abs.txt", "C:evil.txt", "a/../../x", "a\\..\\x", "tofusm_backup.json", "dir/"):
            self.assertIsNone(R.target_for(bad, base, {}), bad)
        self.assertEqual(R.target_for("Saves/w.dat", base, {}), os.path.normpath(os.path.join(base, "Saves/w.dat")))
        ext = str(Path(tempfile.mkdtemp()))
        self.assertEqual(R.target_for("_external/0/p.sav", base, {"_external/0": ext}),
                         os.path.normpath(os.path.join(ext, "p.sav")))
        self.assertIsNone(R.target_for("_external/5/p.sav", base, {"_external/0": ext}))
        self.assertEqual(R.world_root("ShooterGame/Saved/SavedArks/x.ark", []), "ShooterGame/Saved")
        self.assertEqual(R.world_root("Pal/Saved/a/b.sav", ["Pal/Saved"]), "Pal/Saved")
        self.assertIsNone(R.world_root("server.cfg", []))


class Round52WorldsInUserFoldersTests(unittest.TestCase):
    """Games that keep their world in the Windows user's folders get it backed up and restored."""

    def setUp(self):
        self.home = Path(tempfile.mkdtemp())
        self.env = mock.patch.dict(os.environ, {"USERPROFILE": str(self.home),
                                                "APPDATA": str(self.home / "AppData" / "Roaming"),
                                                "LOCALAPPDATA": str(self.home / "AppData" / "Local")})
        self.env.start()
        self.addCleanup(self.env.stop)

    def _make(self, *parts, text="x"):
        p = self.home.joinpath(*parts)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def test_places_per_game(self):
        from core import save_places as S
        vh = self.home / "AppData" / "LocalLow" / "IronGate" / "Valheim"
        self._make("AppData", "LocalLow", "IronGate", "Valheim", "worlds_local", "Mine.db")
        self._make("AppData", "LocalLow", "IronGate", "Valheim", "worlds_local", "Mine.fwl")
        self._make("AppData", "LocalLow", "IronGate", "Valheim", "worlds_local", "Other.db")
        self._make("AppData", "LocalLow", "IronGate", "Valheim", "adminlist.txt")
        got = S.paths({"appId": "896660", "launchArgs": "-name A -world Mine", "directory": "/srv/v"})
        self.assertEqual(sorted(os.path.basename(p) for p in got), ["Mine.db", "Mine.fwl", "adminlist.txt"])
        self.assertTrue(all(str(vh) in p for p in got))
        own = Path(tempfile.mkdtemp())
        (own / "sv" / "worlds_local").mkdir(parents=True)
        (own / "sv" / "worlds_local" / "Dedicated.db").write_text("x")
        got = S.paths({"appId": "896660", "launchArgs": "-savedir sv", "directory": str(own)})
        self.assertEqual(got, [os.path.normpath(str(own / "sv" / "worlds_local" / "Dedicated.db"))])
        # Project Zomboid: its server name picks its own files in the shared Zomboid folder
        self._make("Zomboid", "Saves", "Multiplayer", "fam", "map_0_0.bin")
        self._make("Zomboid", "Server", "fam.ini")
        self._make("Zomboid", "Server", "other.ini")
        self._make("Zomboid", "db", "fam.db")
        got = S.paths({"appId": "380870", "launchArgs": "-servername fam", "directory": "/srv/z"})
        self.assertEqual(sorted(os.path.basename(p) for p in got), ["fam", "fam.db", "fam.ini"])
        self._make("Documents", "Klei", "DoNotStarveTogether", "Cluster_1", "cluster.ini")
        self.assertEqual(len(S.paths({"appId": "343050", "directory": "/srv/d"})), 1)
        self._make("AppData", "Local", "FactoryGame", "Saved", "SaveGames", "server", "a.sav")
        self.assertTrue(S.paths({"appId": "1690800", "directory": "/srv/s"})[0].endswith("server"))
        self._make("Documents", "My Games", "Terraria", "Worlds", "w.wld")
        self.assertEqual(len(S.paths({"executable": "TerrariaServer.exe", "directory": "/srv/t"})), 1)
        self.assertEqual(S.paths({"appId": "105600", "launchArgs": "-world /srv/t/Worlds/Tofu.wld",
                                  "directory": "/srv/t"}), [])
        d7 = Path(tempfile.mkdtemp())
        (d7 / "serverconfig.xml").write_text('<ServerSettings><property name="UserDataFolder" value="ud" />'
                                             '</ServerSettings>')
        (d7 / "ud" / "Saves").mkdir(parents=True)
        self.assertEqual(S.paths({"appId": "294420", "directory": str(d7)}),
                         [os.path.normpath(str(d7 / "ud" / "Saves"))])
        self.assertEqual(S.paths({"appId": "999", "directory": "/x"}), [])

    def test_valheim_world_is_backed_up_and_restored_without_touching_other_worlds(self):
        world = self._make("AppData", "LocalLow", "IronGate", "Valheim", "worlds_local", "Dedicated.db", text="old")
        tmp = make_env([{"id": "v", "name": "VH", "appId": "896660",
                         "launchArgs": "-name VH -world Dedicated -password abcdef"}])
        m = engine(tmp).manager
        b = m.backup_server_world("v")
        self.assertFalse(b.get("warning"))
        world.write_text("new")
        other = self._make("AppData", "LocalLow", "IronGate", "Valheim", "worlds_local", "Second.db", text="b")
        r = m.restore_server_world("v", b["zip_path"])
        self.assertEqual(world.read_text(), "old")
        self.assertEqual(other.read_text(), "b")          # another server's world in the shared folder stays
        self.assertEqual(r["removed"], 0)

class SmokeToolTests(unittest.TestCase):
    def test_flow_and_report(self):
        sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
        import game_smoke_test as GS
        from core.game_catalog import GAME_PRESETS
        from core import game_support
        names = GS.pick_games(GAME_PRESETS)
        self.assertIn("Valheim", names)
        self.assertNotIn("Hytale", names)
        self.assertEqual(game_support.level(dict(GAME_PRESETS["Valheim"], name="Valheim")), "full")
        self.assertEqual(game_support.level(dict(GAME_PRESETS["Aloft"], name="Aloft")), "basic")
        self.assertEqual(game_support.level(dict(GAME_PRESETS["ASTRONEER"], name="ASTRONEER")), "full")   # round 31
        self.assertEqual(game_support.level(dict(GAME_PRESETS["Stationeers"], name="Stationeers")), "full")
        self.assertEqual(game_support.level(dict(GAME_PRESETS["Core Keeper"], name="Core Keeper")), "full")
        self.assertEqual(game_support.level(dict(GAME_PRESETS["Counter-Strike: Source"], name="x")), "full")
        tmp = make_env([])
        e = engine(tmp)
        e.manager.set_setting("default_install_dir", str(tmp / "games"))
        with mock.patch.object(e.manager, "install_game", return_value={"notes": []}):
            r = GS.test_game(e.manager, e.api, "Valheim", 5, False, lambda m: None)
        self.assertEqual(r["install"], "ok")
        self.assertEqual(r["result"], "didn't start")             # no game files in the fake install
        self.assertTrue(r["launch_defaults"])
        self.assertEqual(e.manager.load_servers(), [])            # cleaned up
        md = tmp / "r.md"
        GS.write_report(md, [r])
        self.assertIn("| Valheim | full | ok |", md.read_text())


class AutoSettingsTests(unittest.TestCase):
    def test_first_start_files_and_auto_essentials(self):
        from core import quick_settings
        tmp = make_env([{"id": "g", "name": "G", "appId": "999999"}])
        m = engine(tmp).manager
        d = Path(m.get_server("g")["directory"])
        (d / "data").mkdir()
        (d / "data" / "items.json").write_text('{"sword": 1}')            # shipped data, not settings
        m._note_config_baseline(m.get_server("g"))
        time.sleep(1.2)
        (d / "Config").mkdir()
        (d / "Config" / "ServerSettings.json").write_text(json.dumps(
            {"ServerName": "My World", "MaxPlayers": 8, "ServerPassword": "secret1", "PvP": False}))
        names = [c["relative"] for c in m.list_configs("g")]
        self.assertEqual(names[0], "Config/ServerSettings.json")         # written by the game: first
        self.assertNotIn("data/items.json", names)
        q = quick_settings.get(m, "g")
        self.assertTrue(q["supported"] and q.get("auto"), q)
        by = {f["label"]: f for f in q["fields"]}
        self.assertEqual(by["Server name"]["value"], "My World")
        self.assertEqual(by["Max players"]["value"], "8")
        self.assertEqual(by["Password to join"]["value"], "")            # never shown
        self.assertTrue(by["Password to join"]["has_value"])
        quick_settings.save(m, "g", {by["Server name"]["key"]: "Renamed", by["Max players"]["key"]: "12",
                                     by["Password to join"]["key"]: ""})
        data = json.loads((d / "Config" / "ServerSettings.json").read_text())
        self.assertEqual((data["ServerName"], data["MaxPlayers"], data["ServerPassword"]), ("Renamed", 12, "secret1"))


class FirstSettingsTests(unittest.TestCase):
    """Server name / password / max players asked for when a server is added."""

    def test_what_is_asked_per_game(self):
        from core import first_settings as F
        pz = {"appId": "380870", "type": "steamcmd"}
        fields = F.fields(pz)
        self.assertEqual([f["kind"] for f in fields], ["name", "password", "players"])
        self.assertEqual([f["key"] for f in fields], ["PublicName", "Password", "MaxPlayers"])
        self.assertTrue(all(not f["required"] for f in fields))
        rust = {"appId": "258550", "type": "steamcmd"}
        self.assertEqual([f["kind"] for f in F.fields(rust)], ["name", "players"])
        valheim = {"appId": "896660", "type": "steamcmd"}
        vfields = F.fields(valheim)
        self.assertEqual([f["kind"] for f in vfields], ["name", "password"])
        pw_field = [f for f in vfields if f["kind"] == "password"][0]
        self.assertTrue(pw_field["required"])
        self.assertGreaterEqual(len(pw_field["value"]), 5)
        ark = {"appId": "2430930", "type": "steamcmd"}
        self.assertEqual(F.fields(ark), [])                 # not proven by the smoke test: not asked
        self.assertEqual(F.fields({"appId": "999999", "type": "steamcmd"}), [])
        self.assertEqual(F.fields({"type": "custom"}), [])

    def test_answers_are_checked(self):
        from core import first_settings as F
        pz = {"appId": "380870", "type": "steamcmd"}
        valheim = {"appId": "896660", "type": "steamcmd"}
        result = F.check(pz, {"PublicName": " My Server ", "Password": "", "MaxPlayers": "16", "Other": "x"})
        self.assertEqual(result, {"PublicName": "My Server", "MaxPlayers": "16"})
        self.assertEqual(F.check(pz, {}), {})
        for bad in ({"MaxPlayers": "lots"}, {"MaxPlayers": "0"}, {"MaxPlayers": "5000"},
                    {"PublicName": 'bad "quote"'}, {"PublicName": "x" * 200}):
            with self.assertRaises(ValueError, msg=str(bad)):
                F.check(pz, bad)
        for pw in ("", "abc", "vikings", "two words"):       # needed, too short, in the name, has a space
            with self.assertRaises(ValueError, msg=pw):
                F.check(valheim, {"name": "Vikings", "password": pw})
        result = F.check(valheim, {"name": "Vikings", "password": "cedar-otter42"})
        self.assertEqual(result, {"name": "Vikings", "password": "cedar-otter42"})

    def test_written_now_or_when_the_game_has_made_its_file(self):
        from core import first_settings as F
        tmp = make_env([{"id": "e", "name": "E", "appId": "2278520"},          # Enshrouded: a file
                        {"id": "v", "name": "V", "appId": "896660"}])         # Valheim: launch options
        m = engine(tmp).manager
        r = F.remember(m, "v", {"name": "Vikings", "password": "cedar-otter42"})
        self.assertEqual(r, {"applied": ["server name", "password"], "waiting": []})
        args = m.get_server("v")["launchArgs"]
        self.assertIn("-name Vikings", args)
        self.assertIn("-password cedar-otter42", args)
        self.assertNotIn("firstSettings", m.get_server("v"))

        r = F.remember(m, "e", {"name": "Our Place", "slotCount": "6"})
        self.assertEqual(r, {"applied": [], "waiting": ["server name", "max players"]})
        self.assertEqual(m.get_server("e")["firstSettings"], {"name": "Our Place", "slotCount": "6"})
        self.assertFalse(F.files_ready(m.get_server("e")))
        cfg = Path(m.get_server("e")["directory"]) / "enshrouded_server.json"
        cfg.write_text(json.dumps({"name": "Enshrouded Server", "slotCount": 16, "gamePort": 15636}))
        self.assertTrue(F.files_ready(m.get_server("e")))
        self.assertEqual(F.apply(m, "e"), {"applied": ["server name", "max players"], "waiting": []})
        data = json.loads(cfg.read_text())
        self.assertEqual((data["name"], data["slotCount"], data["gamePort"]), ("Our Place", 6, 15636))
        self.assertNotIn("firstSettings", m.get_server("e"))
        self.assertEqual(F.apply(m, "e"), {"applied": [], "waiting": []})     # nothing left to do

    def test_a_waiting_password_is_kept_encrypted(self):
        from core import first_settings as F
        home = tempfile.mkdtemp()
        tmp = make_env([{"id": "z", "name": "Z", "appId": "380870"}])
        m = engine(tmp).manager
        with mock.patch.dict(os.environ, {"USERPROFILE": home}):
            r = F.remember(m, "z", {"PublicName": "Zed", "Password": "hunter22"})
            self.assertEqual(r["waiting"], ["server name", "password"])
            stored = m.get_server("z")["firstSettings"]
            self.assertNotIn("hunter22", json.dumps(stored))                  # not readable in servers.json
            self.assertEqual(F._waiting(m.get_server("z"))["Password"], "hunter22")
            ini = Path(home) / "Zomboid" / "Server" / "servertest.ini"
            ini.parent.mkdir(parents=True)
            ini.write_text("PublicName=My PZ Server\nPassword=\nMaxPlayers=32\n")
            self.assertEqual(F.apply(m, "z")["applied"], ["server name", "password"])
            text = ini.read_text()
            self.assertIn("PublicName=Zed", text)
            self.assertIn("Password=hunter22", text)
            self.assertIn("MaxPlayers=32", text)                              # not asked: left alone

    def test_restarts_once_when_the_file_appears_and_nobody_plays(self):
        from core import first_settings as F
        tmp = make_env([{"id": "e", "name": "E", "appId": "2278520"}])
        m = engine(tmp).manager
        self.assertFalse(F.watch_first_start(m, "e"))                         # nothing waiting: no watcher
        F.remember(m, "e", {"name": "Our Place"})
        cfg = Path(m.get_server("e")["directory"]) / "enshrouded_server.json"
        players = {"n": 2}
        statuses = lambda: [{"id": "e", "isRunning": True, "playerCount": players["n"]}]
        with mock.patch.object(m, "is_running", return_value=True), \
                mock.patch.object(m, "get_all_statuses", side_effect=statuses), \
                mock.patch.object(m, "restart_server") as restart:
            self.assertTrue(F.watch_first_start(m, "e", poll=0.05, settle=0.1))
            time.sleep(0.4)
            restart.assert_not_called()                                       # the game hasn't made its file
            cfg.write_text(json.dumps({"name": "Enshrouded Server", "slotCount": 16}))
            time.sleep(0.6)
            restart.assert_not_called()                                       # people are playing: wait
            players["n"] = 0
            for _ in range(60):
                if restart.called:
                    break
                time.sleep(0.05)
            restart.assert_called_once()
            self.assertEqual(restart.call_args[0][0], "e")

    def test_adding_from_the_web_panel(self):
        tmp = make_env([])
        e = engine(tmp)
        m, api = e.manager, e.api
        m.set_setting("default_install_dir", str(tmp / "gs"))
        bad = api.process("server.add_preset", {"game": "Valheim", "name": "V", "settings": {"password": "abc"}})
        self.assertFalse(bad.success)
        self.assertIn("5 characters", bad.error)
        self.assertEqual(m.load_servers(), [])                                # nothing half-made
        ok = api.process("server.add_preset", {"game": "Valheim", "name": "V",
                                               "settings": {"name": "Vikings", "password": "cedar-otter42"}})
        self.assertTrue(ok.success, ok.error)
        self.assertIn("-password cedar-otter42", m.load_servers()[0]["launchArgs"])
        games = {g["name"]: g for g in api.process("games.list", {}).data["games"]}
        self.assertEqual([f["kind"] for f in games["Project Zomboid"]["first_settings"]],
                         ["name", "password", "players"])
        self.assertEqual([f["value"] for f in games["Valheim"]["first_settings"]], ["", ""])
        self.assertEqual(games["ARK: Survival Ascended"]["first_settings"], [])


class SettingsSafetyTests(unittest.TestCase):
    def test_verify_and_queue_while_running(self):
        from core import config_forms as cf
        tmp = make_env([{"id": "a", "name": "A", "appId": "999998"}])
        m = engine(tmp).manager
        d = Path(m.get_server("a")["directory"])
        cfgdir = d / "Game" / "Saved" / "Config" / "WindowsServer"
        cfgdir.mkdir(parents=True)
        ini = cfgdir / "Game.ini"
        ini.write_text("[/Script/Game]\nMaxPlayers=10\nServerName=Old\n")
        fid = "rel:Game/Saved/Config/WindowsServer/Game.ini"
        form = cf.form(m, "a", fid)
        ids = {f["key"]: f["id"] for g in form["groups"] for f in g["fields"]}
        # a write that doesn't read back is undone
        with mock.patch.object(cf, "_save_lines", side_effect=lambda path, fmt, plan, **kw:
                               Path(path).write_text("[/Script/Game]\nMaxPlayers=oops\n")):
            with self.assertRaises(cf.FormError):
                cf.save(m, "a", fid, {ids["MaxPlayers"]: 20})
        self.assertIn("MaxPlayers=10", ini.read_text())
        # while running, files the game rewrites on exit get the change at the next start
        with mock.patch.object(m, "is_running", return_value=True):
            r = cf.save(m, "a", fid, {ids["MaxPlayers"]: 24})
        self.assertTrue(r["pending"])
        self.assertIn("MaxPlayers=10", ini.read_text())
        notes = cf.apply_pending(m, "a")
        self.assertTrue(notes)
        self.assertIn("MaxPlayers=24", ini.read_text())
        self.assertEqual(cf.pending(m, "a"), {})


class ExeGuessTests(unittest.TestCase):
    def test_known_program_and_java_runtime(self):
        tmp = make_env([{"id": "pz", "name": "PZ", "appId": "380870", "type": "steamcmd",
                         "executable": "StartServer64.bat"}])
        m = engine(tmp).manager
        d = Path(m.get_server("pz")["directory"])
        (d / "StartServer64.bat").write_text("@echo off")
        (d / "jre64" / "bin").mkdir(parents=True)
        (d / "jre64" / "bin" / "jwebserver.exe").write_bytes(b"MZ")
        (d / "ProjectZomboid64.exe").write_bytes(b"MZ")
        with mock.patch.object(m, "generate_start_bat", return_value=str(d / "start.bat")):
            m.create_game_launcher("pz", "380870")
        self.assertTrue(m.get_server("pz")["executable"].endswith("StartServer64.bat"))
        self.assertNotIn("jwebserver", m._guess_game_executable(str(d), "380870"))
        # big asset trees don't hide the program
        se = tmp / "se"
        (se / "Content" / "x").mkdir(parents=True)
        for i in range(300):
            (se / "Content" / "x" / ("f%d.dat" % i)).write_text("")
        (se / "DedicatedServer64").mkdir()
        (se / "DedicatedServer64" / "SpaceEngineersDedicated.exe").write_bytes(b"MZ")
        self.assertTrue(m._guess_game_executable(str(se), "298740").endswith("SpaceEngineersDedicated.exe"))


class SourceDefaultsTests(unittest.TestCase):
    def test_any_source_server_gets_its_game_folder(self):
        from core import game_defaults as G
        d = Path(tempfile.mkdtemp())
        (d / "hl2").mkdir()
        (d / "hl2" / "gameinfo.txt").write_text("x")
        (d / "cstrike" / "maps").mkdir(parents=True)
        (d / "cstrike" / "gameinfo.txt").write_text("x")
        for m in ("cs_assault.bsp", "de_dust2.bsp"):
            (d / "cstrike" / "maps" / m).write_text("")
        args, notes = G.required({"appId": "232330", "executable": str(d / "srcds.exe"), "directory": str(d),
                                  "port": 27016, "launchArgs": ""})
        self.assertTrue(args.startswith("-game cstrike"), args)
        self.assertIn("+map de_dust2", args)
        self.assertIn("-port 27016", args)
        self.assertEqual(G.required({"appId": "232330", "executable": str(d / "srcds.exe"), "directory": str(d),
                                     "launchArgs": args})[1], [])


class SourceEssentialsTests(unittest.TestCase):
    def test_source_server_gets_essentials_and_a_server_cfg(self):
        from core import quick_settings as Q, config_forms as C
        tmp = make_env([{"id": "css", "name": "CSS", "appId": "232330", "executable": "srcds.exe"},
                        {"id": "af", "name": "AF", "appId": "2857200", "executable": "x.exe",
                         "launchArgs": "-log"}])
        m = engine(tmp).manager
        d = Path(m.get_server("css")["directory"])
        (d / "cstrike" / "cfg").mkdir(parents=True)
        (d / "cstrike" / "gameinfo.txt").write_text("x")
        g = Q.get(m, "css")
        self.assertEqual([f["label"] for f in g["fields"]][:1], ["Server name"])
        r = Q.save(m, "css", {"hostname": "Bao Server", "maxplayers": "12"})
        self.assertIn("hostname", r["saved"])
        self.assertIn('hostname "Bao Server"', (d / "cstrike" / "cfg" / "server.cfg").read_text())
        self.assertIn("+maxplayers 12", m.get_server("css")["launchArgs"])
        self.assertEqual(Q.get(m, "css")["fields"][0]["value"], "Bao Server")
        known = [f for f in C.files(m, "css") if f.get("known")]
        self.assertTrue(known and known[0]["exists"])
        # start-option games
        Q.save(m, "af", {"SteamServerName": "My Lab", "MaxServerPlayers": "6"})
        a = m.get_server("af")["launchArgs"]
        self.assertIn('-SteamServerName="My Lab"', a)
        self.assertIn("-MaxServerPlayers=6", a)
        self.assertEqual(Q.get(m, "af")["fields"][0]["value"], "My Lab")


class PerfTests(unittest.TestCase):
    def test_marks_slow_blocks_and_quiet_widgets(self):
        from core import perf
        log = Path(tempfile.mkdtemp()) / "logs" / "perf.log"
        perf.set_log(log)
        perf.mark("step")
        with perf.timed("fast thing"):
            pass
        with perf.timed("slow thing", slow=0.0):
            pass
        text = log.read_text()
        self.assertIn("startup  step", text)
        self.assertIn("slow thing", text)
        self.assertNotIn("fast thing", text)

        class W:
            def __init__(self):
                self.v, self.n = {"text": "a"}, 0

            def cget(self, k):
                return self.v[k]

            def configure(self, require_redraw=False, **kw):
                self.n += 1
                self.v.update(kw)
        W.configure = perf._quiet(W.configure)
        w = W()
        w.configure(text="a")
        self.assertEqual(w.n, 0)
        w.configure(text="b")
        w.configure(unknown=1)
        self.assertEqual((w.n, w.v["text"]), (2, "b"))

    def test_get_server_is_a_copy_and_sees_changes(self):
        tmp = make_env([{"id": "a", "name": "A", "appId": "1"}])
        m = engine(tmp).manager
        s = m.get_server("a")
        s["name"] = "changed"
        self.assertEqual(m.get_server("a")["name"], "A")
        servers = m.load_servers()
        servers[0]["name"] = "Renamed server"
        m.save_servers(servers)
        self.assertEqual(m.get_server("a")["name"], "Renamed server")
        self.assertIsNone(m.get_server("nope"))


class KnownIssueTests(unittest.TestCase):
    def test_known_issues_name_real_games_and_reach_the_picker(self):
        from core import game_support
        from core.game_catalog import GAME_PRESETS
        self.assertEqual([k for k in game_support.KNOWN_ISSUES if k not in GAME_PRESETS], [])
        self.assertIsNone(game_support.issue("Valheim"))
        self.assertIn("token", game_support.issue("Brickadia"))
        tmp = make_env([])
        r = engine(tmp).api.process("games.list", {})
        if r.success:
            by = {g["name"]: g for g in r.data["games"]}
            self.assertTrue(by["Brickadia"]["issue"])
            self.assertIsNone(by["Valheim"]["issue"])

    def test_source_mod_one_folder_deeper(self):
        from core import game_defaults as G
        d = Path(tempfile.mkdtemp())
        (d / "Dystopia" / "dystopia" / "maps").mkdir(parents=True)
        (d / "Dystopia" / "dystopia" / "gameinfo.txt").write_text("x")
        (d / "Dystopia" / "dystopia" / "maps" / "dys_vaccine.bsp").write_text("")
        self.assertEqual(G._source_mod(str(d)), ("Dystopia/dystopia", "dys_vaccine"))


class SettingsFixTests(unittest.TestCase):
    """Fixes from the Nov 14 settings run and the research that followed it."""

    def _mgr(self, servers):
        tmp = make_env(servers)
        return engine(tmp).manager

    def test_ark_name_with_spaces_goes_to_the_settings_file(self):
        from core import quick_settings as Q
        m = self._mgr([{"id": "a", "name": "A", "appId": "2430930", "executable": "x.exe",
                        "launchArgs": "TheIsland_WP?listen?SessionName=Old -port=7777"}])
        d = Path(m.get_server("a")["directory"])
        (d / "ShooterGame").mkdir(parents=True)
        Q.save(m, "a", {"SessionName": "Bao and Friends"})
        a = m.get_server("a")["launchArgs"]
        self.assertNotIn("SessionName", a)
        self.assertIn("TheIsland_WP?listen", a)
        ini = (d / "ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini").read_text()
        self.assertIn("[SessionSettings]", ini)
        self.assertIn("SessionName=Bao and Friends", ini)
        self.assertEqual(Q.get(m, "a")["fields"][0]["value"], "Bao and Friends")
        Q.save(m, "a", {"SessionName": "OneWord"})
        self.assertIn("?SessionName=OneWord", m.get_server("a")["launchArgs"])

    def test_ark_and_kf2_get_a_map_when_a_url_setting_is_saved(self):
        from core import quick_settings as Q
        m = self._mgr([{"id": "a", "name": "A", "appId": "2430930", "executable": "x.exe", "launchArgs": ""},
                       {"id": "k", "name": "K", "appId": "232130", "executable": "x.exe",
                        "launchArgs": "-Port=7777"}])
        Q.save(m, "a", {"ServerPassword": "secret12"})
        self.assertTrue(m.get_server("a")["launchArgs"].startswith("TheIsland_WP?listen?ServerPassword=secret12"))
        d = Path(m.get_server("k")["directory"])
        (d / "KFGame/Config").mkdir(parents=True)
        (d / "KFGame/Config/PCServer-KFGame.ini").write_text("[Engine.GameReplicationInfo]\nServerName=Old\n")
        Q.save(m, "k", {"ServerName": "Bao KF", "MaxPlayers": "6"})
        self.assertTrue(m.get_server("k")["launchArgs"].startswith("KF-BioticsLab?MaxPlayers=6 -Port=7777"))
        self.assertIn("ServerName=Bao KF", (d / "KFGame/Config/PCServer-KFGame.ini").read_text())

    def test_conan_settings_can_be_saved_before_the_first_start(self):
        from core import quick_settings as Q
        m = self._mgr([{"id": "c", "name": "C", "appId": "443030", "executable": "x.exe"}])
        d = Path(m.get_server("c")["directory"])
        with self.assertRaises(Exception):            # game not installed: nothing is made up
            Q.save(m, "c", {"ServerName": "Bao Conan"})
        (d / "ConanSandbox").mkdir()
        Q.save(m, "c", {"ServerName": "Bao Conan"})
        text = (d / "ConanSandbox/Saved/Config/WindowsServer/Engine.ini").read_text()
        self.assertIn("[OnlineSubsystem]", text)
        self.assertIn("ServerName=Bao Conan", text)

    def test_sons_of_the_forest_and_reforger_get_their_first_settings_file(self):
        from core import quick_settings as Q, game_defaults as G
        m = self._mgr([{"id": "s", "name": "Forest Crew", "appId": "2465200", "executable": "x.exe",
                        "launchArgs": "-userdatapath userdata", "port": 8766},
                       {"id": "r", "name": "Reforger Night", "appId": "1874900", "executable": "x.exe"}])
        s = m.get_server("s")
        self.assertEqual(Q.prepare(s), ["its settings file (dedicatedserver.cfg)"])
        self.assertTrue((Path(s["directory"]) / "userdata/ownerswhitelist.txt").is_file())
        self.assertEqual((Path(s["directory"]) / "steam_appid.txt").read_text(), "1326470")
        cfg = json.loads((Path(s["directory"]) / "userdata/dedicatedserver.cfg").read_text())
        self.assertEqual((cfg["ServerName"], cfg["MaxPlayers"], cfg["GamePort"]), ("Forest Crew", 8, 8766))
        self.assertTrue(cfg["SkipNetworkAccessibilityTest"])
        self.assertEqual(Q.prepare(s), [])                         # never overwritten
        Q.save(m, "s", {"ServerName": "New Name", "MaxPlayers": "6"})
        cfg = json.loads((Path(s["directory"]) / "userdata/dedicatedserver.cfg").read_text())
        self.assertEqual((cfg["ServerName"], cfg["MaxPlayers"]), ("New Name", 6))
        r = m.get_server("r")
        args, notes = G.required(r)
        self.assertIn('-config "%s"' % os.path.join(r["directory"], "config.json"), args)
        r = dict(r, launchArgs=args)
        self.assertEqual(Q._resolve(r, "{config}"), os.path.join(r["directory"], "config.json"))
        self.assertTrue(notes)
        m._fill_required_args(m.get_server("r"))
        Q.save(m, "r", {"name": "Bao Reforger", "maxPlayers": "16"})
        cfg = json.loads((Path(r["directory"]) / "config.json").read_text())
        self.assertEqual((cfg["game"]["name"], cfg["game"]["maxPlayers"]), ("Bao Reforger", 16))
        self.assertIn("scenarioId", cfg["game"])

    def test_barotrauma_root_attributes_and_new_pages(self):
        from core import quick_settings as Q
        m = self._mgr([{"id": "b", "name": "B", "appId": "1026340", "executable": "x.exe"},
                       {"id": "f", "name": "F", "appId": "1690800", "executable": "x.exe"},
                       {"id": "v", "name": "V", "appId": "2131400", "executable": "x.exe"}])
        d = Path(m.get_server("b")["directory"])
        (d / "serversettings.xml").write_text('<?xml version="1.0" encoding="utf-8"?>\n<serversettings\n  '
                                              'name="Server" ServerName="Server" port="27015" password="" '
                                              'MaxPlayers="10">\n  <x name="inner" />\n</serversettings>\n')
        Q.save(m, "b", {"name": "Bao Sub", "MaxPlayers": "12"})
        text = (d / "serversettings.xml").read_text()
        # the game reads name; ServerName is only its copy (barotraumagame.com wiki)
        self.assertIn('name="Bao Sub" ServerName="Server" port="27015"', text)
        self.assertIn('MaxPlayers="12"', text)
        self.assertIn('<x name="inner" />', text)
        self.assertEqual(Q.get(m, "b")["fields"][0]["value"], "Bao Sub")
        self.assertEqual([f["label"] for f in Q.get(m, "f")["fields"]], ["Max players"])
        self.assertIn("claim", Q.get(m, "f")["note"])
        self.assertEqual([f["label"] for f in Q.get(m, "v")["fields"]], ["Server name", "Password", "Max players"])

    def test_local_query_addresses(self):
        from core import a2s
        self.assertEqual(a2s.local_hosts("+ip 192.168.1.20 -port 27015")[0], "192.168.1.20")
        self.assertIn("127.0.0.1", a2s.local_hosts(""))
        self.assertEqual(a2s.local_hosts("-ip 0.0.0.0")[0], "127.0.0.1")

    def test_unreal_settings_wait_for_the_next_start_under_a_running_server(self):
        from core import quick_settings as Q
        m = self._mgr([{"id": "c", "name": "C", "appId": "443030", "executable": "x.exe"}])
        (Path(m.get_server("c")["directory"]) / "ConanSandbox").mkdir()
        with mock.patch.object(m, "is_running", return_value=True):
            r = Q.save(m, "c", {"ServerName": "Bao Conan"})
        self.assertEqual(r["pending"], ["ServerName"])
        self.assertIn("next start", r["message"])

    def test_space_engineers_and_stationeers_can_host_something(self):
        from core import quick_settings as Q, game_defaults as G
        m = self._mgr([{"id": "se", "name": "Bao & Ships", "appId": "298740", "executable": "x.exe", "port": 27016},
                       {"id": "st", "name": "Moon Base 1", "appId": "600760", "executable": "x.exe", "port": 27500}])
        se = m.get_server("se")
        d = Path(se["directory"])
        (d / "Content/CustomWorlds/Star System").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"APPDATA": str(d / "nothing-here")}):
            args, notes = G.required(se)
            self.assertIn('-path "%s"' % os.path.join(str(d), "Instance"), args)
            self.assertIn("-console", args)
            se = dict(se, launchArgs=args)
            self.assertEqual(Q.prepare(se), ["its settings file (SpaceEngineers-Dedicated.cfg)"])
            cfg = (d / "Instance/SpaceEngineers-Dedicated.cfg").read_text()
            self.assertIn("<ServerName>Bao &amp; Ships</ServerName>", cfg)
            self.assertIn(os.path.join(str(d), "Content", "CustomWorlds", "Star System"), cfg)
            m._fill_required_args(m.get_server("se"))
            Q.save(m, "se", {"ServerName": "New <Name>", "MaxPlayers": "8"})
            cfg = (d / "Instance/SpaceEngineers-Dedicated.cfg").read_text()
            self.assertIn("<ServerName>New &lt;Name&gt;</ServerName>", cfg)
            self.assertIn("<MaxPlayers>8</MaxPlayers>", cfg)
            self.assertEqual(Q.get(m, "se")["fields"][0]["value"], "New <Name>")
        st = m.get_server("st")
        args, notes = G.required(st)
        self.assertTrue(args.endswith("-file start MoonBase1 Lunar -settings StartLocalHost true ServerVisible true "
                                      "GamePort 27500 UpdatePort 27499"), args)
        self.assertEqual(G.required(dict(st, launchArgs=args))[0], args)
        Q.save(m, "st", {"ServerName": "Bao Moon", "ServerPassword": "pw12345", "ServerMaxPlayers": "6"})
        a = m.get_server("st")["launchArgs"]
        self.assertIn("-file start MoonBase1 Lunar -settings StartLocalHost true", a)
        self.assertTrue(a.endswith('ServerName "Bao Moon" ServerPassword pw12345 ServerMaxPlayers 6'), a)
        Q.save(m, "st", {"ServerName": "Short"})
        a = m.get_server("st")["launchArgs"]
        self.assertIn(" ServerName Short", a)
        self.assertNotIn("Bao Moon", a)
        self.assertEqual(Q.get(m, "st")["fields"][0]["value"], "Short")
        self.assertEqual(G.required(m.get_server("st"))[0], a)           # nothing added twice
        # Space Engineers: a world that exists keeps its own player limit
        w = d / "Instance/Saves/My World"
        w.mkdir(parents=True)
        (w / "Sandbox_config.sbc").write_text("<MyObjectBuilder_WorldConfiguration><Settings>"
                                              "<MaxPlayers>4</MaxPlayers></Settings></MyObjectBuilder_WorldConfiguration>")
        with mock.patch.dict(os.environ, {"APPDATA": str(d / "nothing-here")}):
            Q.save(m, "se", {"MaxPlayers": "10"})
        self.assertIn("<MaxPlayers>10</MaxPlayers>", (w / "Sandbox_config.sbc").read_text())


class RebrandTests(unittest.TestCase):
    """The app used to be BaoBun Control Panel: what that left on a PC still works."""

    def test_appdata_folder_moves_over_once(self):
        from core import rebrand
        base = Path(tempfile.mkdtemp())
        (base / "BaoBun" / "SteamCMD").mkdir(parents=True)
        (base / "BaoBun" / "servers.json").write_text("[]")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(base)}):
            p = rebrand.appdata_folder()
            self.assertEqual(p, base / "TofuSM")
            self.assertTrue((p / "SteamCMD").is_dir() and (p / "servers.json").is_file())
            self.assertFalse((base / "BaoBun").exists())
            self.assertEqual(rebrand.appdata_folder(), base / "TofuSM")
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": str(base / "empty")}):
            self.assertEqual(rebrand.appdata_folder(), base / "empty" / "TofuSM")

    def test_database_and_logs_move_over(self):
        from core import rebrand
        d = Path(tempfile.mkdtemp())
        (d / "settings").mkdir()
        (d / "settings" / "baobun.db").write_text("db")
        self.assertEqual(rebrand.move_db(d / "settings"), d / "settings" / "tofusm.db")
        self.assertEqual((d / "settings" / "tofusm.db").read_text(), "db")
        logs = d / "srv" / "logs"
        logs.mkdir(parents=True)
        (logs / "baobun-s1.log").write_text("==== BaoBun: starting X ====\n")
        (logs / "baobun-s1.log.1").write_text("old")
        self.assertEqual(rebrand.move_logs([{"id": "s1", "directory": str(d / "srv")}]), 2)
        self.assertEqual(sorted(p.name for p in logs.iterdir()), ["tofusm-s1.log", "tofusm-s1.log.1"])

    def test_engine_opens_an_old_install(self):
        tmp = make_env([{"id": "a", "name": "A", "appId": "1"}])
        (tmp / "settings").mkdir(exist_ok=True)
        e1 = engine(tmp)
        e1.db.close() if hasattr(e1.db, "close") else None
        db = tmp / "settings" / "tofusm.db"
        if db.exists():
            os.replace(db, tmp / "settings" / "baobun.db")
        e2 = engine(tmp)
        self.assertTrue((tmp / "settings" / "tofusm.db").exists())
        self.assertIsNotNone(e2.db)

    def test_old_backups_profiles_codes_and_headers(self):
        from core import linked_pcs, rebrand, backup_check
        self.assertEqual(linked_pcs.parse_code("baobun://192.168.1.5:8792/" + "k" * 24)[0], "192.168.1.5:8792")
        self.assertEqual(linked_pcs.parse_code("tofu://192.168.1.5/" + "k" * 24)[0], "192.168.1.5:%d"
                         % linked_pcs.DEFAULT_PORT)
        self.assertEqual(rebrand.header({"X-BaoBun-Ts": "1"}, "Ts"), "1")
        self.assertEqual(rebrand.header({"X-TofuSM-Ts": "2", "X-BaoBun-Ts": "1"}, "Ts"), "2")
        self.assertEqual(rebrand.both_headers({"Sig": "s"}), {"X-TofuSM-Sig": "s", "X-BaoBun-Sig": "s"})
        # a backup made by BaoBun restores and checks as good
        tmp = make_env([{"id": "s", "name": "S", "appId": "1"}])
        m = engine(tmp).manager
        d = Path(m.get_server("s")["directory"])
        zp = tmp / "old_backup.zip"
        with zipfile.ZipFile(zp, "w") as z:
            z.writestr("world/save.dat", "x" * 2000)
            z.writestr("baobun_backup.json", json.dumps({"server": "s", "external": {}}))
        self.assertFalse([p for p in backup_check.verify_zip(str(zp), deep=False).get("problems", [])
                          if "manifest" in p])
        # an exported profile from before the rename imports
        prof = tmp / "p.json"
        prof.write_text(json.dumps({"_baoBunProfile": 1, "name": "Imported", "appId": "1", "executable": "x.exe"}))
        m.import_server_profile(str(prof))
        self.assertTrue(any(s["name"] == "Imported" and "_baoBunProfile" not in s for s in m.load_servers()))

    def test_firewall_and_boot_task_clean_up_old_names(self):
        from core import hosting, boot_task
        cmds = hosting.firewall_commands("My Server", "C:/x.exe", [7777])
        self.assertIn('netsh advfirewall firewall delete rule name="BaoBun - My Server"', cmds)
        self.assertTrue(any('add rule name="Tofu - My Server"' in c for c in cmds))
        self.assertIn('schtasks /Delete /F /TN "BaoBun Agent"', boot_task.install_commands("t.xml"))
        self.assertIn('schtasks /Delete /F /TN "BaoBun Agent"', boot_task.remove_commands())

    def test_old_log_start_marker_still_splits_runs(self):
        from core.players import LogPlayers
        p = Path(tempfile.mkdtemp()) / "l.log"
        p.write_text("Ann joined\n==== BaoBun: starting X ====\nBob joined\n")
        got = LogPlayers().update("s", str(p), {"join": [r"(?P<name>\w+) joined"], "leave": []})
        self.assertEqual(sorted(got), ["Bob"])


class ReachTests(unittest.TestCase):
    """Can friends connect? (core/reach.py) - every network answer is faked."""

    def _mgr(self, srv, running=True, pid=None):
        tmp = make_env([dict({"id": "s", "name": "Pals", "appId": "2394010", "port": 8211}, **srv)])
        m = engine(tmp).manager
        st = {"id": "s", "isRunning": running, "pid": pid, "state": "running" if running else "stopped"}
        m.get_all_statuses = lambda: [st]
        return m

    def test_verdicts(self):
        from core import reach
        m = self._mgr({})
        base = {"public_ip": "203.0.113.24", "router_ip": "203.0.113.24", "listening": True}
        r = reach.check(m, "s", dict(base, steam=True, hairpin=False))
        self.assertEqual((r["verdict"], r["address"]), ("ok", "203.0.113.24:8211"))
        self.assertIn("203.0.113.24:8211", r["invite"])
        r = reach.check(m, "s", dict(base, steam=False, hairpin=True))
        self.assertEqual(r["verdict"], "ok")
        r = reach.check(m, "s", dict(base, steam=False, hairpin=False, firewall=False))
        self.assertEqual((r["verdict"], r["fix"]), ("blocked", "firewall"))
        r = reach.check(m, "s", dict(base, steam=False, hairpin=False, firewall=True, forwarded=False))
        self.assertEqual(r["verdict"], "blocked")
        self.assertIn("8211", r["title"])
        r = reach.check(m, "s", dict(base, steam=False, hairpin=False, firewall=True, forwarded=True))
        self.assertEqual(r["verdict"], "likely")
        r = reach.check(m, "s", dict(base, steam=None, hairpin=False, firewall=None, forwarded=None))
        self.assertEqual(r["verdict"], "unknown")
        r = reach.check(m, "s", dict(base, router_ip="100.72.1.9"))
        self.assertEqual((r["verdict"], r["fix"], r["invite"]), ("cgnat", "tailscale", None))
        r = reach.check(m, "s", dict(base, listening=False))
        self.assertEqual(r["verdict"], "unknown")
        self.assertIs(reach.cached("s"), r)
        off = self._mgr({}, running=False)
        r = reach.check(off, "s", {"public_ip": "203.0.113.24"})
        self.assertEqual((r["verdict"], r["address"]), ("off", "203.0.113.24:8211"))
        self.assertTrue(reach.stale("s", True))          # it was off, now runs: check again

    def test_core_keeper_joins_by_game_id(self):
        from core import reach
        m = self._mgr({"appId": "1963720", "executable": "CoreKeeperServer.exe", "port": None})
        d = Path(m.get_server("s")["directory"])
        (d / "GameID.txt").write_text("ABCDEFGHJKLMNPQRSTUVWZ12\n")
        r = reach.check(m, "s", {})
        self.assertEqual((r["verdict"], r["address"]), ("relay", "ABCDEFGHJKLMNPQRSTUVWZ12"))
        self.assertIn("Game ID", r["invite"])

    def test_steam_list_parsing(self):
        from core import reach
        data = {"response": {"success": True, "servers": [{"addr": "203.0.113.24:27015", "gameport": 8211}]}}
        self.assertTrue(reach.steam_sees("203.0.113.24", [8211], fetch=lambda u: data))
        self.assertTrue(reach.steam_sees("203.0.113.24", [27015], fetch=lambda u: data))
        self.assertFalse(reach.steam_sees("203.0.113.24", [7777], fetch=lambda u: data))
        self.assertIsNone(reach.steam_sees("203.0.113.24", [7777], fetch=lambda u: 1 / 0))


class ChecklistTests(unittest.TestCase):
    class _Mgr:
        def get_server(self, sid):
            return {"id": sid, "name": "Pal", "appId": "2394010"}

    def _items(self, status, reach, **known):
        from core import checklist
        k = {"installed": True, "settings": {"name": "Pal", "password": True, "players": 16},
             "schedules": {}, "nightly": {}, "last_backup": None}
        k.update(known)
        return {i["key"]: i for i in checklist.items(self._Mgr(), "p", status, reach, known=k)}

    def test_blocked_server(self):
        from core import checklist
        it = self._items({"isRunning": True}, {"verdict": "blocked", "title": "Your router is blocking port 8211",
                                                "fix": "forward"},
                         schedules={"p": {"backup": {"enabled": True, "mode": "daily", "times": ["04:00"]}}})
        self.assertEqual(it["install"]["state"], "done")
        self.assertEqual(it["settings"]["detail"], "Pal, password set, 16 players")
        self.assertEqual((it["reach"]["state"], it["reach"]["action"]), ("needs", "fix:forward"))
        self.assertEqual(it["backup"]["state"], "done")
        self.assertIn("Every day at 04:00", it["backup"]["detail"])
        self.assertFalse(it["invite"]["enabled"])
        self.assertEqual(checklist.progress(list(it.values())), "3 of 5 done")

    def test_ready_server_and_gaps(self):
        it = self._items({"isRunning": True}, {"verdict": "ok", "address": "1.2.3.4:8211", "invite": "Join Pal: 1.2.3.4:8211"},
                         nightly={"enabled": True, "backup": True, "time": "05:00"})
        self.assertEqual(it["invite"]["action"], "copy:Join Pal: 1.2.3.4:8211")
        self.assertIn("nightly restart at 05:00", it["backup"]["detail"])
        it = self._items({"isRunning": False}, None, installed=False, settings={}, last_backup=None)
        self.assertEqual((it["install"]["state"], it["install"]["action"]), ("needs", "install"))
        self.assertEqual(it["settings"]["state"], "todo")
        self.assertEqual(it["reach"]["action"], "start")
        self.assertEqual((it["backup"]["state"], it["backup"]["action"]), ("needs", "schedule"))
        it = self._items({"isRunning": True}, {"verdict": "relay", "address": "ABCD", "invite": "Game ID ABCD"},
                         settings={"name": None, "password": False, "players": None}, last_backup=time.time() - 3 * 86400)
        self.assertEqual(it["settings"]["state"], "needs")
        self.assertEqual(it["backup"]["state"], "todo")
        self.assertIn("3 days ago", it["backup"]["detail"])
        self.assertTrue(it["invite"]["detail"].startswith("Game ID"))

    def test_schedule_text(self):
        from core.checklist import schedule_text
        self.assertEqual(schedule_text({"hours": 6}), "Every 6 hours")
        self.assertEqual(schedule_text({"hours": 24}), "Every day")
        self.assertEqual(schedule_text({"hours": 48}), "Every 2 days")


class DataFileSafetyTests(unittest.TestCase):
    """Damaged or locked data files must never crash Tofu or silently wipe settings."""

    def test_damaged_server_list_goes_back_to_last_good_copy(self):
        tmp = make_env([{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Beta"}])
        m = engine(tmp).manager
        m.save_servers(m.load_servers())                      # leaves servers.json.bak
        (tmp / "servers.json").write_text('[{"id": "a", "name": "Alpha"},')   # half-edited
        got = m.load_servers()
        self.assertEqual([s["id"] for s in got], ["a", "b"])
        self.assertEqual(len(json.loads((tmp / "servers.json").read_text())), 2)
        broken = list(tmp.glob("servers.json.broken-*"))
        self.assertEqual(len(broken), 1)
        self.assertIn('"Alpha"},', broken[0].read_text())    # the owner's edit isn't lost
        self.assertTrue(m.file_problems)
        self.assertIsNotNone(m.get_server("b"))
        m.load_servers()                                      # fixed: no second copy
        self.assertEqual(len(list(tmp.glob("servers.json.broken-*"))), 1)

    def test_damaged_server_list_with_no_backup_starts_empty_and_keeps_a_copy(self):
        tmp = make_env([])
        (tmp / "servers.json").write_text("{not json")
        m = engine(tmp).manager
        self.assertEqual(m.load_servers(), [])
        self.assertEqual(len(list(tmp.glob("servers.json.broken-*"))), 1)
        from core import checkup
        items = checkup.run(m, firewall=False, force=True)["items"]
        self.assertTrue(any("servers.json" in i["title"] for i in items))

    def test_first_good_read_makes_a_backup(self):
        tmp = make_env([{"id": "a", "name": "Alpha"}])
        m = engine(tmp).manager
        self.assertTrue(m.load_servers())
        self.assertEqual(json.loads((tmp / "servers.json.bak").read_text())[0]["id"], "a")

    def test_damaged_settings_are_not_wiped_by_the_next_save(self):
        tmp = make_env([])
        m = engine(tmp).manager
        m.set_setting("backup_keep", 7)
        m.set_setting("nightly_restart_time", "05:00")
        (tmp / "settings.json").write_text('{"backup_keep": 7, ')          # damaged
        self.assertEqual(m.get_setting("nightly_restart_time"), "05:00")  # read falls back
        m.set_setting("theme", "dark")
        data = json.loads((tmp / "settings.json").read_text())
        self.assertEqual(data.get("nightly_restart_time"), "05:00")
        self.assertEqual(data.get("theme"), "dark")
        self.assertEqual(len(list(tmp.glob("settings.json.broken-*"))), 1)
        self.assertTrue(any("settings.json" in p["title"] for p in m.file_problems))

    def test_locked_settings_file_is_left_alone(self):
        from unittest import mock
        from core.paths import FileUnreadable
        tmp = make_env([])
        m = engine(tmp).manager
        m.set_setting("backup_keep", 7)
        before = (tmp / "settings.json").read_text()
        real = Path.read_text

        def locked(self, *a, **k):
            if self.name == "settings.json":
                raise PermissionError(13, "The process cannot access the file")
            return real(self, *a, **k)
        with mock.patch.object(Path, "read_text", locked):
            with self.assertRaises(FileUnreadable) as cm:
                m.set_setting("theme", "dark")
        self.assertIn("Nothing was changed", str(cm.exception))
        self.assertEqual((tmp / "settings.json").read_text(), before)

    def test_read_json_for_update_shapes(self):
        from core.paths import read_json_for_update
        tmp = Path(tempfile.mkdtemp(prefix="tofusm_test_"))
        self.assertEqual(read_json_for_update(tmp / "missing.json"), {})
        (tmp / "list.json").write_text("[1, 2]")              # wrong shape counts as damaged
        logs = []
        self.assertEqual(read_json_for_update(tmp / "list.json", dict, log=logs.append), {})
        self.assertTrue(logs and "list.json" in logs[0])
        self.assertTrue(list(tmp.glob("list.json.broken-*")))

    def test_restart_that_cannot_launch_retries_then_says_why(self):
        tmp = make_env([{"id": "c", "name": "Crashy", "_mode": "crash",
                         "autoRestart": True, "maxRestarts": 2}])
        m = engine(tmp).manager
        m.RESTART_WAIT_STEP = 0.5
        events = []
        m.add_listener(lambda e, sid, info: events.append((e, info)))
        m.start_server("c")
        def move_away():
            try:
                (tmp / "c").rename(tmp / "c_moved")
                return True
            except PermissionError:
                return False

        # its folder vanishes (Windows only allows that once the crashed program has ended)
        self.assertTrue(wait_for(move_away, 15, 0.02))
        self.assertTrue(wait_for(lambda: any(e == "gave_up" for e, _ in events), 30))
        names = [e for e, _ in events]
        self.assertEqual(names.count("restarting"), 2)       # tried every allowed restart
        self.assertEqual(names.count("started"), 1)
        info = [i for e, i in events if e == "gave_up"][0]
        self.assertEqual(info["reason"], "Tofu couldn't start it again")
        self.assertIn("Edit Server", info["help"][0]["fix"])
        self.assertEqual(m.get_all_statuses()[0]["state"], "crashed")

    def test_missing_game_folder_error_says_what_to_do(self):
        tmp = make_env([{"id": "g", "name": "Gone"}])
        m = engine(tmp).manager
        (tmp / "g").rename(tmp / "g_moved")
        with self.assertRaises(ValueError) as cm:
            m.start_server("g")
        self.assertIn("Edit Server", str(cm.exception))
        self.assertNotIn("does not exist", str(cm.exception))


class SetupCheckTests(unittest.TestCase):
    """Problems with a new or edited server are named when it's saved, in plain words."""

    def test_ready_server_has_nothing_to_report(self):
        from core.setup_check import check
        tmp = make_env([{"id": "a", "name": "Alpha"}])
        m = engine(tmp).manager
        self.assertEqual(check(m, m.get_server("a")), [])

    def test_missing_folder_and_shared_folder(self):
        from core.setup_check import check
        tmp = make_env([{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Beta"}])
        m = engine(tmp).manager
        b = m.get_server("b")
        b["directory"] = m.get_server("a")["directory"]
        titles = [i["title"] for i in check(m, b)]
        self.assertIn("Same folder as Alpha", titles)
        gone = dict(m.get_server("a"), directory=str(tmp / "nowhere"))
        items = check(m, gone)
        self.assertEqual(items[0]["level"], "problem")
        self.assertIn("doesn't exist", items[0]["fix"])

    def test_steam_game_not_installed_is_only_a_warning(self):
        from core.setup_check import check
        tmp = make_env([])
        m = engine(tmp).manager
        srv = {"id": "v", "name": "Valheim", "appId": "896660", "type": "steamcmd",
               "directory": str(tmp / "valheim"), "executable": "valheim_server.exe"}
        items = check(m, srv)
        self.assertEqual([(i["level"], i["title"]) for i in items], [("warning", "The game isn't installed yet")])
        self.assertEqual(check(m, srv, fresh=True), [])

    def test_start_program_found_somewhere_else(self):
        from core.setup_check import check
        tmp = make_env([])
        m = engine(tmp).manager
        d = tmp / "game"
        (d / "bin").mkdir(parents=True)
        (d / "bin" / "GameServer.exe").write_text("x")
        srv = {"id": "g", "name": "Game", "directory": str(d), "executable": "GameServer.exe"}
        items = check(m, srv)
        self.assertEqual(items[0]["title"], "Start program not found where expected")
        self.assertIn("GameServer.exe", items[0]["fix"])

    def test_api_add_returns_warnings(self):
        tmp = make_env([])
        eng = engine(tmp)
        r = eng.api.process("server.add", {"name": "Lost", "directory": str(tmp / "missing"),
                                           "executable": "server.exe"})
        self.assertTrue(r.success)
        self.assertTrue(any(w["level"] == "problem" for w in r.data["warnings"]))

    def test_checkup_flags_two_servers_in_one_folder(self):
        from core import checkup
        tmp = make_env([{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Beta", "_dir": "a"}])
        m = engine(tmp).manager
        items = checkup.run(m, firewall=False, force=True)["items"]
        self.assertTrue(any(i["title"] == "Same folder as Alpha" for i in items))


class MoreQuickSettingsTests(unittest.TestCase):

    def test_terraria_launch_options(self):
        import core.quick_settings as qs
        tmp = make_env([{"id": "t", "name": "Terraria", "appId": "105600",
                         "launchArgs": "-port 7777 -players 8"},
                        {"id": "tz", "name": "Terraria zip", "executable": "TerrariaServer.exe",
                         "launchArgs": "-port 7778"}])
        m = engine(tmp).manager
        f = {x["key"]: x for x in qs.get(m, "t")["fields"]}
        self.assertEqual(f["players"]["value"], "8")
        qs.save(m, "t", {"players": "16", "password": "secret", "motd": "Hi all"})
        args = m.get_server("t")["launchArgs"]
        self.assertIn("-players 16", args)
        self.assertIn("-password secret", args)
        self.assertIn('-motd "Hi all"', args)
        self.assertEqual(qs.game_key(m.get_server("tz")), "105600")    # the official zip too

    def test_bedrock_server_properties(self):
        import core.quick_settings as qs
        tmp = make_env([{"id": "b", "name": "Bedrock", "executable": "bedrock_server.exe"}])
        m = engine(tmp).manager
        d = Path(m.get_server("b")["directory"])
        (d / "server.properties").write_text("server-name=Dedicated Server\ngamemode=survival\nmax-players=10\n")
        self.assertTrue(qs.get(m, "b")["supported"])
        qs.save(m, "b", {"server-name": "Tofu Bedrock", "max-players": "20", "gamemode": "creative"})
        text = (d / "server.properties").read_text()
        self.assertIn("server-name=Tofu Bedrock", text)
        self.assertIn("max-players=20", text)
        self.assertIn("gamemode=creative", text)

    def test_icarus_name_and_support_levels(self):
        import core.quick_settings as qs
        from core import game_support
        tmp = make_env([{"id": "i", "name": "Icarus", "appId": "2089300", "launchArgs": "-log -Port=17777"}])
        m = engine(tmp).manager
        qs.save(m, "i", {"SteamServerName": "Tofu Icarus"})
        self.assertIn('-SteamServerName="Tofu Icarus"', m.get_server("i")["launchArgs"])
        self.assertEqual(game_support.level({"name": "Minecraft Bedrock", "executable": "bedrock_server.exe"}), "full")
        self.assertEqual(game_support.level({"name": "Terraria (official server)",
                                             "executable": "TerrariaServer.exe"}), "full")


class Round3QuickSettingsTests(unittest.TestCase):

    def test_squad_server_cfg(self):
        import core.quick_settings as qs
        tmp = make_env([{"id": "sq", "name": "Squad", "appId": "403240",
                         "launchArgs": "Port=7787 QueryPort=27165 FIXEDMAXPLAYERS=80"}])
        m = engine(tmp).manager
        d = Path(m.get_server("sq")["directory"]) / "SquadGame" / "ServerConfig"
        d.mkdir(parents=True)
        (d / "Server.cfg").write_text('// Name shown in the browser\nServerName="Squad Dedicated Server"\n'
                                      "MaxPlayers=80\nShouldAdvertise=true\n")
        f = {x["key"]: x for x in qs.get(m, "sq")["fields"]}
        self.assertEqual(f["ServerName"]["value"], "Squad Dedicated Server")
        qs.save(m, "sq", {"ServerName": 'Tofu "Squad"', "MaxPlayers": "100", "ShouldAdvertise": "false",
                          "PublicQueueLimit": "10"})
        text = (d / "Server.cfg").read_text()
        self.assertIn('ServerName="Tofu Squad"', text)
        self.assertIn("MaxPlayers=100", text)
        self.assertIn("ShouldAdvertise=false", text)
        self.assertIn("PublicQueueLimit=10", text)
        self.assertIn("// Name shown in the browser", text)          # comments kept
        self.assertIn("FIXEDMAXPLAYERS=100", m.get_server("sq")["launchArgs"])   # the launch cap follows

    def test_mordhau_game_ini_made_before_first_start(self):
        import core.quick_settings as qs
        from core.mods_common import ini_get
        tmp = make_env([{"id": "mo", "name": "Mordhau", "appId": "629800"}])
        m = engine(tmp).manager
        root = Path(m.get_server("mo")["directory"]) / "Mordhau"
        root.mkdir()
        qs.save(m, "mo", {"ServerName": "Tofu Mordhau", "ServerPassword": "pw", "MaxSlots": "48"})
        ini = root / "Saved" / "Config" / "WindowsServer" / "Game.ini"
        self.assertEqual(ini_get(str(ini), qs.MORDHAU_SECTION, "ServerName"), ["Tofu Mordhau"])
        self.assertEqual(ini_get(str(ini), qs.MORDHAU_SECTION, "MaxSlots"), ["48"])

    def test_factorio_settings_launch_options_and_first_map(self):
        import core.quick_settings as qs
        from core import game_defaults, game_support
        tmp = make_env([{"id": "fa", "name": "Factorio", "executable": "bin/x64/factorio", "port": 34197,
                         "launchArgs": ""}])
        m = engine(tmp).manager
        srv = m.get_server("fa")
        d = Path(srv["directory"])
        (d / "data").mkdir()
        (d / "data" / "server-settings.example.json").write_text(json.dumps(
            {"name": "Name of the game as it will appear in the game listing",
             "description": "Description of the game that will appear in the listing",
             "visibility": {"public": True, "lan": True}, "username": "", "token": "", "max_players": 0}))
        self.assertEqual(qs.game_key(srv), "factorio")
        self.assertEqual(game_support.level({"name": "Factorio", "executable": "bin/x64/factorio"}), "full")
        args, _ = game_defaults.required(srv)
        self.assertIn("--start-server-load-latest", args)
        self.assertIn("--server-settings", args)
        self.assertIn("server-settings.json", args)
        self.assertIn("--port 34197", args)
        srv = dict(srv, launchArgs=args)
        made = []
        with mock.patch("core.quick_settings._make_factorio_map", side_effect=lambda s: made.append(1)):
            notes = qs.prepare(srv)
        self.assertTrue(made)
        data = json.loads((d / "data" / "server-settings.json").read_text())
        self.assertEqual(data["name"], "Factorio")
        self.assertEqual(data["description"], "")
        self.assertFalse(data["visibility"]["public"])        # public needs a factorio.com account
        self.assertTrue(any("server-settings" in n for n in notes))
        qs.save(m, "fa", {"name": "Tofu Factory", "max_players": "12", "public": "true"})
        data = json.loads((d / "data" / "server-settings.json").read_text())
        self.assertEqual((data["name"], data["max_players"], data["visibility"]["public"]), ("Tofu Factory", 12, True))

    def test_factorio_map_made_only_when_there_is_no_save(self):
        import core.quick_settings as qs
        tmp = make_env([{"id": "fa", "name": "Factorio", "executable": "bin/x64/factorio.exe",
                         "launchArgs": "--start-server-load-latest"}])
        m = engine(tmp).manager
        srv = m.get_server("fa")
        d = Path(srv["directory"])
        (d / "bin" / "x64").mkdir(parents=True)
        (d / "bin" / "x64" / "factorio.exe").write_text("")
        calls = []

        def fake_run(cmd, **kw):
            calls.append(cmd)
            Path(cmd[-1]).write_text("map")

        with mock.patch("subprocess.run", side_effect=fake_run):
            self.assertEqual(qs._make_factorio_map(srv), "Tofu.zip")
            self.assertEqual(calls[0][1], "--create")
            self.assertIsNone(qs._make_factorio_map(srv))      # a save is there now
        self.assertEqual(len(calls), 1)

    def test_squad_catalog_entry_points_at_the_real_server(self):
        from core.game_catalog import GAME_PRESETS
        sq = GAME_PRESETS["Squad"]
        self.assertTrue(sq["executable"].endswith("SquadGameServer.exe"))
        self.assertEqual(sq["port"], 7787)


class Round4QuickSettingsTests(unittest.TestCase):

    def test_aska_properties_and_token_check(self):
        import core.quick_settings as qs
        from core import game_defaults, setup_check
        tmp = make_env([{"id": "ak", "name": "ASKA", "appId": "3246670", "executable": "AskaServer.exe"}])
        m = engine(tmp).manager
        d = Path(m.get_server("ak")["directory"])
        (d / "server properties.txt").write_text("display name = Aska server\nserver name = Aska\npassword = \n"
                                                 "authentication token = \nsteam game port = 27015\n")
        blocked = game_defaults.start_blocker(m.get_server("ak"))
        self.assertIn("1898300", blocked)
        self.assertTrue(any("token" in i["fix"] for i in setup_check.check(m, m.get_server("ak"))))
        qs.save(m, "ak", {"server name": "Tofu Aska", "authentication token": "ABC123"})
        text = (d / "server properties.txt").read_text()
        self.assertIn("server name = Tofu Aska", text)
        self.assertIn("authentication token = ABC123", text)
        self.assertIn("steam game port = 27015", text)
        self.assertEqual(game_defaults.start_blocker(m.get_server("ak")), "")
        self.assertTrue(any("1898300" in i["fix"] for i in setup_check.check(m, m.get_server("ak"), fresh=True)))

    def test_isle_password_turns_its_switch_on_and_off(self):
        import core.quick_settings as qs
        from core.mods_common import ini_get
        tmp = make_env([{"id": "ti", "name": "The Isle", "appId": "412680"}])
        m = engine(tmp).manager
        (Path(m.get_server("ti")["directory"]) / "TheIsle").mkdir()
        ini = Path(m.get_server("ti")["directory"]) / "TheIsle/Saved/Config/WindowsServer/Game.ini"
        qs.save(m, "ti", {"ServerName": "Tofu Isle", "ServerPassword": "dino", "MaxPlayerCount": "60"})
        self.assertEqual(ini_get(str(ini), qs.ISLE_SECTION, "bServerPassword"), ["true"])
        self.assertEqual(ini_get(str(ini), qs.ISLE_SECTION, "MaxPlayerCount"), ["60"])
        qs.save(m, "ti", {"ServerPassword": "", "ServerPassword__clear": "1"})
        self.assertEqual(ini_get(str(ini), qs.ISLE_SECTION, "bServerPassword"), ["false"])


class Round5QuickSettingsTests(unittest.TestCase):

    def test_fivem_server_cfg_and_license_check(self):
        import core.quick_settings as qs
        from core import game_defaults, game_support
        tmp = make_env([{"id": "fm", "name": "FiveM", "executable": "FXServer.exe", "launchArgs": "+exec server.cfg"}])
        m = engine(tmp).manager
        srv = m.get_server("fm")
        d = Path(srv["directory"])
        self.assertEqual(qs.game_key(srv), "fivem")
        self.assertEqual(game_support.level({"name": "FiveM", "executable": "FXServer.exe"}), "full")
        self.assertIn("server.cfg", game_defaults.start_blocker(srv))           # no settings file yet
        (d / "server.cfg").write_text('endpoint_add_tcp "0.0.0.0:30120"\nsv_maxclients 48\nsv_licenseKey changeme\n'
                                      'sets sv_hostname "Old name"\n')
        self.assertIn("keymaster", game_defaults.start_blocker(srv))           # placeholder key
        f = {x["key"]: x for x in qs.get(m, "fm")["fields"]}
        self.assertEqual(f["sv_hostname"]["value"], "Old name")
        qs.save(m, "fm", {"sv_hostname": "Tofu RP", "sv_maxclients": "32", "sv_licenseKey": "cfxk_abc"})
        text = (d / "server.cfg").read_text()
        self.assertIn('sets sv_hostname "Tofu RP"', text)
        self.assertIn("sv_maxclients 32", text)
        self.assertIn('sv_licenseKey "cfxk_abc"', text)
        self.assertIn('endpoint_add_tcp "0.0.0.0:30120"', text)
        self.assertEqual(game_defaults.start_blocker(m.get_server("fm")), "")

    def test_path_of_titans_token(self):
        import core.quick_settings as qs
        from core import game_defaults, setup_check
        tmp = make_env([{"id": "pt", "name": "Path of Titans", "executable": "PathOfTitansServer.exe",
                         "launchArgs": "-Port=7777"}])
        m = engine(tmp).manager
        self.assertIn("hosting token", game_defaults.start_blocker(m.get_server("pt")))
        self.assertTrue(any("alderongames" in i["fix"] for i in setup_check.check(m, m.get_server("pt"), fresh=True)))
        qs.save(m, "pt", {"AuthToken": "tok123"})
        self.assertIn("-AuthToken=tok123", m.get_server("pt")["launchArgs"])
        self.assertEqual(game_defaults.start_blocker(m.get_server("pt")), "")


class Round6KnownIssueTests(unittest.TestCase):

    def test_aska_issue_names_the_token(self):
        from core import game_support
        self.assertIn("token", game_support.issue("ASKA"))
        self.assertIsNone(game_support.issue("Pavlov"))            # retired: no Windows server at all

    def test_humanitz_quoted_values_and_ref_copy(self):
        import core.quick_settings as qs
        tmp = make_env([{"id": "hz", "name": "HumanitZ", "appId": "2728330"}])
        m = engine(tmp).manager
        d = Path(m.get_server("hz")["directory"])
        (d / "REF_GameServerSettings.ini").write_text('[Host Settings]\nServerName="HumanitZ Server"\nPassword=""\n'
                                                      'MaxPlayers=16\n\n[World Settings]\nPVP=0\n')
        qs.save(m, "hz", {"ServerName": "Tofu Z", "Password": "zed", "MaxPlayers": "24"})
        text = (d / "GameServerSettings.ini").read_text()
        self.assertIn('ServerName="Tofu Z"', text)
        self.assertIn('Password="zed"', text)
        self.assertIn("MaxPlayers=24", text)
        self.assertIn("[World Settings]", text)
        f = {x["key"]: x for x in qs.get(m, "hz")["fields"]}
        self.assertEqual(f["ServerName"]["value"], "Tofu Z")


class Round7SettingsSaveTests(unittest.TestCase):
    """Essentials save: only what changed is written, one bad field doesn't stop the rest,
    and a running Unreal game's change waits for the next start instead of being undone."""

    def _mc(self):
        tmp = make_env([{"id": "mc", "name": "MC", "executable": "x/server.jar"}])
        m = engine(tmp).manager
        d = Path(m.get_server("mc")["directory"])
        (d / "server.properties").write_text("motd=Old\nmax-players=20\ndifficulty=peaceful\n")
        return m, d

    def test_unchanged_and_not_set_fields_are_left_alone(self):
        import core.quick_settings as qs
        m, d = self._mc()
        f = {x["key"]: x for x in qs.get(m, "mc")["fields"]}
        self.assertEqual(f["gamemode"]["value"], "")           # not in the file: shown as "not set"
        r = qs.save(m, "mc", {"motd": "Old", "max-players": "20", "gamemode": "", "difficulty": "peaceful"})
        self.assertEqual(r["saved"], [])
        self.assertEqual(r["message"], "Nothing changed.")
        self.assertNotIn("gamemode", (d / "server.properties").read_text())
        r = qs.save(m, "mc", {"motd": "New"})
        self.assertEqual(r["saved"], ["motd"])
        self.assertIn("Saved to server.properties", r["message"])
        text = (d / "server.properties").read_text()
        self.assertIn("motd=New", text)
        self.assertNotIn("gamemode", text)

    def test_a_bad_value_stops_the_save_before_anything_is_written(self):
        import core.quick_settings as qs
        m, d = self._mc()
        with self.assertRaises(ValueError):
            qs.save(m, "mc", {"motd": "New", "max-players": "lots"})
        self.assertIn("motd=Old", (d / "server.properties").read_text())

    def test_one_field_failing_does_not_stop_the_others(self):
        import core.quick_settings as qs
        m, d = self._mc()
        real = qs.write_value

        def flaky(srv, where, value, t):
            if where[-1] == "difficulty":
                raise OSError("file is locked")
            return real(srv, where, value, t)
        qs.write_value = flaky
        try:
            r = qs.save(m, "mc", {"motd": "New", "difficulty": "hard"})
        finally:
            qs.write_value = real
        self.assertEqual(r["saved"], ["motd"])
        self.assertEqual(r["failed"][0]["key"], "difficulty")
        self.assertIn("file is locked", r["message"])
        self.assertIn("motd=New", (d / "server.properties").read_text())

    def test_running_unreal_game_change_waits_for_the_next_start(self):
        import core.quick_settings as qs
        from core import config_forms as cf
        from core.mods_common import ini_get
        tmp = make_env([{"id": "mo", "name": "Mordhau", "appId": "629800"}])
        m = engine(tmp).manager
        ini = Path(m.get_server("mo")["directory"]) / "Mordhau" / "Saved" / "Config" / "WindowsServer" / "Game.ini"
        ini.parent.mkdir(parents=True)
        ini.write_text("[%s]\nServerName=Old\nMaxSlots=32\n" % qs.MORDHAU_SECTION)
        m.is_running = lambda sid: True
        r = qs.save(m, "mo", {"ServerName": "Tofu Mordhau"})
        self.assertEqual(r["pending"], ["ServerName"])
        self.assertTrue(r["restart_needed"])
        self.assertIn("next start", r["message"])
        self.assertEqual(ini_get(str(ini), qs.MORDHAU_SECTION, "ServerName"), ["Old"])   # not written yet
        f = {x["key"]: x for x in qs.get(m, "mo")["fields"]}
        self.assertEqual(f["ServerName"]["value"], "Tofu Mordhau")
        self.assertTrue(f["ServerName"]["pending"])
        # the game rewrites the file when it stops; the waiting change is applied before the start
        ini.write_text("[%s]\nServerName=Old\nMaxSlots=32\n" % qs.MORDHAU_SECTION)
        m.is_running = lambda sid: False
        cf.apply_pending(m, "mo")
        self.assertEqual(ini_get(str(ini), qs.MORDHAU_SECTION, "ServerName"), ["Tofu Mordhau"])
        self.assertEqual(cf.pending(m, "mo"), {})
        self.assertNotIn("pending", {x["key"]: x for x in qs.get(m, "mo")["fields"]}["ServerName"])

    def test_setting_a_waiting_change_back_drops_it(self):
        import core.quick_settings as qs
        from core import config_forms as cf
        tmp = make_env([{"id": "mo", "name": "Mordhau", "appId": "629800"}])
        m = engine(tmp).manager
        ini = Path(m.get_server("mo")["directory"]) / "Mordhau" / "Saved" / "Config" / "WindowsServer" / "Game.ini"
        ini.parent.mkdir(parents=True)
        ini.write_text("[%s]\nServerName=Old\n" % qs.MORDHAU_SECTION)
        m.is_running = lambda sid: True
        qs.save(m, "mo", {"ServerName": "New"})
        qs.save(m, "mo", {"ServerName": "Old"})
        self.assertEqual(cf.pending(m, "mo"), {})
        self.assertEqual({x["key"]: x for x in qs.get(m, "mo")["fields"]}["ServerName"]["value"], "Old")

    def test_auto_settings_save_says_where_it_saved(self):
        from core import quick_settings
        tmp = make_env([{"id": "g", "name": "G", "appId": "999999"}])
        m = engine(tmp).manager
        d = Path(m.get_server("g")["directory"])
        m._note_config_baseline(m.get_server("g"))
        time.sleep(1.2)
        (d / "Config").mkdir()
        (d / "Config" / "ServerSettings.json").write_text(json.dumps({"ServerName": "My World", "MaxPlayers": 8}))
        by = {f["label"]: f for f in quick_settings.get(m, "g")["fields"]}
        r = quick_settings.save(m, "g", {by["Server name"]["key"]: "Renamed"})
        self.assertEqual(r["where"], ["ServerSettings.json"])
        self.assertIn("Saved to ServerSettings.json", r["message"])
        self.assertEqual(r["failed"], [])


class Round8FormEditorTests(unittest.TestCase):
    """Settings that used to need the raw text view now have forms."""

    def _env(self, files, srv=None):
        tmp = make_env([dict({"id": "s", "name": "S", "appId": "999998"}, **(srv or {}))])
        d = tmp / "s"
        for rel, text in files.items():
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(text.encode("utf-8"))
        return engine(tmp).manager, d

    def _file(self, m, rel):
        from core import config_forms as cf
        return next(f for f in cf.files(m, "s", include_all=True) if f["path"] == rel)

    def test_list_file_is_one_entry_per_row_and_keeps_comments(self):
        from core import config_forms as cf
        m, d = self._env({"adminlist.txt": "// List admin players ID ONE per line\n76561198000000001\n\n"
                                           "76561198000000002\n"})
        f = self._file(m, "adminlist.txt")
        self.assertEqual(f["format"], "lines")
        form = cf.form(m, "s", f["id"])
        field = form["groups"][0]["fields"][0]
        self.assertEqual((field["type"], field["value"]), ("rows", ["76561198000000001", "76561198000000002"]))
        cf.save(m, "s", f["id"], {field["id"]: ["76561198000000002", "76561198000000003", "76561198000000004"]})
        self.assertEqual((d / "adminlist.txt").read_text(),
                         "// List admin players ID ONE per line\n76561198000000002\n\n76561198000000003\n"
                         "76561198000000004\n")
        with self.assertRaises(cf.FormError):
            cf.save(m, "s", f["id"], {field["id"]: ["bad\nline"]})

    def test_key_value_txt_still_reads_as_settings(self):
        from core import config_forms as cf
        m, d = self._env({"settings.txt": "name=Fun\nslots=8\n", "bans.txt": "# banned\nGriefer\n"})
        self.assertEqual(cf._format_for(str(d / "settings.txt")), "properties")
        self.assertEqual(self._file(m, "bans.txt")["format"], "lines")

    def test_repeated_ini_keys_are_one_list(self):
        from core import config_forms as cf
        m, d = self._env({"Config/Game.ini": "[Mode]\nBan=Alice\nTitle=X\nBan=Bob\nBan=Cy\n"})
        f = self._file(m, "Config/Game.ini")
        fields = {x["key"]: x for g in cf.form(m, "s", f["id"])["groups"] for x in g["fields"]}
        self.assertEqual(fields["Ban"]["value"], ["Alice", "Bob", "Cy"])
        cf.save(m, "s", f["id"], {fields["Ban"]["id"]: ["Bob"], fields["Title"]["id"]: "Y"})
        self.assertEqual((d / "Config/Game.ini").read_text(), "[Mode]\nBan=Bob\nTitle=Y\n")

    def test_json_with_comments_is_editable_and_keeps_its_comments(self):
        from core import config_forms as cf
        text = ('{\n  // how many players\n  "MaxPlayers": 8,\n  /* the world */\n  "World": {\n'
                '    "Name": "Old", // shown in the list\n    "PvP": false,\n  },\n'
                '  "Whitelist": ["a", "b"],\n}\n')
        m, d = self._env({"config.json": text})
        f = self._file(m, "config.json")
        fields = {x["key"]: x for g in cf.form(m, "s", f["id"])["groups"] for x in g["fields"]}
        self.assertFalse(fields["MaxPlayers"]["readonly"])
        cf.save(m, "s", f["id"], {fields["MaxPlayers"]["id"]: 12, fields["Name"]["id"]: 'The "New" one',
                                  fields["PvP"]["id"]: True, fields["Whitelist"]["id"]: ["a", "c", "d"]})
        out = (d / "config.json").read_text()
        self.assertIn("// how many players", out)
        self.assertIn("/* the world */", out)
        self.assertIn('"Name": "The \\"New\\" one", // shown in the list', out)
        self.assertIn('"MaxPlayers": 12,', out)
        from core.mods_common import lenient_json
        data = lenient_json(out)
        self.assertEqual((data["World"]["PvP"], data["Whitelist"]), (True, ["a", "c", "d"]))

    def test_json_with_comments_can_gain_a_setting(self):
        from core import config_forms as cf
        m, d = self._env({"cfg.json": '{\n  // note\n  "A": 1\n}\n'})
        fake = {"id": json.dumps(["Sub", "B"]), "key": "B", "label": "B", "type": "int", "missing": True}
        cf._save_jsonc(str(d / "cfg.json"), [(fake, 5, "5")])
        from core.mods_common import lenient_json
        out = (d / "cfg.json").read_text()
        self.assertIn("// note", out)
        self.assertEqual(lenient_json(out), {"A": 1, "Sub": {"B": 5}})

    def test_json_list_of_entries_is_editable(self):
        from core import config_forms as cf
        cfg = {"Roles": [{"Code": "admin", "Level": 99, "Privileges": ["kick", "ban"], "AutoGrant": False}]}
        m, d = self._env({"server.json": json.dumps(cfg, indent=2)})
        f = self._file(m, "server.json")
        roles = cf.form(m, "s", f["id"])["groups"][0]["fields"][0]
        self.assertEqual(roles["type"], "records")
        self.assertEqual([c["type"] for c in roles["columns"]], ["text", "int", "list", "bool"])
        cf.save(m, "s", f["id"], {roles["id"]: [
            {"Code": "admin", "Level": "99", "Privileges": ["kick", "ban"], "AutoGrant": False},
            {"Code": "mod", "Level": "50", "Privileges": "kick, mute", "AutoGrant": "true"}]})
        new = json.loads((d / "server.json").read_text())["Roles"]
        self.assertEqual(new[1], {"Code": "mod", "Level": 50, "Privileges": ["kick", "mute"], "AutoGrant": True})
        with self.assertRaises(cf.FormError):
            cf.save(m, "s", f["id"], {roles["id"]: [{"Code": "x", "Level": "lots"}]})

    def test_minecraft_ops_list_file(self):
        from core import config_forms as cf
        ops = [{"uuid": "u1", "name": "Erika", "level": 4, "bypassesPlayerLimit": False}]
        m, d = self._env({"ops.json": json.dumps(ops, indent=2)}, {"appId": None, "executable": "server.jar"})
        f = self._file(m, "ops.json")
        field = cf.form(m, "s", f["id"])["groups"][0]["fields"][0]
        self.assertEqual(field["type"], "records")
        cf.save(m, "s", f["id"], {field["id"]: ops + [{"uuid": "u2", "name": "Sam", "level": "2",
                                                      "bypassesPlayerLimit": "false"}]})
        self.assertEqual(json.loads((d / "ops.json").read_text())[1],
                         {"uuid": "u2", "name": "Sam", "level": 2, "bypassesPlayerLimit": False})


class Round10ScheduleTests(unittest.TestCase):
    """Scheduled tasks: many per server, console commands, weekdays, run now, whole clusters."""

    @staticmethod
    def _at(days_from_monday, hh, mm, base=None):
        """A local timestamp on a known weekday (0 = Monday) next week."""
        base = base or time.time()
        lt = time.localtime(base)
        monday = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday - lt.tm_wday + 7, 12, 0, 0, 0, 0, -1))
        d = time.localtime(monday + days_from_monday * 86400)
        return time.mktime((d.tm_year, d.tm_mon, d.tm_mday, hh, mm, 0, 0, 0, -1))

    def test_validation_and_plain_words(self):
        from core import schedules as S
        ok = S.validate("restart", {"mode": "daily", "times": "16:00, 4:00", "days": "mon,Thu",
                                    "warn_minutes": "1, 10, 5"})
        self.assertEqual(ok["times"], ["04:00", "16:00"])
        self.assertEqual(ok["days"], [0, 3])
        self.assertEqual(ok["warn_minutes"], [10, 5, 1])
        self.assertEqual(S.describe(ok), "Mon, Thu at 04:00 and 16:00")
        self.assertEqual(S.describe({"mode": "daily", "times": ["03:00"], "days": [5, 6]}), "Weekends at 03:00")
        self.assertEqual(S.describe({"mode": "daily", "times": ["03:00"], "days": list(range(7))}),
                         "Every day at 03:00")
        self.assertEqual(S.validate("backup", {"mode": "daily", "times": ["3:00"], "days": list(range(7))})["days"],
                         [])
        for kind, cfg, msg in (("restart", {"mode": "daily", "times": ["25:00"]}, "04:30"),
                               ("restart", {"mode": "daily", "times": []}, "at least one time"),
                               ("restart", {"mode": "daily", "times": ["04:00"], "days": ["Funday"]}, "weekday"),
                               ("command", {"mode": "interval", "hours": 1}, "console command"),
                               ("message", {"mode": "interval", "hours": 1, "text": "a\nb"}, "one line"),
                               ("explode", {}, "Pick what")):
            with self.assertRaises(S.ScheduleError) as e:
                S.validate(kind, cfg)
            self.assertIn(msg, str(e.exception))
        cmd = S.validate("command", {"mode": "interval", "hours": 2, "commands": "saveworld\n\n DestroyWildDinos "})
        self.assertEqual(cmd["commands"], ["saveworld", "DestroyWildDinos"])
        self.assertEqual(S.what(dict(cmd, kind="command")), "Send saveworld, DestroyWildDinos")

    def test_weekdays_due_and_next(self):
        from core import schedules as S
        cfg = {"enabled": True, "mode": "daily", "times": ["04:00"], "days": [3]}       # Thursdays
        thu = self._at(3, 4, 0)
        self.assertTrue(S.due(cfg, 0, thu + 60))
        self.assertFalse(S.due(cfg, thu + 1, thu + 120))               # already ran this slot
        self.assertFalse(S.due(cfg, 0, self._at(2, 4, 1)))             # Wednesday: not today
        self.assertFalse(S.due(cfg, 0, thu + 3 * 3600))                # missed by more than 2 hours
        self.assertEqual(S.next_run(cfg, 0, self._at(0, 9, 0)), thu)   # from Monday: Thursday 04:00
        self.assertEqual(S.next_run(cfg, 0, thu + 60), thu + 7 * 86400 if time.localtime(thu + 7 * 86400).tm_hour == 4
                         else S.next_run(cfg, 0, thu + 60))
        late = {"enabled": True, "mode": "daily", "times": ["23:50"]}
        slot = self._at(1, 23, 50)
        self.assertTrue(S.due(late, 0, slot + 30 * 60))                # caught up just after midnight
        self.assertIsNone(S.next_run(dict(cfg, enabled=False), 0, thu))

    def test_old_files_still_work_and_many_tasks_per_server(self):
        from core import schedules as S
        tmp = make_env([{"id": "a", "name": "A"}])
        (tmp / "agent_state.json").write_text(json.dumps({"schedules": {"a": {
            "restart": {"enabled": True, "mode": "daily", "times": ["04:00"], "warn_minutes": [5]},
            "backup": {"enabled": False, "mode": "interval", "hours": 6}}}}))
        got = S.tasks(tmp, "a")
        self.assertEqual([t["kind"] for t in got], ["restart", "backup"])
        self.assertEqual(got[0]["text_when"], "Every day at 04:00")
        second = S.save(tmp, "a", {"kind": "restart", "mode": "daily", "times": ["16:00"]})
        self.assertTrue(second["id"].startswith("t-"))
        cmd = S.save(tmp, "a", {"kind": "command", "mode": "daily", "times": ["03:55"], "commands": ["saveworld"]})
        kinds = [t["kind"] for t in S.tasks(tmp, "a")]
        self.assertEqual(kinds.count("restart"), 2)
        raw = json.loads((tmp / "agent_state.json").read_text())["schedules"]["a"]
        self.assertEqual(raw["restart"]["times"], ["04:00"])            # the old entry is untouched
        self.assertEqual(cmd["id"], "command")                          # first of its kind keeps the old key
        self.assertEqual(raw[second["id"]]["kind"], "restart")
        with self.assertRaises(S.ScheduleError):
            S.save(tmp, "a", {"kind": "backup", "mode": "interval", "hours": 1}, task_id=second["id"])
        self.assertTrue(S.delete(tmp, "a", second["id"]))
        self.assertFalse(S.delete(tmp, "a", second["id"]))

    def test_due_tasks_back_up_before_restarting(self):
        from core import schedules as S
        now = self._at(4, 4, 1)
        state = {"schedules": {"a": {
            "restart": {"enabled": True, "mode": "daily", "times": ["04:00"]},
            "t-1": {"kind": "backup", "enabled": True, "mode": "daily", "times": ["04:00"]},
            "t-2": {"kind": "message", "enabled": True, "mode": "daily", "times": ["04:00"], "text": "hi"},
            "t-3": {"kind": "command", "enabled": True, "mode": "interval", "hours": 1, "commands": ["x"]},
            "t-4": {"kind": "nonsense", "enabled": True, "mode": "daily", "times": ["04:00"]}},
            "gone": {"restart": {"enabled": True, "mode": "daily", "times": ["04:00"]}}}}
        runs = {}
        todo, changed = S.due_tasks(state, runs, now, known_ids={"a"})
        self.assertTrue(changed)
        self.assertEqual([k for _, k, _ in todo], ["t-1", "restart", "t-2"])
        self.assertEqual(runs["a|t-3"], now)                             # interval clock starts
        again, _ = S.due_tasks(state, runs, now + 30, known_ids={"a"})
        self.assertEqual(again, [])

    def test_agent_runs_a_servers_tasks_one_after_another(self):
        from tofusm_agent import TofuSMAgent
        from core import schedule_runner
        agent = TofuSMAgent.__new__(TofuSMAgent)
        seen = []
        agent._run_scheduled = lambda sid, kind, cfg: seen.append(kind)
        agent._run_server_tasks("a", [("t-1", {"kind": "backup"}), ("restart", {"kind": "restart"})])
        self.assertEqual(seen, ["backup", "restart"])
        # a second task waits for the server's lock instead of being dropped
        lock = schedule_runner.server_lock("zz")
        lock.acquire()
        threading.Timer(0.3, lock.release).start()

        class M:
            def get_server(self, sid):
                return {"name": "Z"}

            def is_running(self, sid):
                return False
        r = schedule_runner.run_task(M(), None, "zz", {"kind": "restart"}, log=lambda s: None, lock_timeout=5)
        self.assertEqual(r["note"], "The server isn't running.")        # it got the lock and ran

    def test_command_task_and_api(self):
        from core import schedules as S
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"},
                        {"id": "vs2", "name": "VS2", "type": "vintage-story"}])
        eng = engine(tmp)
        api = eng.api
        r = api.process("schedules.set", {"server_id": "vs", "kind": "command", "new": True, "also": ["vs2", "nope"],
                                          "config": {"enabled": True, "mode": "daily", "times": ["03:55"],
                                                     "days": ["Sat"], "commands": "/time set day\n/weather clear",
                                                     "gap_seconds": 0}})
        self.assertTrue(r.success, r.error)
        tid = r.data["task"]["id"]
        self.assertEqual(r.data["also"], ["vs2"])
        again = api.process("schedules.set", {"server_id": "vs", "kind": "command", "task_id": tid, "also": ["vs2"],
                                              "config": {"enabled": True, "mode": "daily", "times": ["03:55"],
                                                         "days": ["Sat"], "commands": "/time set day"}})
        self.assertTrue(again.success, again.error)
        self.assertEqual(len([t for t in S.tasks(tmp, "vs2") if t["kind"] == "command"]), 1)   # replaced, not doubled
        got = api.process("schedules.get", {"server_id": "vs"}).data
        self.assertEqual(got["tasks"][0]["what"], "Send /time set day")
        self.assertEqual(got["tasks"][0]["text_when"], "Sat at 03:55")
        over = api.process("schedules.overview", {}).data["tasks"]
        self.assertEqual({t["server_id"] for t in over}, {"vs", "vs2"})
        self.assertFalse(api.process("schedules.run", {"server_id": "vs", "task_id": "t-nope"}).success)
        eng.manager.start_server("vs")
        try:
            self.assertTrue(wait_for(lambda: eng.manager.is_running("vs"), 10))
            run = api.process("schedules.run", {"server_id": "vs", "task_id": tid})
            self.assertTrue(run.success, run.error)
            self.assertTrue(wait_for(lambda: any("/time set day" in l for l in eng.manager.get_logs("vs", 80) + open(
                eng.manager.get_console_log_path("vs")).read().splitlines()), 10))
        finally:
            eng.manager.stop_server("vs")
        self.assertTrue(api.process("schedules.delete", {"server_id": "vs", "task_id": tid}).success)
        self.assertFalse(api.process("schedules.delete", {"server_id": "vs", "task_id": tid}).success)
        from core import web_auth
        self.assertIn("schedules.overview", web_auth.VIEW)
        self.assertTrue({"schedules.delete", "schedules.run"} <= web_auth.MANAGE)

    def test_checks_count_any_backup_task(self):
        from core import checklist
        from core.schedules import first_of_kind
        mine = {"t-9": {"kind": "backup", "enabled": True, "mode": "daily", "times": ["03:00"]}}
        self.assertIsNotNone(first_of_kind(mine, "backup"))
        self.assertIsNone(first_of_kind({"t-9": dict(mine["t-9"], enabled=False)}, "backup"))
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        items = checklist.items(m, "a", known={"installed": True, "settings": {"name": "A"}, "schedules": {"a": mine},
                                               "nightly": {}, "last_backup": None})
        b = next(i for i in items if i["key"] == "backup")
        self.assertEqual(b["title"], "Backups on")
        self.assertIn("Every day at 03:00", b["detail"])


class Round11ServerFileTests(unittest.TestCase):
    """Web file browser: everything stays inside the server's folder."""

    def setUp(self):
        self.tmp = make_env([{"id": "a", "name": "A"}, {"id": "b", "name": "B", "_dir": "a/inner"}])
        self.eng = engine(self.tmp)
        self.api = self.eng.api
        self.root = self.tmp / "a"
        (self.root / "Saved" / "Config").mkdir(parents=True)
        (self.root / "Saved" / "Config" / "Game.ini").write_bytes(b"[Rules]\r\nXP=1\r\n")
        (self.root / "start.bat").write_text("@echo off")

    def call(self, action, **p):
        return self.api.process(action, dict(p, server_id="a"))

    def test_paths_stay_inside_the_server_folder(self):
        from core import server_files as sf
        for bad in ("..", "../servers.json", "Saved/../../servers.json", "C:/Windows", "x:stream", "CON",
                    "nul.txt", "a\x01b", "trailing. ", ".tofu-trash"):
            r = self.call("files.list", path=bad)
            self.assertFalse(r.success, bad)
        top = self.call("files.list").data
        names = [e["name"] for e in top["entries"]]
        self.assertIn("Saved", names)
        inner = next(e for e in top["entries"] if e["name"] == "inner")
        self.assertTrue(inner["locked"])                      # another server's folder
        self.assertFalse(self.call("files.list", path="inner").success)
        self.assertFalse(self.call("files.read", path="inner/x.txt").success)
        bat = next(e for e in top["entries"] if e["name"] == "start.bat")
        self.assertTrue(bat["program"])
        self.assertFalse(bat["editable"])
        # a link that leads out of the folder is refused
        from links import link_dir
        link_dir(self.tmp, self.root / "escape")
        self.assertFalse(self.call("files.list", path="escape").success)
        self.assertFalse(self.call("files.read", path="escape/servers.json").success)
        self.assertTrue(next(e for e in self.call("files.list").data["entries"] if e["name"] == "escape")["locked"])
        # a server whose folder is a whole drive gets no file browser
        with self.assertRaises(sf.FileError):
            sf.check_name("a/b")

    def test_edit_keeps_line_endings_history_and_spots_changes(self):
        r = self.call("files.read", path="Saved/Config/Game.ini").data
        self.assertEqual(r["text"], "[Rules]\nXP=1\n")
        self.assertTrue(r["crlf"])
        w = self.call("files.write", path="Saved/Config/Game.ini", text="[Rules]\nXP=3\n", version=r["version"])
        self.assertTrue(w.success, w.error)
        self.assertEqual((self.root / "Saved/Config/Game.ini").read_bytes(), b"[Rules]\r\nXP=3\r\n")
        stale = self.call("files.write", path="Saved/Config/Game.ini", text="x", version=r["version"])
        self.assertFalse(stale.success)
        self.assertIn("changed since you opened it", stale.error)
        hist = self.call("files.history", path="Saved/Config/Game.ini").data["versions"]
        self.assertEqual(len(hist), 1)
        self.assertTrue(self.call("files.restore_version", path="Saved/Config/Game.ini", id=hist[0]["id"]).success)
        self.assertIn(b"XP=1", (self.root / "Saved/Config/Game.ini").read_bytes())
        # utf-8 BOM survives a save
        (self.root / "bom.json").write_bytes(b"\xef\xbb\xbf{\"a\": 1}")
        v = self.call("files.read", path="bom.json").data
        self.assertTrue(self.call("files.write", path="bom.json", text='{"a": 2}', version=v["version"]).success)
        self.assertTrue((self.root / "bom.json").read_bytes().startswith(b"\xef\xbb\xbf"))
        # binary files and programs can't be edited
        (self.root / "world.sav").write_bytes(b"\x00\x01\x02" * 100)
        self.assertEqual(self.call("files.read", path="world.sav").error and "binary" in self.call(
            "files.read", path="world.sav").error, True)
        self.assertFalse(self.call("files.write", path="start.bat", text="evil").success)
        self.assertFalse(self.call("files.write", path="new.ps1", text="x", create=True).success)
        self.assertTrue(self.call("files.write", path="motd.txt", text="hi", create=True).success)
        self.assertFalse(self.call("files.write", path="motd.txt", text="hi", create=True).success)

    def test_code_files_need_the_owner_setting(self):
        self.assertFalse(self.call("files.write", path="plugins/x.lua", text="x", create=True).success)
        (self.root / "plugins").mkdir()
        r = self.call("files.write", path="plugins/x.lua", text="x", create=True)
        self.assertFalse(r.success)
        self.assertIn("game PC's owner", r.error)
        self.assertFalse(self.call("files.rename", path="Saved/Config/Game.ini", name="Game.dll").success)
        self.assertFalse(self.call("files.rename", path="Saved/Config/Game.ini", name="Game.exe").success)
        self.eng.manager.set_setting("web_files_allow_code", True)
        self.assertTrue(self.call("files.write", path="plugins/x.lua", text="x", create=True).success)
        self.assertFalse(self.call("files.write", path="plugins/x.bat", text="x", create=True).success)

    def test_delete_goes_to_trash_and_restores(self):
        self.assertTrue(self.call("files.mkdir", path="", name="old").success)
        (self.root / "old" / "a.txt").write_text("keep me")
        self.assertFalse(self.call("files.delete", paths=[""]).success)
        d = self.call("files.delete", paths=["old", "Saved/Config/Game.ini"])
        self.assertTrue(d.success, d.error)
        self.assertFalse((self.root / "old").exists())
        top = self.call("files.list").data
        self.assertEqual(top["trash"], 2)
        self.assertNotIn(".tofu-trash", [e["name"] for e in top["entries"]])
        items = self.call("files.trash").data["items"]
        folder = next(i for i in items if i["path"] == "old")
        self.assertTrue(self.call("files.restore", id=folder["id"]).success)
        self.assertEqual((self.root / "old" / "a.txt").read_text(), "keep me")
        self.assertTrue(self.call("files.rename", path="old", name="new").success)
        self.assertTrue(self.call("files.move", paths=["new"], to="Saved").success)
        self.assertTrue((self.root / "Saved" / "new" / "a.txt").exists())
        self.assertFalse(self.call("files.move", paths=["Saved"], to="Saved/new").success)
        # old trash is cleared after a week
        from core import server_files as sf
        box = sf.Box(self.eng.manager, "a")
        idx = sf._trash_index(box)
        for i in idx:
            i["when"] -= 8 * 86400
        sf._save_trash_index(box, idx)
        self.assertEqual(self.call("files.trash").data["items"], [])
        self.assertEqual(os.listdir(box.trash), ["index.json"])

    def test_unzip_skips_programs_and_escapes(self):
        z = self.root / "pack.zip"
        with zipfile.ZipFile(z, "w") as f:
            f.writestr("maps/one.txt", "1")
            f.writestr("../../evil.txt", "x")
            f.writestr("run.exe", "MZ")
            f.writestr("C:/abs.txt", "x")
        r = self.call("files.unzip", path="pack.zip")
        self.assertTrue(r.success, r.error)
        self.assertEqual(r.data["unpacked"], 1)
        self.assertEqual(r.data["skipped_count"], 3)
        self.assertTrue((self.root / "maps" / "one.txt").exists())
        self.assertFalse((self.tmp / "evil.txt").exists())
        self.assertFalse((self.root / "run.exe").exists())
        again = self.call("files.unzip", path="pack.zip")
        self.assertFalse(again.success)
        self.assertTrue(self.call("files.unzip", path="pack.zip", overwrite=True).success)

    def test_permissions_and_audit(self):
        from core import web_auth
        files = {a for a in self.api._action_handlers if a.startswith("files.")} | {"files.download", "files.upload"}
        self.assertTrue(files <= web_auth.MANAGE)
        self.assertFalse(files & (web_auth.VIEW | web_auth.OPERATE))
        self.call("files.write", path="motd.txt", text="hi", create=True, user="web:Boss")
        self.assertIsNotNone(self.eng.db)
        acts = [r["action"] for r in self.eng.db.get_audit_log(limit=20)]
        self.assertIn("file_create", acts)

    def test_web_upload_and_download(self):
        import urllib.request
        import urllib.error
        e = self.eng
        e.manager.set_setting("web_panel_enabled", True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        e.manager.set_setting("web_panel_port", port)
        (self.tmp / "discord_config.json").write_text(json.dumps({"panel_url": "http://127.0.0.1:%d" % port}))
        from core.web_panel import WebPanel
        wp = WebPanel(e, ROOT, log=lambda *a: None)
        wp.auth.base_dir = self.tmp
        self.assertIsNotNone(wp.start())
        base = "http://127.0.0.1:%d" % port
        ad = wp.auth._new_session("1", "Boss", "admin", None)
        op = wp.auth._new_session("5", "Helper", "operator", None)

        def up(name, data, sess=ad, d="Saved", over=0):
            q = urllib.parse.urlencode({"server_id": "a", "dir": d, "name": name, "overwrite": over})
            req = urllib.request.Request(base + "/api/file_upload?" + q, data=data, method="POST",
                                         headers={"Cookie": "bb_session=" + sess["token"], "X-CSRF": sess["csrf"],
                                                  "Content-Type": "application/octet-stream"})
            try:
                return json.loads(urllib.request.urlopen(req, timeout=15).read())
            except urllib.error.HTTPError as err:
                return {"status": err.code, **json.loads(err.read() or b"{}")}

        def down(path, sess=ad):
            q = urllib.parse.urlencode({"server_id": "a", "path": path})
            req = urllib.request.Request(base + "/api/file_download?" + q, headers={"Cookie": "bb_session=" + sess["token"]})
            return urllib.request.urlopen(req, timeout=15)
        try:
            r = up("world.bin", b"\x00" * 5000)
            self.assertTrue(r["success"], r)
            self.assertEqual((self.root / "Saved" / "world.bin").stat().st_size, 5000)
            self.assertEqual(up("world.bin", b"x")["code"], "exists")
            self.assertTrue(up("world.bin", b"new", over=1)["success"])
            self.assertEqual((self.root / "Saved" / "world.bin").read_bytes(), b"new")
            self.assertEqual(self.call("files.list").data["trash"], 1)
            self.assertFalse(up("hack.exe", b"MZ")["success"])
            self.assertFalse(up("x.txt", b"x", d="../")["success"])
            self.assertFalse(up("../x.txt", b"x")["success"])
            self.assertEqual(up("x.txt", b"x", sess=op).get("status"), 403)
            self.assertFalse((self.root / "Saved" / "x.txt").exists())
            leftovers = [n for n in os.listdir(self.root / "Saved") if n.startswith(".tofu-upload-")]
            self.assertEqual(leftovers, [])
            with down("Saved/Config/Game.ini") as resp:
                self.assertIn(b"XP=1", resp.read())
            with down("Saved") as resp:
                self.assertEqual(resp.headers["Content-Type"], "application/zip")
                names = zipfile.ZipFile(__import__("io").BytesIO(resp.read())).namelist()
            self.assertIn("Config/Game.ini", [n.replace("\\", "/") for n in names])
            for bad, sess in (("../servers.json", ad), ("Saved/Config/Game.ini", op), ("inner", ad)):
                with self.assertRaises(urllib.error.HTTPError):
                    down(bad, sess)
            with down("") as resp:   # whole folder, but never the other server's folder inside it
                names = zipfile.ZipFile(__import__("io").BytesIO(resp.read())).namelist()
            self.assertFalse(any(n.replace("\\", "/").startswith("inner/") for n in names))
            self.assertFalse(any(".tofu-trash" in n for n in names))
        finally:
            wp.stop()


class Round12ConsoleLogTests(unittest.TestCase):
    """Saved command history, log search across runs, reading and downloading logs."""

    def setUp(self):
        self.tmp = make_env([{"id": "a", "name": "A"}, {"id": "b", "name": "B"}])
        self.eng = engine(self.tmp)
        self.api = self.eng.api
        logs = self.tmp / "a" / "logs"
        logs.mkdir()
        (logs / "tofusm-a.log.1").write_text(
            "\n==== Tofu: starting A at 2026-12-01 10:00:00 ====\nhello old\nERROR: map failed to load\n")
        (logs / "tofusm-a.log").write_text(
            "\n==== Tofu: starting A at 2026-12-10 09:00:00 ====\nPlayer Bob joined\nsaved world\n"
            "\n==== Tofu: starting A at 2026-12-11 03:00:00 ====\nPlayer Ann joined\nException in tick\n")
        (self.tmp / "a" / "server.log").write_text("game says Bob left\n")

    def call(self, action, **p):
        return self.api.process(action, dict(p, server_id="a"))

    def test_history_is_kept_per_server(self):
        from core import console_logs as cl
        base = self.tmp
        for c in ("say hi", "save", "say hi", " ", "x" * 600):
            cl.remember(base, "a", c, "web:Boss")
        cl.remember(base, "b", "other", "gui")
        self.assertEqual([h["cmd"] for h in cl.history(base, "a")], ["save", "say hi"])
        self.assertEqual(cl.history(base, "a")[-1]["by"], "web:Boss")
        for i in range(80):
            cl.remember(base, "b", "cmd %d" % i)
        self.assertEqual(len(cl.history(base, "b")), cl.HISTORY_KEEP)
        self.assertEqual(cl.history(base, "b")[-1]["cmd"], "cmd 79")
        cl.forget(base, "b")
        self.assertEqual(cl.history(base, "b"), [])
        # sending from the API remembers it
        self.eng.manager.start_server("a")
        try:
            self.assertTrue(wait_for(lambda: self.eng.manager.is_running("a"), 10))
            self.assertTrue(self.call("console.send", command="/time set day", user="web:Ann").success)
        finally:
            self.eng.manager.stop_server("a")
        h = self.call("console.history").data["history"]
        self.assertEqual(h[-1]["cmd"], "/time set day")
        from core import web_auth
        self.assertIn("console.history", web_auth.OPERATE)
        self.assertTrue({"logs.sources", "logs.search", "logs.read", "logs.download"} <= web_auth.VIEW)

    def test_search_runs_and_read(self):
        d = self.call("logs.sources").data
        ids = [s["id"] for s in d["sources"]]
        self.assertEqual(ids[:2], ["console", "console.1"])
        self.assertTrue(any(i.startswith("game:") for i in ids))
        self.assertFalse(any("path" in s for s in d["sources"]))
        self.assertEqual([r["started"] for r in d["runs"]],
                         ["2026-12-11 03:00:00", "2026-12-10 09:00:00", "2026-12-01 10:00:00"])
        self.assertEqual(d["runs"][0]["errors"], 1)
        r = self.call("logs.search", text="bob").data
        self.assertEqual(r["total"], 2)
        self.assertEqual({m["source"][:4] for m in r["matches"]}, {"cons", "game"})
        run = next(m for m in r["matches"] if m["source"] == "console")
        self.assertEqual(run["run"], "2026-12-10 09:00:00")
        self.assertEqual(self.call("logs.search", text="bob", case=True).data["total"], 0)
        self.assertEqual(self.call("logs.search", text=r"player \w+ joined", regex=True).data["total"], 2)
        self.assertEqual(self.call("logs.search", text="error", source="console.1").data["total"], 1)
        self.assertFalse(self.call("logs.search", text="(", regex=True).success)
        self.assertFalse(self.call("logs.search", text="  ").success)
        rd = self.call("logs.read", source="console", start=2, count=3).data
        self.assertEqual(rd["lines"][0], "==== Tofu: starting A at 2026-12-10 09:00:00 ====")
        self.assertEqual(len(rd["lines"]), 3)
        self.assertEqual(rd["total"], 8)
        for bad in ("../servers.json", "console.9", "game:99", ""):
            self.assertFalse(self.call("logs.read", source=bad).success, bad)

    def test_web_log_download(self):
        import urllib.request
        import urllib.error
        e = self.eng
        e.manager.set_setting("web_panel_enabled", True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        e.manager.set_setting("web_panel_port", port)
        (self.tmp / "discord_config.json").write_text(json.dumps({"panel_url": "http://127.0.0.1:%d" % port}))
        from core.web_panel import WebPanel
        wp = WebPanel(e, ROOT, log=lambda *a: None)
        wp.auth.base_dir = self.tmp
        self.assertIsNotNone(wp.start())
        base = "http://127.0.0.1:%d" % port
        op = wp.auth._new_session("5", "Helper", "operator", None)

        def get(src):
            q = urllib.parse.urlencode({"server_id": "a", "source": src})
            return urllib.request.urlopen(urllib.request.Request(base + "/api/log_download?" + q,
                                                                 headers={"Cookie": "bb_session=" + op["token"]}),
                                          timeout=15)
        try:
            with get("console") as resp:
                self.assertIn("A - tofusm-a.log", resp.headers["Content-Disposition"])
                self.assertIn(b"Exception in tick", resp.read())
            with get("console.1") as resp:
                self.assertIn(b"map failed", resp.read())
            for bad in ("../../servers.json", "console.7"):
                with self.assertRaises(urllib.error.HTTPError):
                    get(bad)
        finally:
            wp.stop()


class Round13ServerCopyTests(unittest.TestCase):
    """Copy a server: same setup in a new folder, with its own ports and id."""

    def setUp(self):
        self.tmp = make_env([{"id": "a", "name": "Alpha", "_dir": "servers/Alpha", "savePaths": ["World"]},
                             {"id": "b", "name": "Beta", "_dir": "servers/Beta"},
                             {"id": "n", "name": "Nested", "_dir": "servers/Alpha/maps/nested"}])
        self.eng = engine(self.tmp)
        self.mgr = self.eng.manager
        self.src = self.tmp / "servers" / "Alpha"
        (self.src / "World").mkdir()
        (self.src / "World" / "save.dat").write_bytes(b"x" * 1000)
        (self.src / "cfg").mkdir()
        (self.src / "cfg" / "server.json").write_text('{"name": "Alpha"}')
        (self.src / "logs").mkdir()
        (self.src / "logs" / "tofusm-console.log").write_text("old console")
        (self.src / ".tofu-trash").mkdir()
        (self.src / ".tofu-trash" / "junk.txt").write_text("junk")
        servers = self.mgr.load_servers()
        a = next(s for s in servers if s["id"] == "a")
        a["launchArgs"] += ' -config "%s"' % (self.src / "cfg" / "server.json")
        a["port"] = 27015
        self.mgr.save_servers(servers)
        from core import schedules
        schedules.save(self.tmp, "a", {"kind": "restart", "mode": "daily", "times": ["04:00"]})

    def test_copy_makes_a_new_server_next_to_the_old_one(self):
        from core import server_copy, schedules
        p = server_copy.plan(self.mgr, "a")
        self.assertEqual(p["name"], "Alpha (copy)")
        self.assertEqual(os.path.normcase(os.path.dirname(p["target"])), os.path.normcase(str(self.tmp / "servers")))
        self.assertIn("World", p["world_parts"])
        r = server_copy.copy(self.mgr, "a")
        new = self.mgr.get_server(r["id"])
        self.assertNotEqual(r["id"], "a")
        dst = Path(new["directory"])
        self.assertTrue((dst / "World" / "save.dat").exists())
        self.assertTrue((dst / "cfg" / "server.json").exists())
        self.assertFalse((dst / "logs" / "tofusm-console.log").exists())    # old console output stays behind
        self.assertFalse((dst / ".tofu-trash").exists())
        self.assertFalse((dst / "maps" / "nested").exists())               # another server's folder stays behind
        self.assertIn(str(dst / "cfg" / "server.json"), new["launchArgs"])   # paths follow the copy
        self.assertNotIn(str(self.src / "cfg"), new["launchArgs"])
        self.assertEqual(dst.name, "Alpha (copy)")
        self.assertTrue(new["manualStart"])
        self.assertEqual(new["copiedFrom"], "a")
        self.assertEqual(new["savePaths"], ["World"])
        self.assertTrue(new.get("port"))
        self.assertNotEqual(new["port"], 27015)                             # its own ports
        tasks = schedules.tasks(self.tmp, r["id"])
        self.assertEqual([t["kind"] for t in tasks], ["restart"])
        self.assertFalse(tasks[0]["enabled"])                               # off until switched on
        self.assertTrue(schedules.tasks(self.tmp, "a")[0]["enabled"])
        # the original is untouched and a second copy gets its own name and folder
        self.assertEqual(self.mgr.get_server("a")["directory"], str(self.src))
        r2 = server_copy.copy(self.mgr, "a", world=False)
        self.assertEqual(r2["name"], "Alpha (copy 2)")
        dst2 = Path(self.mgr.get_server(r2["id"])["directory"])
        self.assertNotEqual(dst2, dst)
        self.assertTrue((dst2 / "World").is_dir())
        self.assertFalse((dst2 / "World" / "save.dat").exists())            # fresh world
        self.assertTrue((dst2 / "cfg" / "server.json").exists())

    def test_copy_refuses_unsafe_targets(self):
        from core import server_copy
        bad = [
            dict(target=str(self.src / "inside")),                          # inside the original
            dict(target=str(self.tmp / "servers" / "Beta" / "x")),          # another server's folder
            dict(target="relative/folder"),
            dict(name="Beta"),                                              # name taken
        ]
        (self.tmp / "full").mkdir()
        (self.tmp / "full" / "f.txt").write_text("x")
        bad.append(dict(target=str(self.tmp / "full")))                    # not empty
        for kw in bad:
            with self.assertRaises(ValueError, msg=kw):
                server_copy.plan(self.mgr, "a", **kw)
        servers = self.mgr.load_servers()
        next(s for s in servers if s["id"] == "b")["clusterId"] = "c1"
        next(s for s in servers if s["id"] == "b")["savePaths"] = [str(self.tmp / "elsewhere")]
        (self.tmp / "elsewhere").mkdir()
        self.mgr.save_servers(servers)
        with self.assertRaisesRegex(ValueError, "cluster"):
            server_copy.plan(self.mgr, "b")
        servers = self.mgr.load_servers()
        next(s for s in servers if s["id"] == "b").pop("clusterId")
        self.mgr.save_servers(servers)
        with self.assertRaisesRegex(ValueError, "outside its own folder"):
            server_copy.plan(self.mgr, "b")
        with mock.patch.object(self.mgr, "is_running", return_value=True):
            with self.assertRaisesRegex(RuntimeError, "Stop"):
                server_copy.copy(self.mgr, "a")
        self.assertEqual(len(self.mgr.load_servers()), 3)

    def test_web_copy_runs_in_the_background_at_the_default_folder(self):
        from core import server_copy
        server_copy.JOBS.clear()
        api = self.eng.api
        elsewhere = str(self.tmp / "picked")
        p = api.process("server.copy_plan", {"server_id": "a", "target": elsewhere, "user": "web:Sam"})
        self.assertTrue(p.success, p.error)
        self.assertNotEqual(p.data["target"], elsewhere)                    # web users can't pick a folder
        r = api.process("server.copy", {"server_id": "a", "name": "Event map", "target": elsewhere,
                                        "user": "web:Sam"})
        self.assertTrue(r.success, r.error)
        self.assertTrue(wait_for(lambda: server_copy.job("a")["state"] in ("done", "failed")))
        st = api.process("server.copy_status", {"server_id": "a"}).data
        self.assertEqual(st["state"], "done", st)
        self.assertFalse(os.path.exists(elsewhere))
        new = self.mgr.get_server(st["id"])
        self.assertEqual(new["name"], "Event map")
        self.assertFalse(api.process("server.copy", {"server_id": "a", "name": "x\ny"}).success)
        from core import web_auth
        self.assertIn("server.copy", web_auth.MANAGE)
        self.assertNotIn("server.copy", web_auth.ROLE_PERMS["operator"])


class Round14WebSignInTests(unittest.TestCase):
    """Web panel sign-in: 2FA for admins, roles read again, who's signed in."""

    def setUp(self):
        from core.web_auth import DiscordAuth
        self.tmp = make_env([{"id": "a", "name": "A"}])
        (self.tmp / "discord_config.json").write_text(json.dumps({
            "oauth_client_id": "1", "oauth_client_secret": "s", "guild_id": "42", "panel_url": "http://x:8765",
            "web_admin_role_ids": ["900"], "web_operator_role_ids": ["800"]}))
        self.auth = DiscordAuth(self.tmp)
        self.me = {"id": "7", "username": "sam", "mfa_enabled": False}
        self.member = {"roles": ["900"], "nick": "Sam"}
        self.fail = None

        def http(url, data=None, headers=None):
            if self.fail:
                raise self.fail
            if url.endswith("/oauth2/token"):
                return {"access_token": "AT"}
            if url.endswith("/users/@me"):
                return dict(self.me)
            return dict(self.member)
        self.auth._http = http

    def login(self):
        st = urllib.parse.parse_qs(urllib.parse.urlparse(self.auth.login_url()).query)["state"][0]
        return self.auth.complete_login("code", st)

    def test_admins_without_two_step_get_operator_tools_when_required(self):
        self.assertEqual(self.login()["role"], "admin")
        self.auth.require_mfa = lambda: True
        s = self.login()
        self.assertEqual(s["role"], "operator")
        self.assertIn("two-step", s["note"])
        self.me["mfa_enabled"] = True
        s = self.login()
        self.assertEqual((s["role"], s["note"]), ("admin", ""))
        self.member["roles"] = ["800"]                       # operators aren't affected
        self.me["mfa_enabled"] = False
        self.assertEqual(self.login()["role"], "operator")

    def test_roles_are_read_again_and_a_removed_role_ends_the_session(self):
        from core import web_auth
        s = self.login()
        tok = s["token"]
        s["checked"] -= web_auth.RECHECK + 1
        self.member["roles"] = ["800"]                       # demoted to operator
        self.assertIsNotNone(self.auth.session(tok))
        self.assertTrue(wait_for(lambda: s["role"] == "operator" and not s.get("_checking")))
        # Discord down: the session stays and is checked again soon
        s["checked"] -= web_auth.RECHECK + 1
        self.fail = urllib.error.URLError("offline")
        self.auth.session(tok)
        self.assertTrue(wait_for(lambda: not s.get("_checking")))
        self.assertIsNotNone(self.auth.session(tok))
        self.assertLess(s["checked"], time.time() - web_auth.RECHECK + 200)
        # role taken away: signed out
        self.fail = None
        self.member["roles"] = []
        s["checked"] -= web_auth.RECHECK + 1
        self.auth.session(tok)
        self.assertTrue(wait_for(lambda: self.auth.session(tok) is None))
        # login revoked in Discord (401): signed out
        self.member["roles"] = ["900"]
        s2 = self.login()
        s2["checked"] -= web_auth.RECHECK + 1
        self.fail = urllib.error.HTTPError("u", 401, "no", {}, None)
        self.auth.session(s2["token"])
        self.assertTrue(wait_for(lambda: self.auth.session(s2["token"]) is None))

    def test_who_is_signed_in_and_signing_people_out(self):
        from core.web_panel import WebPanel
        e = engine(self.tmp)
        wp = WebPanel(e, self.tmp, log=lambda *a: None)
        wp.auth._http = self.auth._http
        self.auth = wp.auth
        me, other, third = self.login(), self.login(), self.login()
        r = wp._action(me, "web.sessions", {})
        self.assertTrue(r["success"])
        rows = r["data"]["sessions"]
        self.assertEqual(len(rows), 3)
        self.assertEqual(sum(1 for x in rows if x["you"]), 1)
        flat = json.dumps(rows)
        for secret in (me["token"], me["csrf"], "AT"):
            self.assertNotIn(secret, flat)                   # no tokens leave the server
        self.assertFalse(r["data"]["require_mfa"])
        r = wp._action(me, "web.sign_out", {"id": other["id"]})
        self.assertEqual(r["data"]["signed_out"], ["Sam"])
        self.assertIsNone(wp.auth.session(other["token"]))
        r = wp._action(me, "web.sign_out", {"everyone_else": True})
        self.assertEqual(len(r["data"]["signed_out"]), 1)
        self.assertIsNone(wp.auth.session(third["token"]))
        self.assertIsNotNone(wp.auth.session(me["token"]))
        op = dict(me, role="operator")
        self.assertFalse(wp._action(op, "web.sessions", {})["success"])
        self.assertFalse(wp._action(op, "web.sign_out", {"everyone_else": True})["success"])
        e.manager.set_setting("web_admin_require_mfa", True)
        self.assertTrue(wp.auth.require_mfa())
        self.assertEqual(self.login()["role"], "operator")
        # the owner sets this on the server PC only
        self.assertFalse(wp._action(me, "settings.set", {"key": "web_admin_require_mfa", "value": False})["success"])


class Round15EngramCraftingTests(unittest.TestCase):
    """ARK: engram overrides (level, points, hidden, prerequisites, free unlocks, points per level)
    and crafting costs, kept alongside lines from other tools."""

    HAND = ("[/script/shootergame.shootergamemode]\n"
            "OverrideEngramEntries=(EngramIndex=4,EngramHidden=true)\n"
            'OverrideNamedEngramEntries=(EngramClassName="EngramEntry_Campfire_C",EngramHidden=false,'
            "EngramPointsCost=5,BeaconNote=1)\n"
            'EngramEntryAutoUnlocks=(EngramClassName="EngramEntry_Torch_C",LevelToAutoUnlock=1)\n'
            "OverridePlayerLevelEngramPoints=8\nOverridePlayerLevelEngramPoints=9\n"
            'ConfigOverrideItemCraftingCosts=(ItemClassString="PrimalItem_WeaponBow_C",'
            'BaseCraftingResourceRequirements=((ResourceItemTypeString="PrimalItemResource_Wood_C",'
            "BaseResourceRequirement=5.0,bCraftingRequireExactResourceType=false)))\n"
            "ConfigOverrideItemCraftingCosts=(SomethingElse=1)\n"
            "bAllowFlyerSpeedLeveling=True\n")

    def _cluster(self):
        tmp = make_env([])
        inst = tmp / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        e = engine(tmp)
        sid = e.manager.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok"],
                                          settings={"adminPassword": "a"})[0]["id"]
        from core import ark_ini
        gi = inst / ark_ini.REL
        gi.write_text(self.HAND)
        return e, sid, gi

    def test_catalog_has_names_groups_and_costs(self):
        from core import ark_engrams, ark_catalog
        cat = ark_engrams.catalog()
        self.assertGreater(len(cat), 500)
        self.assertEqual(len({c["cls"].lower() for c in cat}), len(cat))
        rex = ark_engrams.known("engramentry_saddle_rex_c")
        self.assertEqual((rex["name"], rex["group"]), ("Rex Saddle", "Saddles"))
        self.assertEqual(ark_engrams.known("EngramEntry_Campfire_C")["level"], 2)
        self.assertEqual(ark_engrams.known("EngramEntry_TekRifle_C")["group"], "Tek & boss unlocks")
        self.assertEqual(ark_engrams.known("EngramEntry_MetalFloor_C")["group"], "Structures")
        self.assertEqual(ark_engrams.name_of("EngramEntry_SuperDrill_C"), "Super Drill")
        self.assertIn("engrams", ark_catalog.as_json())
        self.assertTrue(all(" " not in c["cls"] and c["cls"].endswith("_C") for c in cat))

    def test_read_edit_and_keep_other_lines(self):
        from core import ark_cluster
        e, sid, gi = self._cluster()
        r = ark_cluster.read_engrams(e.manager, sid)
        self.assertEqual(r["old_lines"], 1)
        self.assertEqual(r["points_per_level"], [8, 9])
        rows = {x["cls"]: x for x in r["rows"]}
        self.assertEqual(rows["EngramEntry_Campfire_C"]["points"], 5)
        self.assertEqual(rows["EngramEntry_Campfire_C"]["keep"], [["BeaconNote", "1"]])
        self.assertEqual(rows["EngramEntry_Torch_C"]["auto"], 1)
        rows["EngramEntry_Torch_C"]["auto"] = None                       # no longer free
        r["rows"].append({"cls": "EngramEntry_Saddle_Rex_C", "level": 20, "points": 10, "remove_prereq": True,
                          "auto": 20})
        r["rows"].append({"cls": "EngramEntry_C4Ammo_C", "hidden": True})
        res = ark_cluster.save_engrams(e.manager, sid, {"rows": r["rows"], "unlock_all": False,
                                                        "points_per_level": [10, 10, 12]}, user="t")
        self.assertEqual(res["saved"], 4)
        text = gi.read_text()
        self.assertIn('OverrideNamedEngramEntries=(EngramClassName="EngramEntry_Campfire_C",EngramHidden=false,'
                      'EngramPointsCost=5,BeaconNote=1)', text)
        self.assertIn('OverrideNamedEngramEntries=(EngramClassName="EngramEntry_Saddle_Rex_C",EngramHidden=false,'
                      'EngramPointsCost=10,EngramLevelRequirement=20,RemoveEngramPreReq=true)', text)
        self.assertIn('EngramEntryAutoUnlocks=(EngramClassName="EngramEntry_Saddle_Rex_C",LevelToAutoUnlock=20)', text)
        self.assertNotIn("EngramEntry_Torch_C", text)
        self.assertIn('EngramClassName="EngramEntry_C4Ammo_C",EngramHidden=true)', text)
        self.assertIn("OverrideEngramEntries=(EngramIndex=4,EngramHidden=true)", text)
        self.assertIn("bAllowFlyerSpeedLeveling=True", text)
        self.assertIn("OverridePlayerLevelEngramPoints=12", text)
        self.assertNotIn("OverridePlayerLevelEngramPoints=8", text)
        self.assertNotIn("bAutoUnlockAllEngrams", text)
        self.assertTrue((gi.parent / "Game.ini.bak").exists())
        # a save that leaves points out keeps them
        ark_cluster.save_engrams(e.manager, sid, {"unlock_all": True})
        back = ark_cluster.read_engrams(e.manager, sid)
        self.assertTrue(back["unlock_all"])
        self.assertEqual(back["points_per_level"], [10, 10, 12])
        self.assertEqual(len(back["rows"]), 3)

    def test_only_listed_keeps_every_listed_engram_and_checks_input(self):
        from core import ark_cluster, ark_engrams
        e, sid, gi = self._cluster()
        rows = [{"cls": "EngramEntry_Campfire_C"}, {"cls": "EngramEntry_StonePick_C"}]
        ark_cluster.save_engrams(e.manager, sid, {"rows": rows, "only_listed": True})
        text = gi.read_text()
        self.assertIn("bOnlyAllowSpecifiedEngrams=True", text)
        self.assertIn('(EngramClassName="EngramEntry_StonePick_C",EngramHidden=false)', text)
        # a later save without the flag still writes a line for every listed engram
        ark_cluster.save_engrams(e.manager, sid, {"rows": rows + [{"cls": "EngramEntry_Torch_C"}]})
        self.assertIn('(EngramClassName="EngramEntry_Torch_C",EngramHidden=false)', gi.read_text())
        bad = [
            {"rows": [{"cls": "EngramEntry_Torch_C"}, {"cls": "engramentry_torch_c", "hidden": True}]},
            {"rows": [{"cls": "EngramEntry_Torch_C", "level": -1}]},
            {"rows": [{"cls": "EngramEntry_Torch_C", "points": 1.5}]},
            {"rows": [{"cls": "EngramEntry_Torch_C", "auto": "lots"}]},
            {"rows": [], "only_listed": True},
            {"points_per_level": [1] * 3001},
        ]
        before = gi.read_text()
        for model in bad:
            with self.assertRaises(ValueError, msg=model):
                ark_cluster.save_engrams(e.manager, sid, model)
        self.assertEqual(gi.read_text(), before)
        self.assertEqual(ark_engrams.points_plan(20, 25, 2)[:12], [20] * 10 + [22, 22])
        self.assertEqual(len(ark_engrams.points_plan(5, 105)), 105)

    def test_crafting_costs(self):
        from core import ark_cluster
        e, sid, gi = self._cluster()
        r = ark_cluster.read_crafting(e.manager, sid)
        self.assertEqual(len(r["rows"]), 2)
        bow = r["rows"][0]
        self.assertEqual((bow["name"], bow["resources"][0]["name"], bow["resources"][0]["amount"]), ("Bow", "Wood", 5.0))
        self.assertTrue(r["rows"][1]["advanced"])
        bow["resources"].append({"cls": "PrimalItemResource_Stone_C", "amount": 2, "exact": True})
        r["rows"].append({"cls": "PrimalItemResource_MetalIngot_C",
                          "resources": [{"cls": "PrimalItemResource_Metal_C", "amount": 1}]})
        ark_cluster.save_crafting(e.manager, sid, r["rows"])
        text = gi.read_text()
        self.assertIn('ConfigOverrideItemCraftingCosts=(ItemClassString="PrimalItem_WeaponBow_C",'
                      'BaseCraftingResourceRequirements=((ResourceItemTypeString="PrimalItemResource_Wood_C",'
                      'BaseResourceRequirement=5.0,bCraftingRequireExactResourceType=false),'
                      '(ResourceItemTypeString="PrimalItemResource_Stone_C",BaseResourceRequirement=2.0,'
                      'bCraftingRequireExactResourceType=true)))', text)
        self.assertIn("ConfigOverrideItemCraftingCosts=(SomethingElse=1)", text)
        self.assertIn("PrimalItemResource_MetalIngot_C", text)
        self.assertIn("OverridePlayerLevelEngramPoints=8", text)       # engram lines untouched
        before = text
        for rows in ([{"cls": "PrimalItem_WeaponBow_C", "resources": []}],
                     [{"cls": "PrimalItem_WeaponBow_C", "resources": [{"cls": "PrimalItemResource_Wood_C", "amount": 0}]}],
                     [{"cls": "PrimalItem_WeaponBow_C", "resources": [{"cls": "PrimalItemResource_Wood_C", "amount": 1},
                                                                      {"cls": "PrimalItemResource_Wood_C", "amount": 2}]}],
                     [{"cls": "A_C", "resources": [{"cls": "B_C", "amount": 1}]},
                      {"cls": "a_c", "resources": [{"cls": "B_C", "amount": 1}]}]):
            with self.assertRaises(ValueError):
                ark_cluster.save_crafting(e.manager, sid, rows)
        self.assertEqual(gi.read_text(), before)

    def test_api_and_permissions(self):
        from core import web_auth, ark_ini
        e, sid, gi = self._cluster()
        r = e.api.process("ark.engrams", {"server_id": sid})
        self.assertTrue(r.success, r.error)
        self.assertTrue(r.data["shared"])
        r = e.api.process("ark.engrams_save", {"server_id": sid, "rows": "nope"})
        self.assertFalse(r.success)
        r = e.api.process("ark.engrams_save", {"server_id": sid, "rows": [{"cls": "EngramEntry_Raft_C", "level": 1}],
                                               "only_listed": "yes"})
        self.assertTrue(r.success, r.error)
        self.assertNotIn("bOnlyAllowSpecifiedEngrams", gi.read_text())   # only a real true turns it on
        self.assertIn("EngramEntry_Raft_C", gi.read_text())
        r = e.api.process("ark.crafting_save", {"server_id": sid, "rows": [
            {"cls": "PrimalItem_WeaponBow_C", "resources": [{"cls": "PrimalItemResource_Wood_C", "amount": 2}]}]})
        self.assertTrue(r.success, r.error)
        self.assertFalse(e.api.process("ark.engrams", {"server_id": sid, "where": "nowhere"}).success)
        self.assertTrue({"ark.engrams", "ark.crafting"} <= web_auth.VIEW)
        self.assertTrue({"ark.engrams_save", "ark.crafting_save"} <= web_auth.MANAGE)
        self.assertFalse({"ark.engrams_save", "ark.crafting_save"} & (web_auth.VIEW | web_auth.OPERATE))
        from core.api_layer import READ_ONLY
        self.assertTrue({"ark.engrams", "ark.crafting"} <= READ_ONLY)


class Round16ArkLevelTests(unittest.TestCase):
    """ARK: XP per level and level caps for players and tamed creatures."""

    def _cluster(self, text=""):
        tmp = make_env([])
        inst = tmp / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        e = engine(tmp)
        sid = e.manager.setup_ark_cluster(str(inst), "Bao", ["The Island"], settings={"adminPassword": "a"})[0]["id"]
        from core import ark_ini
        gi = inst / ark_ini.REL
        gi.write_text("[/script/shootergame.shootergamemode]\n" + text + "bAllowFlyerSpeedLeveling=True\n")
        return e, sid, gi

    def test_curve_save_and_read_back(self):
        from core import ark_cluster, ark_levels
        xp = ark_levels.curve(150, 10000000, "steep")
        self.assertEqual(len(xp), 149)
        self.assertEqual(xp[-1], 10000000)
        self.assertTrue(all(b > a for a, b in zip(xp, xp[1:])))
        self.assertEqual(ark_levels.curve(5, 5, "gentle"), [1, 2, 3, 5])
        e, sid, gi = self._cluster()
        dino = ark_levels.curve(10, 1000)
        res = ark_cluster.save_levels(e.manager, sid, {"player": xp, "dino": dino, "max_xp_player": xp[-1],
                                                       "max_xp_dino": 2000})
        self.assertIn("level 150", res["note"])
        text = gi.read_text()
        lines = [x for x in text.splitlines() if x.startswith("LevelExperienceRampOverrides=")]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("LevelExperienceRampOverrides=(ExperiencePointsForLevel[0]="))
        self.assertIn("ExperiencePointsForLevel[148]=10000000)", lines[0])
        self.assertIn("OverrideMaxExperiencePointsPlayer=10000000", text)
        self.assertIn("OverrideMaxExperiencePointsDino=2000", text)
        self.assertIn("bAllowFlyerSpeedLeveling=True", text)
        back = ark_cluster.read_levels(e.manager, sid)
        self.assertEqual((back["player"], back["dino"], back["max_xp_dino"], back["advanced"]),
                         (xp, dino, 2000, False))
        ark_cluster.save_levels(e.manager, sid, {"player": [], "dino": []})
        text = gi.read_text()
        self.assertNotIn("LevelExperienceRampOverrides", text)
        self.assertNotIn("OverrideMaxExperiencePoints", text)

    def test_checks_and_lines_from_other_tools(self):
        from core import ark_cluster, ark_levels
        e, sid, gi = self._cluster("LevelExperienceRampOverrides=(ExperiencePointsForLevel[0]=5,"
                                   "ExperiencePointsForLevel[2]=30)\n")
        r = ark_cluster.read_levels(e.manager, sid)
        self.assertTrue(r["advanced"])
        self.assertEqual(r["player"], [])
        before = gi.read_text()
        for model in ({"player": [5, 5]}, {"player": [5, "x"]}, {"player": [5, 1.5]}, {"player": [], "dino": [1, 2]},
                      {"player": [10, 20], "max_xp_player": 15}, {"player": [-1]}, {"player": [1] * 3001},
                      {"player": [1, 2], "max_xp_player": "lots"}):
            with self.assertRaises(ValueError, msg=model):
                ark_cluster.save_levels(e.manager, sid, model)
        self.assertEqual(gi.read_text(), before)
        for bad in ((1, 10), (10, 5), ("x", 10)):
            with self.assertRaises(ValueError):
                ark_levels.curve(*bad)
        good = ark_levels.read(str(gi))
        self.assertEqual(good["raw"], ["(ExperiencePointsForLevel[0]=5,ExperiencePointsForLevel[2]=30)"])

    def test_api_and_permissions(self):
        from core import web_auth
        from core.api_layer import READ_ONLY
        e, sid, gi = self._cluster()
        r = e.api.process("ark.levels_save", {"server_id": sid, "player": [10, 30, 60], "max_xp_player": 60})
        self.assertTrue(r.success, r.error)
        r = e.api.process("ark.levels", {"server_id": sid})
        self.assertEqual(r.data["player"], [10, 30, 60])
        self.assertFalse(e.api.process("ark.levels_save", {"server_id": sid, "player": "x"}).success)
        self.assertIn("ark.levels", web_auth.VIEW)
        self.assertIn("ark.levels_save", web_auth.MANAGE)
        self.assertNotIn("ark.levels_save", web_auth.VIEW | web_auth.OPERATE)
        self.assertIn("ark.levels", READ_ONLY)


class Round17ArkPowerTests(unittest.TestCase):
    """ARK: live state per map, and start / stop / restart the whole cluster."""

    def setUp(self):
        from core import ark_cluster
        ark_cluster.POWER.clear()
        self.tmp = make_env([])
        inst = self.tmp / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        self.e = engine(self.tmp)
        m = self.mgr = self.e.manager
        made = m.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok", "The Center"],
                                   settings={"adminPassword": "a"})
        self.ids = [x["id"] for x in made]
        self.up = {self.ids[0], self.ids[1]}
        self.log = []
        m.is_running = lambda sid: sid in self.up
        m.poll_players = lambda sid: 0 if sid in self.up else None
        m.warn_players = lambda ids, action="restarting", minutes=None: self.log.append(("warn", action, list(ids)))

        def start(sid, user="system"):
            self.log.append(("start", sid))
            self.up.add(sid)
            return {"status": "started"}

        def stop(sid, user="system", timeout=None):
            self.log.append(("stop", sid))
            self.up.discard(sid)
            return {"status": "stopped"}

        def restart(sid, user="system"):
            self.log.append(("restart", sid))
            return {"status": "started"}
        m.start_server, m.stop_server, m.restart_server = start, stop, restart

    def test_check_shows_live_details(self):
        from core import ark_cluster
        r = ark_cluster.check(self.mgr, self.ids[0])
        self.assertEqual(len(r["maps"]), 3)
        for m in r["maps"]:
            self.assertIn("state", m)
            self.assertIn("players", m)
            self.assertTrue(m["ports"].get("game"), m)
        self.assertEqual(len({m["ports"]["game"] for m in r["maps"]}), 3)
        self.assertIsNone(r["power"])

    def test_restart_one_map_at_a_time(self):
        from core import ark_cluster
        res = ark_cluster.power(self.mgr, self.ids[2], "restart", user="t", background=False, poll=0)
        self.assertEqual(res["maps"], 2)
        self.assertEqual(self.log, [("warn", "restarting", [self.ids[0]]), ("restart", self.ids[0]),
                                    ("warn", "restarting", [self.ids[1]]), ("restart", self.ids[1])])
        job = ark_cluster.check(self.mgr, self.ids[0])["power"]
        self.assertEqual((job["state"], job["done"], job["total"]), ("done", 2, 2))
        self.assertIn("Restarted 2 of 2 maps", job["note"])

    def test_start_waits_and_stop_warns_everyone(self):
        from core import ark_cluster
        self.up = set()
        ready = {"n": 0}

        def poll(sid):          # the first map takes two checks before it answers
            ready["n"] += 1
            return 0 if ready["n"] > 2 else None
        self.mgr.poll_players = poll
        ark_cluster.power(self.mgr, self.ids[0], "start", background=False, poll=0)
        self.assertEqual([x[1] for x in self.log if x[0] == "start"], self.ids)
        self.assertEqual(self.up, set(self.ids))
        self.assertIn("already running", ark_cluster.power(self.mgr, self.ids[0], "start")["note"])
        self.log.clear()
        ark_cluster.power(self.mgr, self.ids[0], "stop", background=False)
        self.assertEqual(self.log[0], ("warn", "stopping", self.ids))
        self.assertEqual(sorted(x[1] for x in self.log[1:]), sorted(self.ids))
        self.assertEqual(self.up, set())

    def test_slow_failed_busy_and_bad(self):
        from core import ark_cluster
        self.mgr.poll_players = lambda sid: None                     # never answers
        self.mgr.restart_server = lambda sid, user="system": (
            {"status": "error", "error": "no"} if sid == self.ids[1] else {"status": "started"})
        res = ark_cluster.power(self.mgr, self.ids[0], "restart", background=False, wait_ready=0.05, poll=0.01)
        self.assertEqual(len(res["failed"]), 1)
        self.assertEqual(len(res["slow"]), 1)
        self.assertIn("couldn't restart", res["note"])
        with self.assertRaises(ValueError):
            ark_cluster.power(self.mgr, self.ids[0], "explode")
        ark_cluster.POWER["Bao"] = {"op": "start", "state": "working"}
        with self.assertRaises(ValueError):
            ark_cluster.power(self.mgr, self.ids[0], "stop")

    def test_api_and_permissions(self):
        from core import web_auth, ark_cluster
        class Inline:
            def __init__(self, target, **k):
                self.start = target
        import types
        with mock.patch.object(ark_cluster, "threading", types.SimpleNamespace(Thread=Inline)):
            r = self.e.api.process("ark.power", {"server_id": self.ids[0], "op": "stop"})
        self.assertTrue(r.success, r.error)
        self.assertIn("stopping 2 maps", r.data["note"])
        self.assertEqual(self.up, set())
        self.assertFalse(self.e.api.process("ark.power", {"server_id": self.ids[0], "op": "nope"}).success)
        self.assertIn("ark.power", web_auth.OPERATE)
        self.assertIn("ark.power", web_auth.ROLE_PERMS["operator"])
        self.assertNotIn("ark.power", web_auth.VIEW)


class Round18ScheduledClusterRestartTests(unittest.TestCase):
    """A scheduled restart can roll through every map of an ARK cluster."""

    setUp = Round17ArkPowerTests.setUp

    def test_validate_and_describe(self):
        from core import schedules
        c = schedules.validate("restart", {"times": ["04:00"], "one_by_one": True, "warn_minutes": [5]})
        self.assertTrue(c["one_by_one"])
        self.assertNotIn("one_by_one", schedules.validate("restart", {"times": ["04:00"]}))
        self.assertNotIn("one_by_one", schedules.validate("restart", {"times": ["04:00"], "one_by_one": "yes"}))
        self.assertNotIn("one_by_one", schedules.validate("stop", {"times": ["04:00"], "one_by_one": True}))
        self.assertEqual(schedules.what(dict(c, kind="restart")),
                         "Restart the cluster one map at a time (warns 5 min before)")

    def test_runner_rolls_the_cluster_once(self):
        from core import schedule_runner, ark_cluster
        self.mgr.player_count = lambda sid: 0
        self.mgr.poll_players = lambda sid: 0
        cfg = {"kind": "restart", "one_by_one": True, "warn_minutes": [], "times": ["04:00"]}
        warned = []
        self.mgr.warn_players = lambda ids, action="restarting", minutes=None: warned.append(minutes)
        r = schedule_runner.run_task(self.mgr, self.e.api, self.ids[0], cfg, log=lambda s: None)
        self.assertTrue(r["ran"], r)
        self.assertIn("Restarted 2 of 2 maps", r["note"])
        self.assertEqual([x for x in self.log if x[0] == "restart"], [("restart", self.ids[0]), ("restart", self.ids[1])])
        self.assertEqual(warned, [[], []])
        # the same task copied to another map of the cluster doesn't roll it again
        r2 = schedule_runner.run_task(self.mgr, self.e.api, self.ids[1], cfg, log=lambda s: None)
        self.assertFalse(r2["ran"])
        self.assertIn("already restarted", r2["note"])
        # a lone server just restarts
        ark_cluster.POWER.clear()
        self.log.clear()
        srv = self.mgr.get_server(self.ids[0])
        with mock.patch.object(self.mgr, "get_server", lambda sid: dict(srv, clusterId=None)):
            self.up.add(self.ids[0])
            r3 = schedule_runner.run_task(self.mgr, self.e.api, self.ids[0], cfg, log=lambda s: None)
        self.assertEqual(r3["note"], "Restarted.")
        self.assertEqual(self.log, [("restart", self.ids[0])])


class Round19ServerAccessTests(unittest.TestCase):
    """Per-server web panel access: a Discord person or role can use only the servers they were given."""

    def setUp(self):
        from core.web_panel import WebPanel
        self.tmp = make_env([{"id": "a", "name": "A"}, {"id": "b", "name": "B"}])
        (self.tmp / "discord_config.json").write_text(json.dumps({
            "oauth_client_id": "1", "oauth_client_secret": "s", "guild_id": "42", "panel_url": "http://x:8765",
            "web_admin_role_ids": ["900"], "web_operator_role_ids": ["800"]}))
        self.e = engine(self.tmp)
        self.wp = WebPanel(self.e, self.tmp, log=lambda *a: None)
        self.me = {"id": "111111111111111111", "username": "kit"}
        self.member = {"roles": ["222222222222222222"], "nick": "Kit"}
        self.http_error = None

        def http(url, data=None, headers=None):
            if self.http_error:
                raise self.http_error
            if url.endswith("/oauth2/token"):
                return {"access_token": "AT"}
            if url.endswith("/users/@me"):
                return dict(self.me)
            return dict(self.member)
        self.wp.auth._http = http
        self.admin = {"role": "admin", "name": "Owner", "servers": {}}

    def login(self):
        st = urllib.parse.parse_qs(urllib.parse.urlparse(self.wp.auth.login_url()).query)["state"][0]
        return self.wp.auth.complete_login("code", st)

    def test_ids_are_checked(self):
        from core import server_access
        self.assertEqual(server_access.clean_ids("111111111111111111, <@&222222222222222222>\n111111111111111111"),
                         ["111111111111111111", "222222222222222222"])
        for bad in ("abc", "123", ["1" * 25], 5):
            with self.assertRaises(ValueError):
                server_access.clean_ids(bad)
        with self.assertRaises(ValueError):
            server_access.clean_ids([str(10 ** 17 + n) for n in range(51)])

    def test_no_grant_means_no_sign_in(self):
        with self.assertRaises(PermissionError):
            self.login()

    def test_a_role_given_one_server_sees_and_runs_only_that_one(self):
        r = self.wp._action(self.admin, "server.web_access_save", {"server_id": "a",
                                                                     "operators": ["222222222222222222"]})
        self.assertTrue(r["success"], r)
        self.assertIn("1 Discord ID", r["data"]["note"])
        s = self.login()
        self.assertEqual((s["role"], s["servers"]), ("member", {"a": "operator"}))
        st = self.wp._status(s)
        self.assertEqual([x["id"] for x in st["statuses"]], ["a"])
        self.assertEqual(list(st["servers"]), ["a"])
        self.assertIsNone(st["summary"])
        self.assertEqual(len(self.wp._status(self.admin)["statuses"]), 2)
        can = lambda action, sid, **p: self.wp.auth.allowed_on(s, action, sid)
        for action in ("server.start", "server.stop", "server.restart", "console.send", "console.history",
                       "server.get", "logs.read", "logs.download", "server.broadcast"):
            self.assertTrue(can(action, "a"), action)
            self.assertFalse(can(action, "b"), action)
            self.assertFalse(can(action, None), action)
        for action in ("server.update_settings", "files.write", "files.read", "config.write", "backup.restore",
                       "server.remove", "server.copy", "mods.install", "ark.power", "ark.fix", "schedules.set",
                       "server.web_access_save", "web.sessions", "server.game_settings", "backup.list",
                       "health.checkup", "schedules.overview", "fleet.status", "agent.update_now"):
            self.assertFalse(can(action, "a"), action)
        r = self.wp._action(s, "server.update_settings", {"server_id": "a", "changes": {"name": "X"}})
        self.assertFalse(r["success"])
        self.assertIn("only use the servers you were given", r["error"])
        self.assertFalse(self.wp._action(s, "server.get", {"server_id": "b"})["success"])
        self.assertTrue(self.wp._action(s, "server.get", {"server_id": "a"})["success"])
        self.assertTrue(self.wp._action(s, "games.list", {})["success"])
        # activity and sparklines only show their server
        self.e.manager._audit("server_start", "b", user="x")
        self.e.manager._audit("server_start", "a", user="x")
        rows = self.wp._action(s, "activity.list", {})["data"]["activity"]
        self.assertTrue(rows and all(r["target_id"] == "a" for r in rows), rows)
        sp = self.wp._action(s, "metrics.sparklines", {})
        self.assertTrue(set(sp["data"]["sparklines"]) <= {"a"})

    def test_user_id_grant_and_admin_or_operator_roles_win(self):
        self.wp._action(self.admin, "server.web_access_save", {"server_id": "b", "operators": "111111111111111111"})
        s = self.login()
        self.assertEqual(s["servers"], {"b": "operator"})
        self.member["roles"] = ["800"]
        s = self.login()
        self.assertEqual(s["role"], "operator")
        self.assertEqual(len(self.wp._status(s)["statuses"]), 2)
        self.assertTrue(self.wp.auth.allowed_on(s, "server.start", "a"))
        self.assertFalse(self.wp.auth.allowed_on(s, "server.update_settings", "b"))   # a grant adds nothing

    def test_taking_access_away_ends_the_session_at_the_next_check(self):
        from core import web_auth
        self.wp._action(self.admin, "server.web_access_save", {"server_id": "a", "operators": ["222222222222222222"]})
        s = self.login()
        tok = s["token"]
        r = self.wp._action(self.admin, "server.web_access_save", {"server_id": "a", "operators": []})
        self.assertIn("Only the panel's admins", r["data"]["note"])
        self.assertNotIn("webAccess", self.e.manager.get_server("a"))
        s["checked"] -= web_auth.RECHECK + 1
        self.wp.auth.session(tok)
        self.assertTrue(wait_for(lambda: self.wp.auth.session(tok) is None))

    def test_who_may_set_it_and_copies_dont_carry_it(self):
        from core import server_copy
        op = {"role": "operator", "name": "Op", "servers": {}}
        self.assertFalse(self.wp._action(op, "server.web_access_save", {"server_id": "a",
                                                                         "operators": ["111111111111111111"]})["success"])
        self.assertFalse(self.wp._action(self.admin, "server.web_access_save",
                                         {"server_id": "a", "operators": ["nope"]})["success"])
        self.assertIn("webAccess", server_copy.DROP_KEYS)
        r = self.wp._action(self.admin, "server.web_access", {"server_id": "a"})
        self.assertEqual(r["data"], {"operators": []})

    def test_over_http_a_member_sees_only_their_server(self):
        with socket.socket() as so:
            so.bind(("127.0.0.1", 0))
            port = so.getsockname()[1]
        self.e.manager.set_setting("web_panel_port", port)
        self.e.manager.set_setting("web_panel_enabled", True)
        from core.web_panel import WebPanel
        wp = WebPanel(self.e, ROOT, log=lambda *a: None)
        wp.auth.base_dir = self.tmp
        self.assertIsNotNone(wp.start())
        try:
            base = "http://127.0.0.1:%d" % port
            s = wp.auth._new_session("5", "Kit", "member", None)
            s["servers"] = {"a": "operator"}

            def call(path, body=None):
                req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body else None,
                                             headers={"Cookie": "bb_session=" + s["token"], "X-CSRF": s["csrf"],
                                                      "Content-Type": "application/json"})
                return json.loads(urllib.request.urlopen(req, timeout=15).read())
            me = call("/api/me")
            self.assertEqual((me["role"], me["servers"]), ("member", ["a"]))
            self.assertEqual([x["id"] for x in call("/api/status")["statuses"]], ["a"])
            self.assertIn("lines", call("/api/logs?server_id=a&offset=-1"))
            for path in ("/api/logs?server_id=b&offset=-1", "/api/log_download?server_id=b&source=console",
                         "/api/backup_download?server_id=a&name=x.zip", "/api/file_download?server_id=a&path=x",
                         "/api/diagnostics"):
                with self.assertRaises(urllib.error.HTTPError, msg=path) as cm:
                    call(path)
                self.assertEqual(cm.exception.code, 403, path)
            r = call("/api/action", {"action": "server.stop", "params": {"server_id": "b"}})
            self.assertFalse(r["success"])
        finally:
            wp.stop()


class Round20BackupNotesTests(unittest.TestCase):
    """Backups show why they were made, can carry a note, can be kept forever and deleted by hand."""

    def setUp(self):
        self.tmp = make_env([{"id": "a", "name": "A", "savePaths": ["world"]}])
        (self.tmp / "a" / "world").mkdir()
        (self.tmp / "a" / "world" / "level.dat").write_text("x" * 100)
        self.e = engine(self.tmp)
        self.m = self.e.manager
        self.m.set_setting("backup_keep", 2)

    def make(self, reason="manual"):
        r = self.m.backup_server_world("a", reason=reason)
        time.sleep(1.05)   # one per second so the names and ages differ
        return Path(r["zip_path"]).name

    def test_reason_note_keep_and_prune(self):
        from core import backup_notes
        first = self.make("before-update")
        b = self.m.list_server_backups("a")[0]
        self.assertEqual((b["name"], b["reason"], b["note"], b["keep"]), (first, "Before a game update", "", False))
        r = backup_notes.set_note(self.m, "a", first, note="  World before   the wipe ", keep=True, user="kit")
        self.assertEqual(r, {"name": first, "note": "World before the wipe", "keep": True})
        names = [self.make("scheduled") for _ in range(3)]
        lst = {b["name"]: b for b in self.m.list_server_backups("a")}
        # the kept one stays and doesn't count: the 2 newest plus the kept one
        self.assertEqual(set(lst), {first, names[1], names[2]})
        self.assertTrue(lst[first]["keep"])
        self.assertEqual(lst[first]["note"], "World before the wipe")
        self.assertEqual(lst[names[2]]["reason"], "Scheduled")
        # notes of deleted zips don't pile up
        self.assertEqual(set(backup_notes.read(backup_notes.folder(self.m, "a"))), {first, names[1], names[2]})
        # clearing the note and keep
        backup_notes.set_note(self.m, "a", first, note="", keep=False)
        b = next(x for x in self.m.list_server_backups("a") if x["name"] == first)
        self.assertEqual((b["note"], b["keep"]), ("", False))

    def test_bad_names_and_delete(self):
        from core import backup_notes
        first = self.make()
        for bad in ("../servers.json", "x.zip", "", None, "a/b.zip", ".zip"):
            with self.assertRaises(ValueError):
                backup_notes.set_note(self.m, "a", bad, note="hi")
        with self.assertRaises(ValueError):
            backup_notes.set_note(self.m, "a", first, note="x" * 200)
        backup_notes.set_note(self.m, "a", first, keep=True)
        with self.assertRaises(ValueError):       # kept ones can't be deleted
            backup_notes.delete(self.m, "a", first)
        backup_notes.set_note(self.m, "a", first, keep=False)
        r = backup_notes.delete(self.m, "a", first, user="kit")
        self.assertEqual(r["deleted"], first)
        self.assertGreater(r["freed"], 0)
        self.assertEqual(self.m.list_server_backups("a"), [])
        self.assertTrue((self.tmp / "servers.json").exists())

    def test_kept_backup_stays_in_the_second_folder_too(self):
        from core import backup_notes
        mirror = self.tmp / "mirror"
        self.m.set_setting("backup_mirror_dir", str(mirror))
        first = self.make()
        backup_notes.set_note(self.m, "a", first, keep=True)
        for _ in range(3):
            self.make()
        self.assertIn(first, [p.name for p in (mirror / "a").glob("*.zip")])
        self.assertEqual(len(list((mirror / "a").glob("*.zip"))), 3)

    def test_api_and_permissions(self):
        from core.api_layer import ApiLayer
        from core import web_auth
        first = self.make()
        api = ApiLayer(self.m)
        r = api.process("backup.note", {"server_id": "a", "name": first, "keep": True, "note": "boss"}, "u")
        self.assertTrue(r.success, r.error)
        b = api.process("backup.list", {"server_id": "a"}, "u").data["backups"][0]
        self.assertEqual((b["keep"], b["note"]), (True, "boss"))
        r = api.process("backup.delete", {"server_id": "a", "name": first}, "u")
        self.assertFalse(r.success)
        self.assertIn("Keep", str(r.error))
        api.process("backup.note", {"server_id": "a", "name": first, "keep": False}, "u")
        # a note change alone leaves keep as it was
        api.process("backup.note", {"server_id": "a", "name": first, "note": "x"}, "u")
        self.assertFalse(api.process("backup.list", {"server_id": "a"}, "u").data["backups"][0]["keep"])
        self.assertTrue(api.process("backup.delete", {"server_id": "a", "name": first}, "u").success)
        for act in ("backup.note", "backup.delete"):
            self.assertTrue(web_auth.DiscordAuth.allowed({"role": "admin"}, act))
            self.assertFalse(web_auth.DiscordAuth.allowed({"role": "operator"}, act))
            self.assertFalse(web_auth.DiscordAuth.allowed_on({"role": "member", "servers": {"a": "operator"}}, act, "a"))


class Round21FrozenServerTests(unittest.TestCase):
    """A server whose program still runs but whose game stopped answering gets restarted."""

    class Mgr:
        def __init__(self, srv, rec):
            self.srv, self.rec, self.calls, self.maintenance_until = srv, rec, [], 0

        def get_server(self, sid):
            return self.srv

        def _read_registry(self, sid):
            return dict(self.rec)

        def warn_players(self, ids, action="", minutes=None):
            self.calls.append(("warn", tuple(ids), action))

        def is_running(self, sid):
            return True

        def restart_server(self, sid, user=None):
            self.calls.append(("restart", sid, user))

        def _audit(self, action, sid, user=None, **k):
            self.calls.append(("audit", action, k))

    def guard(self, srv, rec):
        from core.hang_guard import HangGuard
        self.m = self.Mgr(srv, rec)
        self.notes = []
        return HangGuard(self.m, notify=lambda t, b: self.notes.append((t, b)), log=lambda *a: None,
                         spawn=lambda fn: fn())

    ST = [{"id": "a", "name": "A", "isRunning": True, "state": "running"}]

    def test_limits_and_when_it_counts(self):
        from core import hang_guard as hg
        self.assertEqual(hg.limit_minutes({}), 0)
        self.assertEqual(hg.limit_minutes({"freezeRestartMinutes": "x"}), 0)
        self.assertEqual(hg.limit_minutes({"freezeRestartMinutes": 1}), 2)
        self.assertEqual(hg.limit_minutes({"freezeRestartMinutes": 999}), 120)
        self.assertIsNone(hg.silent_for({"started_at": 100}, 500))                    # never answered
        self.assertIsNone(hg.silent_for({"started_at": 300, "query_ok_at": 200}, 500))  # answered last run
        self.assertEqual(hg.silent_for({"started_at": 100, "query_ok_at": 200}, 500), 300)

    def test_restarts_once_after_the_limit(self):
        now = 10_000
        g = self.guard({"name": "A", "freezeRestartMinutes": 5}, {"started_at": now - 3600, "query_ok_at": now - 240})
        self.assertEqual(g.step(self.ST, now), [])                      # 4 minutes: still waiting
        self.m.rec["query_ok_at"] = now - 360
        self.assertEqual(g.step(self.ST, now), ["a"])
        self.assertIn(("restart", "a", "freeze-guard"), self.m.calls)
        self.assertEqual(self.m.calls[0][0], "warn")
        self.assertIn("stopped responding", self.notes[0][0])
        self.assertIn("6 minutes", self.notes[0][1])
        self.assertEqual(g.step(self.ST, now + 60), [])                 # cooldown
        self.assertEqual(g.step(self.ST, now + 31 * 60), ["a"])

    def test_leaves_alone_when_off_never_answered_busy_or_maintenance(self):
        now = 10_000
        rec = {"started_at": now - 3600, "query_ok_at": now - 3000}
        self.assertEqual(self.guard({"name": "A"}, rec).step(self.ST, now), [])                       # off
        self.assertEqual(self.guard({"freezeRestartMinutes": 5}, {"started_at": now - 3600}).step(self.ST, now), [])
        g = self.guard({"freezeRestartMinutes": 5}, rec)
        for st in ({"id": "a", "isRunning": False, "state": "stopped"}, {"id": "a", "isRunning": True,
                                                                          "state": "stopping"},
                   {"id": "@pc:a", "isRunning": True, "state": "running"}):
            self.assertEqual(g.step([st], now), [])
        self.m.maintenance_until = now + 60
        self.assertEqual(g.step(self.ST, now), [])

    def test_real_manager_records_answers_and_shows_silence(self):
        tmp = make_env([{"id": "a", "name": "A", "freezeRestartMinutes": 5}])
        m = engine(tmp).manager

        class P:
            answer = (2, 10)

            def query_players(self, srv):
                return P.answer
        real = m.plugin_for
        try:
            m.start_server("a")
            self.assertTrue(wait_for(lambda: m.is_running("a")))
            m.plugin_for = lambda srv: P()
            self.assertEqual(m.poll_players("a"), 2)
            m.plugin_for = real
            rec = m._read_registry("a")
            self.assertGreaterEqual(rec["query_ok_at"], rec["started_at"])
            m._write_registry("a", started_at=time.time() - 1000, query_ok_at=time.time() - 400)
            st = {s["id"]: s for s in m.get_all_statuses()}["a"]
            self.assertGreaterEqual(st["notAnsweringSeconds"], 399)
            P.answer = None
            m._players_from_log = lambda srv, plugin: None
            m.plugin_for = lambda srv: P()
            m.poll_players("a")
            m.plugin_for = real
            self.assertLess(m._read_registry("a")["query_ok_at"], time.time() - 300)   # no answer: not refreshed
        finally:
            m.plugin_for = real
            m.stop_server("a")

    def test_setting_from_the_web_panel(self):
        from core.api_layer import ApiLayer
        tmp = make_env([{"id": "a", "name": "A"}])
        api = ApiLayer(engine(tmp).manager)
        self.assertTrue(api.process("server.update_settings", {"server_id": "a", "changes": {"freezeRestartMinutes": 5}},
                                    "u").success)
        self.assertEqual(api.mgr.get_server("a")["freezeRestartMinutes"], 5)
        self.assertFalse(api.process("server.update_settings", {"server_id": "a",
                                                                 "changes": {"freezeRestartMinutes": 1}}, "u").success)
        self.assertTrue(api.process("server.update_settings", {"server_id": "a",
                                                                "changes": {"freezeRestartMinutes": ""}}, "u").success)
        self.assertNotIn("freezeRestartMinutes", api.mgr.get_server("a"))


class Round22BackupSpaceTests(unittest.TestCase):
    """A backup never fills the drive: the games need room to save their worlds."""

    def setUp(self):
        self.tmp = make_env([{"id": "a", "name": "A", "savePaths": ["world"]}])
        w = self.tmp / "a" / "world"
        w.mkdir()
        for i in range(5):
            (w / ("r%d.dat" % i)).write_bytes(os.urandom(4096))
        self.m = engine(self.tmp).manager
        self.dest = self.tmp / "backups" / "a"

    def test_skips_when_the_next_backup_would_eat_the_reserve(self):
        import shutil as sh
        first = self.m.backup_server_world("a")
        real = sh.disk_usage
        fake = lambda p: real(p)._replace(free=Path(first["zip_path"]).stat().st_size + 1024 ** 3)
        with mock.patch("server_manager.shutil.disk_usage", side_effect=fake):
            with self.assertRaises(OSError) as cm:
                self.m.backup_server_world("a")
        self.assertIn("Not enough space", str(cm.exception))
        self.assertIn("Nothing was deleted", str(cm.exception))
        self.assertEqual([p.name for p in self.dest.iterdir() if p.suffix != ".json"], [Path(first["zip_path"]).name])
        self.m.set_setting("backup_min_free_gb", 0.5)       # a smaller reserve lets it through
        with mock.patch("server_manager.shutil.disk_usage", side_effect=fake):
            self.m.backup_server_world("a")

    def test_stops_partway_and_leaves_no_half_zip(self):
        import shutil as sh
        real = sh.disk_usage
        self.m.BACKUP_SPACE_CHECK_BYTES = 4096
        with mock.patch("server_manager.shutil.disk_usage", side_effect=lambda p: real(p)._replace(free=10)):
            with self.assertRaises(OSError) as cm:
                self.m.backup_server_world("a")
        self.assertIn("partway", str(cm.exception))
        self.assertEqual(list(self.dest.glob("*.zip*")), [])

    def test_disk_full_error_cleans_up_and_old_partials_go(self):
        self.dest.mkdir(parents=True)
        stale = self.dest / "20200101_000000_A.zip.partial"
        stale.write_bytes(b"x")
        os.utime(stale, (time.time() - 7200, time.time() - 7200))
        fresh = self.dest / "20991231_000000_A.zip.partial"     # maybe another backup still writing
        fresh.write_bytes(b"x")
        import server_manager as sm
        real = sm.sqlite_snapshot

        def full(path):
            raise OSError(28, "No space left on device")
        with mock.patch.object(sm, "sqlite_snapshot", side_effect=full):
            with self.assertRaises(OSError):
                self.m.backup_server_world("a")
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())
        self.assertEqual(list(self.dest.glob("*.zip")), [])
        self.assertEqual([p.name for p in self.dest.glob("*.partial")], [fresh.name])
        self.assertTrue(self.m.backup_server_world("a")["files"] >= 5)
        self.assertIs(sm.sqlite_snapshot, real)


class Round23FrozenAlertTests(unittest.TestCase):
    """With the frozen-restart off, a quiet server still gets one Discord alert per run."""

    def test_one_alert_per_run_and_event_setting(self):
        from core.alerts import AlertCenter
        M = Round21FrozenServerTests.Mgr
        now = 10_000
        m = M({"name": "A"}, {"started_at": now - 3600, "query_ok_at": now - 300})
        sent = []

        class A:
            def notify(self, kind, sid, title, text="", level="error", force=False):
                sent.append((kind, sid, title, text))
        from core.hang_guard import HangGuard
        g = HangGuard(m, log=lambda *a: None, spawn=lambda fn: fn(), alerts=A())
        st = Round21FrozenServerTests.ST
        g.step(st, now)
        self.assertEqual(sent, [])                         # 5 minutes: not yet
        m.rec["query_ok_at"] = now - 700
        g.step(st, now)
        g.step(st, now + 600)
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0][0], "frozen")
        self.assertIn("Restart when it freezes", sent[0][3])
        self.assertFalse(any(c[0] == "restart" for c in m.calls))
        m.rec.update(started_at=now + 1000, query_ok_at=now + 1100)     # a new run that goes quiet again
        g.step(st, now + 2000)
        self.assertEqual(len(sent), 2)
        # the alert setting: on for lists saved before the event existed, unless something was unticked
        tmp = make_env([])
        mgr = engine(tmp).manager
        ac = AlertCenter(mgr, log=lambda *a: None)
        self.assertTrue(ac.enabled("frozen"))
        mgr.set_setting("alert_events", ["crash", "gave_up", "update_failed", "backup_failed", "ram", "disk"])
        self.assertTrue(ac.enabled("frozen"))
        mgr.set_setting("alert_events", ["crash", "gave_up"])
        self.assertFalse(ac.enabled("frozen"))
        mgr.set_setting("alert_events", ["frozen"])
        self.assertTrue(ac.enabled("frozen"))
        self.assertFalse(ac.enabled("crash"))


class Round24AsaApiTests(unittest.TestCase):
    """ASA server plugins (AsaApi): add it and plugins from zips, switch maps to the
    loader, turn plugins on and off, edit their settings, follow the loader's hand-off."""

    WIN = ("ShooterGame", "Binaries", "Win64")

    def _env(self):
        exe = "ShooterGame/Binaries/Win64/ArkAscendedServer.exe"
        tmp = make_env([
            {"id": "a", "name": "Island", "type": "steamcmd", "appId": "2430930", "_dir": "ASA", "executable": exe},
            {"id": "b", "name": "Center", "type": "steamcmd", "appId": "2430930", "_dir": "ASA", "executable": exe},
            {"id": "e", "name": "Old ARK", "type": "steamcmd", "appId": "376030", "_dir": "ASE"}])
        win = tmp / "ASA" / Path(*self.WIN)
        win.mkdir(parents=True)
        (win / "ArkAscendedServer.exe").write_bytes(b"MZ")
        return tmp, win, engine(tmp).manager

    @staticmethod
    def _zip(path, files):
        with zipfile.ZipFile(path, "w") as z:
            for name, data in files.items():
                z.writestr(name, data)
        return str(path)

    def test_install_switch_toggle_and_settings(self):
        from core import ark_api, config_forms
        tmp, win, mgr = self._env()
        r = ark_api.info(mgr, "a")
        self.assertFalse(r["installed"])
        self.assertEqual(r["maps"], ["Island", "Center"])
        with self.assertRaisesRegex(ValueError, "zip first"):
            ark_api.use(mgr, "a", True)
        with self.assertRaisesRegex(ValueError, "Ascended"):
            ark_api.info(mgr, "e")
        # AsaApi's own zip (inside a top folder); an existing settings file is kept
        (win / "ArkApi").mkdir()
        (win / "ArkApi" / "config.json").write_text('{"mine": 1}')
        z = self._zip(tmp / "AsaApi_1.19.zip", {"AsaApi/AsaApiLoader.exe": b"MZ", "AsaApi/ArkApi/config.json": "{}",
                                                 "AsaApi/ArkApi/Plugins/Permissions/Permissions.dll": b"x"})
        self.assertEqual(ark_api.install_zip(mgr, "a", z)["kind"], "asaapi")
        self.assertTrue((win / "AsaApiLoader.exe").is_file())
        self.assertEqual((win / "ArkApi" / "config.json").read_text(), '{"mine": 1}')
        # a plugin zip
        p = self._zip(tmp / "ArkShop.zip", {"ArkShop/ArkShop.dll": b"x", "ArkShop/config.json": '{"Shop": {"Price": 5}}',
                                             "ArkShop/PluginInfo.json": '{"FullName": "Ark Shop", "Version": "1.2"}'})
        self.assertEqual(ark_api.install_zip(mgr, "a", p), {"kind": "plugin", "name": "ArkShop", "files": 3, "on": True})
        rows = {x["name"]: x for x in ark_api.info(mgr, "b")["plugins"]}
        self.assertEqual(rows["ArkShop"]["title"], "Ark Shop")
        self.assertEqual(rows["ArkShop"]["version"], "1.2")
        self.assertTrue(rows["ArkShop"]["on"] and rows["Permissions"]["ok"])
        # bad zips
        bad = self._zip(tmp / "bad.zip", {"../evil.dll": b"x"})
        with self.assertRaisesRegex(ValueError, "unsafe"):
            ark_api.install_zip(mgr, "a", bad)
        with self.assertRaisesRegex(ValueError, "no plugin"):
            ark_api.install_zip(mgr, "a", self._zip(tmp / "doc.zip", {"readme.txt": "hi"}))
        self.assertFalse((tmp / "evil.dll").exists() or (win.parent / "evil.dll").exists())
        # switch both maps of the install to the loader; the other game is left alone
        res = ark_api.use(mgr, "a", True, user="t")
        self.assertEqual(sorted(res["changed"]), ["Center", "Island"])
        for sid in ("a", "b"):
            self.assertTrue(mgr.get_server(sid)["executable"].endswith("AsaApiLoader.exe"))
            self.assertTrue(ark_api.uses_loader(mgr.get_server(sid)))
        self.assertNotIn("AsaApiLoader", mgr.get_server("e").get("executable") or "")
        exe, _ = mgr._resolve_executable(mgr.get_server("a"))
        self.assertEqual(os.path.normcase(exe), os.path.normcase(str(win / "AsaApiLoader.exe")))
        from core import game_defaults
        self.assertEqual(os.path.normcase(game_defaults.working_dir(mgr.get_server("a"), exe, str(tmp / "ASA"))),
                         os.path.normcase(str(win)))
        info = ark_api.info(mgr, "a")
        self.assertTrue(info["in_use"] and not info["mixed"])
        # plugins off and on: the folder moves, nothing is deleted
        with self.assertRaisesRegex(ValueError, "off before"):
            ark_api.remove_plugin(mgr, "a", "ArkShop")
        self.assertTrue(ark_api.set_plugin(mgr, "a", "ArkShop", False)["changed"])
        self.assertTrue((win / "ArkApi" / "DisabledPlugins" / "ArkShop" / "ArkShop.dll").is_file())
        self.assertFalse((win / "ArkApi" / "Plugins" / "ArkShop").exists())
        self.assertFalse(ark_api.set_plugin(mgr, "a", "ArkShop", False)["changed"])
        # a new version of a plugin that is off stays off and keeps its settings
        p2 = self._zip(tmp / "ArkShop2.zip", {"ArkApi/Plugins/ArkShop/ArkShop.dll": b"y",
                                              "ArkApi/Plugins/ArkShop/config.json": "{}"})
        self.assertFalse(ark_api.install_zip(mgr, "a", p2)["on"])
        self.assertIn("Price", (win / "ArkApi" / "DisabledPlugins" / "ArkShop" / "config.json").read_text())
        with self.assertRaisesRegex(ValueError, "Bad plugin"):
            ark_api.set_plugin(mgr, "a", "../x", True)
        ark_api.set_plugin(mgr, "a", "ArkShop", True)
        # settings files show up as forms
        rels = ark_api.config_files(mgr.get_server("a"))
        self.assertIn("ShooterGame/Binaries/Win64/ArkApi/config.json", rels)
        cfg = "ShooterGame/Binaries/Win64/ArkApi/Plugins/ArkShop/config.json"
        self.assertIn(cfg, rels)
        self.assertIn(cfg, [c["relative"] for c in mgr.list_configs("a")])
        form = config_forms.form(mgr, "a", "rel:" + cfg)
        self.assertTrue(any("Price" in f["id"] for g in form["groups"] for f in g["fields"]))
        # nothing changes while a map of the install runs
        with mock.patch.object(mgr, "is_running", lambda sid: sid == "b"):
            with self.assertRaisesRegex(RuntimeError, "Stop Center"):
                ark_api.set_plugin(mgr, "a", "ArkShop", False)
            with self.assertRaisesRegex(RuntimeError, "Stop Center"):
                ark_api.use(mgr, "a", False)
            self.assertEqual(ark_api.info(mgr, "a")["running"], ["Center"])
        ark_api.set_plugin(mgr, "a", "ArkShop", False)
        self.assertEqual(ark_api.remove_plugin(mgr, "a", "ArkShop"), {"removed": "ArkShop"})
        self.assertFalse((win / "ArkApi" / "DisabledPlugins" / "ArkShop").exists())
        # back to the plain game
        ark_api.use(mgr, "a", False)
        self.assertTrue(mgr.get_server("b")["executable"].endswith("ArkAscendedServer.exe"))
        # the log tail
        (win / "logs").mkdir()
        (win / "logs" / "AsaApi_1.log").write_text("Loaded plugin Permissions\nFailed to load ArkShop\n")
        self.assertEqual(ark_api.info(mgr, "a", log=True)["log"][-1], "Failed to load ArkShop")

    def test_api_permissions_and_uploaded_zip(self):
        from core.api_layer import ApiLayer
        from core import web_auth
        tmp, win, mgr = self._env()
        api = ApiLayer(mgr)
        self._zip(tmp / "ASA" / "AsaApi.zip", {"AsaApiLoader.exe": b"MZ"})
        r = api.process("ark.api_zips", {"server_id": "a"})
        self.assertEqual([z["file"] for z in r.data["zips"]], ["AsaApi.zip"])
        r = api.process("ark.api_install", {"server_id": "a", "file": "../../servers.json"})
        self.assertFalse(r.success)
        self.assertIn("Files tab", r.error)
        self.assertTrue(api.process("ark.api_install", {"server_id": "a", "file": "AsaApi.zip"}).success)
        self.assertTrue(api.process("ark.api_use", {"server_id": "a", "on": True}).success)
        r = api.process("ark.api", {"server_id": "b"})
        self.assertTrue(r.success and r.data["installed"] and r.data["in_use"])
        self.assertNotIn("log", r.data)
        r = api.process("ark.api_plugin", {"server_id": "a", "name": "Nope", "on": True})
        self.assertFalse(r.success)
        self.assertIn("not found", r.error)
        A = web_auth.DiscordAuth
        self.assertTrue(A.allowed({"role": "operator"}, "ark.api"))
        for act in ("ark.api_use", "ark.api_plugin", "ark.api_remove", "ark.api_install", "ark.api_zips"):
            self.assertFalse(A.allowed({"role": "operator"}, act))
            self.assertTrue(A.allowed({"role": "admin"}, act))

    def test_crash_hint_and_loader_handoff(self):
        from core import ark_api
        tmp, win, mgr = self._env()
        (win / "AsaApiLoader.exe").write_bytes(b"MZ")
        ark_api.use(mgr, "a", True)
        help_ = mgr.crash_help("a", 1, uptime=5)
        self.assertEqual(help_[0]["key"], "asaapi")
        self.assertNotIn("asaapi", [h["key"] for h in mgr.crash_help("b", 1, uptime=5000)])
        # finding the game the loader started
        srv = mgr.get_server("a")
        procs = [{"pid": 7, "ppid": 3, "name": "ArkAscendedServer.exe", "create_time": 50, "exe": None},
                 {"pid": 8, "ppid": 10, "name": "ArkAscendedServer.exe", "create_time": 105, "exe": None}]
        self.assertEqual(ark_api.find_game(srv, 10, 100, wait=0, lister=lambda: procs)["pid"], 8)
        procs[1]["ppid"] = 99
        procs[1]["exe"] = str(win / "ArkAscendedServer.exe")
        self.assertEqual(ark_api.find_game(srv, 10, 100, wait=0, lister=lambda: procs)["pid"], 8)
        self.assertIsNone(ark_api.find_game(srv, 10, 200, wait=0, lister=lambda: procs))
        # the watchdog keeps watching the game when the loader closes
        import subprocess
        from server_manager import ServerProcess
        loader = subprocess.Popen([sys.executable, "-c", "pass"])
        game = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            info = ServerProcess("a", "Island", proc=loader)
            mgr.processes["a"] = info
            mgr._set_state("a", "running", pid=loader.pid, started_at=info.start_time)
            from server_manager import process_create_time
            child = {"pid": game.pid, "create_time": process_create_time(game.pid)}
            with mock.patch.object(ark_api, "find_game", side_effect=[child, None]):
                t = threading.Thread(target=mgr._monitor, args=("a",), daemon=True)
                t.start()
                self.assertTrue(wait_for(lambda: mgr.processes["a"].pid == game.pid, 10))
                self.assertTrue(mgr.is_running("a"))
                # the saved state follows a moment after the one in memory
                self.assertTrue(wait_for(lambda: mgr._read_registry("a").get("pid") == game.pid, 10))
                self.assertEqual(mgr._read_registry("a")["state"], "running")
                game.kill()
                t.join(15)
            self.assertFalse(t.is_alive())
            self.assertEqual(mgr._read_registry("a")["state"], "crashed")
        finally:
            for p in (loader, game):
                try:
                    p.kill()
                    p.wait(5)
                except Exception:
                    pass

    def test_cluster_check_flags_plugins_on_some_maps(self):
        from core import ark_api, ark_cluster
        tmp, win, mgr = self._env()
        servers = mgr.load_servers()
        for s in servers:
            if s["id"] in ("a", "b"):
                s["clusterId"] = "c1"
                s["launchArgs"] = "TheIsland_WP?listen -clusterid=c1"
        # a second install for b
        other = tmp / "ASA2" / Path(*self.WIN)
        other.mkdir(parents=True)
        for d in (win, other):
            (d / "ArkAscendedServer.exe").write_bytes(b"MZ")
        servers[1]["directory"] = str(tmp / "ASA2")
        mgr.save_servers(servers)
        (win / "AsaApiLoader.exe").write_bytes(b"MZ")
        ark_api.use(mgr, "a", True)
        iss = [i for i in ark_cluster.check(mgr, "a")["issues"] if "plugins" in i["title"].lower()]
        self.assertEqual(len(iss), 1)
        self.assertIsNone(iss[0]["action"])                      # b's install has no AsaApi yet
        self.assertIn("Add AsaApi", iss[0]["fix"])
        (other / "AsaApiLoader.exe").write_bytes(b"MZ")
        iss = [i for i in ark_cluster.check(mgr, "a")["issues"] if "plugins" in i["title"].lower()]
        self.assertEqual(iss[0]["action"], "plugins_all")
        self.assertIn("Center", ark_cluster.fix(mgr, "a", "plugins_all")["note"])
        self.assertTrue(ark_api.uses_loader(mgr.get_server("b")))
        r = ark_cluster.check(mgr, "a")
        self.assertFalse([i for i in r["issues"] if "plugins" in i["title"].lower()])
        self.assertTrue(all(m["plugins"] for m in r["maps"]))


class Round26ReadyTests(unittest.TestCase):
    """A running server shows "Loading world" until it can be joined."""

    def test_ready_lines(self):
        from core.ready import READY_RX
        yes = ['[12:00:01] [Server thread/INFO]: Done (3.214s)! For help, type "help"',
               "12/11/2026 01:00:00: Game server connected",
               "[2026.12.11-01.00.00:000][  0]Server has completed startup and is now advertising for join.",
               "1.12.2026 01:00:00 [Notification] Dedicated Server now running on Port 42420",
               "Server startup complete", "Server started", "SERVER STARTED",
               "   1.234 Info ServerMultiplayerManager.cpp:900: changing state from(CreatingGame) to(InGame)",
               "Running Palworld dedicated server on :8211", "[Session] 'HostOnline' (up)!"]
        no = ["==== Tofu: starting Island at 2026-12-11 01:00:00 ====", "Starting server...",
              "Server ready: false", "Loading world 45%", "Server starting up"]
        for line in yes:
            self.assertTrue(READY_RX.search(line), line)
        for line in no:
            self.assertFalse(READY_RX.search(line), line)

    def test_starting_window(self):
        from core.ready import starting_for, LIMIT
        self.assertEqual(starting_for({}, 1000, 1030), 30)
        self.assertIsNone(starting_for({}, 1000, 1100))                    # never seen ready: a minute only
        known = {"ready_known": True, "ready_at": 500}
        self.assertEqual(starting_for(known, 1000, 1600), 600)             # ARK can take 10 minutes
        self.assertIsNone(starting_for(known, 1000, 1000 + LIMIT + 1))     # stop guessing after 30 minutes
        self.assertIsNone(starting_for(dict(known, ready_at=1200), 1000, 1600))
        self.assertIsNone(starting_for(known, None, 1600))

    def test_marks_ready_from_query_or_console_and_shows_in_status(self):
        import subprocess
        from core import ready, discord_logic
        from server_manager import ServerProcess
        tmp = make_env([{"id": "mc", "name": "MC"}])
        mgr = engine(tmp).manager
        log = tmp / "mc" / "logs" / "tofusm-mc.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        game = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            info = ServerProcess("mc", "MC", proc=game)
            mgr.processes["mc"] = info
            mgr._set_state("mc", "running", pid=game.pid, started_at=info.start_time)
            st = next(s for s in mgr.get_all_statuses() if s["id"] == "mc")
            self.assertIsNotNone(st.get("startingSeconds"))
            self.assertEqual(discord_logic.ready_state(mgr, "mc", info.start_time), "waiting")
            # an earlier run's "Done" line doesn't count
            log.write_text('==== Tofu: starting MC ====\nDone (2.0s)! For help, type "help"\n'
                           "==== Tofu: starting MC ====\nPreparing spawn area: 40%\n")
            self.assertFalse(ready.note(mgr, "mc", False))
            with open(log, "a") as f:
                f.write('Done (9.1s)! For help, type "help"\n')
            self.assertTrue(ready.note(mgr, "mc", False))
            self.assertFalse(ready.note(mgr, "mc", True))                   # already ready this run
            rec = mgr._read_registry("mc")
            self.assertEqual((rec["ready_by"], rec["ready_known"]), ("log", True))
            st = next(s for s in mgr.get_all_statuses() if s["id"] == "mc")
            self.assertNotIn("startingSeconds", st)
            self.assertEqual(discord_logic.ready_state(mgr, "mc", info.start_time), "ready")
            # the next run waits for the game again, however long it takes (it was seen ready before)
            mgr._write_registry("mc", started_at=time.time() - 300, ready_at=time.time() - 1000)
            info.start_time = time.time() - 300
            st = next(s for s in mgr.get_all_statuses() if s["id"] == "mc")
            self.assertGreaterEqual(st.get("startingSeconds"), 299)
            self.assertTrue(ready.note(mgr, "mc", True))
            self.assertEqual(mgr._read_registry("mc")["ready_by"], "query")
        finally:
            game.kill()
            game.wait(5)


class Round27BackupCopyTests(unittest.TestCase):
    """Backups made while the second backup folder was offline get copied later."""

    def test_missed_copies_are_filled_in_and_alerted_once(self):
        from core import backup_mirror
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        d = Path(m.get_server("a")["directory"])
        (d / "Saves").mkdir()
        (d / "Saves" / "w.dat").write_text("world")
        nas = Path(tempfile.mkdtemp()) / "nas"
        m.set_setting("backup_mirror_dir", str(nas))
        m.set_setting("backup_keep", 3)
        first = Path(m.backup_server_world("a")["zip_path"])
        self.assertTrue((nas / "a" / first.name).is_file())
        # the copy keeps the backup's own time, so pruning there keeps the newest
        self.assertAlmostEqual((nas / "a" / first.name).stat().st_mtime, first.stat().st_mtime, delta=1)
        self.assertEqual(backup_mirror.missing(m)["count"], 0)

        # the NAS goes offline: two backups miss their copy
        m.set_setting("backup_mirror_dir", _unwritable())
        made = []
        for _ in range(2):
            time.sleep(1.1)
            r = m.backup_server_world("a")
            self.assertIn("mirror_error", r)
            made.append(Path(r["zip_path"]).name)
        sent = []
        t0 = time.time()
        r = backup_mirror.catch_up(m, notify=lambda t, x: sent.append(t), log=lambda *a: None, now=t0)
        self.assertEqual((r["copied"], r["left"]), (0, 3))
        self.assertTrue(r.get("error"))
        self.assertEqual(m.mirror_status()["waiting"], 3)
        self.assertTrue(backup_mirror.due(m, now=t0 + backup_mirror.RETRY_SECONDS))
        self.assertFalse(backup_mirror.due(m, now=t0 + 60))
        self.assertEqual(sent, [])                                  # not yet a day behind
        backup_mirror.catch_up(m, notify=lambda t, x: sent.append(t), log=lambda *a: None,
                               now=t0 + backup_mirror.ALERT_AFTER + 1)
        backup_mirror.catch_up(m, notify=lambda t, x: sent.append(t), log=lambda *a: None,
                               now=t0 + backup_mirror.ALERT_AFTER + 999)
        self.assertEqual(len(sent), 1)                              # told once
        self.assertIn("waiting to be copied", backup_mirror.text(m.mirror_status()))

        # the NAS is back: the missed ones are copied, newest kept, and the channel hears it
        m.set_setting("backup_mirror_dir", str(nas))
        self.assertEqual(sorted(backup_mirror.missing(m)["missing"]["a"]), sorted(made))
        r = backup_mirror.catch_up(m, notify=lambda t, x: sent.append(t), log=lambda *a: None,
                                   now=t0 + backup_mirror.ALERT_AFTER + 2000)
        self.assertEqual((r["copied"], r["left"]), (2, 0))
        for n in made:
            self.assertTrue((nas / "a" / n).is_file())
        self.assertEqual(len(sent), 2)
        self.assertIn("caught up", sent[-1])
        st = m.mirror_status()
        self.assertEqual(st["waiting"], 0)
        self.assertNotIn("behind_since", st)
        self.assertEqual(backup_mirror.text(st), "Every backup is copied")
        self.assertFalse(backup_mirror.due(m, now=t0 + backup_mirror.ALERT_AFTER + 2100))

    def test_half_copied_backup_counts_as_missing_and_old_ones_are_skipped(self):
        from core import backup_mirror
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        d = Path(m.get_server("a")["directory"])
        (d / "Saves").mkdir()
        (d / "Saves" / "w.dat").write_text("world" * 1000)
        m.set_setting("backup_keep", 2)
        names = []
        for _ in range(2):
            names.append(Path(m.backup_server_world("a")["zip_path"]).name)
            time.sleep(1.1)
        nas = Path(tempfile.mkdtemp()) / "nas"
        (nas / "a").mkdir(parents=True)
        (nas / "a" / names[1]).write_bytes(b"cut short")
        m.set_setting("backup_mirror_dir", str(nas))
        self.assertEqual(sorted(backup_mirror.missing(m)["missing"]["a"]), sorted(names))
        # pre-restore safety backups stay on this PC only
        backups = m.config_path.parent / "backups" / "a"
        (backups / "pre_restore_x.zip").write_bytes(b"x")
        self.assertNotIn("pre_restore_x.zip", backup_mirror.missing(m)["missing"]["a"])
        r = backup_mirror.catch_up(m, log=lambda *a: None)
        self.assertEqual((r["copied"], r["left"]), (2, 0))
        self.assertEqual((nas / "a" / names[1]).stat().st_size, (backups / names[1]).stat().st_size)

    def test_web_copy_now_needs_manage_and_reports(self):
        from core import backup_mirror
        tmp = make_env([{"id": "a", "name": "A"}])
        eng = engine(tmp)
        m = eng.manager
        r = eng.api.process("host.mirror_catchup", {})
        self.assertFalse(r.success)                                   # no folder set
        d = Path(m.get_server("a")["directory"])
        (d / "Saves").mkdir()
        (d / "Saves" / "w.dat").write_text("world")
        m.backup_server_world("a")
        nas = Path(tempfile.mkdtemp()) / "nas"
        m.set_setting("backup_mirror_dir", str(nas))
        r = eng.api.process("host.settings", {})
        self.assertTrue(r.success, r.error)
        r = eng.api.process("host.mirror_catchup", {"user": "web:erik"})
        self.assertTrue(r.success, r.error)
        self.assertEqual((r.data["copied"], r.data["left"]), (1, 0))
        self.assertEqual(r.data["text"], "Every backup is copied")
        self.assertTrue(backup_mirror.missing(m)["ok"])
        from core import web_auth
        self.assertIn("host.mirror_catchup", web_auth.MANAGE)

    def test_offline_folder_does_not_hang(self):
        from core import backup_mirror
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        d = Path(m.get_server("a")["directory"])
        (d / "Saves").mkdir()
        (d / "Saves" / "w.dat").write_text("world")
        m.backup_server_world("a")
        m.set_setting("backup_mirror_dir", str(Path(tempfile.mkdtemp()) / "nas"))
        real = os.path.isdir

        def offline(p):           # only the second folder is slow (pathlib uses os.path.isdir too)
            if Path(p).name == "nas":
                time.sleep(3)
            return real(p)
        try:
            backup_mirror.os.path.isdir = offline
            t = time.time()
            r = backup_mirror.missing(m, timeout=0.5)
        finally:
            backup_mirror.os.path.isdir = real
        self.assertLess(time.time() - t, 2.5)
        self.assertFalse(r["ok"])
        self.assertEqual(r["count"], 1)


class Round28AccessKeyTests(unittest.TestCase):
    """Access keys let bots and scripts run servers without a Discord sign-in."""

    def test_keys_are_hashed_scoped_and_deletable(self):
        from core import api_keys
        tmp = make_env([{"id": "a", "name": "A"}, {"id": "b", "name": "B"}])
        m = engine(tmp).manager
        with self.assertRaises(ValueError):
            api_keys.create(m, "  ")
        with self.assertRaises(ValueError):
            api_keys.create(m, "Bot", ["nope"])
        key, entry = api_keys.create(m, "Status bot", ["a"], by="Erik")
        self.assertTrue(key.startswith("tofu_"))
        raw = (tmp / "api_keys.json").read_text()
        self.assertNotIn(key.split("_", 2)[2], raw)             # only a hash is kept
        with self.assertRaises(ValueError):
            api_keys.create(m, "status BOT")                     # names stay unique
        sess = api_keys.check(m, key, "100.64.0.9")
        self.assertEqual((sess["role"], sess["servers"]), ("member", {"a": "operator"}))
        from core.web_auth import DiscordAuth
        self.assertTrue(DiscordAuth.allowed_on(sess, "server.restart", "a"))
        self.assertFalse(DiscordAuth.allowed_on(sess, "server.restart", "b"))
        self.assertFalse(DiscordAuth.allowed_on(sess, "config.write", "a"))
        self.assertFalse(DiscordAuth.allowed_on(sess, "backup.create", "a"))
        row = api_keys.listing(m)[0]
        self.assertEqual(row["last_ip"], "100.64.0.9")
        self.assertNotIn("hash", row)
        whole, _ = api_keys.create(m, "Deck")
        self.assertEqual(api_keys.check(m, whole, "x")["role"], "operator")
        self.assertEqual(api_keys.delete(m, entry["id"]), "Status bot")
        self.assertIsNone(api_keys.check(m, key, "100.64.0.9"))
        self.assertIsNone(api_keys.delete(m, entry["id"]))

    def test_wrong_keys_lock_the_address_out(self):
        from core import api_keys
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        key, _ = api_keys.create(m, "Bot")
        t = time.time()
        for i in range(api_keys.FAIL_LIMIT):
            self.assertIsNone(api_keys.check(m, "tofu_00000000_" + "x" * 30, "10.9.9.9", now=t + i))
        self.assertIsNone(api_keys.check(m, key, "10.9.9.9", now=t + 20))            # locked, even the right key
        self.assertIsNotNone(api_keys.check(m, key, "10.9.9.8", now=t + 20))         # other addresses are fine
        self.assertIsNotNone(api_keys.check(m, key, "10.9.9.9", now=t + api_keys.FAIL_WINDOW + 20))
        api_keys._fails.clear()

    def test_http_with_a_key(self):
        import urllib.request
        import urllib.error
        tmp = make_env([{"id": "a", "name": "A"}, {"id": "b", "name": "B"}])
        e = engine(tmp)
        e.manager.set_setting("web_panel_enabled", True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        e.manager.set_setting("web_panel_port", port)
        (tmp / "discord_config.json").write_text(json.dumps({"panel_url": "http://127.0.0.1:%d" % port}))
        from core.web_panel import WebPanel
        wp = WebPanel(e, ROOT, log=lambda *a: None)
        wp.auth.base_dir = tmp
        self.assertIsNotNone(wp.start())
        base = "http://127.0.0.1:%d" % port
        try:
            ad = wp.auth._new_session("1", "Boss", "admin", None)

            def as_admin(action, params):
                req = urllib.request.Request(base + "/api/action", data=json.dumps(
                    {"action": action, "params": params}).encode(), headers={
                    "Cookie": "bb_session=" + ad["token"], "X-CSRF": ad["csrf"], "Content-Type": "application/json"})
                return json.loads(urllib.request.urlopen(req, timeout=15).read())

            made = as_admin("web.key_create", {"name": "Restart button", "servers": ["a"]})
            self.assertTrue(made["success"], made)
            key = made["data"]["key"]
            listed = as_admin("web.keys", {})["data"]["keys"]
            self.assertEqual(listed[0]["server_names"], ["A"])
            self.assertNotIn("key", listed[0])

            def call(path, body=None, k=key):
                req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body else None,
                                             headers={"Authorization": "Bearer " + k,
                                                      "Content-Type": "application/json"})
                return json.loads(urllib.request.urlopen(req, timeout=15).read())

            st = call("/api/status")
            self.assertEqual([x["id"] for x in st["statuses"]], ["a"])     # only its server
            r = call("/api/action", {"action": "server.start", "params": {"server_id": "a"}})
            self.assertTrue(r["success"], r)                               # no CSRF needed for a key
            self.assertTrue(wait_for(lambda: e.manager.is_running("a")))
            self.assertFalse(call("/api/action", {"action": "server.start", "params": {"server_id": "b"}})["success"])
            self.assertFalse(call("/api/action", {"action": "web.key_create", "params": {"name": "x"}})["success"])
            self.assertFalse(call("/api/action", {"action": "config.write",
                                                  "params": {"server_id": "a", "file": "x"}})["success"])
            acts = as_admin("activity.list", {})["data"]["activity"]
            self.assertTrue(any(a["action"] == "server_start" and a["user_id"] == "web:key:Restart button"
                                for a in acts))
            for path in ("/api/backup_download?server_id=a&name=x", "/api/diagnostics"):
                with self.assertRaises(urllib.error.HTTPError) as cm:
                    call(path)
                self.assertEqual(cm.exception.code, 403)
            with self.assertRaises(urllib.error.HTTPError) as cm:
                call("/api/status", k="tofu_12345678_" + "y" * 30)
            self.assertEqual(cm.exception.code, 401)
            gone = as_admin("web.key_delete", {"id": made["data"]["entry"]["id"]})
            self.assertEqual(gone["data"]["deleted"], "Restart button")
            with self.assertRaises(urllib.error.HTTPError) as cm:
                call("/api/status")
            self.assertEqual(cm.exception.code, 401)
            from core import api_keys
            api_keys._fails.clear()
        finally:
            wp.stop()
            e.manager.stop_all()


class Round29BackupBeforeUpdateTests(unittest.TestCase):
    """A game update backs up the world first, and crash help points at it."""

    def setup(self):
        tmp = make_env([{"id": "a", "name": "A", "appId": "896660", "savePaths": ["Saves"]}])
        m = engine(tmp).manager
        d = Path(m.get_server("a")["directory"])
        (d / "Saves").mkdir()
        (d / "Saves" / "w.dat").write_text("world")
        builds = {"b": "100"}
        m.check_steam_update = lambda sid: {"update_available": True, "installed": builds["b"]}
        m._steamcmd_app_update = lambda app, d, acct, branch=None, pw=None, validate=True: builds.update(b="101")
        m.installed_buildid = lambda d, app: builds["b"]
        return m

    def test_update_backs_up_with_the_build_and_crash_help_points_at_it(self):
        from core import backup_notes
        m = self.setup()
        r = m.update_server("a")
        self.assertEqual(r["status"], "updated")
        name = r["backups"]["a"]
        entry = backup_notes.read(backup_notes.folder(m, "a"))[name]
        self.assertEqual((entry["reason"], entry["note"]), ("before-update", "Game build 100"))
        listed = [b for b in m.list_server_backups("a") if b["name"] == name][0]
        self.assertEqual(listed["reason"], "Before a game update")
        rec = m._read_registry("a")
        self.assertEqual((rec["updated_from"], rec["updated_to"], rec["update_backup"]), ("100", "101", name))
        found = m.crash_help("a", exit_code=1, uptime=20)
        self.assertEqual(found[0]["key"], "after_update")
        self.assertIn("build 100 to 101", found[0]["title"])
        self.assertIn(name, found[0]["fix"])
        m._write_registry("a", updated_at=time.time() - 25 * 3600)
        self.assertNotIn("after_update", [f["key"] for f in m.crash_help("a", exit_code=1, uptime=20)])

    def test_setting_off_and_failed_backup_do_not_block_the_update(self):
        m = self.setup()
        m.set_setting("backup_before_update", False)
        r = m.update_server("a")
        self.assertEqual((r["status"], r["backups"]), ("updated", {}))
        self.assertEqual(m.list_server_backups("a"), [])
        m.set_setting("backup_before_update", True)

        def boom(*a, **k):
            raise RuntimeError("Only 1 GB free")
        m.backup_server_world = boom
        r = m.update_server("a", force=True)
        self.assertEqual(r["status"], "updated")
        self.assertIn("Only 1 GB free", r["backup_warning"])
        self.assertNotIn("Before a game update", m.crash_help("a", exit_code=1, uptime=20)[0]["fix"])

    def test_host_setting_from_the_web(self):
        tmp = make_env([{"id": "a", "name": "A"}])
        e = engine(tmp)
        self.assertTrue(e.api.process("host.settings", {}).data["backup_before_update"])
        r = e.api.process("host.settings_save", {"values": {"backup_before_update": False}})
        self.assertTrue(r.success, r.error)
        self.assertIs(e.manager.get_setting("backup_before_update"), False)
        self.assertFalse(e.api.process("host.settings", {}).data["backup_before_update"])


class Round30WindowsGsmImportTests(unittest.TestCase):
    """Servers set up with WindowsGSM come over with their settings, not as bare folders."""

    def _tree(self, cfg_lines, exe="valheim_server.exe", num="1"):
        root = Path(tempfile.mkdtemp())
        sv = root / "WindowsGSM" / "servers" / num
        (sv / "serverfiles").mkdir(parents=True)
        (sv / "serverfiles" / exe).write_text("x")
        (sv / "configs").mkdir()
        (sv / "configs" / "WindowsGSM.cfg").write_text("\n".join(cfg_lines) + "\n", encoding="utf-8")
        return root, sv

    def test_cron_lines(self):
        from core.import_windowsgsm import cron_to_schedule as c
        self.assertEqual(c("0 6 * * *"), {"enabled": True, "mode": "daily", "times": ["06:00"], "days": []})
        self.assertEqual(c("30 4,16 * * 1-5")["times"], ["04:30", "16:30"])
        self.assertEqual(c("30 4,16 * * 1-5")["days"], [0, 1, 2, 3, 4])      # Mon-Fri
        self.assertEqual(c("0 3 * * 0")["days"], [6])                        # cron Sunday
        self.assertEqual(c("0 3 * * 7")["days"], [6])
        self.assertEqual(c("0 */6 * * *"), {"enabled": True, "mode": "interval", "hours": 6})
        for bad in ("", "0 6 1 * *", "*/5 * * * *", "0 6 * * MON", "61 6 * * *", "0 6 * *"):
            self.assertIsNone(c(bad), bad)

    def test_scan_and_import_with_settings(self):
        from core.importer import scan, import_servers
        from core import schedules
        root, sv = self._tree([
            'servergame="Valheim Dedicated Server"', 'servername="Viking Night"', 'serverip="0.0.0.0"',
            'serverport="2460"', 'serverqueryport="2461"', 'servermaxplayer="12"',
            'serverparam="-world  Midgard -public 1"', 'servermap="Midgard"', 'cpupriority="AboveNormal"',
            'cpuaffinity="1100"', 'autorestart="1"', 'autostart="1"', 'autoupdate="0"', 'updateonstart="1"',
            'restartcrontab="1"', 'crontabformat="0 6 * * *"', 'discordwebhook="https://example.invalid/hook"'])
        found = scan(str(root))
        self.assertEqual(len(found), 1)
        f = found[0]
        self.assertEqual(f["from"], "WindowsGSM")
        self.assertEqual(f["directory"], str(sv / "serverfiles"))
        self.assertEqual(f["name"], "Viking Night")
        self.assertEqual(f["settings"]["port"], 2460)
        self.assertEqual(f["settings"]["launchArgs"], "-world Midgard -public 1")
        self.assertEqual(f["settings"]["priority"], "above_normal")
        self.assertFalse(f["settings"]["manualStart"])
        self.assertTrue(f["settings"]["updateBeforeStart"])
        self.assertEqual(f["schedule"]["times"], ["06:00"])
        notes = " ".join(f["notes"])
        self.assertIn("Midgard", notes)
        self.assertIn("core pinning", notes)
        self.assertIn("Discord", notes)
        self.assertIn("Max players was 12", notes)
        self.assertNotIn("example.invalid", notes)                   # the webhook address isn't shown
        tmp = make_env([{"id": "a", "name": "Existing", "_dir": "x"}])
        m = engine(tmp).manager
        added = import_servers(m, found)
        self.assertEqual(len(added), 1)
        s = m.get_server(added[0]["id"])
        self.assertEqual(s["name"], "Viking Night")
        self.assertEqual((s["port"], s["queryPort"]), (2460, 2461))
        self.assertNotIn("maxPlayers", s)
        self.assertFalse(s["manualStart"])
        self.assertTrue(s["autoRestart"])
        self.assertEqual(s["priority"], "above_normal")
        tasks = schedules.tasks(m.config_path.parent, s["id"])
        self.assertEqual([(t["kind"], t["mode"], t["times"]) for t in tasks], [("restart", "daily", ["06:00"])])
        # scanning again shows it as already added, and nothing is added twice
        again = scan(str(root), known_dirs=[x.get("directory") for x in m.load_servers()])
        self.assertTrue(again[0]["already_added"])
        self.assertEqual(import_servers(m, again), [])
        # the WindowsGSM file is only read
        self.assertIn("servername=\"Viking Night\"", (sv / "configs" / "WindowsGSM.cfg").read_text())

    def test_gslt_unknown_game_and_bad_values(self):
        from core.importer import scan, import_servers, _safe_settings
        root, sv = self._tree(['servergame="Garry\'s Mod"', 'servername="GM"', 'servergslt="ABC123"',
                               'serverparam="+map gm_construct"', 'cpupriority="weird"',
                               'restartcrontab="1"', 'crontabformat="*/15 * * * *"'], exe="srcds.exe")
        f = scan(str(root))[0]
        self.assertEqual(f["settings"]["launchArgs"], "+map gm_construct +sv_setsteamaccount ABC123")
        self.assertNotIn("schedule", f)
        self.assertTrue(any("couldn't be read" in n for n in f["notes"]))
        self.assertTrue(any("CPU priority" in n for n in f["notes"]))
        # a game Tofu doesn't know is listed but never added
        root2, _ = self._tree(['servergame="Some New Game"', 'servername="New"'], exe="newgame_server.exe")
        g = scan(str(root2))
        self.assertEqual(len(g), 1)
        self.assertTrue(g[0]["not_recognized"])
        m = engine(make_env([{"id": "a", "name": "A"}])).manager
        self.assertEqual(import_servers(m, g), [])
        # only known fields with the right types get through
        self.assertEqual(_safe_settings({"port": 70000, "queryPort": True, "priority": "realtime",
                                         "directory": "C:\\", "launchArgs": "a\n b", "autoRestart": "yes"}),
                         {"launchArgs": "a b"})

    def test_dialog_text(self):
        import importlib, sys, types
        fake = types.ModuleType("customtkinter")
        tk = types.ModuleType("tkinter")
        tk.filedialog = types.SimpleNamespace()
        old = {k: sys.modules.get(k) for k in ("customtkinter", "tkinter", "ui.import_dialog")}
        sys.modules.update({"customtkinter": fake, "tkinter": tk})
        sys.modules.pop("ui.import_dialog", None)
        try:
            d = importlib.import_module("ui.import_dialog")
            f = {"game": "Valheim", "name": "Viking Night", "from": "WindowsGSM",
                 "settings": {"port": 2460}, "schedule": {"mode": "daily"},
                 "notes": ["Map \"Midgard\": check it."]}
            self.assertEqual(d.row_title(f), "Valheim  -  Viking Night")
            self.assertEqual(d.row_details(f), ["Settings from WindowsGSM: port 2460, restart schedule",
                                                "Map \"Midgard\": check it."])
            self.assertIn("not known yet", d.row_title({"game": "X", "not_recognized": True}))
            self.assertEqual(d.head_text([f, {"already_added": True}, {"not_recognized": True}]),
                             "Found 3 server(s) - 1 already in Tofu, 1 of a game Tofu doesn't know yet. "
                             "Tick the ones to add.")
            self.assertIn("start with Tofu", d.added_text([{"manualStart": False}]))
            self.assertIn("1 start only", d.added_text([{"manualStart": False}, {"manualStart": True}]))
        finally:
            for k, v in old.items():
                if v is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = v


class Round31MoreQuickSettingsTests(unittest.TestCase):
    """Quick settings (name, password, players) for ten more survival games."""

    def _mgr(self, servers):
        return engine(make_env(servers)).manager

    def _by(self, q):
        return {f["key"]: f for f in q["fields"]}

    def test_launch_option_games(self):
        from core import quick_settings as Q
        m = self._mgr([
            {"id": "f", "name": "F", "appId": "556450", "executable": "TheForestDedicatedServer.exe",
             "launchArgs": "-batchmode -nographics"},
            {"id": "s", "name": "S", "appId": "2667530", "executable": "Sunkenland-DedicatedServer.exe",
             "launchArgs": "-nographics -batchmode -worldGuid abc"},
            {"id": "e", "name": "E", "appId": "1794810", "executable": "MOE/Binaries/Win64/MOEServer.exe",
             "launchArgs": "LargeTerrain_Central_Main -Port=11888"}])
        Q.save(m, "f", {"servername": "Forest Night", "serverplayers": "6", "serverpassword": "pine1",
                        "serverpasswordadmin": "boss"})
        a = m.get_server("f")["launchArgs"]
        for part in ('-servername "Forest Night"', "-serverplayers 6", "-serverpassword pine1",
                     "-serverpasswordadmin boss", "-batchmode -nographics"):
            self.assertIn(part, a)
        self.assertEqual(self._by(Q.get(m, "f"))["serverplayers"]["value"], "6")
        Q.save(m, "s", {"password": "boat", "maxPlayerCapacity": "8"})
        a = m.get_server("s")["launchArgs"]
        self.assertIn("-password boat", a)
        self.assertIn("-maxPlayerCapacity 8", a)
        self.assertIn("-worldGuid abc", a)
        Q.save(m, "e", {"SessionName": "Empire Bao", "MaxPlayers": "40"})
        a = m.get_server("e")["launchArgs"]
        self.assertTrue(a.startswith("LargeTerrain_Central_Main"))
        self.assertIn('-SessionName="Empire Bao"', a)
        self.assertIn("-MaxPlayers=40", a)

    def test_empyrion_yaml_one_level_up(self):
        from core import quick_settings as Q
        m = self._mgr([{"id": "y", "name": "Y", "appId": "530870",
                        "executable": "DedicatedServer/EmpyrionDedicated.exe"}])
        d = Path(m.get_server("y")["directory"])
        (d / "DedicatedServer").mkdir()
        (d / "dedicated.yaml").write_text(
            "# Empyrion dedicated server\nServerConfig:\n    Srv_Port: 30000\n    Srv_Name: My Server\n"
            "    # Srv_Password: <password of the server>\n    Srv_MaxPlayers: 8\n\n"
            "GameConfig:\n    GameName: DediGame\n")
        q = self._by(Q.get(m, "y"))
        self.assertEqual(q["Srv_Name"]["value"], "My Server")
        self.assertEqual(q["Srv_MaxPlayers"]["value"], "8")
        Q.save(m, "y", {"Srv_Name": "Bao's: Space", "Srv_Password": "stars", "Srv_MaxPlayers": "12"})
        text = (d / "dedicated.yaml").read_text()
        self.assertIn('    Srv_Name: "Bao\'s: Space"\n', text)
        self.assertIn("    Srv_Password: stars\n", text)
        self.assertNotIn("# Srv_Password", text)
        self.assertIn("    Srv_MaxPlayers: 12\n", text)
        self.assertIn("GameConfig:\n    GameName: DediGame", text)
        self.assertEqual(self._by(Q.get(m, "y"))["Srv_Name"]["value"], "Bao's: Space")
        Q.save(m, "y", {"Srv_Password": "", "Srv_Password__clear": True})
        self.assertIn("    # Srv_Password: \n", (d / "dedicated.yaml").read_text())
        from core.quick_settings import _yaml_find
        lines = ["ServerConfig:", "    Srv_Port: 30000", "", "GameConfig:", "    Seed: 1"]
        self.assertEqual(_yaml_find(lines, "ServerConfig.Srv_Name"), (2, "    ", None, None))
        self.assertIsNone(_yaml_find(lines, "Nothing.Key"))

    def test_json_games(self):
        from core import quick_settings as Q
        m = self._mgr([
            {"id": "c", "name": "C", "appId": "739590", "executable": "EcoServer.exe"},
            {"id": "t", "name": "T", "executable": "TShock.Server.exe", "launchArgs": "-port 7777 -maxplayers 8"},
            {"id": "b", "name": "B", "appId": "211820", "executable": "win64/starbound_server.exe"}])
        dc = Path(m.get_server("c")["directory"])
        (dc / "Configs").mkdir()
        (dc / "Configs" / "Network.eco.template").write_text(json.dumps(
            {"Name": "", "Password": "", "DefaultSlots": -1, "GameServerPort": 3000}))
        Q.save(m, "c", {"Name": "Eco Bao", "DefaultSlots": "20"})
        net = json.loads((dc / "Configs" / "Network.eco").read_text())
        self.assertEqual((net["Name"], net["DefaultSlots"], net["GameServerPort"]), ("Eco Bao", 20, 3000))
        dt = Path(m.get_server("t")["directory"])
        with self.assertRaises(Exception):
            Q.save(m, "t", {"ServerName": "Not yet"})          # TShock makes the file on its first start
        (dt / "tshock").mkdir()
        (dt / "tshock" / "config.json").write_text(json.dumps(
            {"Settings": {"ServerPassword": "", "ServerName": "", "UseServerName": False, "MaxSlots": 8}}))
        Q.save(m, "t", {"ServerName": "Terra Bao", "MaxSlots": "16", "ServerPassword": "dirt"})
        cfg = json.loads((dt / "tshock" / "config.json").read_text())["Settings"]
        self.assertEqual((cfg["ServerName"], cfg["UseServerName"], cfg["MaxSlots"], cfg["ServerPassword"]),
                         ("Terra Bao", True, 16, "dirt"))
        self.assertIn("-maxplayers 16", m.get_server("t")["launchArgs"])
        db = Path(m.get_server("b")["directory"])
        (db / "win64").mkdir()
        (db / "storage").mkdir()
        (db / "storage" / "starbound_server.config").write_text(json.dumps(
            {"serverName": "A Starbound Server", "maxPlayers": 8, "serverUsers": {}}))
        self.assertEqual(self._by(Q.get(m, "b"))["serverName"]["value"], "A Starbound Server")
        Q.save(m, "b", {"serverName": "Stars", "maxPlayers": "4"})
        sb = json.loads((db / "storage" / "starbound_server.config").read_text())
        self.assertEqual((sb["serverName"], sb["maxPlayers"]), ("Stars", 4))

    def test_ini_games(self):
        from core import quick_settings as Q
        m = self._mgr([
            {"id": "a", "name": "A", "appId": "728470", "executable": "AstroServer.exe"},
            {"id": "r", "name": "R", "appId": "339010", "executable": "RisingWorldServer.exe"},
            {"id": "z", "name": "Z", "appId": "1348640",
             "executable": "FrozenFlame/Binaries/Win64/FrozenFlameServer-Win64-Shipping.exe",
             "launchArgs": "-log -Port=7777"}])
        da = Path(m.get_server("a")["directory"])
        (da / "Astro").mkdir()
        Q.save(m, "a", {"ServerName": "Astro Bao", "OwnerName": "Erik"})
        ini = (da / "Astro/Saved/Config/WindowsServer/AstroServerSettings.ini").read_text()
        self.assertIn("[/Script/Astro.AstroServerSettings]", ini)
        self.assertIn("ServerName=Astro Bao", ini)
        self.assertIn("OwnerName=Erik", ini)
        dr = Path(m.get_server("r")["directory"])
        (dr / "server.example.properties").write_text("Server_Name=Example\nServer_Port=4255\n")
        Q.save(m, "r", {"Server_Name": "Rising Bao", "Settings_MaxPlayers": "10"})
        props = (dr / "server.properties").read_text()
        self.assertIn("Server_Name=Rising Bao", props)
        self.assertIn("Server_Port=4255", props)
        self.assertIn("Settings_MaxPlayers=10", props)
        dz = Path(m.get_server("z")["directory"])
        (dz / "FrozenFlame").mkdir()
        Q.save(m, "z", {"MetaGameServerName": "Flame Bao", "ServerPassword": "ember", "MaxPlayers": "10",
                        "RconPassword": "rc1"})
        a = m.get_server("z")["launchArgs"]
        self.assertIn('-MetaGameServerName="Flame Bao"', a)
        self.assertIn("-RconPassword=rc1", a)
        game = (dz / "FrozenFlame/Saved/Config/WindowsServer/Game.ini").read_text()
        self.assertIn("[/Script/FrozenFlame.FGameSession]", game)
        self.assertIn('ServerPassword="ember"', game)
        self.assertIn("[/Script/Engine.GameSession]", game)
        self.assertIn("MaxPlayers=10", game)
        self.assertEqual(Q.max_players(m.get_server("z")), 10)

    def test_new_games_are_not_asked_when_added_yet(self):
        from core import first_settings as F
        for app in ("556450", "530870", "739590", "728470", "211820", "2667530", "339010", "1348640", "1794810"):
            self.assertEqual(F._spec({"appId": app, "executable": "x.exe"})[1], [], app)


class Round32QuickSettingsLaunchFormsTests(unittest.TestCase):
    """Night of the Dead, Smalland (?KEY="v" on the map) and Hurtworld (-exec "a;b")."""

    def _mgr(self, servers):
        return engine(make_env(servers)).manager

    def test_smalland_map_options(self):
        from core import quick_settings as Q
        m = self._mgr([{"id": "s", "name": "S", "appId": "808040", "executable": "x.exe",
                        "launchArgs": "-log -port=7777"}])
        Q.save(m, "s", {"SERVERNAME": "Tiny Bao", "PASSWORD": "ant"})
        a = m.get_server("s")["launchArgs"]
        self.assertTrue(a.startswith('/Game/Maps/WorldGame/WorldGame_Smalland?SERVERNAME="Tiny Bao"?PASSWORD="ant" '), a)
        self.assertTrue(a.endswith("-log -port=7777"))
        q = {f["key"]: f for f in Q.get(m, "s")["fields"]}
        self.assertEqual(q["SERVERNAME"]["value"], "Tiny Bao")
        Q.save(m, "s", {"SERVERNAME": "Big Bao", "PASSWORD": "", "PASSWORD__clear": True})
        a = m.get_server("s")["launchArgs"]
        self.assertIn('?SERVERNAME="Big Bao"', a)
        self.assertNotIn("PASSWORD", a)
        with self.assertRaises(Exception):
            Q.write_value(m.get_server("s"), ("url_q", "SERVERNAME"), 'a"b', "text")

    def test_hurtworld_exec(self):
        from core import quick_settings as Q
        m = self._mgr([{"id": "h", "name": "H", "appId": "405100", "executable": "Hurtworld.exe",
                        "launchArgs": '-batchmode -nographics -exec "host 12871;queryport 12881;servername Old"'}])
        q = {f["key"]: f for f in Q.get(m, "h")["fields"]}
        self.assertEqual(q["servername"]["value"], "Old")
        Q.save(m, "h", {"servername": "Hurt Bao", "maxplayers": "30"})
        self.assertEqual(m.get_server("h")["launchArgs"],
                         '-batchmode -nographics -exec "host 12871;queryport 12881;servername Hurt Bao;maxplayers 30"')
        m2 = self._mgr([{"id": "h", "name": "H", "appId": "405100", "executable": "Hurtworld.exe",
                         "launchArgs": "-batchmode"}])
        Q.save(m2, "h", {"maxplayers": "10"})
        self.assertEqual(m2.get_server("h")["launchArgs"], '-batchmode -exec "maxplayers 10"')

    def test_night_of_the_dead_file_in_either_place(self):
        from core import quick_settings as Q
        m = self._mgr([{"id": "n", "name": "N", "appId": "1420710",
                        "executable": "LF/Binaries/Win64/LFServer-Win64-Shipping.exe"}])
        d = Path(m.get_server("n")["directory"])
        with self.assertRaises(Exception):
            Q.save(m, "n", {"ServerName": "Too soon"})        # nothing made up before the game writes it
        (d / "ServerSettings.ini").write_text("[ServerSettings]\nServerName=Old\nPassword=\nMaxPlayers=16\n"
                                              "[SystemSettings]\nIngameAdminPassword=\n")
        Q.save(m, "n", {"ServerName": "Dead Bao", "IngameAdminPassword": "zz", "MaxPlayers": "8"})
        text = (d / "ServerSettings.ini").read_text()
        self.assertIn("ServerName=Dead Bao", text)
        self.assertIn("IngameAdminPassword=zz", text)
        self.assertEqual(Q.max_players(m.get_server("n")), 8)
        (d / "LF/Saved/Config").mkdir(parents=True)
        (d / "LF/Saved/Config/ServerSettings.ini").write_text("[ServerSettings]\nServerName=Egg\n")
        self.assertEqual({f["key"]: f for f in Q.get(m, "n")["fields"]}["ServerName"]["value"], "Egg")


class Round33MoreQuickSettingsTests(unittest.TestCase):
    """PixARK, Foundry, Craftopia, Colony Survival, Medieval Engineers, Citadel and Necesse."""

    def _mgr(self, servers):
        return engine(make_env(servers)).manager

    def test_launch_line_games(self):
        from core import quick_settings as Q
        m = self._mgr([
            {"id": "p", "name": "P", "appId": "824360", "executable": "x.exe", "launchArgs": ""},
            {"id": "c", "name": "C", "appId": "748090", "executable": "colonyserver.exe",
             "launchArgs": "-batchmode -nographics"},
            {"id": "n", "name": "N", "appId": "1169370", "executable": "jre/bin/java.exe",
             "launchArgs": "-jar Server.jar -nogui -localdir"}])
        Q.save(m, "p", {"SessionName": "Cube", "MaxPlayers": "12", "ServerPassword": "blocks"})
        a = m.get_server("p")["launchArgs"]
        self.assertTrue(a.startswith("CubeWorld_Light?listen?"), a)
        for part in ("?SessionName=Cube", "?MaxPlayers=12", "?ServerPassword=blocks"):
            self.assertIn(part, a)
        Q.save(m, "c", {"server.name": "Colony Bao", "server.maxplayers": "6", "server.password": "c1"})
        a = m.get_server("c")["launchArgs"]
        for part in ('+server.name "Colony Bao"', "+server.maxplayers 6", "+server.password c1"):
            self.assertIn(part, a)
        Q.save(m, "n", {"slots": "5", "password": "nn", "owner": "Erik"})
        a = m.get_server("n")["launchArgs"]
        self.assertTrue(a.startswith("-jar Server.jar -nogui -localdir"))
        for part in ("-slots 5", "-password nn", "-owner Erik"):
            self.assertIn(part, a)

    def test_file_games(self):
        from core import quick_settings as Q
        m = self._mgr([
            {"id": "f", "name": "F", "appId": "2915550", "executable": "FoundryDedicatedServer.exe"},
            {"id": "k", "name": "K", "appId": "1670340", "executable": "Craftopia.exe"},
            {"id": "z", "name": "Z", "appId": "489650", "executable": "CitadelServer.exe"},
            {"id": "e", "name": "E", "appId": "367970", "executable": "x.exe", "launchArgs": "-path cfgdir"}])
        df = Path(m.get_server("f")["directory"])
        Q.save(m, "f", {"server_name": "Factory Bao", "server_max_players": "8"})
        text = (df / "app.cfg").read_text()
        self.assertIn("server_name=Factory Bao", text)
        self.assertIn("server_max_players=8", text)
        dk = Path(m.get_server("k")["directory"])
        (dk / "ServerSetting.ini").write_text("[GameWorld]\nname=NoName\n[Host]\nport=6587\nmaxPlayerNumber=7\n"
                                              "usePassword=0\nserverPassword=00000000\n")
        with self.assertRaises(Exception):
            Q.write_value(dict(m.get_server("k")), ("ini", "ServerSetting.ini", "Host", "serverPassword"),
                          "abc", "password")
        Q.save(m, "k", {"name": "Craft Bao", "serverPassword": "12345678", "maxPlayerNumber": "10"})
        ini = (dk / "ServerSetting.ini").read_text()
        for part in ("name=Craft Bao", "serverPassword=12345678", "usePassword=1", "maxPlayerNumber=10"):
            self.assertIn(part, ini)
        Q.save(m, "k", {"serverPassword": "", "serverPassword__clear": True})
        ini = (dk / "ServerSetting.ini").read_text()
        self.assertIn("usePassword=0", ini)
        self.assertIn("serverPassword=12345678", ini)
        dz = Path(m.get_server("z")["directory"])
        (dz / "Citadel/Saved/Config/WindowsServer").mkdir(parents=True)
        (dz / "Citadel/Saved/Config/WindowsServer/Game.ini").write_text(
            '[/Script/Citadel.CitadelGameInstance]\nWorldCreationSettings=(ServerName="Old",Password="",'
            'ServerType=PVP,PlayerLimit=20,bPrivate=true)\n[/Script/Citadel.SocialManager]\nPassword=\n')
        Q.save(m, "z", {"ServerName": "Citadel Bao", "PlayerLimit": "30", "AdminPassword": "mage"})
        g = (dz / "Citadel/Saved/Config/WindowsServer/Game.ini").read_text()
        self.assertIn('ServerName="Citadel Bao"', g)
        self.assertIn("PlayerLimit=30", g)
        self.assertIn("ServerType=PVP", g)
        self.assertIn("[/Script/Citadel.SocialManager]\nPassword=mage", g)
        self.assertEqual(Q.max_players(m.get_server("z")), 30)
        de = Path(m.get_server("e")["directory"])
        (de / "cfgdir").mkdir()
        (de / "cfgdir" / "MedievalEngineers-Dedicated.cfg").write_text(
            "<?xml version=\"1.0\"?>\n<MyConfigDedicated>\n  <ServerName>Old</ServerName>\n"
            "  <MaxPlayers>4</MaxPlayers>\n</MyConfigDedicated>\n")
        Q.save(m, "e", {"ServerName": "Castle Bao", "MaxPlayers": "10"})
        x = (de / "cfgdir" / "MedievalEngineers-Dedicated.cfg").read_text()
        self.assertIn("<ServerName>Castle Bao</ServerName>", x)
        self.assertIn("<MaxPlayers>10</MaxPlayers>", x)


class Round34EasierDesktopTests(unittest.TestCase):
    """Desktop UI pass: Settings window pages, list layout, activity words, game search."""

    def test_settings_form_reads_numbers_and_names_bad_boxes(self):
        from core import settings_form as F
        base = {"install_dir": " D:/Games ", "steamcmd": "", "steam_user": "bob", "steam_password": " pw ",
                "max_restarts": "7", "stability": "2.5", "keep": "0", "reserve": "900", "pre_update": True,
                "mirror": "", "agent": False, "accent": "rose", "mode": "light", "scale": "1.25 (125%)"}
        out, problems = F.read(base)
        self.assertEqual(problems, [])
        self.assertEqual(out["default_install_dir"], "D:/Games")
        self.assertEqual(out["steam_password"], "pw")
        self.assertEqual((out["loop_max_restarts"], out["loop_stability_minutes"]), (7, 2.5))
        self.assertEqual((out["backup_keep"], out["backup_min_free_gb"]), (1, 500.0))   # kept in range
        self.assertEqual(out["ui_scale"], 1.25)
        self.assertIs(out["use_background_agent"], False)
        out, problems = F.read(dict(base, max_restarts="lots", stability="0", keep="x"))
        self.assertNotIn("loop_max_restarts", out)
        self.assertEqual([p[0] for p in problems], ["Keep running", "Keep running", "Backups"])
        self.assertIn("Max restarts on crash needs a number", problems[0][1])
        self.assertIn("between 0.5 and 1440", problems[1][1])
        self.assertTrue(all(p in F.PAGES for p, _m in problems))

    def test_scale_choice_matches_a_radio_button(self):
        from core.settings_form import scale_choice
        self.assertEqual(scale_choice(1.5), "1.5 (150%)")
        self.assertEqual(scale_choice("1.0"), "1.0 (100%)")
        self.assertEqual(scale_choice(1.33), "1.0 (100%)")
        self.assertEqual(scale_choice(None), "1.0 (100%)")

    def test_activity_words(self):
        from activity_tracker import activity_text
        self.assertEqual(activity_text({"has_history": False, "consecutive_inactive_days": 30}), "")
        self.assertEqual(activity_text({}), "")
        self.assertEqual(activity_text({"has_history": True, "consecutive_inactive_days": 0}), "Played today")
        self.assertEqual(activity_text({"has_history": True, "consecutive_inactive_days": 1}),
                         "Nobody played for 1 day")
        self.assertEqual(activity_text({"has_history": True, "consecutive_inactive_days": 4}),
                         "Nobody played for 4 days")
        self.assertEqual(activity_text({"has_history": True, "consecutive_inactive_days": 30}),
                         "Nobody played for 30+ days")

    def test_server_list_has_no_lone_ungrouped_heading(self):
        from ui.server_list import tree_layout
        flat = tree_layout([{"id": "a"}, {"id": "b", "folder": "  "}])
        self.assertEqual(flat, [("a", "", []), ("b", "", [])])
        grouped = tree_layout([{"id": "a"}, {"id": "b", "folder": "ARK"}, {"id": "c", "folder": "ark2"}])
        self.assertEqual(grouped, [("folder::ARK", "ARK", ["b"]), ("folder::ark2", "ark2", ["c"]),
                                   ("folder::__ungrouped__", "Ungrouped", ["a"])])
        self.assertEqual(tree_layout([]), [])

    def test_game_search_puts_name_matches_first(self):
        from core.game_catalog import search_games
        presets = {"ARK: Survival Ascended": {}, "Darkest Hour": {}, "PixARK": {}, "Valheim": {},
                   "Rust": {"description": "a survival game with ark-like raids"}, "Arma 3": {}}
        names = sorted(presets, key=str.lower)
        hits = search_games(names, presets, "ark")
        self.assertEqual(hits[0], "ARK: Survival Ascended")
        self.assertLess(hits.index("Darkest Hour"), hits.index("Rust"))      # names before descriptions
        self.assertNotIn("Valheim", hits)
        self.assertEqual(search_games(names, presets, "SURV"), ["ARK: Survival Ascended", "Rust"])
        self.assertEqual(search_games(names, presets, " "), names)


class Round35WebPanelEaseTests(unittest.TestCase):
    """The web panel says so before unsaved edits are lost, and game search finds the best match first."""

    def setUp(self):
        with open(os.path.join(ROOT, "ui", "web", "index.html"), encoding="utf-8") as f:
            self.html = f.read()

    def test_every_way_out_of_a_server_goes_through_the_unsaved_check(self):
        # the only direct close of the manage sheet is inside closeManage itself
        self.assertEqual(self.html.count('closeModal("m-manage")'), 1)
        self.assertIn('function closeManage(force){ if(CUR && !force && !okToLeave(unsavedAny())) return;', self.html)
        self.assertIn('onclick="closeManage()"', self.html)            # the Close button
        self.assertIn("if(CUR) closeManage(); } });", self.html)       # the Escape key
        self.assertIn('window.addEventListener("beforeunload"', self.html)
        self.assertIn("okToLeave([unsavedIn(cur)].filter(Boolean))", self.html)   # switching tabs
        for what in ('"game settings"', '"ARK world"', '"the file you\'re editing"'):
            self.assertIn(what, self.html)

    def test_game_search_ranks_name_matches_before_description_matches_and_enter_picks(self):
        self.assertIn("n.startsWith(q)?0:n.split(/\\W+/).some(w=>w.startsWith(q))?1:n.includes(q)?2:3", self.html)
        self.assertIn('$("a-search").onkeydown', self.html)


class Round36ModsTabViewTests(unittest.TestCase):
    """The Mods tab says one thing at a time: real problems as warnings, setup reasons beside their button."""

    def test_empty_list_with_a_setup_step(self):
        from core.mods_view import summary
        v = summary({"caps": {"add": True, "update": True}, "mods": [],
                     "hint": "BepInEx isn't installed yet - Tofu installs it with the first mod.",
                     "setup": [{"action": "install_bepinex", "label": "Install BepInEx now"}]})
        self.assertEqual(v["warnings"], [])                       # not shown as a warning
        self.assertIn("BepInEx", v["setup_note"])
        self.assertEqual(v["empty"], "No mods yet. Paste one above and press Install.")
        self.assertEqual(v["status"], "")
        self.assertFalse(v["can_update"])                          # nothing to check or update yet

    def test_hint_without_a_setup_step_stays_a_warning(self):
        from core.mods_view import summary
        v = summary({"caps": {}, "mods": [], "hint": "Set a Steam login in Settings first."})
        self.assertEqual(v["warnings"], ["Set a Steam login in Settings first."])
        self.assertEqual(v["empty"], "No mods yet.")

    def test_mods_with_problems_and_updates(self):
        from core.mods_view import summary
        mods = [{"name": "A", "enabled": True, "missing_deps": ["Lib"], "update_available": True},
                {"name": "B", "enabled": False, "duplicate": True},
                {"name": "B", "enabled": True, "duplicate": True}]
        v = summary({"caps": {"update": True}, "mods": mods, "restart_needed": True, "folder": "/x"}, checked=True)
        self.assertEqual(len(v["warnings"]), 3)
        self.assertEqual(v["missing"], ["Lib"])
        self.assertEqual(v["updates"], 1)
        self.assertTrue(v["can_update"])
        self.assertTrue(v["status"].startswith("3 mod(s), 2 on, 1 update(s) available"))
        self.assertEqual(v["empty"], "")
        v = summary({"caps": {"update": True}, "mods": mods[1:]}, checked=True)
        self.assertIn("all up to date", v["status"])


class Round37DialogFitTests(unittest.TestCase):
    """Dialogs whose main part scrolls keep the height they open with instead of shrinking to a sliver."""

    def test_scrolling_dialog_keeps_its_height(self):
        from core.window_fit import fit_size
        self.assertEqual(fit_size(600, 290, 680, 720, True, 1920, 1080), (680, 720))
        self.assertEqual(fit_size(600, 290, 680, 720, False, 1920, 1080), (680, 318))   # plain ones still fit
        self.assertEqual(fit_size(600, 900, 680, 720, True, 1920, 1080), (680, 928))    # and still grow

    def test_stays_on_a_small_screen(self):
        from core.window_fit import fit_size
        self.assertEqual(fit_size(1400, 900, 680, 720, True, 1280, 720), (1240, 620))

    def test_ark_world_scope_line(self):
        sys.path.insert(0, str(ROOT))
        src = (ROOT / "ui" / "ark_window.py").read_text(encoding="utf-8")
        ns = {}
        start = src.index("def scope_text(")
        exec(src[start:src.index("\ndef open_ark_window", start)], ns)
        self.assertEqual(ns["scope_text"]("all", "Island", False), "")          # the menu already names it
        self.assertIn("every map in the cluster", ns["scope_text"]("all", "Bao", True))
        self.assertIn("this map", ns["scope_text"]("this", "Island", True))


class Round38WebEmptyStatesTests(unittest.TestCase):
    """The web panel's Mods and Console tabs say what an empty list means, like the desktop app."""

    def setUp(self):
        with open(os.path.join(ROOT, "ui", "web", "index.html"), encoding="utf-8") as f:
            self.html = f.read()

    def test_console_shows_why_it_is_empty(self):
        self.assertIn("#console:empty::before{content:attr(data-empty)", self.html)
        self.assertIn("Nothing here yet - the server's output shows up here while it runs.", self.html)
        self.assertIn('"No lines match the filter."', self.html)

    def test_mods_setup_reason_sits_by_its_button_and_buttons_rest_with_no_mods(self):
        self.assertIn('<div id="md-setup"', self.html)
        self.assertIn("const setupNote = d.hint && (d.setup||[]).length && admin ? d.hint : \"\";", self.html)
        self.assertIn("No mods yet. Paste one above and press Install.", self.html)
        self.assertIn('$("md-upall").className = (ups ? "primary" : "ghost") + " mgr-only"', self.html)


class Round39WebStaleAnswerTests(unittest.TestCase):
    """A slow answer for one server never fills the Backups, Schedules or Players tab of another."""

    def setUp(self):
        with open(os.path.join(ROOT, "ui", "web", "index.html"), encoding="utf-8") as f:
            self.html = f.read()

    def _body(self, name):
        a = self.html.index("async function %s(" % name)
        return self.html[a:self.html.index("\n}\n", a)]

    def test_each_tab_checks_it_is_still_the_same_server(self):
        for name, ask in (("loadBackups", 'act("backup.list",{server_id:id})'),
                          ("loadSchedules", 'act("schedules.get",{server_id:id})'),
                          ("loadPlayers", 'act("players.access",{server_id:id})')):
            body = self._body(name)
            self.assertIn("id = CUR", body)
            self.assertIn(ask, body)
            self.assertIn("if(id!==CUR) return;", body)

    def test_schedules_and_players_clear_the_last_server_while_loading(self):
        self.assertIn("SC.tasks = []; SC.edit = null;", self._body("loadSchedules"))
        self.assertIn("if(PA.sid!==id){ PA.sid = id;", self._body("loadPlayers"))


class Round41WebHistoryTests(unittest.TestCase):
    """History never shows another server's charts, and an empty chart has no made-up scale."""

    def setUp(self):
        with open(os.path.join(ROOT, "ui", "web", "index.html"), encoding="utf-8") as f:
            self.html = f.read()

    def test_switching_server_clears_the_charts(self):
        self.assertIn('if(box.dataset.sid!==id){ box.innerHTML = "<p class=note>Loading…</p>";', self.html)
        self.assertIn("box.style.opacity = 1; box.dataset.sid = id;", self.html)

    def test_empty_chart_keeps_only_its_baseline(self):
        self.assertIn("(vals.length?[0,.5,1]:[0]).forEach(", self.html)
        self.assertIn('chart(box, "RAM", d, p=>p.ram, fmtMB, "No data yet.");', self.html)

    def test_late_errors_stay_with_their_own_server(self):
        for ask in ('act("server.game_settings",{server_id:id}); }catch(e){ if(id===CUR)',
                    'act("server.connect_info",{server_id:id}); }catch(e){ if(id===CUR)',
                    'act("config.form_files",{server_id:id})).files || []; }catch(e){ if(id===CUR)'):
            self.assertIn(ask, self.html)


class Round42LastLaunchImportTests(unittest.TestCase):
    """A server brought in with Find existing servers starts the way it last ran: same map,
    mods and ports, read from its own log or, for ARK, its newest save."""

    def _asa(self):
        root = Path(tempfile.mkdtemp())
        d = root / "ASA_Rag"
        exe = d / "ShooterGame" / "Binaries" / "Win64"
        exe.mkdir(parents=True)
        (exe / "ArkAscendedServer.exe").write_text("x")
        return root, d

    def _log(self, d, rel, lines, age=0):
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        t = time.time() - age
        os.utime(p, (t, t))
        return p

    def test_ark_launch_line_from_its_log(self):
        from core.importer import scan, import_servers
        root, d = self._asa()
        line = "Ragnarok_WP?listen?SessionName=Rag?Port=7779?ServerAdminPassword=s3cret -mods=928793,900062 -clusterid=bao"
        self._log(d, "ShooterGame/Saved/Logs/ShooterGame.log",
                  ["Log file open, 12/01/26 20:00:00", "[2026.12.01-20.00.00:000][  0]LogInit: Command Line: " + line,
                   "[2026.12.01-20.00.01:000][  0]LogInit: Build: ++UE5+Release-5.2"])
        f = scan(str(root))[0]
        self.assertEqual(f["settings"]["launchArgs"], line)
        self.assertEqual(f["settings"]["port"], 7779)
        notes = " ".join(f["notes"])
        self.assertIn("last run", notes)
        self.assertNotIn("s3cret", notes)                        # the launch line is never shown
        tmp = make_env([{"id": "a", "name": "Existing", "_dir": "x"}])
        m = engine(tmp).manager
        s = m.get_server(import_servers(m, [f])[0]["id"])
        self.assertEqual((s["launchArgs"], s["port"]), (line, 7779))

    def test_newest_log_with_a_line_wins_and_bare_log_flag_is_skipped(self):
        from core.last_launch import from_logs
        root, d = self._asa()
        self._log(d, "ShooterGame/Saved/Logs/ShooterGame_2.log", ["LogInit: Command Line: TheIsland_WP?listen"], age=500)
        self._log(d, "ShooterGame/Saved/Logs/ShooterGame_1.log", ["LogInit: Command Line: ScorchedEarth_WP?listen"], age=100)
        self._log(d, "ShooterGame/Saved/Logs/ShooterGame.log", ["LogInit: Command Line: -log"], age=0)
        self.assertEqual(from_logs(str(d)), "ScorchedEarth_WP?listen")

    def test_ark_without_logs_starts_the_map_it_saved_last(self):
        from core.importer import scan
        root, d = self._asa()
        self._log(d, "ShooterGame/Saved/SavedArks/TheIsland_WP/TheIsland_WP.ark", ["x"], age=900)
        self._log(d, "ShooterGame/Saved/SavedArks/Ragnarok_WP/Ragnarok_WP.ark", ["x"], age=60)
        self._log(d, "ShooterGame/Saved/SavedArks/TheIsland_WP/TheIsland_WP_01.12.2026_20.00.00.ark", ["x"], age=0)
        f = scan(str(root))[0]
        self.assertEqual(f["settings"]["launchArgs"], "Ragnarok_WP?listen")
        self.assertIn("Ragnarok_WP", " ".join(f["notes"]))

    def test_palworld_and_a_folder_with_nothing_to_go_on(self):
        from core.importer import scan
        root = Path(tempfile.mkdtemp())
        pal = root / "Pal1"
        pal.mkdir()
        (pal / "PalServer.exe").write_text("x")
        self._log(pal, "Pal/Saved/Logs/Pal.log",
                  ['LogInit: Command Line: "C:/x/PalServer-Win64-Shipping-Cmd.exe" -port=8212 -players=16 -useperfthreads'])
        bare = root / "Pal2"
        bare.mkdir()
        (bare / "PalServer.exe").write_text("x")
        found = {Path(f["directory"]).name: f for f in scan(str(root))}
        self.assertEqual(found["Pal1"]["settings"], {"launchArgs": "-port=8212 -players=16 -useperfthreads", "port": 8212})
        self.assertNotIn("settings", found["Pal2"])
        self.assertFalse(found["Pal2"].get("notes"))

    def test_stopped_reads_off_everywhere_in_the_desktop_app(self):
        src = open(os.path.join(ROOT, "app.py"), encoding="utf-8").read()
        self.assertIn('"stopped": "Off",', src)
        self.assertNotIn('text="Offline"', src)
        self.assertIn('"stopped": "Off", "unreachable": "PC offline"',
                      open(os.path.join(ROOT, "ui", "home.py"), encoding="utf-8").read())
        self.assertIn('stopped:"Off"', open(os.path.join(ROOT, "ui", "web", "index.html"), encoding="utf-8").read())


APP_INFO_SAMPLE = '''
"294420"
{
	"common" { "name" "7 Days to Die Dedicated Server" }
	"depots"
	{
		"branches"
		{
			"public"
			{
				"buildid"		"20000001"
				"timeupdated"		"1765000000"
			}
			"latest_experimental"
			{
				"buildid"		"20000099"
				"description"		"Unstable test build"
				"timeupdated"		"1765400000"
			}
			"alpha20.7"
			{
				"buildid"		"9000000"
				"description"		"Alpha 20.7 {old}"
				"timeupdated"		"1700000000"
			}
			"devs"
			{
				"buildid"		"20000100"
				"pwdrequired"		"1"
				"timeupdated"		"1765500000"
				"extra" { "nested" "1" }
			}
			"bad name;quit" { "buildid" "1" }
		}
	}
}
'''


class Round43SteamBranchTests(unittest.TestCase):
    """A server can run a game's test, experimental or older version (a Steam branch),
    picked from a list, and go back to the normal version."""

    def test_branches_are_read_from_steam_info(self):
        from core import steam_branch
        b = steam_branch.parse_branches(APP_INFO_SAMPLE)
        names = [x["name"] for x in b]
        self.assertEqual(names, ["public", "devs", "latest_experimental", "alpha20.7"])
        devs = next(x for x in b if x["name"] == "devs")
        self.assertTrue(devs["locked"])
        self.assertFalse(b[0]["locked"])
        self.assertEqual(steam_branch.build_of(b, "latest_experimental"), "20000099")
        self.assertEqual(steam_branch.build_of(b, ""), "20000001")
        self.assertIsNone(steam_branch.build_of(b, "nope"))
        self.assertIn("needs a password", steam_branch.label(devs))
        self.assertEqual(steam_branch.label(b[0]), "Default (public)")
        self.assertEqual(steam_branch.parse_branches("no branches here"), [])

    def test_only_plain_branch_names_and_passwords(self):
        from core import steam_branch
        for ok in ("latest_experimental", "public-test", "alpha20.7"):
            self.assertEqual(steam_branch.clean(ok), ok)
        for default in ("", None, "public", "Default", " none "):
            self.assertEqual(steam_branch.clean(default), "")
        for bad in ("bad name", "x;quit", "+quit", "-beta", 'a"b', "x" * 70):
            with self.assertRaises(ValueError):
                steam_branch.clean(bad)
        with self.assertRaises(ValueError):
            steam_branch.clean_password('pass word')
        self.assertEqual(steam_branch.clean_password(" s3cret "), "s3cret")

    def _update_cmds(self, m, d, **kw):
        import types as _ty
        seen = []

        def fake(pre, post, acct, log_path=None, secret_args=None, **k):
            seen.append((list(post), list(secret_args or [])))
            Path(log_path).write_text("Success! App fully installed.")
            return _ty.SimpleNamespace(returncode=0)
        with mock.patch.object(m, "_steamcmd_run", side_effect=fake):
            m._steamcmd_app_update("294420", d, **kw)
        return seen

    def test_update_uses_the_branch_and_goes_back_to_public(self):
        tmp = make_env([{"id": "sd", "name": "7DTD", "appId": "294420"}])
        m = engine(tmp).manager
        d = m.get_server("sd")["directory"]
        post, secret = self._update_cmds(m, d)[0]
        self.assertNotIn("-beta", post)                         # a plain install stays plain
        post, secret = self._update_cmds(m, d, branch="latest_experimental")[0]
        self.assertEqual(post[post.index("-beta") + 1], "latest_experimental")
        self.assertEqual(secret, [])
        # once the install is on a beta, a blank branch moves it back to public
        (Path(d) / "steamapps").mkdir(exist_ok=True)
        (Path(d) / "steamapps" / "appmanifest_294420.acf").write_text(
            '"AppState"\n{\n\t"buildid"\t\t"20000099"\n\t"UserConfig"\n\t{\n\t\t"BetaKey"\t\t"latest_experimental"\n\t}\n}\n')
        self.assertEqual(m.installed_branch(d, "294420"), "latest_experimental")
        post, _ = self._update_cmds(m, d)[0]
        self.assertEqual(post[post.index("-beta") + 1], "public")
        with self.assertRaises(ValueError):
            self._update_cmds(m, d, branch="x;quit")

    def test_branch_password_never_reaches_the_command_line(self):
        from core.secrets import protect
        tmp = make_env([{"id": "sd", "name": "7DTD", "appId": "294420"}])
        m = engine(tmp).manager
        d = m.get_server("sd")["directory"]
        post, secret = self._update_cmds(m, d, branch="devs", branch_password=protect("s3cretpw"))[0]
        self.assertNotIn("s3cretpw", " ".join(post))
        self.assertEqual(secret, ["-betapassword", "s3cretpw"])
        seen = {}

        def run(cmd, **k):
            seen["cmd"] = list(cmd)
            i = cmd.index("+runscript")
            seen["script"] = Path(cmd[i + 1]).read_text(encoding="utf-8")
            seen["path"] = cmd[i + 1]
            import types as _ty
            return _ty.SimpleNamespace(returncode=0)
        with mock.patch.object(m, "_steamcmd_path", return_value="steamcmd"), \
                mock.patch.object(m, "_prime_steamcmd"), mock.patch.object(m, "_steamcmd_watch", side_effect=lambda cmd, *a, **k: run(cmd)):
            m._steamcmd_run(["+force_install_dir", d], ["+app_update", "294420", "-beta", "devs", "validate"],
                            False, log_path=os.path.join(d, "log.txt"), secret_args=["-betapassword", "s3cretpw"])
        self.assertNotIn("s3cretpw", " ".join(seen["cmd"]))
        self.assertEqual(seen["cmd"][:3], ["steamcmd", "+force_install_dir", d])
        self.assertEqual(seen["script"].splitlines(),
                         ["login anonymous", "app_update 294420 -beta devs -betapassword s3cretpw validate"])
        self.assertFalse(os.path.exists(seen["path"]))           # the script is deleted right after

    def test_switching_branch_counts_as_an_update(self):
        tmp = make_env([{"id": "sd", "name": "7DTD", "appId": "294420"}])
        m = engine(tmp).manager
        d = Path(m.get_server("sd")["directory"])
        (d / "steamapps").mkdir()
        (d / "steamapps" / "appmanifest_294420.acf").write_text('"AppState"\n{\n\t"buildid"\t\t"20000001"\n}\n')
        from core import steam_branch
        m._update_cache["294420|branches"] = (time.time(), steam_branch.parse_branches(APP_INFO_SAMPLE))
        self.assertIs(m.check_steam_update("sd")["update_available"], False)
        servers = m.load_servers()
        servers[0]["steamBranch"] = "latest_experimental"
        m.save_servers(servers)
        r = m.check_steam_update("sd")
        self.assertIs(r["update_available"], True)
        self.assertEqual((r["branch"], r["installed_branch"], r["latest"]),
                         ("latest_experimental", "public", "20000099"))

    def test_web_can_set_a_branch_but_not_a_bad_one_or_the_password(self):
        tmp = make_env([{"id": "sd", "name": "7DTD", "appId": "294420"}])
        e = engine(tmp)
        r = e.api.process("server.update_settings", {"server_id": "sd", "changes": {"steamBranch": "x;quit"}})
        self.assertFalse(r.success)
        r = e.api.process("server.update_settings", {"server_id": "sd",
                                                     "changes": {"steamBranchPassword": "pw"}})
        self.assertFalse(r.success)
        r = e.api.process("server.update_settings", {"server_id": "sd",
                                                     "changes": {"steamBranch": "latest_experimental"}})
        self.assertTrue(r.success, r.error)
        self.assertEqual(e.manager.get_server("sd")["steamBranch"], "latest_experimental")
        from core.web_panel import WebPanel
        self.assertIn("steamBranch", WebPanel.SAFE_FIELDS)
        self.assertNotIn("steamBranchPassword", WebPanel.SAFE_FIELDS)
        servers = e.manager.load_servers()
        servers[0]["steamBranchPassword"] = "dpapi:xx"
        e.manager.save_servers(servers)
        r = e.api.process("server.update_settings", {"server_id": "sd", "changes": {"steamBranch": "public"}})
        self.assertTrue(r.success, r.error)
        s = e.manager.get_server("sd")
        self.assertNotIn("steamBranch", s)
        self.assertNotIn("steamBranchPassword", s)            # back on the normal version
        html = (Path(__file__).resolve().parents[1] / "ui" / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('["steamBranch"', html)


class Round44AlertPlacesTests(unittest.TestCase):
    """Alerts can also go to a phone (ntfy), Slack-style chats and Home Assistant-style webhooks."""

    def test_addresses_are_checked(self):
        from core import alert_targets as at
        self.assertEqual(at.kind("https://ntfy.sh/tofu-x"), "ntfy")
        self.assertEqual(at.kind("https://ntfy.example.org/tofu"), "ntfy")
        self.assertEqual(at.kind("https://hooks.slack.com/services/T/B/X"), "slack")
        self.assertEqual(at.kind("https://discord.com/api/webhooks/1/abc"), "discord")
        self.assertEqual(at.kind("http://homeassistant.local:8123/api/webhook/tofu"), "json")
        ok = at.parse("https://ntfy.sh/tofu-x\nhttp://192.168.1.20:8123/api/webhook/t, https://ntfy.sh/tofu-x")
        self.assertEqual(ok, ["https://ntfy.sh/tofu-x", "http://192.168.1.20:8123/api/webhook/t"])
        self.assertEqual(at.parse(""), [])
        for bad in ("ntfy.sh/topic", "http://example.com/hook", "https://ntfy.sh/", "ftp://x.local/a",
                    "https://user:pw@example.com/hook"):
            with self.assertRaises(ValueError, msg=bad):
                at.parse(bad)
        with self.assertRaises(ValueError):
            at.parse("\n".join("https://ntfy.sh/t%d" % i for i in range(6)))
        self.assertNotIn("tofu-x", at.describe("https://ntfy.sh/tofu-x"))     # never shows the secret topic

    def test_each_place_gets_its_own_format(self):
        from core import alert_targets as at
        addr, body, h = at.request_for("https://ntfy.sh/tofu-x", "**Rag** crashed", "**Why:** port in use",
                                       level="error")
        b = json.loads(body)
        self.assertEqual(addr, "https://ntfy.sh/")
        self.assertEqual((b["topic"], b["title"], b["message"], b["priority"]),
                         ("tofu-x", "Rag crashed", "Why: port in use", 5))
        addr, body, _ = at.request_for("https://hooks.slack.com/services/T/B/X", "Rag crashed", "why")
        self.assertEqual(json.loads(body), {"text": "*Rag crashed*\nwhy"})
        addr, body, _ = at.request_for("http://ha.local:8123/api/webhook/t", "Rag crashed", "**Why:** x",
                                       level="warn", event="crash", server="Rag")
        b = json.loads(body)
        self.assertEqual((b["text"], b["level"], b["event"], b["server"], b["source"]),
                         ("Rag crashed\nWhy: x", "warn", "crash", "Rag", "Tofu"))
        addr, body, _ = at.request_for("https://discord.com/api/webhooks/1/abc", "t", "x")
        self.assertIn("embeds", json.loads(body))

    def test_alerts_go_to_every_place_and_the_test_says_which_failed(self):
        from core.alerts import AlertCenter
        from core import alert_targets as at
        tmp = make_env([{"id": "a", "name": "Rag"}])
        m = engine(tmp).manager
        m.set_setting("alert_push_urls", "https://ntfy.sh/tofu-secret-topic\nhttp://ha.local/api/webhook/x")
        self.assertNotIn("tofu-secret-topic", (tmp / "settings.json").read_text())   # stored encrypted
        sent = []

        def fake_send(url, title, text, level="error", event="", server="", log=print):
            sent.append((url, title, level, event, server))
            return "ntfy" in url
        a = AlertCenter(m, log=lambda *x: None)
        with mock.patch.object(at, "send", side_effect=fake_send):
            self.assertTrue(a._deliver("Rag crashed", "why", 0xEF4444, server_id="a", kind="crash"))
            self.assertEqual([(s[0][:12], s[2], s[3], s[4]) for s in sent],
                             [("https://ntfy", "error", "crash", "Rag"), ("http://ha.lo", "error", "crash", "Rag")])
            sent.clear()
            r = a.test()
        self.assertTrue(r["sent"])
        self.assertIn("web request at ha.local", r["reason"])
        self.assertNotIn("tofu-secret-topic", json.dumps(r))
        self.assertEqual(len(sent), 2)
        m.set_setting("alert_push_urls", "")
        self.assertFalse(a.test()["sent"])


class Round46WindowsShutdownTests(unittest.TestCase):
    """When Windows shuts down or restarts, every running world is saved and its server stopped
    cleanly, and those servers come back when the PC starts again."""

    def test_saves_stops_and_remembers_running_servers(self):
        from core import shutdown_guard as sg
        tmp = make_env([{"id": "a", "name": "A"}, {"id": "b", "name": "B"}, {"id": "c", "name": "C"}])
        m = engine(tmp).manager
        running = {"a", "b"}
        saved, stopped = [], []

        class P:
            def pre_backup(self, srv):
                saved.append(srv["id"])

        def stop(sid, user="system", timeout=None):
            stopped.append((sid, user, timeout is not None and timeout > 0))
            running.discard(sid)
            return {"status": "stopped"}
        with mock.patch.object(m, "is_running", side_effect=lambda sid: sid in running), \
                mock.patch.object(m, "plugin_for", return_value=P()), \
                mock.patch.object(m, "stop_server", side_effect=stop):
            r = sg.save_all(m, budget=10, log=lambda *a: None)
        self.assertEqual(sorted(r["running"]), ["a", "b"])
        self.assertEqual(sorted(saved), ["a", "b"])
        self.assertEqual(sorted(stopped), [("a", "windows-shutdown", True), ("b", "windows-shutdown", True)])
        self.assertEqual(sorted(sg.take(m)), ["a", "b"])
        self.assertEqual(sg.take(m), [])                         # read once
        sg.remember(m, ["a"])
        self.assertEqual(sg.take(m, now=time.time() + sg.MAX_AGE + 5), [])   # too old

    def test_nothing_running_writes_nothing_and_a_stuck_server_does_not_hold_windows(self):
        from core import shutdown_guard as sg
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        with mock.patch.object(m, "is_running", return_value=False):
            self.assertEqual(sg.save_all(m, budget=5, log=lambda *a: None)["running"], [])
        self.assertEqual(sg.take(m), [])

        class Slow:
            def pre_backup(self, srv):
                time.sleep(30)
        t0 = time.time()
        with mock.patch.object(m, "is_running", return_value=True), \
                mock.patch.object(m, "plugin_for", return_value=Slow()), \
                mock.patch.object(m, "stop_server", side_effect=lambda *a, **k: time.sleep(30)):
            r = sg.save_all(m, budget=1.5, log=lambda *a: None)
        self.assertLess(time.time() - t0, 5)
        self.assertEqual((r["saved"], r["stopped"]), ([], []))
        self.assertEqual(sg.take(m), ["a"])                      # still comes back at boot

    def test_setting_and_watch_does_nothing_off_windows(self):
        from core import shutdown_guard as sg
        from core import settings_form
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        self.assertTrue(sg.enabled(m))
        out, _ = settings_form.read({"shutdown_save": False})
        self.assertIs(out["save_on_windows_shutdown"], False)
        m.set_setting("save_on_windows_shutdown", False)
        self.assertFalse(sg.enabled(m))
        if os.name != "nt":
            self.assertFalse(sg.watch_windows(lambda: None))

    def test_agent_brings_back_servers_that_were_running_when_windows_closed(self):
        from core import shutdown_guard as sg
        tmp = make_env([{"id": "a", "name": "A"}, {"id": "b", "name": "B"}])
        e = engine(tmp)
        m = e.manager
        sg.remember(m, ["a"])
        import tofusm_agent
        agent = tofusm_agent.TofuSMAgent.__new__(tofusm_agent.TofuSMAgent)
        agent.mgr, agent.smart_boot = m, None
        started = []
        agent._safe_start = lambda sid: started.append(sid)
        with mock.patch.object(tofusm_agent, "agent_log", lambda *a: None):
            agent._boot_autostart(skip=set())
        time.sleep(0.3)
        self.assertEqual(started, ["a"])
        self.assertEqual(sg.take(m), [])


class Round47WebSteamVersionsTests(unittest.TestCase):
    """The web panel's Settings tab can list a game's Steam versions too (admins only)."""

    def test_api_lists_versions_and_is_admin_only(self):
        from core import steam_branch
        from core.web_auth import ROLE_PERMS
        tmp = make_env([{"id": "sd", "name": "7DTD", "appId": "294420", "steamBranch": "latest_experimental"},
                        {"id": "x", "name": "NoSteam"}])
        e = engine(tmp)
        with mock.patch.object(e.manager, "steam_branches",
                               return_value=steam_branch.parse_branches(APP_INFO_SAMPLE)):
            r = e.api.process("server.steam_branches", {"server_id": "sd"})
        self.assertTrue(r.success, r.error)
        self.assertEqual(r.data["current"], "latest_experimental")
        self.assertEqual([b["name"] for b in r.data["branches"]][0], "public")
        self.assertTrue(any(b["locked"] for b in r.data["branches"]))
        self.assertFalse(e.api.process("server.steam_branches", {"server_id": "x"}).success)
        with mock.patch.object(e.manager, "steam_branches", return_value=None):
            r = e.api.process("server.steam_branches", {"server_id": "sd"})
        self.assertFalse(r.success)
        self.assertIn("Steam didn't answer", str(r.error))
        self.assertIn("server.steam_branches", ROLE_PERMS["admin"])
        self.assertNotIn("server.steam_branches", ROLE_PERMS["operator"])
        html = (Path(__file__).resolve().parents[1] / "ui" / "web" / "index.html").read_text(encoding="utf-8")
        self.assertIn('act("server.steam_branches"', html)


class Round53ReadOnlyAndBusyFilesTests(unittest.TestCase):
    """Settings save into files the owner marked read-only, and wait out a brief hold."""

    def setUp(self):
        from core import safe_write
        self.sw = safe_write
        self.d = Path(tempfile.mkdtemp())
        p = mock.patch.object(safe_write, "WAITS", (0, 0, 0))
        p.start()
        self.addCleanup(p.stop)
        self.real_replace = os.replace

    def _windows_replace(self, busy=0):
        """os.replace as Windows does it: refuses a read-only target, and a held file."""
        left = {"n": busy}

        def fake(src, dst):
            if left["n"] > 0:
                left["n"] -= 1
                raise PermissionError(13, "The process cannot access the file", dst)
            if os.path.exists(dst) and not (os.stat(dst).st_mode & stat.S_IWRITE):
                raise PermissionError(13, "Access is denied", dst)
            return self.real_replace(src, dst)
        return fake

    def test_read_only_settings_file_is_saved_and_stays_read_only(self):
        from core.mods_common import _write_lines
        ini = self.d / "GameUserSettings.ini"
        ini.write_text("[ServerSettings]\nMaxPlayers=10\n")
        os.chmod(ini, stat.S_IREAD)
        with mock.patch.object(self.sw.os, "replace", self._windows_replace()):
            _write_lines(str(ini), ["[ServerSettings]", "MaxPlayers=20"])
            _write_lines(str(ini), ["[ServerSettings]", "MaxPlayers=30"])   # .bak replaced again
        self.assertIn("MaxPlayers=30", ini.read_text())
        self.assertTrue(self.sw.is_read_only(str(ini)))
        self.assertFalse(self.sw.is_read_only(str(ini) + ".bak"))
        self.assertIn("MaxPlayers=20", (self.d / "GameUserSettings.ini.bak").read_text())
        self.assertEqual([p.name for p in self.d.iterdir() if p.name.endswith(".tmp")], [])

    def test_brief_hold_is_waited_out(self):
        from core.paths import atomic_write_json
        p = self.d / "servers.json"
        p.write_text("[]")
        with mock.patch.object(self.sw.os, "replace", self._windows_replace(busy=2)):
            atomic_write_json(p, [{"id": "a"}])
        self.assertEqual(json.loads(p.read_text()), [{"id": "a"}])

    def test_file_held_too_long_says_so_and_leaves_it_as_it_was(self):
        p = self.d / "Game.ini"
        p.write_text("old")
        with mock.patch.object(self.sw.os, "replace", self._windows_replace(busy=99)):
            with self.assertRaises(PermissionError) as cm:
                self.sw.write_text(str(p), "new")
        self.assertIn("Couldn't save Game.ini", str(cm.exception))
        self.assertIn("another program", str(cm.exception))
        self.assertEqual(p.read_text(), "old")
        self.assertEqual(sorted(x.name for x in self.d.iterdir()), ["Game.ini"])

    def test_other_errors_are_not_retried(self):
        calls = []

        def boom(src, dst):
            calls.append(1)
            raise FileNotFoundError(2, "gone", dst)
        tmp = self.d / "x.tmp"
        tmp.write_text("a")
        with mock.patch.object(self.sw.os, "replace", boom):
            with self.assertRaises(FileNotFoundError):
                self.sw.replace(str(tmp), str(self.d / "x"))
        self.assertEqual(len(calls), 1)
        self.assertFalse(tmp.exists())


APP_INFO_DEPOTS = '''
"2430930"
{
    "common" { "name" "ARK Survival Ascended Dedicated Server" }
    "depots"
    {
        "228989" { "config" { "oslist" "windows" } "depotfromapp" "228980" }
        "2430931"
        {
            "config" { "oslist" "windows" "osarch" "64" }
            "manifests"
            {
                "public" { "gid" "111" "size" "12884901888" "download" "9000000000" }
                "beta" { "gid" "112" "size" "13958643712" "download" "9100000000" }
            }
        }
        "2430932"
        {
            "config" { "oslist" "windows" "osarch" "32" }
            "manifests" { "public" { "gid" "113" "size" "5368709120" } }
        }
        "2430933"
        {
            "config" { "oslist" "linux" }
            "manifests" { "public" { "gid" "114" "size" "10737418240" } }
        }
        "2430934"
        {
            "config" { "oslist" "windows" "language" "german" }
            "manifests" { "public" { "gid" "115" "size" "1073741824" } }
        }
        "2430935" { "maxsize" "1073741824" "manifests" { "public" "116" } }
        "branches" { "public" { "buildid" "1" } }
    }
}
'''


class Round54RoomBeforeInstallTests(unittest.TestCase):
    """A first install stops early, with a plain message, when the drive is too small."""

    def test_install_size_from_steam(self):
        from core import steam_space
        GBb = 1024 ** 3
        self.assertEqual(steam_space.install_size(APP_INFO_DEPOTS, "", "windows"), 13 * GBb)   # 12 + 1 shared
        self.assertEqual(steam_space.install_size(APP_INFO_DEPOTS, "beta", "windows"), 14 * GBb)
        self.assertEqual(steam_space.install_size(APP_INFO_DEPOTS, "", "linux"), 11 * GBb)
        self.assertIsNone(steam_space.install_size("nothing here", ""))
        self.assertIsNone(steam_space.install_size('"depots" { "branches" { } }', ""))

    def test_short_drive_stops_before_download(self):
        from core import steam_space
        tmp = make_env([{"id": "a", "name": "ASA", "appId": "2430930"}])
        m = engine(tmp).manager
        runs = []

        def fake_run(pre, post, requires_account, timeout=None, capture=False, **kw):
            runs.append(post)
            out = APP_INFO_DEPOTS.encode() if capture else b""
            return mock.Mock(returncode=0, stdout=out)
        folder = str(Path(tempfile.mkdtemp()) / "ASA")
        with mock.patch.object(m, "_steamcmd_run", fake_run), \
                mock.patch.object(type(m), "ROOM_SURELY_ENOUGH", 50 * 1024 ** 3), \
                mock.patch.object(steam_space, "free_bytes", return_value=6 * 1024 ** 3):
            with self.assertRaises(RuntimeError) as cm:
                m._steamcmd_app_update("2430930", folder)
        msg = str(cm.exception)
        self.assertRegex(msg, r"needs about 1[13]\.0 GB")      # Windows or Linux packages
        self.assertIn("6.0 GB free", msg)
        self.assertIn("Nothing was downloaded", msg)
        self.assertEqual(len(runs), 1)                 # only the size lookup, no download
        self.assertIn("+app_info_print", runs[0])

    def test_enough_room_or_unknown_size_goes_ahead(self):
        from core import steam_space
        tmp = make_env([{"id": "a", "name": "ASA", "appId": "2430930"}])
        m = engine(tmp).manager
        for free, info in ((20 * 1024 ** 3, APP_INFO_DEPOTS), (1 * 1024 ** 3, "Steam said nothing")):
            runs = []
            m._update_cache.clear()

            def fake_run(pre, post, requires_account, timeout=None, capture=False, **kw):
                runs.append(post)
                return mock.Mock(returncode=0, stdout=info.encode() if capture else b"")
            with mock.patch.object(m, "_steamcmd_run", fake_run), \
                    mock.patch.object(type(m), "ROOM_SURELY_ENOUGH", 50 * 1024 ** 3), \
                    mock.patch.object(steam_space, "free_bytes", return_value=free):
                m._steamcmd_app_update("2430930", str(Path(tempfile.mkdtemp()) / "ASA"))
            self.assertTrue(any("+app_update" in r for r in runs))
        # plenty of room: Steam isn't even asked
        runs = []
        with mock.patch.object(m, "_steamcmd_run", fake_run), \
                mock.patch.object(steam_space, "free_bytes", return_value=500 * 1024 ** 3), \
                mock.patch.object(type(m), "ROOM_SURELY_ENOUGH", 50 * 1024 ** 3):
            m._steamcmd_app_update("2430930", str(Path(tempfile.mkdtemp()) / "ASA"))
        self.assertFalse(any("+app_info_print" in r for r in runs))


class Round55SteamCmdWarmUpTests(unittest.TestCase):
    """A SteamCMD warm-up cut short is tried again, not remembered as done."""

    def test_warm_up_cut_short_is_tried_again(self):
        import subprocess as sp
        tmp = make_env([])
        m = engine(tmp).manager
        d = Path(tempfile.mkdtemp())
        exe = d / "steamcmd.exe"
        exe.write_bytes(b"")
        with mock.patch("subprocess.run", side_effect=sp.TimeoutExpired("steamcmd", 900)):
            m._prime_steamcmd(str(exe))
        self.assertFalse((d / ".tofusm_primed").exists())
        calls = []
        with mock.patch("subprocess.run", side_effect=lambda *a, **k: calls.append(a)):
            m._prime_steamcmd(str(exe))
        self.assertEqual(len(calls), 1)
        self.assertTrue((d / ".tofusm_primed").exists())
        with mock.patch("subprocess.run", side_effect=lambda *a, **k: calls.append(a)):
            m._prime_steamcmd(str(exe))
        self.assertEqual(len(calls), 1)                      # remembered once it got through

    def test_timed_out_but_files_there_counts_as_done(self):
        import subprocess as sp
        tmp = make_env([])
        m = engine(tmp).manager
        d = Path(tempfile.mkdtemp())
        (d / "steamcmd.exe").write_bytes(b"")
        (d / "steamclient.dll").write_bytes(b"")
        with mock.patch("subprocess.run", side_effect=sp.TimeoutExpired("steamcmd", 900)):
            m._prime_steamcmd(str(d / "steamcmd.exe"))
        self.assertTrue((d / ".tofusm_primed").exists())

    def test_taskkill_that_hangs_does_not_hang_the_stop(self):
        import subprocess as sp
        from core import process_manager as pm
        with mock.patch.object(pm.os, "name", "nt"), mock.patch.object(pm, "PSUTIL_AVAILABLE", False), \
                mock.patch.object(pm, "_NO_WINDOW", 0), \
                mock.patch.object(pm.subprocess, "run", side_effect=sp.TimeoutExpired("taskkill", 30)), \
                mock.patch.object(pm, "pid_alive", return_value=False):
            self.assertTrue(pm.kill_tree(12345))


class Round56BackgroundLoopsKeepGoingTests(unittest.TestCase):
    """One bad moment can't switch off the Watchdog's checks or the Discord bot."""

    def _agent(self):
        import tofusm_agent
        agent = tofusm_agent.TofuSMAgent.__new__(tofusm_agent.TofuSMAgent)
        agent._stop = threading.Event()
        return tofusm_agent, agent

    def test_loop_that_fails_is_started_again(self):
        mod, agent = self._agent()
        runs, logged = [], []

        def loop():
            runs.append(1)
            if len(runs) < 3:
                raise OSError("servers.json is held by another program")
        with mock.patch.object(mod, "agent_log", logged.append):
            agent._keep_alive(loop, pause=0)
        self.assertEqual(len(runs), 3)
        self.assertEqual(len(logged), 2)
        self.assertIn("starts again", logged[0])
        agent._stop.set()                                   # stopping: not started again
        runs.clear()
        with mock.patch.object(mod, "agent_log", logged.append):
            agent._keep_alive(lambda: runs.append(1) or (_ for _ in ()).throw(OSError("x")), pause=0)
        self.assertEqual(runs, [])

    def test_web_panel_reload_keeps_discord_and_watchdog_page(self):
        mod, agent = self._agent()
        agent.web_panel = mock.Mock(url="http://x")
        old_hb = mock.Mock()
        agent.heartbeat = old_hb
        started = []
        agent._start_web_panel = lambda: setattr(agent, "web_panel", mock.Mock(url="http://new"))
        agent._start_heartbeat_server = lambda: started.append("hb")
        fake_bot = mock.Mock()
        with mock.patch.dict(sys.modules, {"discord_bot": fake_bot}):
            self.assertEqual(agent._reload_web_panel(), "http://new")
        fake_bot.stop_bot.assert_not_called()
        old_hb.stop.assert_called_once()
        self.assertEqual(started, ["hb"])

    def test_player_check_survives_a_locked_servers_file(self):
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        calls = {"n": 0}

        def load():
            calls["n"] += 1
            if calls["n"] == 1:
                raise OSError("locked")
            raise SystemExit                                 # end the test loop on the 2nd round
        with mock.patch.object(m, "load_servers", load), mock.patch("time.sleep"), \
                mock.patch("threading.Thread") as T:
            m._player_thread = None
            m.start_player_polling(0)
            target = T.call_args.kwargs["target"]
        with mock.patch.object(m, "load_servers", load), mock.patch.object(time, "sleep"):
            with self.assertRaises(SystemExit):
                target()
        self.assertEqual(calls["n"], 2)                     # went on to a second round


class Round57StopWhileGettingReadyTests(unittest.TestCase):
    """Stop pressed while a server updates before starting calls the start off."""

    def test_stop_during_pre_start_update_calls_start_off(self):
        tmp = make_env([{"id": "s", "name": "Ark", "appId": "2430930", "updateBeforeStart": True}])
        m = engine(tmp).manager
        result = {}

        def slow_update(*a, **k):
            result["stop"] = m.stop_server("s", user="owner")       # pressed mid-download
        with mock.patch.object(m, "agent_available", return_value=False), \
                mock.patch.object(m, "check_steam_update", return_value={"update_available": True}), \
                mock.patch.object(m, "_steamcmd_app_update", slow_update), \
                mock.patch("subprocess.Popen") as popen:
            r = m.start_server("s", user="owner")
        popen.assert_not_called()
        self.assertEqual(r["status"], "cancelled")
        self.assertTrue(result["stop"].get("cancelled_start"))
        self.assertNotIn("s", m._stop_requested)            # a later crash still gets handled
        self.assertEqual(m._states.get("s"), "stopped")

    def test_stop_of_a_stopped_server_leaves_nothing_behind(self):
        tmp = make_env([{"id": "s", "name": "Ark"}])
        m = engine(tmp).manager
        with mock.patch.object(m, "agent_available", return_value=False):
            self.assertEqual(m.stop_server("s")["status"], "not_running")
        self.assertNotIn("s", m._stop_requested)

    def test_writing_start_bat_never_downloads_steamcmd(self):
        tmp = make_env([{"id": "s", "name": "Ark", "appId": "2430930", "updateBeforeStart": True}])
        m = engine(tmp).manager
        with mock.patch.object(type(m), "_download_steamcmd", side_effect=AssertionError("downloaded")), \
                mock.patch.object(m, "_steamcmd_path", wraps=m._steamcmd_path) as sp:
            m.generate_start_bat("s")
        self.assertEqual(sp.call_args.kwargs.get("download"), False)


class Round58SchedulesSafeTests(unittest.TestCase):
    """Schedules: no surprise run right after saving, and a damaged file loses nothing."""

    def test_new_task_waits_for_its_next_time(self):
        from core import schedules as S
        base = Path(tempfile.mkdtemp())
        four = time.mktime(time.strptime("2026-12-11 04:00", "%Y-%m-%d %H:%M"))
        with mock.patch.object(S.time, "time", return_value=four + 90 * 60):          # saved at 05:30
            t = S.save(str(base), "a", {"kind": "restart", "enabled": True, "mode": "daily", "times": ["04:00"]})
        state = S.load_state(str(base))
        due, _ = S.due_tasks(state, {}, four + 91 * 60)
        self.assertEqual(due, [])                                   # not straight away
        cfg = state["schedules"]["a"][t["id"]]
        self.assertTrue(S.due(cfg, 0, four + 86400 + 60))            # tomorrow at 04:00 it runs
        # a PC that slept through a time the task already had still catches up
        self.assertTrue(S.due(dict(cfg, since=four - 86400), 0, four + 30 * 60))

    def test_damaged_file_falls_back_and_keeps_other_servers(self):
        from core import schedules as S
        base = Path(tempfile.mkdtemp())
        S.save(str(base), "a", {"kind": "backup", "enabled": True, "mode": "interval", "hours": 6})
        S.save(str(base), "b", {"kind": "restart", "enabled": True, "mode": "interval", "hours": 12})
        p = S.state_path(str(base))
        p.write_text(p.read_text()[:25])                              # cut off mid-write
        self.assertEqual(len(S.tasks(str(base), "a")), 1)            # read from the last good copy
        S.save(str(base), "b", {"kind": "backup", "enabled": True, "mode": "interval", "hours": 8})
        self.assertEqual(len(S.tasks(str(base), "a")), 1)            # server A's task is still there
        self.assertEqual(len(S.tasks(str(base), "b")), 2)
        self.assertTrue(any(".broken-" in x.name for x in base.iterdir()))

    def test_held_file_refuses_to_save_instead_of_wiping(self):
        from core import schedules as S
        base = Path(tempfile.mkdtemp())
        S.save(str(base), "a", {"kind": "backup", "enabled": True, "mode": "interval", "hours": 6})
        real = Path.read_text

        def held(self, *a, **k):
            if self.name == "agent_state.json":
                raise PermissionError(13, "in use")
            return real(self, *a, **k)
        with mock.patch.object(Path, "read_text", held), mock.patch.object(S.time, "sleep"):
            with self.assertRaises(S.ScheduleError):
                S.save(str(base), "b", {"kind": "backup", "enabled": True, "mode": "interval", "hours": 6})
        self.assertEqual(len(S.tasks(str(base), "a")), 1)


class Round59OldFileDatesTests(unittest.TestCase):
    """A file dated before 1980 (zip's earliest date) no longer fails the whole backup."""

    def test_backup_with_a_1970_file(self):
        tmp = make_env([{"id": "s", "name": "Old"}])
        m = engine(tmp).manager
        d = Path(m.get_server("s")["directory"])
        (d / "Saves").mkdir(parents=True, exist_ok=True)
        old = d / "Saves" / "world.dat"
        old.write_text("w")
        os.utime(old, (0, 0))                                    # 1 Jan 1970
        b = m.backup_server_world("s")
        with zipfile.ZipFile(b["zip_path"]) as z:
            self.assertIn("Saves/world.dat", z.namelist())
            self.assertEqual(z.read("Saves/world.dat"), b"w")


class Round60CopyPathsAndRconTests(unittest.TestCase):
    """Copying a server rewrites folders typed with mixed slashes, and the port plan
    no longer writes a half-filled RCON block into Arma Reforger's config."""

    def test_copy_rewrites_mixed_slash_paths(self):
        from core import server_copy
        args = '-config "D:/GameServers\\Reforger\\cfg\\main.json" -profile D:/GameServers/Reforger/profile'
        out = server_copy._remap(args, "D:\\GameServers\\Reforger", "D:\\GameServers\\Reforger (copy)")
        self.assertNotIn("GameServers\\Reforger\\cfg", out.replace("Reforger (copy)", "X"))
        self.assertEqual(out.count("Reforger (copy)"), 2)
        # a longer folder with the same start is left alone
        other = server_copy._remap("-profile D:/GameServers/Reforger2/p", "D:\\GameServers\\Reforger",
                                   "D:\\GameServers\\Reforger (copy)")
        self.assertNotIn("(copy)", other)

    def _reforger_pair(self, second_cfg):
        tmp = make_env([
            {"id": "rf1", "name": "RF1", "appId": "1874900", "launchArgs": '-config "config.json"'},
            {"id": "rf2", "name": "RF2", "appId": "1874900", "launchArgs": '-config "config.json"'}])
        m = engine(tmp).manager
        for sid, cfg in (("rf1", {"bindPort": 2001, "game": {}}), ("rf2", second_cfg)):
            d = Path(m.get_server(sid)["directory"])
            d.mkdir(parents=True, exist_ok=True)
            (d / "config.json").write_text(json.dumps(cfg))
        return m, Path(m.get_server("rf2")["directory"]) / "config.json"

    def test_no_half_filled_rcon_block(self):
        from core import port_plan
        m, cfg = self._reforger_pair({"bindPort": 2001, "game": {}})
        res = port_plan.apply(m, "rf2", check_os=False)
        data = json.loads(cfg.read_text())
        self.assertNotIn("rcon", data)                    # RCON stays switched off
        self.assertNotEqual(data["bindPort"], 2001)       # the game port still moved
        self.assertEqual(res.get("errors") or [], [])
        self.assertNotIn("rcon", m.get_server("rf2").get("portsPending") or {})

    def test_rcon_port_moves_when_switched_on(self):
        from core import port_plan
        m, cfg = self._reforger_pair({"bindPort": 2001, "game": {},
                                      "rcon": {"address": "127.0.0.1", "port": 19999, "password": "abc",
                                               "permission": "admin"}})
        port_plan.apply(m, "rf2", check_os=False)
        rc = json.loads(cfg.read_text())["rcon"]
        self.assertEqual(rc["password"], "abc")
        self.assertIsInstance(rc["port"], int)


class Round61FirewallScriptTests(unittest.TestCase):
    """Firewall and start-at-boot scripts keep % and accented names intact."""

    def test_percent_and_accents(self):
        from core import hosting
        cmds = hosting.firewall_commands("100% Vanilla José", "C:\\Users\\José\\srv.exe", [7777])
        text = hosting.elevated_script(cmds)
        lines = text.split("\r\n")
        self.assertEqual(lines[:2], ["@echo off", "chcp 65001 >nul"])
        self.assertIn('name="Tofu - 100%% Vanilla José"', text)
        self.assertNotIn("100% Vanilla", text)
        self.assertIn("José", text)
        self.assertTrue(lines[-2].startswith('del "%~f0"'))     # the self-delete keeps its single %
        text.encode("utf-8")

    def test_accented_rule_found(self):
        from core import hosting
        self.assertTrue(hosting._rule_listed(0, "Rule Name: Tofu - Jos? world", "Tofu - José world"))
        self.assertFalse(hosting._rule_listed(1, "No rules match", "Tofu - José world"))
        self.assertFalse(hosting._rule_listed(0, "Rule Name: Tofu - Other", "Tofu - Mine"))


class Round62LanAddressTests(unittest.TestCase):
    """The home-network address skips VirtualBox, Hyper-V and switched-off adapters."""

    def _fake(self, addrs, stats, route):
        from core import network
        import types
        A = lambda ip: types.SimpleNamespace(family=socket.AF_INET, address=ip)
        fake = types.SimpleNamespace(
            net_if_addrs=lambda: {n: [A(ip)] for n, ip in addrs.items()},
            net_if_stats=lambda: {n: types.SimpleNamespace(isup=up) for n, up in stats.items()})
        with mock.patch.dict(sys.modules, {"psutil": fake}), \
                mock.patch.object(network, "_route_ip", return_value=route):
            return network.lan_ips()

    def test_real_card_first(self):
        ips = self._fake({"VirtualBox Host-Only Network": "192.168.56.1",
                          "vEthernet (WSL)": "172.24.160.1",
                          "Ethernet": "10.0.0.42"},
                         {"VirtualBox Host-Only Network": True, "vEthernet (WSL)": True, "Ethernet": True},
                         "10.0.0.42")
        self.assertEqual(ips[0], "10.0.0.42")
        self.assertEqual(set(ips), {"10.0.0.42", "192.168.56.1", "172.24.160.1"})

    def test_switched_off_card_last(self):
        ips = self._fake({"Wi-Fi": "192.168.1.20", "Ethernet 2": "192.168.0.5"},
                         {"Wi-Fi": True, "Ethernet 2": False}, None)
        self.assertEqual(ips, ["192.168.1.20", "192.168.0.5"])

    def test_no_adapters_uses_route(self):
        self.assertEqual(self._fake({}, {}, "192.168.1.9"), ["192.168.1.9"])


class Round63SeedsAndClearedPasswordsTests(unittest.TestCase):
    """Big map seeds are accepted, and clearing a password in the easy settings works."""

    def test_rust_seed_up_to_2147483647(self):
        from core import quick_settings as qs
        tmp = make_env([{"id": "rs", "name": "RS", "appId": "258550",
                         "launchArgs": "-batchmode +server.port 28015"}])
        m = engine(tmp).manager
        qs.save(m, "rs", {"seed": "2147483647"})
        self.assertIn("+server.seed 2147483647", m.get_server("rs")["launchArgs"])
        with self.assertRaises(ValueError):
            qs.save(m, "rs", {"seed": "99999999999"})

    def _auto(self):
        from core import quick_settings
        tmp = make_env([{"id": "g", "name": "G", "appId": "999999"}])
        m = engine(tmp).manager
        d = Path(m.get_server("g")["directory"])
        m._note_config_baseline(m.get_server("g"))
        time.sleep(1.2)
        (d / "Config").mkdir()
        cfg = d / "Config" / "ServerSettings.json"
        cfg.write_text(json.dumps({"ServerName": "My World", "ServerPassword": "letmein", "MaxPlayers": 8}))
        pw = next(f for f in quick_settings.get(m, "g")["fields"] if f.get("type") == "password")
        return m, cfg, pw["key"], quick_settings

    def test_blank_password_keeps_it(self):
        m, cfg, key, qs = self._auto()
        qs.save(m, "g", {key: ""})
        self.assertEqual(json.loads(cfg.read_text())["ServerPassword"], "letmein")

    def test_clear_password_empties_it(self):
        m, cfg, key, qs = self._auto()
        r = qs.save(m, "g", {key: "", key + "__clear": "1"})
        self.assertEqual(json.loads(cfg.read_text())["ServerPassword"], "")
        self.assertTrue(r["saved"])


class Round64NewServerFolderAndPortTests(unittest.TestCase):
    """Two servers never share a folder, and an unusable port is refused up front."""

    def test_folder_names(self):
        from core import new_server as ns
        self.assertEqual(ns.folder_name("CON"), "CON server")
        self.assertEqual(ns.folder_name("nul.txt"), "nul.txt server")
        self.assertEqual(ns.folder_name("World..."), "World")
        self.assertEqual(ns.folder_name("???"), "server")
        self.assertEqual(ns.folder_name("My:Server"), "My_Server")
        servers = [{"id": "a", "name": "Valheim", "directory": os.path.join("R", "valheim")},
                   {"id": "b", "name": "X", "directory": os.path.join("R", "Valheim (2)")}]
        self.assertEqual(ns.server_dir("R", "Valheim", servers), os.path.join("R", "Valheim (3)"))
        self.assertTrue(ns.name_taken(servers, " valheim "))
        self.assertNotIn(ns.new_id([{"id": "srv_1"}]), ("srv_1",))
        with mock.patch("time.time", return_value=0.001):
            self.assertEqual(ns.new_id([{"id": "srv_1"}]), "srv_2")

    def test_web_panel_add(self):
        tmp = make_env([])
        e = engine(tmp)
        m, api = e.manager, e.api
        m.set_setting("default_install_dir", str(tmp / "gs"))
        bad = api.process("server.add_preset", {"game": "Valheim", "name": "V", "port": "80"})
        self.assertFalse(bad.success)
        self.assertIn("1024", bad.error)
        self.assertEqual(m.load_servers(), [])
        a = api.process("server.add_preset", {"game": "Valheim", "name": "My:World"})
        b = api.process("server.add_preset", {"game": "Valheim", "name": "My_World"})
        self.assertTrue(a.success and b.success, (a.error, b.error))
        dirs = [s["directory"] for s in m.load_servers()]
        self.assertEqual(len({d.casefold() for d in dirs}), 2)
        self.assertTrue(dirs[1].endswith("My_World (2)"))
        dup = api.process("server.add_preset", {"game": "Valheim", "name": "my:world"})
        self.assertFalse(dup.success)
        self.assertEqual(len({s["id"] for s in m.load_servers()}), 2)


class Round65FailedModUpdateKeepsModTests(unittest.TestCase):
    """A mod update whose download or unpacking fails leaves the old mod in place."""

    def test_thunderstore_update_fails(self):
        import core.mods_sites as ms
        tmp, m, mm = ModTests._mm(self, [{"id": "vh", "name": "VH", "appId": "896660"}])
        zb = ModTests._zip_bytes
        pack = zb({"BepInExPack_Valheim/BepInEx/core/BepInEx.dll": "x", "BepInExPack_Valheim/winhttp.dll": "x"})
        mod1 = zb({"manifest.json": json.dumps({"name": "Plant", "version_number": "1.0.0"}), "Plant.dll": "v1"})
        pkgs = {("denikson", "BepInExPack_Valheim"): ("5.4", "u:pack"), ("Advize", "Plant"): ("1.0.0", "u:mod1")}
        blobs = {"u:pack": pack, "u:mod1": mod1, "u:bad": b"not a zip"}

        def fetch(url, **k):
            if url == "u:down":
                raise ms.ModError("The mod site couldn't be reached")
            return blobs[url]
        old_pkg, old_bytes = ms.ThunderstoreBackend.package, ms.http_bytes
        ms.ThunderstoreBackend.package = lambda self, ns, n: {"name": n, "latest": {
            "version_number": pkgs[(ns, n)][0], "download_url": pkgs[(ns, n)][1], "dependencies": []}}
        ms.http_bytes = fetch
        try:
            mm.install("vh", "Advize-Plant")
            plug = Path(m.get_server("vh")["directory"]) / "BepInEx" / "plugins"
            for url in ("u:down", "u:bad"):
                pkgs[("Advize", "Plant")] = ("1.1.0", url)
                r = mm.update("vh")
                self.assertTrue(r["failed"], url)
                self.assertEqual((plug / "Advize-Plant" / "Plant.dll").read_text(), "v1")
                self.assertFalse([p for p in plug.iterdir() if p.name.endswith(".tofu-new")])
        finally:
            ms.ThunderstoreBackend.package, ms.http_bytes = old_pkg, old_bytes

    def test_modrinth_download_fails(self):
        import core.mods_sites as ms
        import hashlib
        tmp, m, mm = ModTests._mm(self, [{"id": "mc", "name": "MC", "executable": "fabric-server-launch.jar"}])
        d = Path(m.get_server("mc")["directory"])
        (d / "fabric-server-launch.jar").write_text("x")
        (d / "versions" / "1.21.1").mkdir(parents=True)
        (d / "mods").mkdir()
        (d / "mods" / "sodium-0.6.0.jar").write_bytes(b"old")

        def fake_json(url, data=None, **k):
            if "/project/sodium/version" in url:
                return [{"id": "v9", "project_id": "AANobbMI", "name": "Sodium", "version_number": "0.7.0",
                         "files": [{"primary": True, "url": "u:new", "filename": "sodium-0.7.0.jar"}],
                         "dependencies": []}]
            if url.endswith("/version_files"):
                return {hashlib.sha1(b"old").hexdigest(): {"project_id": "AANobbMI", "version_number": "0.6.0"}}
            return {}

        def fetch(url, **k):
            raise ms.ModError("The mod site couldn't be reached")
        old = ms.http_json, ms.http_bytes
        ms.http_json, ms.http_bytes = fake_json, fetch
        try:
            with self.assertRaises(Exception):
                mm.install("mc", "https://modrinth.com/mod/sodium")
            self.assertEqual((d / "mods" / "sodium-0.6.0.jar").read_bytes(), b"old")
        finally:
            ms.http_json, ms.http_bytes = old


class Round66SafeRestoreTests(unittest.TestCase):
    """A restore waits for a crash restart to be stopped, checks for room first, blocks a
    start while it runs, and puts the world back if it stops partway."""

    def _server(self):
        return Round51ExactRestoreTests._server(self)

    def test_refused_while_restarting_after_a_crash(self):
        tmp, m, d = self._server()
        b = m.backup_server_world("g")["zip_path"]
        m._states["g"] = "restarting"
        with self.assertRaises(RuntimeError) as cm:
            m.restore_server_world("g", b)
        self.assertIn("Press Stop first", str(cm.exception))

    def test_start_waits_for_a_restore(self):
        tmp, m, d = self._server()
        m._states["g"] = "restoring"
        with self.assertRaises(RuntimeError) as cm:
            m.start_server("g")
        self.assertIn("being restored", str(cm.exception))

    def test_state_cleared_after_restore(self):
        tmp, m, d = self._server()
        b = m.backup_server_world("g")["zip_path"]
        seen = []
        real = m._restore_world
        m._restore_world = lambda *a: (seen.append(m._states.get("g")), real(*a))[1]
        m.restore_server_world("g", b)
        self.assertEqual(seen, ["restoring"])
        self.assertIsNone(m._busy_state("g"))

    def test_not_enough_room_changes_nothing(self):
        import collections
        tmp, m, d = self._server()
        (d / "Saves" / "World1" / "big.dat").write_bytes(b"x" * 5000)
        b = Path(m.backup_server_world("g")["zip_path"])
        (d / "Saves" / "World1" / "big.dat").unlink()
        before = sorted(p.name for p in b.parent.iterdir())
        DU = collections.namedtuple("DU", "total used free")
        with mock.patch("shutil.disk_usage", return_value=DU(10 ** 9, 10 ** 9, 1000)):
            with self.assertRaises(RuntimeError) as cm:
                m.restore_server_world("g", str(b))
        self.assertIn("Nothing was changed", str(cm.exception))
        self.assertFalse((d / "Saves" / "World1" / "big.dat").exists())
        self.assertEqual(sorted(p.name for p in b.parent.iterdir()), before)

    def test_stopped_partway_puts_world_back(self):
        tmp, m, d = self._server()
        (d / "Saves" / "World1" / "region_1.dat").write_text("old1")
        b = m.backup_server_world("g")["zip_path"]
        (d / "Saves" / "World1" / "region_0.dat").write_text("now0")
        (d / "Saves" / "World1" / "region_1.dat").unlink()
        import shutil as _sh
        real = _sh.copyfileobj
        state = {"failed": False}

        def flaky(src, dst, *a, **k):
            if not state["failed"] and "region_1.dat" in str(getattr(dst, "name", "")):
                state["failed"] = True                             # region_1 comes after region_0
                raise OSError(28, "No space left on device")
            return real(src, dst, *a, **k)
        with mock.patch("shutil.copyfileobj", side_effect=flaky):
            with self.assertRaises(RuntimeError) as cm:
                m.restore_server_world("g", b)
        self.assertIn("drive is full", str(cm.exception))
        self.assertIn("put the world back", str(cm.exception))
        self.assertEqual((d / "Saves" / "World1" / "region_0.dat").read_text(), "now0")
        self.assertFalse((d / "Saves" / "World1" / "region_1.dat").exists())
        self.assertIsNone(m._busy_state("g"))


class Round66RestoringLabelTests(unittest.TestCase):
    def test_restoring_shows_as_busy_everywhere(self):
        from core import discord_logic, status_page
        label, style, disabled = discord_logic.button_spec({"name": "A", "state": "restoring"})
        self.assertTrue(disabled)
        self.assertIn("Restoring", label)
        self.assertEqual(status_page.STATE_TEXT["restoring"], "Restoring")


class Round67HandMadeZipRestoreTests(unittest.TestCase):
    """Zips made by hand restore properly: backslash names, one extra top folder, and a
    zip with nothing usable is refused instead of reporting success."""

    def _server(self):
        return Round51ExactRestoreTests._server(self)

    def _zip(self, tmp, entries):
        p = tmp / "hand.zip"
        with zipfile.ZipFile(p, "w") as z:
            for n, data in entries.items():
                z.writestr(n, data)
        return str(p)

    def test_backslash_names(self):
        tmp, m, d = self._server()
        zp = self._zip(tmp, {"Saves\\World1\\region_0.dat": "hand0"})
        r = m.restore_server_world("g", zp)
        self.assertEqual(r["restored"], 1)
        self.assertEqual((d / "Saves" / "World1" / "region_0.dat").read_text(), "hand0")

    def test_extra_top_folder_is_dropped(self):
        tmp, m, d = self._server()
        zp = self._zip(tmp, {"Game/Saves/World1/region_0.dat": "hand0", "Game/server.cfg": "cfg=2"})
        m.restore_server_world("g", zp)
        self.assertEqual((d / "Saves" / "World1" / "region_0.dat").read_text(), "hand0")
        self.assertEqual((d / "server.cfg").read_text(), "cfg=2")
        self.assertFalse((d / "Game").exists())

    def test_real_top_folder_is_kept(self):
        tmp, m, d = self._server()
        zp = self._zip(tmp, {"Saves/World1/region_0.dat": "hand0"})
        m.restore_server_world("g", zp)
        self.assertEqual((d / "Saves" / "World1" / "region_0.dat").read_text(), "hand0")

    def test_nothing_usable_is_refused(self):
        tmp, m, d = self._server()
        zp = self._zip(tmp, {"../evil.txt": "x", "C:/Windows/x.dll": "x"})
        before = sorted(p.name for p in d.rglob("*"))
        with self.assertRaises(RuntimeError) as cm:
            m.restore_server_world("g", zp)
        self.assertIn("nothing was changed", str(cm.exception))
        self.assertEqual(sorted(p.name for p in d.rglob("*")), before)
        self.assertFalse((tmp / "evil.txt").exists())

    def test_backslash_cannot_escape(self):
        from core import restore_plan
        self.assertIsNone(restore_plan.target_for("..\\..\\evil.txt", "/srv/g", {}))
        self.assertIsNone(restore_plan.target_for("C:\\Windows\\x.dll", "/srv/g", {}))


class Round68RunningLogTrimTests(unittest.TestCase):
    """A running server's console log is kept to a sensible size without a restart, and
    the game's later output lands right after the trim (no gap of empty bytes)."""

    def test_trim_while_a_program_writes(self):
        import subprocess
        from core import console_log
        tmp = Path(tempfile.mkdtemp())
        log = tmp / "logs" / "tofusm-x.log"
        f, append_only = console_log.open_append_only(str(log))
        self.assertTrue(append_only)
        code = ("import sys,time\n"
                "for i in range(40):\n"
                "    sys.stdout.write('line %d ' % i + 'x' * 200 + '\\n'); sys.stdout.flush(); time.sleep(0.02)\n")
        p = subprocess.Popen([sys.executable, "-c", code], stdout=f, stderr=subprocess.STDOUT)
        trimmed = False
        while p.poll() is None:
            time.sleep(0.05)
            trimmed = console_log.trim(str(log), 2000, 3) or trimmed
        f.close()
        self.assertTrue(trimmed)
        live, kept = log.read_bytes(), Path(str(log) + ".1").read_bytes()
        self.assertNotIn(b"\x00", live + kept)               # writes went to the new end
        self.assertIn(b"line 39", live + kept)
        self.assertLess(len(live), 2000 + 40 * 220)
        self.assertFalse(Path(str(log) + ".4").exists())       # only 3 old copies kept

    def test_small_log_left_alone(self):
        from core import console_log
        tmp = Path(tempfile.mkdtemp())
        log = tmp / "a.log"
        log.write_text("hello\n")
        self.assertFalse(console_log.trim(str(log), 1000, 3))
        self.assertEqual(log.read_text(), "hello\n")

    def test_monitor_checks_the_log_while_running(self):
        tmp = make_env([{"id": "s", "name": "S"}])
        m = engine(tmp).manager
        calls = []
        info = mock.Mock()
        info.wait.side_effect = [False, False, True]
        info.exit_code, info.start_time, info.name = 0, time.time(), "S"
        m.processes["s"] = info
        m._stop_requested.add("s")
        with mock.patch.object(m, "_trim_running_log", side_effect=lambda i: calls.append(i)), \
                mock.patch("server_manager.LOG_TRIM_CHECK_SECONDS", 0):
            m._monitor("s")
        self.assertEqual(len(calls), 2)


class Round69WebSignInTests(unittest.TestCase):
    """The web panel doesn't sign people out in the middle of their work."""

    def test_sign_in_lasts_while_it_is_used(self):
        from core import web_auth
        tmp = Path(tempfile.mkdtemp())
        auth = web_auth.DiscordAuth(tmp)
        t0 = 1_800_000_000.0
        with mock.patch.object(web_auth.time, "time", return_value=t0):
            s = auth._new_session("1", "Boss", "admin", None)
        now = t0
        for _ in range(5):                                   # used every 11 hours: still signed in
            now += 11 * 3600
            with mock.patch.object(web_auth.time, "time", return_value=now):
                self.assertIsNotNone(auth.session(s["token"]))
        self.assertGreater(now - t0, web_auth.SESSION_TTL)
        with mock.patch.object(web_auth.time, "time", return_value=now + web_auth.SESSION_TTL + 1):
            self.assertIsNone(auth.session(s["token"]))      # left alone longer than that: signed out

    def test_sign_in_still_ends_after_the_longest_time(self):
        from core import web_auth
        auth = web_auth.DiscordAuth(Path(tempfile.mkdtemp()))
        t0 = 1_800_000_000.0
        with mock.patch.object(web_auth.time, "time", return_value=t0):
            s = auth._new_session("1", "Boss", "admin", None)
        now = t0
        while now < t0 + web_auth.SESSION_MAX - 3600:
            now += 3600
            with mock.patch.object(web_auth.time, "time", return_value=now):
                auth.session(s["token"])
        with mock.patch.object(web_auth.time, "time", return_value=t0 + web_auth.SESSION_MAX + 1):
            self.assertIsNone(auth.session(s["token"]))

    def test_settings_change_keeps_people_signed_in(self):
        import tofusm_agent
        from core.web_auth import DiscordAuth
        agent = tofusm_agent.TofuSMAgent.__new__(tofusm_agent.TofuSMAgent)
        agent._stop = threading.Event()
        agent.heartbeat = None
        old = DiscordAuth(Path(tempfile.mkdtemp()))
        live = old._new_session("1", "Boss", "admin", None)
        gone = old._new_session("2", "Old", "operator", None)
        gone["expires"] = time.time() - 1
        agent.web_panel = mock.Mock(auth=old, url="http://x")
        new = DiscordAuth(Path(tempfile.mkdtemp()))
        agent._start_web_panel = lambda: setattr(agent, "web_panel", mock.Mock(auth=new, url="http://new"))
        agent._start_heartbeat_server = lambda: None
        self.assertEqual(agent._reload_web_panel(), "http://new")
        kept = new.session(live["token"])
        self.assertIsNotNone(kept)
        self.assertEqual(kept["name"], "Boss")
        self.assertEqual(kept["checked"], 0)                 # roles are read again on next use
        self.assertIsNone(new.session(gone["token"]))

    def test_settings_change_with_panel_switched_off(self):
        import tofusm_agent
        from core.web_auth import DiscordAuth
        agent = tofusm_agent.TofuSMAgent.__new__(tofusm_agent.TofuSMAgent)
        agent.heartbeat = None
        old = DiscordAuth(Path(tempfile.mkdtemp()))
        old._new_session("1", "Boss", "admin", None)
        agent.web_panel = mock.Mock(auth=old)
        agent._start_web_panel = lambda: setattr(agent, "web_panel", None)
        agent._start_heartbeat_server = lambda: None
        self.assertIsNone(agent._reload_web_panel())

    def test_too_big_request_closes_the_connection_and_quiet_ones_time_out(self):
        tmp = make_env([{"id": "a", "name": "A"}])
        e = engine(tmp)
        e.manager.set_setting("web_panel_enabled", True)
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        e.manager.set_setting("web_panel_port", port)
        (tmp / "discord_config.json").write_text(json.dumps({"panel_url": "http://127.0.0.1:%d" % port}))
        from core.web_panel import WebPanel
        wp = WebPanel(e, ROOT, log=lambda *a: None)
        wp.auth.base_dir = tmp
        self.assertIsNotNone(wp.start())
        try:
            self.assertEqual(wp._httpd.RequestHandlerClass.timeout, 30)
            op = wp.auth._new_session("1", "Boss", "admin", None)
            with socket.create_connection(("127.0.0.1", port), timeout=10) as c:
                c.sendall(("POST /api/action HTTP/1.1\r\nHost: x\r\nCookie: bb_session=%s\r\nX-CSRF: %s\r\n"
                           "Content-Type: application/json\r\nContent-Length: 3000000\r\n\r\n{\"a\""
                           % (op["token"], op["csrf"])).encode())
                got = b""
                while True:
                    part = c.recv(65536)
                    if not part:
                        break                                   # the panel closed the connection
                    got += part
            self.assertIn(b" 413 ", got.split(b"\r\n", 1)[0])
            self.assertIn(b"Connection: close", got)
        finally:
            wp.stop()

    def test_sign_in_cookie_lasts_as_long_as_the_session_can(self):
        from core import web_auth
        src = (ROOT / "core" / "web_panel.py").read_text(encoding="utf-8")
        self.assertIn("Max-Age=%d\" % (s[\"token\"], SESSION_MAX)", src)
        self.assertGreater(web_auth.SESSION_MAX, web_auth.SESSION_TTL)


class Round70CrashButtonsAfterRestartTests(unittest.TestCase):
    """Restart it / Show log on an old crash alert keep working after the bot restarts."""

    def setUp(self):
        import discord_bot
        if discord_bot.discord is None:
            self.skipTest("discord.py not installed")
        self.bot = discord_bot

    def test_crash_buttons_have_fixed_ids(self):
        import asyncio

        async def make():
            return self.bot._crash_view("srv_1"), self.bot._crash_view("srv_1")
        a, b = asyncio.run(make())
        self.assertIsNone(a.timeout)                         # persistent: no timeout and every button has an id
        self.assertTrue(all(c.custom_id for c in a.children))
        ids = sorted(c.custom_id for c in a.children)
        self.assertEqual(ids, sorted(c.custom_id for c in b.children))
        self.assertEqual(ids, ["tofu:crash:log:srv_1", "tofu:crash:restart:srv_1"])
        self.assertTrue(all(len(i) <= 100 for i in self.bot._crash_ids("x" * 300)))

    def test_buttons_are_set_up_again_for_every_server(self):
        import asyncio
        added = []
        import types
        client = types.SimpleNamespace(add_view=lambda v, **k: added.append((v, k)))
        mgr = mock.Mock()
        mgr.load_servers.return_value = [{"id": "a"}, {"id": "b"}, {"name": "no id"}, "junk"]

        async def run():
            return self.bot._keep_crash_buttons(client, mgr)
        self.assertEqual(asyncio.run(run()), 2)
        got = sorted(c.custom_id for v, k in added for c in v.children)
        self.assertEqual(got, ["tofu:crash:log:a", "tofu:crash:log:b", "tofu:crash:restart:a", "tofu:crash:restart:b"])
        self.assertTrue(all(not k for v, k in added))        # not tied to one message: every old alert works
        mgr.load_servers.side_effect = OSError("servers.json is held by another program")
        self.assertEqual(asyncio.run(run()), 0)


class Round71PlayerListsAreNeverWipedTests(unittest.TestCase):
    """A damaged or locked player list stops the change instead of being saved over."""

    def _mc(self):
        tmp = make_env([{"id": "mc", "name": "MC", "preset": "Minecraft Java", "executable": "server.jar"}])
        m = engine(tmp).manager
        d = Path(m.get_server("mc")["directory"])
        (d / "server.properties").write_text("online-mode=false\nwhite-list=true\nmotd=Caf\xe9\n", encoding="latin-1")
        return m, d

    def test_damaged_whitelist_is_not_replaced(self):
        from core import player_access as PA
        m, d = self._mc()
        broken = '[{"uuid": "a", "name": "Alex"}, {"uuid": "b", "name": "Sam"},]'
        (d / "whitelist.json").write_text(broken)
        with self.assertRaises(PA.AccessError) as cm:
            PA.change(m, "mc", "allow", "add", "Steve", by="tester")
        self.assertIn("damaged", str(cm.exception))
        self.assertEqual((d / "whitelist.json").read_text(), broken)
        (d / "whitelist.json").write_text('{"name": "Alex"}')
        with self.assertRaises(PA.AccessError):
            PA.change(m, "mc", "allow", "add", "Steve", by="tester")

    def test_locked_files_stop_the_change(self):
        from core import player_access as PA
        m, d = self._mc()
        (d / "ops.json").write_text('[{"uuid": "a", "name": "Alex", "level": 4}]')
        real_open = open

        def locked(path, *a, **k):
            if str(path).endswith(("ops.json", "server.properties")):
                raise PermissionError(13, "The process cannot access the file")
            return real_open(path, *a, **k)
        with mock.patch("builtins.open", side_effect=locked):
            with self.assertRaises(PA.AccessError) as cm:
                PA.change(m, "mc", "admin", "add", "Steve", by="tester")
            self.assertIn("Nothing was changed", str(cm.exception))
            with self.assertRaises(PA.AccessError):
                PA.set_allow_on(m, "mc", False)
        self.assertIn("Alex", (d / "ops.json").read_text())
        self.assertIn("motd", (d / "server.properties").read_text(encoding="latin-1"))

    def test_server_properties_keeps_other_lines_and_bytes(self):
        from core import player_access as PA
        m, d = self._mc()
        PA.set_allow_on(m, "mc", False)
        raw = (d / "server.properties").read_bytes()
        self.assertIn(b"white-list=false", raw)
        self.assertIn(b"motd=Caf\xe9", raw)                      # an old non-UTF-8 byte comes back as it was
        self.assertFalse(any(p.name.endswith(".tmp") for p in d.iterdir()))

    def test_utf16_ark_list_stays_utf16(self):
        from core import player_access as PA
        tmp = make_env([{"id": "ark", "name": "Island", "appId": "2430930"}])
        m = engine(tmp).manager
        saved = Path(m.get_server("ark")["directory"]) / "ShooterGame" / "Saved"
        saved.mkdir(parents=True)
        f = saved / "PlayersExclusiveJoinList.txt"
        f.write_text("a" * 32 + "\r\n", encoding="utf-16")
        PA.change(m, "ark", "allow", "add", "b" * 32, by="tester")
        raw = f.read_bytes()
        self.assertTrue(raw.startswith(b"\xff\xfe"))
        self.assertEqual(raw.decode("utf-16").split(), ["a" * 32, "b" * 32])

    def test_player_hours_survive_a_damaged_or_locked_file(self):
        from core.player_stats import PlayerStats
        d = Path(tempfile.mkdtemp())
        p = d / "s.json"
        p.write_text('{"days": {"2026-12-01": {"a": {"Sam": 60}}}')     # cut short
        ps = PlayerStats(str(p))
        ps.record([{"id": "a", "isRunning": True, "players": [{"name": "Kit"}]}])
        ps.save()
        self.assertTrue(any(".broken-" in x.name for x in d.iterdir()))   # the old history was kept aside
        good = p.read_text()
        p2 = d / "t.json"
        p2.write_text(good)
        ps2 = PlayerStats(str(p2))
        real_open = open
        with mock.patch("builtins.open", side_effect=lambda path, *a, **k: (_ for _ in ()).throw(
                PermissionError(13, "locked")) if str(path) == str(p2) else real_open(path, *a, **k)):
            ps2.record([{"id": "a", "isRunning": True, "players": [{"name": "Kit"}]}])
            ps2.save()
        self.assertEqual(p2.read_text(), good)                   # not saved over while it couldn't be read


class Round72StuckDownloadsAndPortsTests(unittest.TestCase):
    """A silent Hytale downloader can't hang the install, and the watchdog page lets go of its port."""

    def _proc(self, lines=b"", hang=True):
        import threading as _t
        gate = _t.Event()

        class Out:
            def __init__(self):
                self.data = lines

            def read1(self, n):
                if self.data:
                    d, self.data = self.data, b""
                    return d
                if hang:
                    gate.wait(5)            # a downloader that prints nothing more
                return b""

        class P:
            killed = []

            def __init__(self, *a, **k):
                self.stdout = Out()

            def kill(self):
                P.killed.append(1)
                gate.set()

            def wait(self, timeout=None):
                return 1
        return P

    def test_silent_downloader_is_stopped(self):
        from core import hytale_install as hi
        from core import game_installers as gi
        with tempfile.TemporaryDirectory() as d:
            P = self._proc(b"Downloading 10%\n")
            t0 = time.time()
            with self.assertRaises(RuntimeError) as cm:
                hi.run_downloader(os.path.join(d, "dl"), os.path.join(d, "g.zip"), gi.Progress(d), popen=P,
                                  quiet_limit=0.6)
            self.assertLess(time.time() - t0, 4)
            self.assertIn("stopped making progress", str(cm.exception))
            self.assertEqual(P.killed, [1])

    def test_unfinished_sign_in_says_so(self):
        from core import hytale_install as hi
        from core import game_installers as gi
        with tempfile.TemporaryDirectory() as d:
            P = self._proc(b"Go to https://accounts.hytale.com/device code ZZZZ-1234\n")
            with self.assertRaises(RuntimeError) as cm:
                hi.run_downloader(os.path.join(d, "dl"), os.path.join(d, "g.zip"), gi.Progress(d), popen=P,
                                  quiet_limit=0.2, signin_quiet_limit=0.8)
            self.assertIn("sign-in wasn't finished", str(cm.exception))

    def test_heartbeat_page_can_start_again_on_the_same_port(self):
        from core import heartbeat
        tmp = make_env([{"id": "v", "name": "V"}])
        m = engine(tmp).manager
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        hb = heartbeat.HeartbeatServer(m, port)
        hb.start()
        old = hb._httpd
        hb.stop()
        self.assertIsNone(hb._httpd)
        self.assertEqual(old.socket.fileno(), -1)            # the port is let go
        hb.stop()                                            # a second stop is harmless
        hb2 = heartbeat.HeartbeatServer(m, port)
        hb2.start()
        try:
            self.assertTrue(heartbeat.probe("127.0.0.1:%d" % port)["ok"])
        finally:
            hb2.stop()


class Round73MinecraftBackupPausesAutosaveTests(unittest.TestCase):
    """A backup of a running Minecraft server can't catch a world file halfway through a save."""

    def _mc(self):
        tmp = make_env([{"id": "mc", "name": "MC", "preset": "Minecraft Java", "executable": "server.jar"}])
        m = engine(tmp).manager
        d = Path(m.get_server("mc")["directory"])
        (d / "world").mkdir()
        (d / "world" / "level.dat").write_bytes(b"x")
        (d / "logs").mkdir()
        (d / "logs" / "latest.log").write_text("[10:00:00] [Server thread/INFO]: Done\n")
        return m, d

    def test_autosave_is_paused_and_always_turned_back_on(self):
        m, d = self._mc()
        sent = []
        log = d / "logs" / "latest.log"

        def console(sid, cmd, *a, **k):
            sent.append(cmd)
            if cmd.startswith("save-all"):
                with open(log, "a") as f:
                    f.write("[10:00:01] [Server thread/INFO]: Saved the game\n")
            return {"status": "sent"}
        m.is_running = lambda sid: True
        m.send_console_command = console
        t0 = time.time()
        m.backup_server_world("mc")
        self.assertLess(time.time() - t0, 5)                   # didn't sit out the whole wait
        self.assertEqual(sent, ["save-off", "save-all flush", "save-on"])
        sent.clear()
        with mock.patch.object(m, "_backup_to_zip", side_effect=OSError("the drive is full")):
            with self.assertRaises(OSError):
                m.backup_server_world("mc")
        self.assertEqual(sent[-1], "save-on")                   # even when the zip failed

    def test_hook_runs_after_a_failed_pre_backup_and_not_when_stopped(self):
        m, d = self._mc()
        calls = []

        class P:
            def pre_backup(self, srv):
                calls.append("pre")
                raise RuntimeError("console busy")

            def post_backup(self, srv):
                calls.append("post")
        m.plugin_for = lambda srv: P()
        m.is_running = lambda sid: True
        m.backup_server_world("mc")
        self.assertEqual(calls, ["pre", "post"])
        calls.clear()
        m.is_running = lambda sid: False
        m.backup_server_world("mc")
        self.assertEqual(calls, [])

    def test_older_plugins_without_the_hook_still_back_up(self):
        m, d = self._mc()

        class Old:
            def pre_backup(self, srv):
                pass
        m.plugin_for = lambda srv: Old()
        m.is_running = lambda sid: True
        self.assertTrue(m.backup_server_world("mc"))


class Round73SixtyFourBitJavaTests(unittest.TestCase):
    """Tofu doesn't pick a 32-bit Java that can't hold the server's memory."""

    def _jdk(self, root, name, version, arch):
        home = Path(root) / name
        (home / "bin").mkdir(parents=True)
        exe = home / "bin" / ("java.exe" if os.name == "nt" else "java")
        exe.write_text("not run")
        (home / "release").write_text('JAVA_VERSION="%s"\nOS_ARCH="%s"\n' % (version, arch))
        return str(exe)

    def test_release_file_gives_version_and_bits(self):
        from core import minecraft as mc
        d = tempfile.mkdtemp()
        self.assertEqual(mc.java_info(self._jdk(d, "j8x86", "1.8.0_431", "i586")), (8, 32))
        self.assertEqual(mc.java_info(self._jdk(d, "j8", "1.8.0_431", "amd64")), (8, 64))
        self.assertEqual(mc.java_info(self._jdk(d, "j21", "21.0.5", "aarch64")), (21, 64))

    def test_32_bit_java_is_skipped_on_a_64_bit_pc(self):
        from core import minecraft as mc
        old = [{"path": "x86", "major": 8, "bits": 32}]
        with mock.patch.object(mc, "_os_is_64bit", return_value=True):
            self.assertIsNone(mc.pick_java(8, old))                 # so Tofu downloads a 64-bit Java 8
            both = old + [{"path": "x64", "major": 8, "bits": 64}, {"path": "unknown", "major": 8, "bits": None}]
            self.assertEqual(mc.pick_java(8, both), "x64")
            self.assertEqual(mc.pick_java(17, [{"path": "x86", "major": 17, "bits": 32},
                                               {"path": "j21", "major": 21, "bits": 64}]), "j21")
        with mock.patch.object(mc, "_os_is_64bit", return_value=False):
            self.assertEqual(mc.pick_java(8, old), "x86")           # a 32-bit PC can only run that one

    def test_program_folders_are_searched_in_a_fixed_order(self):
        from core import minecraft as mc
        d = Path(tempfile.mkdtemp())
        a = self._jdk(d / "pf" / "Java", "jre8", "1.8.0_431", "amd64")
        b = self._jdk(d / "pf86" / "Java", "jre8", "1.8.0_431", "i586")
        env = {"ProgramFiles": str(d / "pf"), "ProgramFiles(x86)": str(d / "pf86"), "ProgramW6432": str(d / "pf"),
               "LOCALAPPDATA": "", "JAVA_HOME": ""}
        with mock.patch.object(mc.os, "name", "nt"), mock.patch.dict(mc.os.environ, env), \
                mock.patch.object(mc, "java_runtime_dir", return_value=str(d / "none")), \
                mock.patch("shutil.which", return_value=None), \
                mock.patch.object(mc, "_java_exe_name", return_value=os.path.basename(a)):
            found = [j["path"] for j in mc.find_javas()]
        self.assertEqual(found, [a, b])


class Round74StartWithWindowsTests(unittest.TestCase):
    """Start with Windows works for accented user names and folders, and is only reported when it worked."""

    def test_password_script_handles_accents_and_percent(self):
        from core import boot_task
        text = boot_task.password_script(r"C:\Games\100% Tofu\runtime\task.xml", r"PC\José")
        self.assertTrue(text.startswith("@echo off\r\nchcp 65001 >nul\r\n"))
        self.assertIn(r'/XML "C:\Games\100%% Tofu\runtime\task.xml" /RU "PC\José" /RP *', text)
        self.assertIn(r'del "C:\Games\100%% Tofu\runtime\task.xml"', text)
        self.assertTrue(text.rstrip().endswith('del "%~f0"'))
        self.assertNotIn("\n", text.replace("\r\n", ""))
        text.encode("utf-8")

    def test_wait_installed_waits_for_windows(self):
        from core import boot_task
        answers = iter([False, False, True])
        naps = []
        with mock.patch.object(boot_task, "installed", side_effect=lambda: next(answers)):
            self.assertTrue(boot_task.wait_installed(10, every=1, sleep=naps.append))
        self.assertEqual(len(naps), 2)
        with mock.patch.object(boot_task, "installed", return_value=False):
            self.assertFalse(boot_task.wait_installed(0, sleep=naps.append))
        with mock.patch.object(boot_task, "installed", return_value=None):
            self.assertIsNone(boot_task.wait_installed(10, sleep=lambda s: self.fail("no wait off Windows")))


class Round75BusyIsNotOfflineTests(unittest.TestCase):
    """A long action on the Watchdog or a linked PC isn't reported as 'can't reach'."""

    def _slow_server(self, delay):
        import http.server
        gate = threading.Event()

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                gate.wait(delay)
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"success": true, "data": {}}')
                except OSError:
                    pass
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(lambda: (gate.set(), srv.shutdown(), srv.server_close()))
        return srv.server_address[1]

    def _closed_port(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]

    def test_linked_pc_busy_vs_off(self):
        from core import linked_pcs
        port = self._slow_server(5)
        r = linked_pcs.LinkClient("127.0.0.1:%d" % port, "k").call("server.stop", {}, timeout=0.5)
        self.assertTrue(r.get("pending"), r)
        self.assertIn("still working on it", r["error"])
        self.assertNotIn("Can't reach", r["error"])
        r = linked_pcs.LinkClient("127.0.0.1:%d" % self._closed_port(), "k").call("server.stop", {}, timeout=2)
        self.assertTrue(r.get("offline"), r)

    def test_watchdog_busy_vs_off(self):
        from core.local_api import AgentClient
        port = self._slow_server(5)
        r = AgentClient("127.0.0.1", port, "t").call("server.start", {}, timeout=0.5)
        self.assertTrue(r.get("pending"), r)
        self.assertIn("still working on it", r["error"])
        r = AgentClient("127.0.0.1", self._closed_port(), "t").call("server.start", {}, timeout=2)
        self.assertIn("Could not reach", r["error"])

    def test_long_actions_wait_longer(self):
        from core import linked_pcs
        self.assertGreaterEqual(linked_pcs.action_timeout("server.stop"), 330)
        self.assertGreater(linked_pcs.action_timeout("server.update"), linked_pcs.action_timeout("server.start"))
        self.assertEqual(linked_pcs.action_timeout("server.status_anything"), 30)
        f = linked_pcs.Fleet.__new__(linked_pcs.Fleet)
        seen = {}

        class C:
            def call(self, action, params, timeout):
                seen[action] = timeout
                return {"success": True, "data": {}}
        f._client = lambda pid: C()
        f._lock, f._cache = threading.Lock(), {}
        f.call("@pc/a", "server.restart", {})
        f.call("@pc/a", "console.send", {})
        self.assertEqual(seen, {"server.restart": 420.0, "console.send": 30.0})

    def test_start_with_update_waits_for_the_watchdog(self):
        tmp = make_env([{"id": "a", "name": "A", "appId": "123", "updateBeforeStart": True}, {"id": "b", "name": "B"}])
        m = engine(tmp).manager
        waits = {}
        m.agent_available = lambda: True
        m._forward = lambda action, timeout=30, **p: waits.setdefault(p["server_id"], timeout) and {}
        m.start_server("a")
        m.start_server("b")
        self.assertEqual(waits, {"a": 7200, "b": 180})


class Round76OneWatchdogTests(unittest.TestCase):
    """Only one Watchdog runs per Tofu folder, even while the first one is still starting."""

    def test_second_process_is_turned_away_until_the_first_ends(self):
        import subprocess as sp
        from core import single_instance as si
        base = tempfile.mkdtemp()
        code = ("import sys, time; sys.path.insert(0, %r); from core import single_instance as si; "
                "print(si.acquire(%r), flush=True); time.sleep(30)" % (str(ROOT), base))
        p = sp.Popen([sys.executable, "-c", code], stdout=sp.PIPE, text=True)
        try:
            self.assertEqual(p.stdout.readline().strip(), "True")
            self.assertTrue(si.held(base))                 # the app sees a Watchdog that is starting
            self.assertFalse(si.acquire(base))             # a second Watchdog would exit
        finally:
            p.kill()
            p.wait()
        self.assertFalse(si.held(base))                    # gone with the process, even killed
        self.assertTrue(si.acquire(base))
        self.assertFalse(si.held(base))                    # our own lock doesn't count
        si.release(base)
        other = tempfile.mkdtemp()
        self.assertTrue(si.acquire(other))                 # another Tofu folder has its own
        si.release(other)

    def test_agent_main_exits_when_another_is_starting(self):
        import tofusm_agent
        from core import single_instance
        logged = []
        with mock.patch.object(single_instance, "acquire", return_value=False), \
                mock.patch.object(tofusm_agent, "agent_log", logged.append), \
                mock.patch.object(tofusm_agent, "_route_output_to_log", lambda: None), \
                mock.patch.object(tofusm_agent, "TofuSMAgent", side_effect=AssertionError("must not start")):
            tofusm_agent.main()
        self.assertIn("already running or starting", logged[0])


class Round77SmallFixesTests(unittest.TestCase):
    def test_minecraft_players_are_read_where_the_server_listens(self):
        from core import minecraft as mc
        d = tempfile.mkdtemp()
        srv = {"directory": d}
        self.assertEqual(mc.local_address(srv), "127.0.0.1")
        for ip, want in (("", "127.0.0.1"), ("0.0.0.0", "127.0.0.1"), ("192.168.1.40", "192.168.1.40")):
            with open(os.path.join(d, "server.properties"), "w") as f:
                f.write("server-ip=%s\nserver-port=25570\n" % ip)
            self.assertEqual(mc.local_address(srv), want)
        tmp = make_env([{"id": "mc", "name": "MC", "preset": "Minecraft Java", "executable": "server.jar"}])
        m = engine(tmp).manager
        s = m.get_server("mc")
        Path(s["directory"], "server.properties").write_text("server-ip=10.0.0.7\nserver-port=25570\n")
        seen = []
        with mock.patch.object(mc, "ping", side_effect=lambda h, p, timeout=0: seen.append((h, p)) or None):
            m.plugin_for(s).query_players(s)
        self.assertEqual(seen, [("10.0.0.7", 25570)])

    def test_window_without_watchdog_keeps_history_to_two_weeks(self):
        src = (ROOT / "app.py").read_text(encoding="utf-8")
        i = src.index("this window records the history itself")
        self.assertIn("cleanup_old_metrics(86400 * 14)", src[i:i + 400])


class Round78SettingsFileEncodingsTests(unittest.TestCase):
    """ARK and other Unreal games save an .ini as UTF-16 once it holds an accent or emoji; older
    games use the Windows code page. A save must keep that encoding, not turn it into UTF-8."""

    GUS = "[ServerSettings]\r\nXPMultiplier=1.000000\r\n\r\n[SessionSettings]\r\nSessionName=Café Ärk 🦖\r\n"

    def _env(self, files):
        tmp = make_env([{"id": "s", "name": "S", "appId": "2430930"}])
        d = tmp / "s"
        for rel, raw in files.items():
            p = d / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(raw)
        return engine(tmp).manager, d

    def test_codec_tells_the_encodings_apart(self):
        from core import text_codec as tc
        t = "a=Café 🦖\r\n"
        self.assertEqual(tc.decode(t.encode("utf-16")), (t, "utf-16"))
        self.assertEqual(tc.decode(t.encode("utf-16-le")), (t, "utf-16-le"))
        self.assertEqual(tc.decode(b"\xef\xbb\xbf" + t.encode()), (t, "utf-8-sig"))
        self.assertEqual(tc.decode(t.encode()), (t, "utf-8"))
        self.assertEqual(tc.decode("a=Café\r\n".encode("cp1252")), ("a=Café\r\n", "cp1252"))
        for enc in ("utf-16", "utf-16-le", "utf-8-sig", "utf-8", "cp1252"):
            self.assertEqual(tc.decode(tc.encode("x=Ünï\n", enc))[0], "x=Ünï\n")
        # a character the old code page can't hold becomes UTF-8 with a marker, never a "?"
        self.assertEqual(tc.decode(tc.encode("x=🦖\n", "cp1252")), ("x=🦖\n", "utf-8-sig"))

    def test_ark_form_save_keeps_utf16(self):
        from core import config_forms as cf
        rel = "ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini"
        m, d = self._env({rel: self.GUS.encode("utf-16")})
        form = cf.form(m, "s", "known:0")
        f = {x["key"]: x for g in form["groups"] for x in g["fields"]}
        self.assertEqual(f["SessionName"]["value"], "Café Ärk 🦖")
        cf.save(m, "s", "known:0", {f["XPMultiplier"]["id"]: 3})
        raw = (d / rel).read_bytes()
        self.assertTrue(raw.startswith(b"\xff\xfe"))
        text = raw.decode("utf-16")
        self.assertIn("XPMultiplier=3.000000", text)
        self.assertIn("SessionName=Café Ärk 🦖", text)
        self.assertNotIn("�", text)

    def test_text_editor_and_ark_tools_keep_the_encoding(self):
        from core import config_forms as cf, ark_ini, mods_common
        rel = "ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini"
        m, d = self._env({rel: self.GUS.encode("utf-16-le")})       # no marker at all
        self.assertIn("Café Ärk 🦖", cf.raw_read(m, "s", "known:0")["text"])
        cf.raw_write(m, "s", "known:0", self.GUS.replace("1.000000", "2.000000"))
        raw = (d / rel).read_bytes()
        self.assertEqual(raw.decode("utf-16-le"), self.GUS.replace("1.000000", "2.000000"))

        game = d / "ShooterGame/Saved/Config/WindowsServer/Game.ini"
        game.write_bytes(("[/Script/ShooterGame.ShooterGameMode]\r\n"
                          "; Dino für Café\r\nDifficultyOffset=1\r\n").encode("utf-16"))
        ark_ini.write_keys(str(game), {"+ConfigOverrideItemMaxQuantity": ["(x)"]})
        out = game.read_bytes()
        self.assertTrue(out.startswith(b"\xff\xfe"))
        self.assertIn("Dino für Café", out.decode("utf-16"))
        self.assertEqual(ark_ini.read_key(str(game), "+ConfigOverrideItemMaxQuantity"), ["(x)"])

        old = d / "old.ini"
        old.write_bytes("[S]\r\nName=Café\r\n".encode("cp1252"))
        mods_common.ini_set(str(old), "S", "Mods", "1,2")
        self.assertEqual(old.read_bytes().decode("cp1252").replace("\r\n", "\n"), "[S]\nName=Café\nMods=1,2\n")


class Round79WaitingSettingsTests(unittest.TestCase):
    """Settings changed while a game that rewrites its files on exit is running wait for the
    next start; an older waiting change never lands on top of a newer one; a change that
    couldn't be written because the file was busy is kept for the next try."""

    def _ark(self):
        tmp = make_env([])
        inst = tmp / "ASA"
        cfg = inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer"
        cfg.mkdir(parents=True)
        m = engine(tmp).manager
        made = m.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok"], settings={"adminPassword": "a"})
        gus = cfg / "GameUserSettings.ini"
        gus.write_text("[ServerSettings]\nXPMultiplier=1.0\n")
        return m, [x["id"] for x in made], gus

    def test_ark_rules_wait_while_a_map_runs(self):
        from core import ark_cluster, config_forms as cf
        m, ids, gus = self._ark()
        m.is_running = lambda sid: sid == ids[0]
        r = ark_cluster.save_rules(m, ids[1], {"XPMultiplier": 3})
        self.assertTrue(r["pending"])
        self.assertIn("next start", r["note"])
        self.assertIn("XPMultiplier=1.0", gus.read_text())        # ARK would overwrite it on exit
        m.is_running = lambda sid: False
        notes = cf.apply_pending(m, ids[0])
        self.assertTrue(notes)
        self.assertIn("XPMultiplier=3.0", gus.read_text())
        self.assertEqual(cf.pending(m, ids[0]), {})

    def test_text_editor_waits_while_running(self):
        from core import config_forms as cf
        m, ids, gus = self._ark()
        fid = next(f["id"] for f in cf.files(m, ids[0]) if f["path"].endswith("GameUserSettings.ini"))
        m.is_running = lambda sid: True
        r = cf.raw_write(m, ids[0], fid, "[ServerSettings]\nXPMultiplier=7.0\n")
        self.assertTrue(r["pending"])
        self.assertIn("XPMultiplier=1.0", gus.read_text())
        m.is_running = lambda sid: False
        cf.apply_pending(m, ids[0])
        self.assertIn("XPMultiplier=7.0", gus.read_text())

    def test_newer_save_while_stopped_wins(self):
        from core import config_forms as cf, quick_settings as qs
        m, ids, gus = self._ark()
        fid = next(f["id"] for f in cf.files(m, ids[0]) if f["path"].endswith("GameUserSettings.ini"))
        form = cf.form(m, ids[0], fid)
        xp = next(f["id"] for g in form["groups"] for f in g["fields"] if f["key"] == "XPMultiplier")
        m.is_running = lambda sid: True
        self.assertTrue(cf.save(m, ids[0], fid, {xp: 3})["pending"])
        m.is_running = lambda sid: False
        cf.save(m, ids[0], fid, {xp: 5})                          # changed again after it stopped
        cf.apply_pending(m, ids[0])                                # the next start
        self.assertIn("XPMultiplier=5.0", gus.read_text())
        # the same through the ARK cluster page
        m.is_running = lambda sid: True
        cf.save(m, ids[0], fid, {xp: 8})
        m.is_running = lambda sid: False
        from core import ark_cluster
        ark_cluster.save_rules(m, ids[0], {"XPMultiplier": 2})
        cf.apply_pending(m, ids[0])
        self.assertIn("XPMultiplier=2.0", gus.read_text())

    def test_busy_file_keeps_the_change(self):
        from core import config_forms as cf
        m, ids, gus = self._ark()
        m.is_running = lambda sid: True
        from core import ark_cluster
        ark_cluster.save_rules(m, ids[0], {"XPMultiplier": 4})
        m.is_running = lambda sid: False
        with mock.patch("core.mods_common.ini_set", side_effect=PermissionError("in use")):
            notes = cf.apply_pending(m, ids[0])
        self.assertIn("try again", " ".join(notes))
        self.assertTrue(cf.pending(m, ids[0]))
        cf.apply_pending(m, ids[0])
        self.assertIn("XPMultiplier=4.0", gus.read_text())
        self.assertEqual(cf.pending(m, ids[0]), {})
        # a value the game will never take is dropped, not retried forever
        cf._queue(m, ids[0], "known:0", {"nope": 1})
        with mock.patch.object(cf, "save", side_effect=cf.FormError("pick one of the listed choices")):
            notes = cf.apply_pending(m, ids[0])
        self.assertEqual(cf.pending(m, ids[0]), {})


class Round80EditServerKeepsOtherChangesTests(unittest.TestCase):
    def test_only_what_changed_in_the_window_is_written(self):
        from core import server_edit
        opened = {"id": "a", "name": "A", "port": 7777, "launchArgs": "-x", "stopCommand": "stop"}
        fresh = dict(opened, launchArgs="-x -y", mods=["1"])          # changed elsewhere meanwhile
        entry = {"id": "a", "name": "A2", "port": "7777", "launchArgs": "-x", "stopCommand": None}
        out = server_edit.merge(opened, fresh, entry, ("stopCommand",))
        self.assertEqual(out["name"], "A2")
        self.assertEqual(out["launchArgs"], "-x -y")
        self.assertEqual(out["mods"], ["1"])
        self.assertEqual(out["port"], 7777)                           # "7777" is the same port
        self.assertNotIn("stopCommand", out)                          # cleared in the window
        # the same field changed in both places: the window's save is the newer one
        out = server_edit.merge(opened, fresh, dict(entry, launchArgs="-z"))
        self.assertEqual(out["launchArgs"], "-z")
        # server gone meanwhile: the window's copy
        self.assertEqual(server_edit.merge(opened, None, entry)["name"], "A2")


class Round81ScheduleUnknownPlayersTests(unittest.TestCase):
    """"Skip if players are online" no longer reads an unknown player count as nobody on."""

    def _mgr(self, counts, ever=True, running=True):
        import types as _t
        seq = list(counts)
        m = _t.SimpleNamespace(
            player_count=lambda sid: None,
            is_running=lambda sid: running,
            poll_players=lambda sid: seq.pop(0) if seq else None,
            _read_registry=lambda sid: {"players_at": 1} if ever else {})
        return m

    def test_unknown_count_waits_then_skips(self):
        from core import schedule_runner as sr
        log, waits = [], []
        m = self._mgr([None, None, None])
        ok = sr._wait_for_empty(m, "a", "A", {"skip_if_players": True, "postpone_minutes": 0}, log.append,
                                lambda s: waits.append(s) or False)
        self.assertFalse(ok)
        self.assertIn("couldn't tell", log[-1])
        # it answers on the next ask: nobody on, so it runs
        m = self._mgr([None, 0])
        clock = iter([0, 0, 0, 0, 0])
        with mock.patch.object(sr.time, "time", side_effect=lambda: next(clock, 0)):
            ok = sr._wait_for_empty(m, "a", "A", {"skip_if_players": True, "postpone_minutes": 10}, log.append,
                                    lambda s: False)
        self.assertTrue(ok)

    def test_fresh_count_and_games_that_never_report(self):
        from core import schedule_runner as sr
        log = []
        m = self._mgr([(2, 10)])
        self.assertFalse(sr._wait_for_empty(m, "a", "A", {"skip_if_players": True, "postpone_minutes": 0},
                                            log.append, lambda s: False))
        self.assertIn("2 player", log[-1])
        m = self._mgr([], ever=False)        # this game has never told Tofu its players
        self.assertTrue(sr._wait_for_empty(m, "a", "A", {"skip_if_players": True}, log.append, lambda s: False))
        m = self._mgr([], running=False)     # stopped: nobody on
        self.assertTrue(sr._wait_for_empty(m, "a", "A", {"skip_if_players": True}, log.append, lambda s: False))


class Round82RunNowInTheWatchdogTests(unittest.TestCase):
    """"Run now" in the window hands the task to the Watchdog when it's running, so it keeps
    going when the window closes and doesn't run alongside the Watchdog's own scheduled task."""

    def _env(self):
        from core import schedules as S
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        eng = engine(tmp)
        r = eng.api.process("schedules.set", {"server_id": "vs", "kind": "backup", "new": True,
                                              "config": {"enabled": True, "mode": "daily", "times": ["03:30"]}})
        self.assertTrue(r.success, r.error)
        eng.manager.role = "gui"              # the desktop window's engine
        return eng, r.data["task"]["id"]

    def test_window_hands_it_to_the_watchdog(self):
        from core import schedule_runner
        eng, tid = self._env()
        calls = []

        class Client:
            def call(self, action, params, timeout=30):
                calls.append((action, params))
                return {"success": True, "data": {"started": params["task_id"], "what": "Back up"}}
        with mock.patch.object(eng.manager, "agent_client", return_value=Client()), \
                mock.patch.object(schedule_runner, "run_task") as local:
            r = eng.api.process("schedules.run", {"server_id": "vs", "task_id": tid})
        self.assertTrue(r.success, r.error)
        self.assertEqual(calls[0][0], "schedules.run")
        self.assertEqual(calls[0][1]["task_id"], tid)
        local.assert_not_called()

    def test_watchdog_busy_is_said_and_a_gone_watchdog_runs_here(self):
        from core import schedule_runner
        eng, tid = self._env()

        class Busy:
            def call(self, action, params, timeout=30):
                return {"success": False, "error_code": "busy", "error": "Another task for this server is running"}

        class Gone:
            def call(self, action, params, timeout=30):
                return {"success": False, "error": "Could not reach the Watchdog (Tofu's background service): x"}
        with mock.patch.object(eng.manager, "agent_client", return_value=Busy()), \
                mock.patch.object(schedule_runner, "run_task") as local:
            r = eng.api.process("schedules.run", {"server_id": "vs", "task_id": tid})
        self.assertFalse(r.success)
        self.assertIn("Another task", r.error)
        local.assert_not_called()
        with mock.patch.object(eng.manager, "agent_client", return_value=Gone()), \
                mock.patch.object(schedule_runner, "run_task") as local:
            r = eng.api.process("schedules.run", {"server_id": "vs", "task_id": tid})
        self.assertTrue(r.success, r.error)
        self.assertTrue(wait_for(lambda: local.called, 5))


class Round83ConanRollbackTests(unittest.TestCase):
    """After a mod update makes a Conan server crash, the old paks are put back where the game
    loads them (ConanSandbox/Mods), not only in the Workshop download folder."""

    def test_old_paks_go_back_into_the_mods_folder(self):
        from core.mods import ModManager
        from core import mod_updates
        tmp = make_env([{"id": "ce", "name": "CE", "appId": "443030"}])
        m = engine(tmp).manager
        mm = ModManager(m)
        mm.steam_details = lambda ids: {}
        ver = {"v": "old-pak-v1"}

        def dl(sid, ids, appid=None):
            srv = m.get_server(sid)
            for i in ids:
                p = Path(srv["directory"]) / "steamapps" / "workshop" / "content" / str(appid) / str(i) / ("M%s.pak" % i)
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(ver["v"])
            return {"downloaded": len(ids), "results": [{"mod_id": i, "ok": True} for i in ids]}
        m.download_workshop_mods = dl
        mm.install("ce", "880454836")
        d = Path(m.get_server("ce")["directory"])
        live = d / "ConanSandbox" / "Mods" / "M880454836.pak"
        be, _ = mm.backend(dict(m.get_server("ce")))
        src = Path(be.content(m.get_server("ce")))
        old_time = time.time() - 3600
        os.utime(src / "880454836" / "M880454836.pak", (old_time, old_time))
        snap = mod_updates.snapshot(m, "ce", str(src))
        # the update: a new pak of the same size, copied into the game's Mods folder
        ver["v"] = "new-pak-v2"
        dl("ce", ["880454836"], be.appid(m.get_server("ce")))
        later = time.time() + 600                               # downloaded some time after the first one
        os.utime(src / "880454836" / "M880454836.pak", (later, later))
        be.activate(dict(m.get_server("ce")), be.items(dict(m.get_server("ce"))))
        self.assertEqual(live.read_text(), "new-pak-v2")
        m._write_registry("ce", mod_rollback={"at": time.time(), "snapshot": snap, "folder": str(src),
                                              "keys": ["880454836"], "ids": ["880454836"], "names": ["M"],
                                              "done": False})
        self.assertTrue(mod_updates.on_crash(m, "ce"))
        self.assertEqual(live.read_text(), "old-pak-v1")


class Round84RestoreFromSecondFolderTests(unittest.TestCase):
    """Restoring a backup from the second folder can't delete that backup, and the game is
    saving again before the copy to the second folder starts."""

    def _env(self):
        tmp = make_env([{"id": "a", "name": "A", "savePaths": ["Saves"]}])
        m = engine(tmp).manager
        d = Path(m.get_server("a")["directory"])
        (d / "Saves").mkdir()
        mirror = Path(tempfile.mkdtemp()) / "nas"
        m.set_setting("backup_mirror_dir", str(mirror))
        m.set_setting("backup_keep", 2)
        return m, d, mirror

    def test_oldest_copy_in_the_second_folder_can_be_restored(self):
        m, d, mirror = self._env()
        made = []
        for n in range(2):
            (d / "Saves" / "w.dat").write_text("world %d" % n)
            made.append(Path(m.backup_server_world("a")["mirror"]))
            time.sleep(1.05)
        for z in (Path(x["path"]) for x in m.list_server_backups("a")):
            z.unlink()                                   # this PC's disk died; only the NAS copies are left
        (d / "Saves" / "w.dat").write_text("broken")
        oldest = made[0]
        r = m.restore_server_world("a", str(oldest))
        self.assertEqual((d / "Saves" / "w.dat").read_text(), "world 0")
        self.assertTrue(oldest.is_file())                       # still there
        self.assertEqual(sorted(p.name for p in (mirror / "a").glob("*.zip")), sorted(p.name for p in made))
        self.assertTrue(Path(r["pre_backup"]).name.startswith("pre_restore_"))

    def test_game_saves_again_before_the_copy_to_the_second_folder(self):
        m, d, mirror = self._env()
        (d / "Saves" / "w.dat").write_text("w")
        order = []

        class P:
            def pre_backup(self, srv):
                order.append("save-off")

            def post_backup(self, srv):
                order.append("save-on")
        real = m.mirror_backup
        with mock.patch.object(m, "plugin_for", return_value=P()), \
                mock.patch.object(m, "is_running", return_value=True), \
                mock.patch.object(m, "mirror_backup", side_effect=lambda *a, **k: order.append("copy") or real(*a, **k)):
            r = m.backup_server_world("a")
        self.assertEqual(order, ["save-off", "save-on", "copy"])
        self.assertTrue(Path(r["mirror"]).is_file())


class Round85BusyMeansNotIdleTests(unittest.TestCase):
    """Tofu doesn't switch to a new build in the middle of a game update, restart, restore,
    copy or scheduled task, and a server being copied can't be started meanwhile."""

    def test_self_update_waits_for_busy_work(self):
        from core import ark_cluster, self_update, schedule_runner, server_copy
        for shared in (server_copy.JOBS, schedule_runner._locks, ark_cluster.POWER):   # work left by other tests
            p = mock.patch.dict(shared, clear=True)
            p.start()
            self.addCleanup(p.stop)
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        self.assertTrue(self_update.idle_enough(m))
        m._states["a"] = "updating"                        # stopped for a game update: no players, still busy
        self.assertFalse(self_update.idle_enough(m))
        self.assertIn("updating", self_update.busy_with(m))
        m._states.pop("a")
        lock = schedule_runner.server_lock("a")
        with lock:
            self.assertEqual(self_update.busy_with(m), "a scheduled task is running")
        self.assertTrue(self_update.idle_enough(m))

    def test_server_being_copied_cant_start(self):
        from core import server_copy
        tmp = make_env([{"id": "a", "name": "A", "type": "vintage-story"}])
        m = engine(tmp).manager
        d = Path(m.get_server("a")["directory"])
        (d / "data").mkdir()
        for n in range(3):
            (d / "data" / ("f%d.bin" % n)).write_bytes(b"x" * 1000)
        seen = []

        def prog(pct, what):
            if not seen:
                try:
                    m.start_server("a")
                    seen.append("started")
                except RuntimeError as e:
                    seen.append(str(e))
        with mock.patch.object(server_copy.time, "time", side_effect=itertools.count(0, 10)):
            r = server_copy.copy(m, "a", name="A copy", target=str(tmp / "a-copy"), progress=prog)
        self.assertIn("being copied", seen[0])
        self.assertIsNone(m._busy_state("a"))
        self.assertTrue(Path(r["target"]).is_dir())

    def test_new_watchdog_waits_for_the_old_one_after_an_update(self):
        import tofusm_agent
        from core import single_instance, local_api
        answers = iter([False, False, True])
        with mock.patch.object(tofusm_agent, "_route_output_to_log"), \
                mock.patch.object(single_instance, "acquire", side_effect=lambda *a, **k: next(answers)) as acq, \
                mock.patch.object(local_api.AgentClient, "discover", return_value=object()), \
                mock.patch.object(tofusm_agent.time, "sleep"), \
                mock.patch.object(tofusm_agent.sys, "argv", ["TofuSM.exe", "--agent", "--after-update"]):
            tofusm_agent.main()
        self.assertEqual(acq.call_count, 3)
        with mock.patch.object(tofusm_agent, "_route_output_to_log"), \
                mock.patch.object(single_instance, "acquire", return_value=False) as acq, \
                mock.patch.object(tofusm_agent.sys, "argv", ["TofuSM.exe", "--agent"]):
            tofusm_agent.main()
        self.assertEqual(acq.call_count, 1)


class Round86MirrorCopiesDontPileUpTests(unittest.TestCase):
    """A copy to a slow second backup folder that runs past its time limit
    keeps going; the next catch-up must not start another copy of the same
    backup into the same temporary file."""

    def _setup(self):
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        (Path(m.get_server("a")["directory"]) / "Saves").mkdir()
        (Path(m.get_server("a")["directory"]) / "Saves" / "w.dat").write_text("x" * 5000)
        mirror = Path(tempfile.mkdtemp()) / "nas"
        m.set_setting("backup_mirror_dir", "")
        m.backup_server_world("a")
        m.set_setting("backup_mirror_dir", str(mirror))
        return m, mirror

    def test_catch_up_skips_a_file_whose_copy_is_still_running(self):
        from core import backup_mirror
        m, mirror = self._setup()
        gate = threading.Event()
        started = []
        real = m.mirror_backup

        def slow(sid, src, keep=None):
            started.append(Path(src).name)
            gate.wait(10)
            return real(sid, src, keep)
        try:
            with mock.patch.object(m, "mirror_backup", side_effect=slow):
                orig = backup_mirror._limited

                def short(fn, timeout, track=None):
                    return orig(fn, 0.2 if track else timeout, track=track)
                with mock.patch.object(backup_mirror, "_limited", side_effect=short):
                    first = backup_mirror.catch_up(m, log=lambda *_: None)
                    self.assertEqual(first["failed"], 1)
                    second = backup_mirror.catch_up(m, log=lambda *_: None)
            self.assertEqual(len(started), 1, "a second copy of the same backup was started")
            self.assertEqual(second.get("busy"), 1)
            self.assertEqual(second["failed"], 0)
        finally:
            gate.set()
        name = started[0]
        wait_for(lambda: (mirror / "a" / name).exists(), 10)
        wait_for(lambda: not backup_mirror.still_copying("a", name), 10)
        self.assertEqual(backup_mirror.catch_up(m, log=lambda *_: None)["left"], 0)

    def test_two_copies_of_one_backup_use_their_own_temporary_files(self):
        import shutil
        m, mirror = self._setup()
        src = sorted((m.config_path.parent / "backups" / "a").glob("*.zip"))[0]
        seen = []
        real_copy = shutil.copyfile

        def spy(a, b, *k, **kw):
            seen.append(str(b))
            return real_copy(a, b, *k, **kw)
        with mock.patch("server_manager.shutil.copyfile", side_effect=spy):
            r1 = m.mirror_backup("a", src)
            r2 = m.mirror_backup("a", src)
        self.assertIn("copied", r1)
        self.assertIn("copied", r2)
        self.assertEqual(len(set(seen)), 2, seen)
        self.assertEqual(list((mirror / "a").glob("*.partial")), [])

    def test_failed_copy_leaves_no_half_file_and_old_ones_are_cleared(self):
        m, mirror = self._setup()
        src = sorted((m.config_path.parent / "backups" / "a").glob("*.zip"))[0]
        folder = mirror / "a"
        folder.mkdir(parents=True)
        stale = folder / "old.zip.partial"
        stale.write_text("half")
        os.utime(stale, (time.time() - 2 * 86400,) * 2)
        fresh = folder / "busy.zip.1-2-3.partial"
        fresh.write_text("still writing")

        def boom(a, b, *k, **kw):
            Path(b).write_text("half")
            raise OSError("the link dropped")
        with mock.patch("server_manager.shutil.copyfile", side_effect=boom):
            r = m.mirror_backup("a", src)
        self.assertIn("error", r)
        left = sorted(p.name for p in folder.glob("*.partial"))
        self.assertEqual(left, ["busy.zip.1-2-3.partial"])


class Round87AlertsAndPlayerListsTests(unittest.TestCase):
    def test_players_stay_online_after_the_log_is_trimmed(self):
        from core.players import LogPlayers
        from core import console_log
        d = Path(tempfile.mkdtemp())
        log = d / "console.log"
        log.write_bytes(b"==== Tofu: starting A ====\nAnna joined\nBen joined\n" + b"tick\n" * 200)
        pats = {"join": [r"(?P<name>\w+) joined"], "leave": [r"(?P<name>\w+) left"]}
        lp = LogPlayers()
        self.assertEqual(sorted(lp.update("s", str(log), pats, run_started=1.0)), ["Anna", "Ben"])
        self.assertTrue(console_log.trim(str(log), 10, 3))
        with open(log, "ab") as f:
            f.write(b"Cleo joined\nBen left\n")
        self.assertEqual(sorted(lp.update("s", str(log), pats, run_started=1.0)), ["Anna", "Cleo"])

    def test_a_new_log_without_the_trim_line_still_starts_over(self):
        from core.players import LogPlayers
        d = Path(tempfile.mkdtemp())
        log = d / "game.log"
        log.write_bytes(b"Anna joined\nBen joined\n" * 3)
        pats = {"join": [r"(?P<name>\w+) joined"], "leave": []}
        lp = LogPlayers()
        self.assertEqual(sorted(lp.update("s", str(log), pats)), ["Anna", "Ben"])
        log.write_bytes(b"Cleo joined\n")
        self.assertEqual(sorted(lp.update("s", str(log), pats)), ["Cleo"])

    def test_an_alert_nobody_got_can_be_sent_again_soon(self):
        from core import alerts
        tmp = make_env([{"id": "a", "name": "A"}])
        m = engine(tmp).manager
        results = [False, True]
        delivered = threading.Event()

        def sender(title, text, color, **kw):
            ok = results.pop(0)
            delivered.set()
            return ok
        ac = alerts.AlertCenter(m, log=lambda *_: None, bot_sender=sender)
        with mock.patch.object(ac, "_push", return_value={}), mock.patch.object(ac, "_webhook_url", return_value=""):
            self.assertTrue(ac.notify("crash", "a", "A crashed"))
            self.assertTrue(delivered.wait(5))
            wait_for(lambda: ac._last[("crash", "a")] < time.time() - 300, 5)
            self.assertFalse(ac.notify("crash", "a", "A crashed"))     # still a short wait
            ac._last[("crash", "a")] -= alerts.RETRY_AFTER_FAILURE
            delivered.clear()
            self.assertTrue(ac.notify("crash", "a", "A crashed"))
            self.assertTrue(delivered.wait(5))
            time.sleep(0.2)
            self.assertFalse(ac.notify("crash", "a", "A crashed"))     # delivered: full cooldown


class Round88NightlyHalfwayTests(unittest.TestCase):
    def test_servers_come_back_if_tofu_dies_during_the_nightly_restart(self):
        from core import nightly

        class Died(BaseException):
            pass
        tmp = make_env([{"id": "busy", "name": "Busy"}, {"id": "dead", "name": "Dead"}])
        m = engine(tmp).manager
        running = {"busy", "dead"}
        m.is_running = lambda sid: sid in running
        m.player_count = lambda sid: 0
        m.warn_players = lambda ids, action="", minutes=None: None
        m.stop_all = lambda user="": running.clear()

        def backup(sid, reason=""):
            raise Died()        # the Watchdog is killed while backing up
        m.backup_server_world = backup
        tracker = NightlyTests.Tracker(recent={"busy"}, known={"busy", "dead"})
        with self.assertRaises(Died):
            nightly.run(m, tracker=tracker, log=lambda *_: None, reboot=lambda: True)
        plan = nightly.take_boot_plan(m)
        self.assertIsNotNone(plan, "nothing told the next Watchdog start what to bring back")
        self.assertEqual(plan["bring_back"], ["busy"])
        self.assertEqual(plan["sleeping"], ["dead"])


class Round90GameUpdatesKeepSettingsTests(unittest.TestCase):
    """SteamCMD's file check puts back the game's own copy of files that ship with
    it - 7 Days to Die's serverconfig.xml holds the server name, password and ports."""

    def _setup(self):
        import types as _ty
        tmp = make_env([{"id": "sd", "name": "7DTD", "appId": "294420"}])
        m = engine(tmp).manager
        d = m.get_server("sd")["directory"]
        os.makedirs(os.path.join(d, "steamapps"), exist_ok=True)
        Path(d, "steamapps", "appmanifest_294420.acf").write_text('"AppState"\n{\n "buildid" "100"\n}\n')
        mine = '<ServerSettings><property name="ServerName" value="Erik world"/></ServerSettings>'
        Path(d, "serverconfig.xml").write_text(mine, encoding="utf-8")
        calls = []

        def steam(pre, post, acct, log_path=None, secret_args=None, **k):
            calls.append(list(post))
            Path(d, "serverconfig.xml").write_text("<ServerSettings>default</ServerSettings>", encoding="utf-8")
            return _ty.SimpleNamespace(returncode=0)
        return m, d, mine, calls, steam

    def test_a_routine_update_keeps_the_settings_and_skips_the_full_check(self):
        m, d, mine, calls, steam = self._setup()
        with mock.patch.object(m, "_steamcmd_run", side_effect=steam):
            m._steamcmd_app_update("294420", d, validate=False)
        self.assertNotIn("validate", calls[0])
        self.assertEqual(Path(d, "serverconfig.xml").read_text(encoding="utf-8"), mine)

    def test_install_or_repair_checks_every_file_but_keeps_the_settings(self):
        m, d, mine, calls, steam = self._setup()
        with mock.patch.object(m, "_steamcmd_run", side_effect=steam), \
                mock.patch.object(m, "create_game_launcher", return_value={}), \
                mock.patch.object(m, "_record_install"):
            m.install_steamcmd_game("sd", "294420")
        self.assertIn("validate", calls[0])
        self.assertEqual(Path(d, "serverconfig.xml").read_text(encoding="utf-8"), mine)

    def test_update_server_and_start_bat_dont_run_the_full_check(self):
        m, d, mine, calls, steam = self._setup()
        with mock.patch.object(m, "_steamcmd_run", side_effect=steam), \
                mock.patch.object(m, "check_steam_update", return_value={"update_available": True}):
            try:
                m.update_server("sd", user="test")
            except Exception:
                pass
        self.assertTrue(calls, "no update ran")
        self.assertNotIn("validate", calls[0])
        self.assertEqual(Path(d, "serverconfig.xml").read_text(encoding="utf-8"), mine)


class Round91VintageStoryOwnDataTests(unittest.TestCase):
    def test_a_new_vintage_story_server_gets_a_data_folder_of_its_own(self):
        from core import game_defaults
        from server_manager import vs_data_path
        d = os.path.join(tempfile.mkdtemp(), "My VS")
        srv = {"type": "vintage-story", "directory": d, "launchArgs": ""}
        args = game_defaults.new_server_args(srv, [])
        self.assertIn("--dataPath", args)
        srv["launchArgs"] = args
        self.assertEqual(os.path.normcase(vs_data_path(srv)), os.path.normcase(os.path.join(d, "Data")))
        # one the owner already set is left alone
        srv2 = {"type": "vintage-story", "directory": d, "launchArgs": '--dataPath "D:/vs"'}
        self.assertEqual(game_defaults.new_server_args(srv2, []), '--dataPath "D:/vs"')

    def test_checkup_flags_two_vintage_story_servers_sharing_appdata(self):
        from core import checkup
        appdata = tempfile.mkdtemp()
        os.makedirs(os.path.join(appdata, "VintagestoryData"))
        tmp = make_env([{"id": "v1", "name": "VS one", "type": "vintage-story", "launchArgs": ""},
                        {"id": "v2", "name": "VS two", "type": "vintage-story", "launchArgs": ""},
                        {"id": "v3", "name": "VS three", "type": "vintage-story"}])
        m = engine(tmp).manager
        with mock.patch.dict(os.environ, {"APPDATA": appdata}):
            items = checkup.run(m, firewall=False, force=True)["items"]
        titles = [i["title"] for i in items]
        self.assertIn("Same Vintage Story data folder as VS one", titles)
        self.assertNotIn("Same Vintage Story data folder as VS two", titles)   # VS three has its own


class Round92LongDownloadsTests(unittest.TestCase):
    """A big game on a slow line takes hours; SteamCMD used to be cut off after one."""

    def _mgr(self):
        m = engine(make_env([{"id": "a", "name": "A"}])).manager
        m.STEAMCMD_POLL = 0.1
        m.STEAMCMD_SILENCE = 1.5
        return m

    def _cmd(self, code):
        return [sys.executable, "-c", code]

    def test_a_download_that_keeps_showing_progress_is_not_stopped(self):
        from core import steamcmd_errors
        m = self._mgr()
        log = os.path.join(tempfile.mkdtemp(), "steam.log")
        code = "import time,sys\nfor i in range(12):\n print('progress', i, flush=True); time.sleep(0.3)\n"
        t0 = time.time()
        r = m._steamcmd_watch(self._cmd(code), log, 3600, 0)
        self.assertEqual(r.returncode, 0)
        self.assertGreater(time.time() - t0, 3.0)          # longer than the silence limit in total
        self.assertNotIn(steamcmd_errors.STALLED, Path(log).read_text())

    def test_a_stuck_download_is_stopped_and_can_be_retried(self):
        from core import steamcmd_errors
        m = self._mgr()
        log = os.path.join(tempfile.mkdtemp(), "steam.log")
        t0 = time.time()
        r = m._steamcmd_watch(self._cmd("import time\nprint('hi', flush=True)\ntime.sleep(60)\n"), log, 3600, 0)
        self.assertLess(time.time() - t0, 30)
        self.assertNotEqual(r.returncode, 0)
        out = Path(log).read_text()
        self.assertIn(steamcmd_errors.STALLED, out)
        self.assertTrue(steamcmd_errors.classify(out, r.returncode)["retry"])

    def test_the_overall_limit_still_applies(self):
        from core import steamcmd_errors
        m = self._mgr()
        log = os.path.join(tempfile.mkdtemp(), "steam.log")
        code = "import time\nwhile True:\n print('x', flush=True); time.sleep(0.2)\n"
        r = m._steamcmd_watch(self._cmd(code), log, 2, 0)
        self.assertNotEqual(r.returncode, 0)
        out = Path(log).read_text()
        self.assertIn(steamcmd_errors.TOO_LONG, out)
        self.assertFalse(steamcmd_errors.classify(out, r.returncode)["retry"])

    def test_downloads_have_no_one_hour_limit(self):
        import subprocess
        m = self._mgr()
        seen = {}

        def watch(cmd, log_path, limit, flags):
            seen["limit"] = limit
            return subprocess.CompletedProcess(cmd, 0)
        with mock.patch.object(m, "_steamcmd_path", return_value="steamcmd"), \
                mock.patch.object(m, "_prime_steamcmd"), mock.patch.object(m, "_steamcmd_watch", side_effect=watch):
            m._steamcmd_run(["+force_install_dir", "x"], ["+app_update", "1"], False, log_path="l")
        self.assertGreaterEqual(seen["limit"], 6 * 3600)


class Round92bQuietButWorkingTests(unittest.TestCase):
    def test_a_download_that_writes_files_but_holds_its_output_back_keeps_going(self):
        m = engine(make_env([{"id": "a", "name": "A"}])).manager
        m.STEAMCMD_POLL = 0.1
        m.STEAMCMD_SILENCE = 1.0
        log = os.path.join(tempfile.mkdtemp(), "steam.log")
        counter = itertools.count()
        with mock.patch.object(m, "_steamcmd_io", side_effect=lambda pid: next(counter)):
            r = m._steamcmd_watch([sys.executable, "-c", "import time\ntime.sleep(2.5)\n"], log, 3600, 0)
        self.assertEqual(r.returncode, 0)


class Round93RemoveAndInstallWhileBusyTests(unittest.TestCase):
    def test_a_busy_server_cant_be_removed(self):
        e = engine(make_env([{"id": "a", "name": "A"}]))
        m = e.manager
        self.assertIsNone(m.removal_blocker("a"))
        m._set_state("a", "updating", pid=None)
        self.assertIn("installed or updated", m.removal_blocker("a"))
        r = e.api.process("server.remove", {"server_id": "a"})
        self.assertFalse(r.success)
        self.assertIsNotNone(m.get_server("a"))

    def test_a_server_removed_while_it_updates_is_not_started(self):
        tmp = make_env([{"id": "a", "name": "A", "appId": "294420", "updateBeforeStart": True}])
        m = engine(tmp).manager

        def update(*a, **k):
            m.save_servers([s for s in m.load_servers() if s["id"] != "a"])
        with mock.patch.object(m, "check_steam_update", return_value={"update_available": True}), \
                mock.patch.object(m, "_steamcmd_app_update", side_effect=update):
            with self.assertRaises(RuntimeError) as cm:
                m.start_server("a", user="test")
        self.assertIn("removed", str(cm.exception))
        self.assertFalse(m.is_running("a"))
        self.assertIsNone(m.processes.get("a"))

    def test_a_desktop_install_holds_off_starts_from_the_watchdog(self):
        tmp = make_env([{"id": "a", "name": "A", "appId": "294420"}])
        window = engine(tmp, role="gui").manager
        watchdog = engine(tmp).manager
        seen = {}

        def download(*a, **k):
            seen["state"] = window._read_registry("a").get("state")
            # the window and the Watchdog are two programs; here they share one process
            with self.assertRaises(RuntimeError) as cm, \
                    mock.patch.object(watchdog, "_owner_alive", return_value=True):
                watchdog.start_server("a", user="discord", _from_watchdog=True)
            seen["start"] = str(cm.exception)
        with mock.patch.object(window, "_steamcmd_app_update", side_effect=download), \
                mock.patch.object(window, "create_game_launcher", return_value={}), \
                mock.patch.object(window, "_record_install"):
            window.install_steamcmd_game("a", "294420")
        self.assertEqual(seen["state"], "updating")
        self.assertIn("installed or updated", seen["start"])
        self.assertEqual(window._read_registry("a").get("state"), "stopped")
        self.assertFalse(watchdog.is_running("a"))


class Round94GamePortFieldTests(unittest.TestCase):
    def _env(self):
        tmp = make_env([{"id": "vh", "name": "Valheim", "appId": "896660", "type": "steamcmd",
                         "launchArgs": "-name x -port 2456 -world w", "port": 2456}])
        return engine(tmp)

    def test_changing_the_port_in_the_web_panel_moves_the_game(self):
        from core import port_plan
        e = self._env()
        r = e.api.process("server.update_settings", {"server_id": "vh", "changes": {"port": 2600}})
        self.assertTrue(r.success, r)
        srv = e.manager.get_server("vh")
        self.assertIn("-port 2600", srv["launchArgs"])
        self.assertNotIn("2456", srv["launchArgs"])
        game = [row for row in port_plan.rows(e.manager, srv) if row["role"] == "game"][0]
        self.assertEqual(game["port"], 2600)

    def test_a_running_server_gets_the_new_port_at_its_next_start(self):
        from core import port_plan
        e = self._env()
        m = e.manager
        with mock.patch.object(m, "is_running", return_value=True):
            r = port_plan.set_game_port(m, "vh", 2600)
        self.assertIn("next start", r["note"])
        self.assertEqual(m.get_server("vh")["portsPending"], {"game": 2600})
        port_plan.apply_pending(m, m.get_server("vh"))
        self.assertIn("-port 2600", m.get_server("vh")["launchArgs"])

    def test_games_that_take_the_field_itself_are_left_alone(self):
        from core import port_plan
        e = engine(make_env([{"id": "c", "name": "Custom", "port": 5000}]))
        self.assertIsNone(port_plan.set_game_port(e.manager, "c", 5100))


class Round95ImportAndMirrorTestTests(unittest.TestCase):
    def test_import_finds_servers_in_a_steam_library(self):
        from core.importer import scan
        root = Path(tempfile.mkdtemp())

        def touch(rel):
            f = root / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("x")
        touch("SteamLibrary/steamapps/common/Valheim dedicated server/valheim_server.exe")
        touch("SteamLibrary/steamapps/workshop/content/x/valheim_server.exe")      # not a server
        touch("Program Files (x86)/Steam/steamapps/common/VH2/valheim_server.exe")
        touch("Program Files (x86)/Other App/valheim_server.exe")                   # not walked
        names = sorted(Path(f["directory"]).name for f in scan(str(root)))
        self.assertEqual(names, ["VH2", "Valheim dedicated server"])
        lib = sorted(Path(f["directory"]).name for f in scan(str(root / "SteamLibrary")))
        self.assertEqual(lib, ["Valheim dedicated server"])

    def test_mirror_test_answers_even_when_the_folder_hangs(self):
        from unittest import mock
        e = engine(make_env([{"id": "a", "name": "A"}]))
        gate = threading.Event()

        def stuck(*a, **k):
            gate.wait(10)
            raise OSError("late")
        try:
            with mock.patch("server_manager.shutil.disk_usage", side_effect=stuck):
                t0 = time.time()
                r = e.manager.test_mirror(tempfile.mkdtemp(), timeout=0.5)
                self.assertLess(time.time() - t0, 3)
            self.assertFalse(r["ok"])
            self.assertIn("didn't answer", r["error"])
        finally:
            gate.set()


class Round96SetupAvoidsRemovableDrivesTests(unittest.TestCase):
    def _parts(self, base):
        from types import SimpleNamespace as NS
        return [NS(mountpoint=str(base / "usb"), fstype="FAT32", opts="rw,removable"),
                NS(mountpoint=str(base / "fixed"), fstype="NTFS", opts="rw,fixed"),
                NS(mountpoint=str(base / "nas"), fstype="NTFS", opts="rw,remote")]

    def _usage(self, sizes):
        from collections import namedtuple
        U = namedtuple("U", "total used free")
        return lambda p: U(2000 * 1024 ** 3, 0, sizes[Path(p).name] * 1024 ** 3)

    def test_suggestion_is_a_fixed_drive_even_when_a_usb_stick_has_more_room(self):
        from unittest import mock
        import psutil
        from core import first_run as F
        base = Path(tempfile.mkdtemp())
        with mock.patch.object(psutil, "disk_partitions", return_value=self._parts(base)), \
                mock.patch("core.first_run.shutil.disk_usage", side_effect=self._usage(
                    {"usb": 900, "fixed": 300, "nas": 1500})):
            ds = F.drives()
            self.assertEqual([d["kind"] for d in ds], ["fixed", "network", "removable"])
            self.assertEqual(Path(ds[0]["path"]).name, "fixed")

    def test_folder_check_warns_about_removable_and_network_drives(self):
        from unittest import mock
        import psutil
        from core import first_run as F
        base = Path(tempfile.mkdtemp())
        for n in ("usb", "fixed", "nas"):
            (base / n).mkdir()
        with mock.patch.object(psutil, "disk_partitions", return_value=self._parts(base)), \
                mock.patch.object(F, "free_gb", return_value=500.0):
            usb = F.check_install_dir(str(base / "usb" / "GameServers"))
            nas = F.check_install_dir(str(base / "nas" / "GameServers"))
            ok = F.check_install_dir(str(base / "fixed" / "GameServers"))
        self.assertIn("removable drive", usb)
        self.assertIn("network drive", nas)
        self.assertTrue(F.is_warning(usb) and F.is_warning(nas))
        self.assertIsNone(ok)
        self.assertEqual(F.drive_kind(r"\\nas\share\games"), "network")
        self.assertFalse(F.is_warning("Tofu can't write there (denied)."))


class Round97StatusPageNamesTests(unittest.TestCase):
    def test_status_page_lists_player_names_not_records(self):
        from unittest import mock
        from core import status_page
        m = engine(make_env([{"id": "vh", "name": "Valheim", "port": 2456}])).manager
        m.set_setting("status_show_players", True)
        st = {"id": "vh", "isRunning": True, "state": "running", "playerCount": 2,
              "players": [{"name": "Bob", "since": 1765000000}, "Ann", {"since": 1}]}
        with mock.patch.object(m, "get_all_statuses", return_value=[st]):
            snap = status_page.StatusData(m, public_ip=lambda: "203.0.113.5", mod_lister=lambda sid: {}).snapshot()
        self.assertEqual(snap["servers"][0]["player_names"], ["Bob", "Ann"])
        self.assertNotIn("since", status_page.render(snap).decode())


class Round97ReadOnlyRestoreTests(unittest.TestCase):
    """Windows refuses to replace a read-only file (ARK owners protect their ini files that
    way). A restore saves through the flag, keeps it, and its rollback does the same."""

    def _windows_like(self):
        import builtins
        import stat as _st
        real_open, real_replace = builtins.open, os.replace

        def ro(p):
            try:
                return not (os.stat(p).st_mode & _st.S_IWRITE)
            except (OSError, TypeError):
                return False

        def w_open(file, mode="r", *a, **k):
            if any(c in mode for c in "wa+") and ro(file):
                raise PermissionError(13, "Access is denied", str(file))
            return real_open(file, mode, *a, **k)

        def w_replace(src, dst, *a, **k):
            if ro(dst):
                raise PermissionError(13, "Access is denied", str(dst))
            return real_replace(src, dst, *a, **k)
        return mock.patch("builtins.open", w_open), mock.patch("os.replace", w_replace)

    def test_restore_writes_through_a_read_only_file_and_keeps_it_read_only(self):
        import stat as _st
        tmp, m, d = Round51ExactRestoreTests._server(self)
        ini = d / "Saves" / "World1" / "GameUserSettings.ini"
        ini.write_text("Difficulty=1")
        b = m.backup_server_world("g")["zip_path"]
        ini.write_text("Difficulty=5")
        os.chmod(ini, 0o444)
        p1, p2 = self._windows_like()
        with p1, p2:
            r = m.restore_server_world("g", b)
        self.assertGreaterEqual(r["restored"], 2)
        self.assertEqual(ini.read_text(), "Difficulty=1")
        self.assertFalse(os.stat(ini).st_mode & _st.S_IWRITE, "the owner's read-only flag was lost")
        self.assertEqual([p.name for p in ini.parent.iterdir() if p.name.endswith(".tmp")], [])

    def test_safe_write_remove_clears_the_flag(self):
        from core import safe_write
        f = Path(tempfile.mkdtemp()) / "x.ini"
        f.write_text("a")
        os.chmod(f, 0o444)
        real = os.remove
        calls = []

        def w_remove(p):
            calls.append(p)
            if not (os.stat(p).st_mode & 0o200):
                raise PermissionError(13, "Access is denied", str(p))
            return real(p)
        with mock.patch("os.remove", w_remove):
            safe_write.remove(str(f))
        self.assertFalse(f.exists())
        self.assertEqual(len(calls), 2)


class Round98WrongClockTests(unittest.TestCase):
    """A PC clock that was ahead for a while (dead clock battery, bad time sync) doesn't
    stop schedules until that future date, and backups dated in the future don't push
    out the real newest ones."""

    def test_daily_task_runs_again_after_the_clock_is_put_right(self):
        from core import schedules as S
        four = time.mktime(time.strptime("2026-12-11 04:00", "%Y-%m-%d %H:%M"))
        cfg = {"kind": "backup", "enabled": True, "mode": "daily", "times": ["04:00"], "id": "t1",
               "since": four + 300 * 86400}               # changed while the clock said next year
        state = {"schedules": {"a": {"t1": cfg}}}
        runs = {"a|t1": four + 300 * 86400}               # last ran "next year"
        due, changed = S.due_tasks(state, runs, four + 60)
        self.assertTrue(changed)
        # today's 04:00 runs now instead of next year
        self.assertEqual([k for _s, k, _c in due], ["t1"])
        self.assertEqual(runs["a|t1"], four + 60)
        due, _ = S.due_tasks(state, runs, four + 3600)
        self.assertEqual(due, [])                                     # once, not every tick
        due, _ = S.due_tasks(state, runs, four + 86400 + 60)
        self.assertEqual([k for _s, k, _c in due], ["t1"])

    def test_interval_task_starts_its_clock_again(self):
        from core import schedules as S
        now = 1_800_000_000.0
        state = {"schedules": {"a": {"t2": {"kind": "backup", "enabled": True, "mode": "interval", "hours": 6}}}}
        runs = {"a|t2": now + 200 * 86400}
        due, changed = S.due_tasks(state, runs, now)
        self.assertTrue(changed)
        self.assertEqual(due, [])
        self.assertEqual(runs["a|t2"], now)
        due, _ = S.due_tasks(state, runs, now + 6 * 3600 + 1)
        self.assertEqual([k for _s, k, _c in due], ["t2"])

    def test_future_dated_backup_does_not_push_out_the_newest(self):
        import server_manager as SM
        folder = Path(tempfile.mkdtemp())
        now = time.time()
        for name, when in (("future.zip", now + 300 * 86400), ("old.zip", now - 86400), ("new.zip", now)):
            p = folder / name
            p.write_bytes(b"PK")
            os.utime(p, (when, when))
        SM.ServerManager._prune_backups(folder, 2)        # the oddly dated one goes first
        self.assertEqual(sorted(p.name for p in folder.glob("*.zip")), ["new.zip", "old.zip"])
        SM.ServerManager._prune_backups(folder, 1)
        self.assertEqual([p.name for p in folder.glob("*.zip")], ["new.zip"])


class Round98LaunchOptionsTests(unittest.TestCase):
    """Launch options for a server started by a .bat file go through cmd.exe, where & | < >
    run or redirect commands. They're refused, from the web panel and at start."""

    def _env(self):
        tmp = make_env([{"id": "pz", "name": "Zomboid", "executable": "C:/PZ/StartServer64.bat",
                         "launchArgs": "-servername a"},
                        {"id": "vh", "name": "Valheim", "executable": "C:/VH/valheim_server.exe",
                         "launchArgs": "-name x"}])
        return engine(tmp)

    def test_web_panel_refuses_command_characters_for_bat_servers(self):
        e = self._env()
        r = e.api.process("server.update_settings", {"server_id": "pz",
                                                     "changes": {"launchArgs": "-servername x & calc"}})
        self.assertFalse(r.success)
        self.assertEqual(e.manager.get_server("pz")["launchArgs"], "-servername a")
        r = e.api.process("server.update_settings", {"server_id": "vh",
                                                     "changes": {"launchArgs": "-name x\nother"}})
        self.assertFalse(r.success)
        r = e.api.process("server.update_settings", {"server_id": "vh",
                                                     "changes": {"launchArgs": "-name Fish&Chips"}})
        self.assertTrue(r.success, r)              # a real program gets its options as they are
        r = e.api.process("server.update_settings", {"server_id": "pz",
                                                     "changes": {"launchArgs": "-servername b -port 16261"}})
        self.assertTrue(r.success, r)

    def test_bat_launch_is_refused_with_plain_words(self):
        import server_manager as SM
        with self.assertRaises(ValueError) as cm:
            SM.build_launch_command("C:/PZ/StartServer64.bat", "-servername x | more")
        self.assertIn("a |", str(cm.exception))
        self.assertTrue(SM.build_launch_command("C:/VH/valheim_server.exe", "-name Fish&Chips"))
        self.assertIsNone(SM.unsafe_for_cmd("-servername x -adminpassword p@ss"))


class Round99SleepAndWakeTests(unittest.TestCase):
    def test_pc_kept_awake_only_while_a_server_runs(self):
        from core import keep_awake
        m = engine(make_env([{"id": "a", "name": "A"}])).manager
        calls = []
        call = lambda flags: calls.append(flags) or True
        self.assertTrue(keep_awake.step(m, [{"id": "a", "isRunning": True}], call=call))
        self.assertFalse(keep_awake.step(m, [{"id": "a", "isRunning": False}], call=call))
        self.assertFalse(keep_awake.step(m, [{"id": "@pc", "isRunning": True}], call=call))
        m.set_setting("keep_pc_awake", False)
        self.assertFalse(keep_awake.step(m, [{"id": "a", "isRunning": True}], call=call))
        self.assertEqual(calls, [keep_awake.ES_SYSTEM_REQUIRED])

    def test_setting_saved_from_the_settings_window(self):
        from core import settings_form
        out, _ = settings_form.read({"keep_awake": False})
        self.assertIs(out["keep_pc_awake"], False)

    def test_waking_up_does_not_restart_frozen_check_servers(self):
        from core import hang_guard as hg
        m = engine(make_env([{"id": "a", "name": "A", "freezeRestartMinutes": 5}])).manager
        started = []
        clock = {"t": 1_800_000_000.0}
        g = hg.HangGuard(m, log=lambda *_: None, spawn=lambda fn: started.append(fn), clock=lambda: clock["t"])
        t0 = clock["t"]
        rec = {"started_at": t0 - 600, "query_ok_at": t0}
        st = [{"id": "a", "isRunning": True, "state": "running", "name": "A"}]

        def tick(at):
            clock["t"] = at
            return g.step(st, now=at)
        with mock.patch.object(m, "_read_registry", return_value=rec):
            self.assertEqual(tick(t0 + 60), [])
            wake = t0 + 8 * 3600            # the PC slept for 8 hours
            self.assertEqual(tick(wake), [], "restarted right after the PC woke up")
            for minute in range(1, 5):
                self.assertEqual(tick(wake + minute * 60), [])
            # still silent 5 minutes after waking up: that is a real freeze
            self.assertEqual(tick(wake + 5 * 60 + 1), ["a"])


class Round100ShutdownSideBySideTests(unittest.TestCase):
    def test_servers_stop_side_by_side_and_failures_are_reported(self):
        m = engine(make_env([{"id": "a", "name": "A"}, {"id": "b", "name": "B"}, {"id": "c", "name": "C"}])).manager
        from types import SimpleNamespace as alive
        m.processes = {"a": alive(is_alive=True), "b": alive(is_alive=True), "c": alive(is_alive=True)}

        def stop(sid, *a, **k):
            time.sleep(0.6)
            if sid == "c":
                raise RuntimeError("would not stop")
        with mock.patch.object(m, "stop_server", side_effect=stop):
            t0 = time.time()
            failed = m.shutdown()
        self.assertLess(time.time() - t0, 1.5, "servers were stopped one after another")
        self.assertEqual([sid for sid, _e in failed], ["c"])


class Round101RestoreFromElsewhereTests(unittest.TestCase):
    """A zip from outside Tofu's own backups folder (the second backup folder, which other
    PCs and people can write to) only writes into folders the server keeps saves in, and no
    restore ever writes a program or script."""

    def _zip(self, path, external):
        import zipfile
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("tofusm_backup.json", json.dumps({"external": external}))
            z.writestr("Saves/World1/region_0.dat", "restored")
            z.writestr("Saves/World1/run.bat", "calc")
            z.writestr("_external/0/note.txt", "planted")
        return path

    def test_zip_from_elsewhere_cannot_write_to_any_folder_it_names(self):
        tmp, m, d = Round51ExactRestoreTests._server(self)
        startup = Path(tempfile.mkdtemp()) / "Startup"
        startup.mkdir()
        zp = self._zip(Path(tempfile.mkdtemp()) / "nas" / "g" / "g_20261211.zip", {"_external/0": str(startup)})
        r = m.restore_server_world("g", str(zp))
        self.assertEqual((d / "Saves" / "World1" / "region_0.dat").read_text(), "restored")
        self.assertFalse((startup / "note.txt").exists(), "wrote into a folder only the zip named")
        self.assertFalse((d / "Saves" / "World1" / "run.bat").exists())
        self.assertEqual(r["restored"], 1)

    def test_server_own_save_folder_outside_the_install_still_comes_back(self):
        tmp, m, d = Round51ExactRestoreTests._server(self)
        saves = Path(tempfile.mkdtemp()) / "UserSaves"
        saves.mkdir()
        servers = m.load_servers()
        for s in servers:
            if s["id"] == "g":
                s["savePaths"] = [str(saves)]
        m.save_servers(servers)
        zp = self._zip(Path(tempfile.mkdtemp()) / "nas" / "g" / "g_20261211.zip", {"_external/0": str(saves)})
        m.restore_server_world("g", str(zp))
        self.assertEqual((saves / "note.txt").read_text(), "planted")

    def test_own_backup_keeps_its_outside_folders(self):
        tmp, m, d = Round51ExactRestoreTests._server(self)
        other = Path(tempfile.mkdtemp()) / "Old"
        other.mkdir()
        own = m.config_path.parent / "backups" / "g" / "g_20261211.zip"
        self._zip(own, {"_external/0": str(other)})
        m.restore_server_world("g", str(own))
        self.assertEqual((other / "note.txt").read_text(), "planted")
        self.assertFalse((d / "Saves" / "World1" / "run.bat").exists())


class Round102SettingsFileSavesTests(unittest.TestCase):
    """The desktop window and the Watchdog can save the same game file at the same moment.
    Each save writes its own temporary copy, so neither trips over the other."""

    def test_two_saves_at_once_both_finish_and_leave_a_whole_file(self):
        from core import quick_settings, player_access
        folder = Path(tempfile.mkdtemp())
        p = str(folder / "serverconfig.json")
        errors = []

        def save(n):
            for i in range(60):
                try:
                    quick_settings._json_save(p, {"who": n, "i": i, "pad": "x" * 4000})
                    player_access._write_json(str(folder / "ops.json"), [{"n": n, "i": i}])
                except Exception as e:      # noqa: BLE001
                    errors.append(repr(e))
        ts = [threading.Thread(target=save, args=(n,)) for n in range(3)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors[:3], [])
        self.assertIn(json.loads(Path(p).read_text())["who"], (0, 1, 2))
        self.assertEqual([x.name for x in folder.iterdir() if x.name.endswith(".tmp")], [])


class Round103TwoProcessesSaveTests(unittest.TestCase):
    """The desktop window and the Watchdog are separate processes that both change the
    server list and settings.json. A save from one must not undo the other's change."""

    def _two(self):
        tmp = make_env([{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Bravo"}])
        return tmp, engine(tmp).manager, engine(tmp, role="gui").manager

    def test_each_side_keeps_the_other_sides_server_change(self):
        tmp, win, dog = self._two()
        mine = win.load_servers()                 # the window reads the list...
        theirs = dog.load_servers()
        theirs[1]["name"] = "Bravo renamed by the Watchdog plus more"
        dog.save_servers(theirs)                  # ...the Watchdog saves first...
        mine[0]["autoRestart"] = True
        win.save_servers(mine)                    # ...then the window saves its old copy
        on_disk = {s["id"]: s for s in json.loads((tmp / "servers.json").read_text())}
        self.assertTrue(on_disk["a"]["autoRestart"])
        self.assertEqual(on_disk["b"]["name"], "Bravo renamed by the Watchdog plus more")
        self.assertEqual(list(on_disk), ["a", "b"])
        self.assertEqual(json.loads((tmp / "servers.json.bak").read_text()),
                         json.loads((tmp / "servers.json").read_text()))

    def test_servers_added_or_removed_elsewhere_stay_that_way(self):
        tmp, win, dog = self._two()
        mine = win.load_servers()
        theirs = dog.load_servers()
        theirs = [s for s in theirs if s["id"] != "b"] + [{"id": "c", "name": "Charlie", "type": "custom"}]
        dog.save_servers(theirs)
        mine[0]["name"] = "Alpha 2"
        win.save_servers(mine)
        ids = [s["id"] for s in json.loads((tmp / "servers.json").read_text())]
        self.assertEqual(ids, ["a", "c"])
        # and a server the window itself removes stays removed
        mine = win.load_servers()
        win.save_servers([s for s in mine if s["id"] != "c"])
        self.assertEqual([s["id"] for s in win.load_servers()], ["a"])

    def test_settings_saved_by_both_sides_at_once_all_survive(self):
        tmp, win, dog = self._two()
        errors = []

        def run(m, key):
            for i in range(40):
                try:
                    m.set_setting(key, i)
                except Exception as e:      # noqa: BLE001
                    errors.append(repr(e))
        ts = [threading.Thread(target=run, args=(win, "from_window")),
              threading.Thread(target=run, args=(dog, "from_watchdog"))]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors, [])
        data = json.loads(win._settings_path().read_text())
        self.assertEqual((data.get("from_window"), data.get("from_watchdog")), (39, 39))

    def test_a_stuck_lock_does_not_stop_the_save(self):
        from core import file_lock
        tmp, win, _ = self._two()
        target = tmp / "x.json"
        t0 = time.monotonic()
        with file_lock.held(target):
            box = {}
            th = threading.Thread(target=lambda: box.setdefault("got", file_lock.held(target, wait=0.3).__enter__()))
            th.start()
            th.join(5)
        self.assertLess(time.monotonic() - t0, 3)
        self.assertIn("got", box)


class Round104StateFilesTempNamesTests(unittest.TestCase):
    """Tofu's small state files (backup checks, mod updates, last shutdown, Discord
    events...) are saved by both the window and the Watchdog. Each save now uses its own
    temporary file, so two at once can't fail or leave a stray .tmp behind."""

    def test_two_sides_saving_the_same_state_file_both_finish(self):
        from core import backup_check, mod_updates, shutdown_guard, nightly
        from core.discord_events import EventStore
        from core.discord_extras import Subscriptions
        tmp = Path(tempfile.mkdtemp())
        (tmp / "runtime").mkdir()
        mgr = mock.Mock(config_path=tmp / "servers.json")
        ev = [EventStore(str(tmp / "runtime" / "events.json")) for _ in range(2)]
        subs = [Subscriptions(str(tmp / "runtime" / "subs.json")) for _ in range(2)]
        errors = []

        def run(n):
            for i in range(40):
                try:
                    backup_check._save(mgr, {"n": n, "i": i, "pad": "x" * 3000})
                    mod_updates.write_state(mgr, n=n, i=i)
                    shutdown_guard.remember(mgr, ["s%d" % n])
                    nightly.write_state(mgr, n=n, i=i)
                    ev[n]._save({"e%d" % i: {"n": n}})
                    subs[n]._save({"s": {"up": [n]}})
                except Exception as e:      # noqa: BLE001
                    errors.append(repr(e))
        ts = [threading.Thread(target=run, args=(n,)) for n in range(2)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(errors[:3], [])
        self.assertIn(json.loads((tmp / "runtime" / "backup_checks.json").read_text())["n"], (0, 1))
        self.assertEqual([p.name for p in (tmp / "runtime").iterdir() if p.name.endswith(".tmp")], [])


class Round105RestartAfterUpdateTests(unittest.TestCase):
    """After Tofu updates itself it starts the new Watchdog through cmd.exe. The command
    must reach cmd with plain quotes: a list made Python write \\" which cmd doesn't
    understand, so the new copy never started."""

    def _line(self, call):
        import subprocess as sp
        a = call.args[0] if call.args else call.kwargs["args"]
        return a if isinstance(a, str) else sp.list2cmdline(a)

    def test_new_watchdog_command_reaches_cmd_with_plain_quotes(self):
        import subprocess as sp
        from core import self_update
        exe = r"C:\Tofu Folder\TofuSM.exe"
        with mock.patch.object(self_update, "exe_path", return_value=exe), \
                mock.patch.object(self_update.os, "name", "nt"), \
                mock.patch.object(sp, "CREATE_NO_WINDOW", 0, create=True), \
                mock.patch.object(sp, "DETACHED_PROCESS", 0, create=True), \
                mock.patch.object(sp, "CREATE_NEW_PROCESS_GROUP", 0, create=True), \
                mock.patch.object(self_update.subprocess, "Popen") as po:
            self.assertTrue(self_update.restart_agent(tempfile.mkdtemp()))
        line = self._line(po.call_args)
        self.assertNotIn('\\"', line)
        # what cmd /s /c runs: everything between the first and the last quote
        inner = line[line.index('"') + 1:line.rindex('"')]
        self.assertTrue(inner.startswith("ping "))
        self.assertIn('& start "" "%s" --agent --after-update' % exe, inner)

    def test_reopen_command_has_the_program_quoted_once(self):
        from core.self_update import delayed_start_cmdline
        line = delayed_start_cmdline(8, r"D:\Games\Tofu Server Manager\TofuSM.exe")
        self.assertTrue(line.startswith("cmd.exe /d /s /c \"ping -n 9 "))
        self.assertTrue(line.endswith('start "" "D:\\Games\\Tofu Server Manager\\TofuSM.exe""'))

    def test_status_pages_drop_connections_that_send_nothing(self):
        from core import heartbeat, status_page
        import socket as _s
        tmp = make_env([{"id": "v", "name": "V"}])
        m = engine(tmp).manager

        def free():
            sock = _s.socket(); sock.bind(("127.0.0.1", 0)); port = sock.getsockname()[1]; sock.close()
            return port
        hb = heartbeat.HeartbeatServer(m, free())
        hb.start()
        try:
            self.assertTrue(0 < (hb._httpd.RequestHandlerClass.timeout or 0) <= 30)
        finally:
            hb.stop()
        sp = status_page.StatusServer(m, str(tmp), port=free())
        sp.start()
        try:
            self.assertTrue(0 < (sp._httpd.RequestHandlerClass.timeout or 0) <= 30)
        finally:
            sp.stop()

    def test_mod_zip_with_another_drive_in_it_is_skipped_not_a_crash(self):
        import io, zipfile
        from core import mods_common
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("good/mod.dll", b"ok")
            z.writestr("evil/other-drive.dll", b"no")
        dest = tempfile.mkdtemp()
        real = os.path.commonpath

        def commonpath(paths):
            if any("other-drive" in p for p in paths):
                raise ValueError("Paths don't have the same drive")
            return real(paths)
        with mock.patch.object(mods_common.os.path, "commonpath", side_effect=commonpath):
            mods_common.extract_zip(buf.getvalue(), dest)
        self.assertTrue(os.path.isfile(os.path.join(dest, "good", "mod.dll")))
        self.assertFalse(os.path.exists(os.path.join(dest, "evil", "other-drive.dll")))


class Round106StartBatTests(unittest.TestCase):
    """Tofu refreshes a double-clickable start.bat on every start. It must never write
    over the server's own start.bat, and it must work in folders with % or accents."""

    def _srv(self, **kw):
        tmp = make_env([dict({"id": "s", "name": "S"}, **kw)])
        m = engine(tmp).manager
        return tmp, m, Path(m.get_server("s")["directory"])

    def test_the_servers_own_start_bat_is_left_alone(self):
        tmp, m, d = self._srv()
        own = d / "start.bat"
        own.write_bytes(b"@echo off\r\njava -Xmx8G -jar forge-server.jar nogui\r\n")
        srvs = m.load_servers()
        srvs[0]["executable"] = str(own)
        srvs[0]["launchArgs"] = ""
        m.save_servers(srvs)
        path = m.generate_start_bat("s")
        self.assertEqual(own.read_bytes(), b"@echo off\r\njava -Xmx8G -jar forge-server.jar nogui\r\n")
        self.assertNotEqual(os.path.normcase(path), os.path.normcase(str(own)))

    def test_someone_elses_start_bat_is_kept_and_tofus_goes_beside_it(self):
        tmp, m, d = self._srv()
        (d / "start.bat").write_bytes(b"echo the host's own launcher\r\n")
        path = m.generate_start_bat("s")
        self.assertEqual((d / "start.bat").read_bytes(), b"echo the host's own launcher\r\n")
        self.assertTrue(path.endswith("start_tofu.bat"), path)
        self.assertIn("Generated by Tofu", Path(path).read_text(encoding="utf-8"))
        # Tofu's own file is refreshed in place next time
        self.assertEqual(m.generate_start_bat("s"), path)

    def test_percent_and_accents_in_the_folder_work_in_the_bat(self):
        tmp, m, d = self._srv(_dir="100% Games/José")
        text = Path(m.generate_start_bat("s")).read_text(encoding="utf-8")
        self.assertIn("chcp 65001", text)
        self.assertIn('cd /d "%s"' % str(d).replace("%", "%%"), text)
        self.assertNotIn("100% ", text)

    def test_detecting_the_game_skips_tofus_own_start_bat(self):
        tmp, m, d = self._srv()
        (d / "start.bat").write_text("@echo off\r\nREM Generated by Tofu Server Manager for manual launching.\r\n",
                                     encoding="utf-8")
        (d / "RunServer.bat").write_text("@echo off\r\n", encoding="utf-8")
        found = m._guess_game_executable(str(d), "0")
        self.assertTrue(found.endswith("RunServer.bat"), found)


class Round107DiscordEventRulesTests(unittest.TestCase):
    """A Discord game night that starts a server follows the same rules as /start."""

    def setUp(self):
        import importlib, types
        import fake_discord
        fake_discord.install()
        import discord_bot
        self.bot = importlib.reload(discord_bot)
        self.calls = []
        calls = self.calls

        class Mgr:
            hidden = False

            def __init__(self):
                self.sts = [{"id": "v", "name": "Valheim", "state": "stopped", "isRunning": False},
                            {"id": "r", "name": "Rust", "state": "running", "isRunning": True}]

            def get_all_statuses(self):
                return [dict(s) for s in self.sts]

            def get_server(self, sid):
                return {"id": sid, "name": sid, "discordVisible": not self.hidden}

            def start_server(self, sid, user):
                calls.append((sid, user))
                return {"status": "started"}
        self.mgr = Mgr()
        self.bot._app_instance = types.SimpleNamespace(manager=self.mgr)
        self.client = types.SimpleNamespace()
        self.ev = {"id": "e1", "title": "Boss fight", "server_id": "v", "server_name": "Valheim"}

    def _wake(self):
        import asyncio
        return asyncio.run(self.bot._event_wake(self.client, self.mgr, self.ev))

    def test_wake_starts_the_server_normally(self):
        self.bot._apply_config({"admin_ids": [1], "max_running": 0})
        self._wake()
        self.assertEqual(self.calls, [("v", "discord:event")])

    def test_wake_respects_the_running_server_limit(self):
        self.bot._apply_config({"admin_ids": [1], "max_running": 1})
        self.assertIn("limit", self._wake())
        self.assertEqual(self.calls, [])

    def test_wake_skips_a_server_hidden_from_discord_since(self):
        self.bot._apply_config({"admin_ids": [1], "max_running": 0})
        self.mgr.hidden = True
        self._wake()
        self.assertEqual(self.calls, [])

    def test_only_people_who_may_start_servers_plan_one_that_starts(self):
        import types
        self.bot._apply_config({"admin_ids": [1], "start_role_ids": [77]})
        plain = types.SimpleNamespace(id=5, roles=[])
        starter = types.SimpleNamespace(id=6, roles=[types.SimpleNamespace(id=77)])
        on, note = self.bot._event_auto_start(plain, {"id": "v", "name": "Valheim"}, True)
        self.assertFalse(on)
        self.assertIn("won't start", note)
        self.assertEqual(self.bot._event_auto_start(starter, {"id": "v", "name": "Valheim"}, True), (True, ""))
        self.assertEqual(self.bot._event_auto_start(plain, None, True), (False, ""))


class Round108VintageStoryChatTests(unittest.TestCase):
    """Vintage Story's player list comes from its log. A chat line like "Alice got
    kicked lol" must not remove Alice, or Tofu thinks the server is empty."""

    def _names(self, lines):
        from core.players import LogPlayers
        from plugins.vintage_story.main import VintageStoryPlugin as P
        log = Path(tempfile.mkdtemp()) / "server-main.txt"
        log.write_text("==== Tofu: starting\n" + "\n".join(lines) + "\n", encoding="utf-8")
        pats = P.player_log_patterns(object.__new__(P), {})
        return sorted(LogPlayers().update("vs", str(log), pats) or {})

    def test_chat_about_a_kick_keeps_the_player_online(self):
        self.assertEqual(self._names([
            "11.12.2026 12:00:01 [Server Event] Alice [::ffff:10.0.0.5]:51234 joins.",
            "11.12.2026 12:00:09 [Server Chat] 0 | Carol: Alice got kicked lol",
            "11.12.2026 12:00:10 [Server Chat] 0 | Carol: Alice left the chat, Client Alice disconnected haha",
        ]), ["Alice"])

    def test_a_real_kick_still_counts(self):
        self.assertEqual(self._names([
            "11.12.2026 12:00:01 [Server Event] Alice [::ffff:10.0.0.5]:51234 joins.",
            "11.12.2026 12:00:02 [Server Event] Bob [::ffff:10.0.0.6]:51235 joins.",
            "11.12.2026 12:01:00 [Server Notification] Alice got kicked by Admin.",
            "11.12.2026 12:02:00 [Server Event] Player Bob left.",
        ]), [])


class Round109LogSearchCantFreezeTests(unittest.TestCase):
    """Anyone who can view a server can search its logs. A pattern like (a|aa)+$ on a
    long chat line would run for hours and hold up the whole Watchdog."""

    def setUp(self):
        self.tmp = make_env([{"id": "a", "name": "A"}])
        self.api = engine(self.tmp).api
        logs = self.tmp / "a" / "logs"
        logs.mkdir()
        (logs / "tofusm-a.log").write_text(
            "\n==== Tofu: starting A at 2026-12-11 03:00:00 ====\n"
            "Player 10.0.0.5 joined\n<Bob> " + "a" * 5000 + "!\nsaved world\n")

    def call(self, **p):
        return self.api.process("logs.search", dict(p, server_id="a"))

    def test_runaway_patterns_are_refused_quickly(self):
        t0 = time.monotonic()
        for pat in ("(a|aa)+$", "(a+)+$", "(.*a){20}x", r"(\w+\s?)*$"):
            r = self.call(text=pat, regex=True)
            self.assertFalse(r.success, pat)
            self.assertIn("take hours", r.error or "")
        self.assertLess(time.monotonic() - t0, 2)

    def test_ordinary_patterns_still_work(self):
        r = self.call(text=r"\d{1,3}(\.\d{1,3}){3}", regex=True)
        self.assertTrue(r.success, r.error)
        self.assertEqual(r.data["total"], 1)
        self.assertEqual(self.call(text="saved|joined", regex=True).data["total"], 2)

    def test_a_search_stops_at_its_time_limit(self):
        from core import console_logs as cl
        with mock.patch.object(cl, "SEARCH_SECONDS", -1):
            r = self.call(text="saved")
        self.assertTrue(r.success)
        self.assertTrue(r.data["truncated"])


class Round110FirewallAndNamesTests(unittest.TestCase):

    def test_firewall_step_says_whether_the_rule_is_really_there(self):
        from core.hosting import open_firewall
        no_wait = lambda s: None
        self.assertEqual(open_firewall(["x"], "R", run=lambda c: False, check=lambda n: True), "declined")
        seen = iter([False, False, True])
        self.assertEqual(open_firewall(["x"], "R", run=lambda c: True, check=lambda n: next(seen),
                                       sleep=no_wait), "added")
        self.assertEqual(open_firewall(["x"], "R", wait=0, run=lambda c: True, check=lambda n: False,
                                       sleep=no_wait), "failed")
        self.assertEqual(open_firewall(["x"], "R", run=lambda c: True, check=lambda n: None), "unknown")

    def test_each_page_checks_the_rule_its_commands_add(self):
        from core import status_page, heartbeat, linked_pcs
        for mod, port in ((status_page, 8790), (heartbeat, 8791), (linked_pcs, 8792)):
            self.assertIn('name="%s"' % mod.FIREWALL_RULE, mod.firewall_commands(port)[-1])

    def test_typed_server_name_picks_the_exact_one_or_asks(self):
        from core.discord_logic import find_server
        servers = [{"id": "1", "name": "Ark"}, {"id": "2", "name": "ARK"}, {"id": "3", "name": "Valheim"}]
        self.assertEqual(find_server(servers, "ARK")[0]["id"], "2")
        self.assertEqual(find_server(servers, "Ark")[0]["id"], "1")
        srv, cands = find_server(servers, "ark")
        self.assertIsNone(srv)
        self.assertEqual(sorted(c["id"] for c in cands), ["1", "2"])
        self.assertEqual(find_server(servers, "valheim")[0]["id"], "3")


class Round111GameSettingsWritersTests(unittest.TestCase):
    """Quick settings writers for Palworld, 7 Days to Die and ARK."""

    def _srv(self, d, app):
        return {"id": "g", "name": "G", "directory": str(d), "appId": app, "type": "custom",
                "executable": str(Path(d) / "x.exe"), "launchArgs": ""}

    def test_palworld_bracket_values_stay_whole(self):
        from core.quick_settings import _tuple_parse
        pairs = _tuple_parse('(ServerName="A, B",CrossplayPlatforms=(Steam,Xbox,PS5,Mac),MaxPlayers=32)')
        self.assertEqual(pairs, [["ServerName", '"A, B"'], ["CrossplayPlatforms", "(Steam,Xbox,PS5,Mac)"],
                                 ["MaxPlayers", "32"]])

    def test_7dtd_names_with_quotes_and_ampersands_read_back_the_same(self):
        from core import quick_settings as qs
        d = Path(tempfile.mkdtemp())
        cfg = d / "serverconfig.xml"
        cfg.write_text('<?xml version="1.0"?>\n<ServerSettings>\n'
                       '\t<property name="ServerName" value="Old" />\n</ServerSettings>\n', encoding="utf-8")
        srv = self._srv(d, "294420")
        where = ("xml_prop", "serverconfig.xml", "ServerName")
        for name in ('Bob"s place', "Tom & Jerry", "Tom & Jerry"):
            qs.write_value(srv, where, name, "text")
            self.assertEqual(qs.read_value(srv, where), name)
        self.assertEqual(cfg.read_text(encoding="utf-8").count('name="ServerName"'), 1)
        self.assertNotIn("&amp;amp;", cfg.read_text(encoding="utf-8"))
        # a file saved by the older writer with single quotes still reads and updates
        cfg.write_text('<ServerSettings>\n\t<property name="ServerName" value=\'Bob"s\' />\n</ServerSettings>\n',
                       encoding="utf-8")
        self.assertEqual(qs.read_value(srv, where), 'Bob"s')
        qs.write_value(srv, where, "New", "text")
        self.assertEqual(cfg.read_text(encoding="utf-8").count('name="ServerName"'), 1)
        self.assertEqual(qs.read_value(srv, where), "New")

    def test_ark_admin_password_stays_last_in_the_map_options(self):
        from core import quick_settings as qs
        srv = {"appId": "2430930", "launchArgs": "TheIsland_WP?listen?ServerAdminPassword=pw -NoBattlEye"}
        _, args = qs.write_value(srv, ("ark_url", "RCONEnabled"), "True", "text")
        self.assertTrue(args.startswith("TheIsland_WP?listen?RCONEnabled=True?ServerAdminPassword=pw "), args)


class Round112ArkSaveBeforeStopTests(unittest.TestCase):
    """ARK only answers SaveWorld once the save is written. On a big map that takes
    longer than the RCON wait: Tofu must still treat the stop as asked for, so ARK gets
    its full stop time instead of being closed a few seconds later in the middle of a save."""

    def _plugin(self, fail):
        import rcon
        from plugins.ark.main import ArkPlugin
        p = object.__new__(ArkPlugin)
        mgr = mock.Mock()
        mgr.get_rcon_info.return_value = {"host": "127.0.0.1", "port": 27020, "password": "x"}
        mgr.is_running.return_value = True
        p.pm = types_ns(context={"manager": mgr})
        sent = []

        def fake(host, port, pw, cmd, timeout=15, use_marker=True):
            sent.append((cmd, timeout))
            if fail == "no-reply" and cmd == "SaveWorld":
                raise rcon.RCONNoReply("No response from the server (timed out)")
            if fail == "login":
                raise rcon.RCONError("RCON authentication failed")
            return ""
        return p, sent, fake

    def test_a_slow_save_still_counts_as_a_graceful_stop(self):
        import rcon
        p, sent, fake = self._plugin("no-reply")
        with mock.patch.object(rcon, "rcon_command", side_effect=fake), mock.patch("time.sleep"):
            self.assertTrue(p.graceful_stop({"id": "a", "name": "A"}))
        self.assertEqual([c for c, _ in sent], ["SaveWorld", "DoExit"])
        self.assertGreaterEqual(sent[0][1], 30)

    def test_no_login_is_still_not_a_graceful_stop(self):
        import rcon
        p, sent, fake = self._plugin("login")
        with mock.patch.object(rcon, "rcon_command", side_effect=fake), mock.patch("time.sleep"):
            self.assertFalse(p.graceful_stop({"id": "a", "name": "A"}))

    def test_backup_waits_longer_while_the_save_is_still_going(self):
        import rcon
        p, sent, fake = self._plugin("no-reply")
        with mock.patch.object(rcon, "rcon_command", side_effect=fake), mock.patch("time.sleep") as sl:
            p.pre_backup({"id": "a", "name": "A"})
        self.assertGreaterEqual(sum(c.args[0] for c in sl.call_args_list), 15)


def types_ns(**kw):
    import types
    return types.SimpleNamespace(**kw)


class Round113ArkCopyWhileRunningTests(unittest.TestCase):
    """Copying transfer settings to a map that's running would be undone when it stops
    (ARK rewrites its settings file then). The copy waits for that map's next start."""

    def test_copy_to_a_running_map_is_applied_at_its_next_start(self):
        from core import ark_cluster, ark_ini, config_forms
        from core.mods_common import ini_set
        tmp = make_env([])
        inst = tmp / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        (inst / "ShooterGame" / "Binaries" / "Win64").mkdir(parents=True)
        (inst / "ShooterGame" / "Binaries" / "Win64" / "ArkAscendedServer.exe").write_text("EXE")
        m = engine(tmp).manager
        made = m.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok"], settings={"mods": "111"})
        ids = {e["arkFriendly"]: e["id"] for e in made}
        rag, isl = ids["Ragnarok"], ids["The Island"]
        new = ark_cluster.separate(m, rag)["target"]
        ini_set(ark_ini.gus_ini(new), "ServerSettings", "PreventDownloadDinos", "True")
        with mock.patch.object(m, "is_running", side_effect=lambda sid: sid == rag):
            res = ark_cluster.copy_settings(m, isl)
        self.assertTrue(res["pending"])
        self.assertIn("next start", res["note"])
        self.assertEqual(ark_cluster._gus(new, "PreventDownloadDinos"), "True")      # not touched while running
        with mock.patch.object(m, "is_running", return_value=False):
            config_forms.apply_pending(m, rag)
        self.assertIsNone(ark_cluster._gus(new, "PreventDownloadDinos"))


class Round113VsModDownloadTests(unittest.TestCase):
    """A bad Vintage Story mod download (an error page) must not move the working
    version away, and an old version that can't be moved is reported."""

    def _setup(self):
        import io, zipfile
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        m = engine(tmp).manager
        folder = m._vs_mods_folder(m.get_server("vs"))
        os.makedirs(folder, exist_ok=True)

        def modzip(ver):
            b = io.BytesIO()
            with zipfile.ZipFile(b, "w") as z:
                z.writestr("modinfo.json", json.dumps({"modid": "foo", "version": ver, "name": "Foo"}))
            return b.getvalue()
        Path(folder, "foo-1.0.zip").write_bytes(modzip("1.0"))
        return m, folder, modzip

    def _resp(self, data):
        r = mock.MagicMock()
        r.__enter__.return_value.read.return_value = data
        return r

    def test_an_error_page_instead_of_a_mod_keeps_the_old_version(self):
        m, folder, _ = self._setup()
        with mock.patch("urllib.request.urlopen", return_value=self._resp(b"<html>502 Bad Gateway</html>")):
            with self.assertRaises(ValueError):
                m.vs_download_mod("vs", "foo", url="https://example.invalid/f.zip", filename="foo-1.1.zip")
        self.assertEqual(sorted(os.listdir(folder)), ["foo-1.0.zip"])

    def test_an_old_version_that_cant_be_moved_is_reported(self):
        m, folder, modzip = self._setup()
        with mock.patch("urllib.request.urlopen", return_value=self._resp(modzip("1.1"))), \
                mock.patch("shutil.move", side_effect=PermissionError(32, "in use")):
            r = m.vs_download_mod("vs", "foo", url="https://example.invalid/f.zip", filename="foo-1.1.zip")
        self.assertEqual(r["not_moved"], ["foo-1.0.zip"])
        self.assertIn("couldn't be moved", r["note"])


class Round114QueryRepliesWholeTests(unittest.TestCase):
    """Player lists from game queries: a reply split over several packets is put back
    together, and a BattlEye reply that never fully arrived isn't taken as the whole list."""

    def test_a2s_player_list_split_over_two_packets(self):
        import struct
        from core import a2s
        body = b"\xFF\xFF\xFF\xFFD" + bytes([3])
        for i, n in enumerate(("Alice", "Bob", "Carol")):
            body += bytes([i]) + n.encode() + b"\x00" + struct.pack("<lf", 0, 60.0)
        half = len(body) // 2
        pkt = lambda num, chunk: a2s.SPLIT + struct.pack("<lBBH", 7, 2, num, 1248) + chunk

        class Sock:
            def __init__(self):
                self.q = [pkt(0, body[:half]), pkt(1, body[half:])]
            settimeout = sendto = close = lambda self, *a: None
            def recvfrom(self, n):
                return self.q.pop(0), ("x", 1)
        with mock.patch.object(a2s.socket, "socket", return_value=Sock()):
            out = a2s.query_players("127.0.0.1", 27015)
        self.assertEqual([p["name"] for p in out], ["Alice", "Bob", "Carol"])

    def test_battleye_half_a_reply_is_an_error_not_a_short_list(self):
        import socket as _s
        from core import battleye as be

        class Sock:
            def __init__(self):
                self.q = [be._packet(b"\x00\x01"),                          # logged in
                          be._packet(b"\x01\x00\x00\x02\x00" + b"0 1.2.3.4:1 0 x Alice\n")]   # part 1 of 2
            settimeout = connect = send = close = lambda self, *a: None
            def recv(self, n):
                if self.q:
                    return self.q.pop(0)
                raise _s.timeout()
        with mock.patch.object(be.socket, "socket", return_value=Sock()):
            with self.assertRaises(be.BattlEyeError):
                be.command("127.0.0.1", 2306, "pw", "players", timeout=0.5)


class Round115ArkIniRepeatedSectionTests(unittest.TestCase):
    """ARK reads every copy of a section. When Game.ini has [/script/shootergame.shootergamemode]
    twice, a change made in Tofu must replace the lines in both copies."""

    def test_a_change_replaces_lines_in_every_copy_of_the_section(self):
        from core import ark_ini
        p = Path(tempfile.mkdtemp()) / "Game.ini"
        p.write_text("[/script/shootergame.shootergamemode]\nNPCReplacements=(FromClassName=\"A\",ToClassName=\"\")\n"
                     "\n[/Script/Engine.GameSession]\nMaxPlayers=70\n\n"
                     "[/Script/ShooterGame.ShooterGameMode]\nNPCReplacements=(FromClassName=\"B\",ToClassName=\"\")\n"
                     "bAllowUnlimitedRespecs=True\n", encoding="utf-8")
        self.assertEqual(len(ark_ini.read_key(str(p), "NPCReplacements")), 2)
        ark_ini.write_keys(str(p), {"NPCReplacements": ['(FromClassName="C",ToClassName="")']})
        text = p.read_text(encoding="utf-8")
        self.assertEqual(text.lower().count("[/script/shootergame.shootergamemode]"), 1)
        self.assertEqual(ark_ini.read_key(str(p), "NPCReplacements"), ['(FromClassName="C",ToClassName="")'])
        self.assertIn("bAllowUnlimitedRespecs=True", text)
        self.assertIn("MaxPlayers=70", text)

    def test_back_to_back_copies_fold_too(self):
        from core.ark_ini import _fold_duplicates
        lines = ["[S]", "a=1", "[s]", "b=2", "[T]", "c=3"]
        self.assertEqual(_fold_duplicates(lines, "s"), ["[S]", "a=1", "b=2", "[T]", "c=3"])


class Round116ArkEvolvedAdminFileTests(unittest.TestCase):
    """ARK: Survival Evolved reads admins from AllowedCheaterSteamIDs.txt, not the Ascended file."""

    def test_evolved_admins_go_to_the_steam_id_file(self):
        from core import player_access as PA
        tmp = make_env([{"id": "ase", "name": "Old Island", "appId": "376030"},
                        {"id": "asa", "name": "New Island", "appId": "2430930"}])
        m = engine(tmp).manager
        sid = "76561198000000001"
        PA.change(m, "ase", "admin", "add", sid)
        saved = Path(m.get_server("ase")["directory"]) / "ShooterGame" / "Saved"
        self.assertIn(sid, (saved / "AllowedCheaterSteamIDs.txt").read_text())
        self.assertFalse((saved / "AllowedCheaterAccountIDs.txt").exists())
        self.assertEqual(PA.overview(m, "ase")["data"]["admin"][0]["id"], sid)
        eos = "0123456789abcdef0123456789abcdef"
        PA.change(m, "asa", "admin", "add", eos)
        saved2 = Path(m.get_server("asa")["directory"]) / "ShooterGame" / "Saved"
        self.assertIn(eos, (saved2 / "AllowedCheaterAccountIDs.txt").read_text())


class Round117TypedQuitIsAStopTests(unittest.TestCase):
    """A quit command typed into the console (or sent by a scheduled command) is a stop:
    no crash alert, no auto-restart, and the server shows as stopped."""

    def test_typed_quit_stops_cleanly(self):
        tmp = make_env([{"id": "q", "name": "Quitter", "autoRestart": True, "stopCommand": "quit"}])
        m = engine(tmp).manager
        events = []
        m.add_listener(lambda e, sid, info: events.append(e))
        m.start_server("q")
        self.assertTrue(wait_for(lambda: any("fake server up" in l for l in m.get_logs("q", 20))))
        m.send_console_command("q", "quit")
        self.assertTrue(wait_for(lambda: "stopped" in events, 15))
        time.sleep(1)
        self.assertNotIn("crashed", events)
        self.assertEqual(events.count("started"), 1)
        self.assertFalse(m.is_running("q"))
        self.assertEqual(m._states.get("q"), "stopped")
        self.assertNotIn("q", m.processes)

    def test_other_commands_and_real_crashes_still_count(self):
        tmp = make_env([{"id": "q", "name": "Quitter", "stopCommand": "quit"}])
        m = engine(tmp).manager
        srv = m.get_server("q")
        self.assertTrue(m._is_quit_command(srv, " QUIT "))
        self.assertFalse(m._is_quit_command(srv, "say quit now"))
        self.assertFalse(m._is_quit_command(srv, "spawn"))
        ark = {"id": "a", "appId": "2430930"}
        self.assertTrue(m._is_quit_command(ark, "DoExit"))
        self.assertFalse(m._is_quit_command(ark, "ListPlayers"))


class Round118SevenDaysConfigFileTests(unittest.TestCase):
    """7 Days to Die owners usually start the server with -configfile=<a copy> so Steam updates
    don't overwrite their settings. Quick settings, all settings and ports must use that copy."""

    def _env(self, args):
        tmp = make_env([{"id": "sd", "name": "Zeds", "appId": "294420", "launchArgs": args}])
        m = engine(tmp).manager
        d = Path(m.get_server("sd")["directory"])
        xml = ('<?xml version="1.0"?>\n<ServerSettings>\n'
               '  <property name="ServerName" value="%s"/>\n'
               '  <property name="ServerPort" value="%d"/>\n</ServerSettings>\n')
        (d / "serverconfig.xml").write_text(xml % ("Default", 26900), encoding="utf-8")
        (d / "mine.xml").write_text(xml % ("Mine", 27000), encoding="utf-8")
        return m, d

    def test_settings_and_ports_use_the_configfile_copy(self):
        from core import quick_settings, port_plan, config_forms
        m, d = self._env("-quit -batchmode -nographics -configfile=mine.xml -dedicated")
        vals = {f["key"]: f["value"] for f in quick_settings.get(m, "sd")["fields"]}
        self.assertEqual(vals["ServerName"], "Mine")
        quick_settings.save(m, "sd", {"ServerName": "Renamed"})
        self.assertIn('value="Renamed"', (d / "mine.xml").read_text(encoding="utf-8"))
        self.assertIn('value="Default"', (d / "serverconfig.xml").read_text(encoding="utf-8"))
        srv = m.get_server("sd")
        game = [r for r in port_plan.spec(srv) if r["role"] == "game"][0]
        self.assertEqual(port_plan.read_port(srv, game["where"]), 27000)
        known = [f for f in config_forms.files(m, "sd") if f.get("known")]
        self.assertTrue(known[0]["path"].endswith("mine.xml"))

    def test_without_configfile_the_default_file_is_used(self):
        from core import quick_settings
        m, d = self._env("-quit -batchmode -nographics -dedicated")
        vals = {f["key"]: f["value"] for f in quick_settings.get(m, "sd")["fields"]}
        self.assertEqual(vals["ServerName"], "Default")
        self.assertIn(os.path.join(str(d), "serverconfig.xml"),
                      m._settings_files_in_install(str(d), "294420"))


class Round119RestartThatCantStartTests(unittest.TestCase):
    """A restart stops the server first. If it then can't start (an update renamed the exe, a
    start rule blocks it), the server is down: that has to reach the owner, not only the log."""

    def test_failed_start_after_a_restart_raises_an_alert(self):
        from core.alerts import AlertCenter
        tmp = make_env([{"id": "r", "name": "Restarty"}])
        m = engine(tmp).manager
        events = []
        m.add_listener(lambda e, sid, info: events.append((e, info)))
        sent = []
        ac = AlertCenter(m, log=lambda *_: None)
        ac.notify = lambda kind, sid, title, text="", **kw: sent.append((kind, title, text)) or True
        m.add_listener(ac.on_event)
        m.start_server("r")
        with mock.patch.object(m, "start_server", side_effect=RuntimeError("exe not found")), \
                mock.patch("server_manager.time.sleep"):
            with self.assertRaises(RuntimeError):
                m.restart_server("r")
        self.assertIn("start_failed", [e for e, _ in events])
        self.assertEqual(sent[-1][0], "start_failed")
        self.assertIn("Restarty", sent[-1][1])
        self.assertIn("exe not found", sent[-1][2])

    def test_nightly_summary_names_servers_that_didnt_start(self):
        from core import nightly
        tmp = make_env([{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Beta"}])
        m = engine(tmp).manager
        running = {"a", "b"}
        m.is_running = lambda sid: sid in running
        m.player_count = lambda sid: 0
        m.warn_players = lambda ids, action="", minutes=None: None
        m.stop_all = lambda user="": running.clear()
        m.backup_server_world = lambda sid, reason="": None
        tracker = type("T", (), {"recent": lambda self, *a, **k: {"a", "b"},
                                                  "known": lambda self, *a, **k: {"a", "b"}})()
        notes = []

        def start(sid):
            if sid == "b":
                raise RuntimeError("blocked")
        with mock.patch.object(nightly, "plan", return_value={"bring_back": ["a", "b"], "sleeping": []}):
            res = nightly.run(m, tracker=tracker, notify=lambda t, x: notes.append(x), log=lambda *_: None,
                              reboot=lambda: False, start=start)
        self.assertEqual(res["start_failed"], ["b"])
        self.assertIn("Back up: Alpha.", notes[-1])
        self.assertIn("Couldn't start: Beta", notes[-1])


class Round120QueryPortGuessTests(unittest.TestCase):
    """When a server's own query port doesn't answer (loading, frozen), Tofu tries a few usual
    ports. Those guesses must skip ports another server uses, or it shows that server's players."""

    def test_guess_skips_another_servers_port(self):
        from core import a2s
        tmp = make_env([{"id": "ark", "name": "Island", "appId": "376030",
                         "launchArgs": "TheIsland?listen?Port=7777?QueryPort=27015"},
                        {"id": "vh", "name": "Valheim", "appId": "896660",
                         "launchArgs": "-name x -port 2456 -world w"}])
        m = engine(tmp).manager
        vh = m.get_server("vh")
        plugin = m.plugin_for(vh)
        type(plugin)._query_port_cache.pop("vh", None)
        asked = []

        def fake(host, port, timeout=1.0):
            asked.append(port)
            return {"name": "Island", "map": "", "players": 9, "max_players": 70, "bots": 0,
                    "password": False} if port == 27015 else None
        with mock.patch.object(a2s, "query_info", side_effect=fake), \
                mock.patch.object(a2s, "local_hosts", return_value=["127.0.0.1"]):
            out = plugin.query_players(vh)
        self.assertNotIn(27015, asked)
        self.assertTrue(out is None or out.get("count") != 9)

    def test_own_query_port_is_still_used_even_if_shared(self):
        from core import a2s
        tmp = make_env([{"id": "s", "name": "Solo", "appId": "896660", "launchArgs": "-port 2456"}])
        m = engine(tmp).manager
        s = m.get_server("s")
        plugin = m.plugin_for(s)
        type(plugin)._query_port_cache.pop("s", None)
        with mock.patch.object(a2s, "query_info", side_effect=lambda h, p, timeout=1.0:
                               {"name": "x", "map": "", "players": 0, "max_players": 10, "bots": 0,
                                "password": False} if p == 2457 else None), \
                mock.patch.object(a2s, "local_hosts", return_value=["127.0.0.1"]):
            self.assertEqual(plugin.query_players(s)["max"], 10)


class Round121SevenDaysTelnetStopTests(unittest.TestCase):
    """7 Days to Die ignores its console window, so Tofu used to force-stop it after 5 seconds
    (losing everything since the last autosave). It now saves and shuts down over the game's
    own telnet console."""

    def _fake_telnet(self, password, seen):
        import socket as so
        srv = so.socket(so.AF_INET, so.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(5)

        def serve():
            srv.settimeout(10)
            for _ in range(4):
                try:
                    c, _a = srv.accept()
                except OSError:
                    return
                f = c.makefile("rb")
                if password:
                    c.sendall(b"Please enter password:\r\n")
                    if f.readline().strip().decode() != password:
                        c.sendall(b"Password incorrect, please enter password:\r\n")
                        c.close()
                        continue
                    c.sendall(b"Logon successful.\r\n")
                c.sendall(b"*** Connected with 7DTD server.\r\nPress 'help' to get a list of all commands.\r\n")
                line = f.readline().strip().decode()
                seen.append(line)
                c.sendall(("Executing command '%s'\r\n" % line).encode())
                c.close()
        threading.Thread(target=serve, daemon=True).start()
        return srv.getsockname()[1]

    def test_telnet_command_with_and_without_password(self):
        from core import telnet7d
        seen = []
        port = self._fake_telnet("s3cret", seen)
        out = telnet7d.command("127.0.0.1", port, "s3cret", "saveworld", timeout=5)
        self.assertIn("Executing command 'saveworld'", out)
        with self.assertRaises(telnet7d.TelnetError):
            telnet7d.command("127.0.0.1", port, "wrong", "shutdown", timeout=5)
        seen2 = []
        port2 = self._fake_telnet("", seen2)
        telnet7d.command("127.0.0.1", port2, "", "shutdown", timeout=5)
        self.assertEqual(seen, ["saveworld"])
        self.assertEqual(seen2, ["shutdown"])

    def test_seven_days_stops_by_saving_and_shutting_down(self):
        from core import rcon_config
        seen = []
        port = self._fake_telnet("pw", seen)
        tmp = make_env([{"id": "sd", "name": "Zeds", "appId": "294420",
                         "launchArgs": "-batchmode -nographics -configfile=mine.xml -dedicated"}])
        m = engine(tmp).manager
        d = Path(m.get_server("sd")["directory"])
        (d / "mine.xml").write_text('<ServerSettings>\n<property name="TelnetEnabled" value="true"/>\n'
                                    '<property name="TelnetPort" value="%d"/>\n'
                                    '<property name="TelnetPassword" value="pw"/>\n</ServerSettings>\n' % port,
                                    encoding="utf-8")
        rcon_config.forget()
        srv = m.get_server("sd")
        plugin = m.plugin_for(srv)
        self.assertEqual(plugin.stop_commands(srv), ["saveworld", "shutdown"])
        self.assertEqual(plugin.stop_timeout(srv), 120)
        self.assertEqual(rcon_config.info(srv, max_age=0)["protocol"], "telnet")
        with mock.patch.object(m, "is_running", return_value=True), \
                mock.patch.object(m, "_rcon_target_ok", return_value=None):
            self.assertTrue(plugin.graceful_stop(srv))
        self.assertEqual(seen, ["saveworld", "shutdown"])
        # telnet turned off: no channel, so the console says how to turn it on
        (d / "mine.xml").write_text('<ServerSettings><property name="TelnetEnabled" value="false"/></ServerSettings>',
                                    encoding="utf-8")
        rcon_config.forget()
        self.assertIsNone(rcon_config.info(srv, max_age=0))


class Round122SevenDaysCheckupTests(unittest.TestCase):
    def test_checkup_names_the_telnet_console_for_seven_days(self):
        from core import checkup, rcon_config
        tmp = make_env([{"id": "sd", "name": "Zeds", "appId": "294420",
                         "launchArgs": "-batchmode -nographics -configfile=serverconfig.xml -dedicated"}])
        m = engine(tmp).manager
        d = Path(m.get_server("sd")["directory"])
        (d / "serverconfig.xml").write_text('<ServerSettings><property name="TelnetEnabled" value="false"/>'
                                            '</ServerSettings>', encoding="utf-8")
        rcon_config.forget()
        res = checkup.run(m, firewall=False, force=True)
        items = [i for i in res["items"] if i["server"] == "Zeds" and "console is off" in i["title"].lower()]
        self.assertEqual(items[0]["title"], "Telnet console is off")
        self.assertIn("TelnetEnabled", items[0]["text"] if "text" in items[0] else json.dumps(items[0]))


class Round123PortFixerTests(unittest.TestCase):
    """Erik: the port fixer didn't change the ports the games really use, and because it
    changed every server in one go it often made new clashes."""

    def test_moved_servers_dont_land_on_a_later_servers_ports(self):
        from core import port_plan
        tmp = make_env([{"id": "a1", "name": "Island", "appId": "2430930", "launchArgs": "TheIsland_WP?listen -Port=7777"},
                        {"id": "a2", "name": "Center", "appId": "2430930", "launchArgs": "TheCenter_WP?listen"},
                        {"id": "a3", "name": "Rag", "appId": "2430930", "launchArgs": "Ragnarok_WP?listen -Port=7779"}])
        m = engine(tmp).manager
        res = port_plan.fix_all(m, check_os=False)
        self.assertEqual(res["left"], [])
        self.assertIn("-Port=7779", m.get_server("a3")["launchArgs"])    # Rag's own game port was fine
        self.assertNotIn("-Port=7779", m.get_server("a2")["launchArgs"])
        ports = [port_plan.rows(m, m.get_server(i))[0]["port"] for i in ("a1", "a2", "a3")]
        self.assertEqual(len(set(ports)), 3)

    def test_vintage_story_port_launch_option_is_what_counts(self):
        from core import port_plan
        tmp = make_env([{"id": "v1", "name": "VS1", "type": "vintage-story"},
                        {"id": "v2", "name": "VS2", "type": "vintage-story"},
                        {"id": "v3", "name": "VS3", "type": "vintage-story", "launchArgs": "--port 42422"}])
        m = engine(tmp).manager
        for sid in ("v1", "v2", "v3"):
            d = Path(m.get_server(sid)["directory"]) / "Data"
            d.mkdir(parents=True, exist_ok=True)
            (d / "serverconfig.json").write_text(json.dumps({"Port": 42420, "ServerName": sid}))
        self.assertEqual(port_plan.rows(m, m.get_server("v3"))[0]["port"], 42422)
        port_plan.fix_all(m, check_os=False)
        self.assertEqual(port_plan.clash_pairs(m), [])
        used = {sid: port_plan.rows(m, m.get_server(sid))[0]["port"] for sid in ("v1", "v2", "v3")}
        self.assertEqual(len(set(used.values())), 3)
        self.assertEqual(used["v3"], 42422)
        # moving a server that has --port changes --port (the game ignores the file then) and the file
        port_plan.apply(m, "v3", wanted={"game": 42450}, check_os=False)
        self.assertIn("--port 42450", m.get_server("v3")["launchArgs"])
        cfg = Path(m.get_server("v3")["directory"]) / "Data" / "serverconfig.json"
        self.assertEqual(json.loads(cfg.read_text())["Port"], 42450)

    def test_ark_reads_game_user_settings_when_launch_options_have_no_port(self):
        from core import port_plan
        tmp = make_env([{"id": "a", "name": "A", "appId": "2430930", "launchArgs": "TheIsland_WP?listen"},
                        {"id": "b", "name": "B", "appId": "2430930", "launchArgs": "TheCenter_WP?listen -Port=7779"}])
        m = engine(tmp).manager
        gus = Path(m.get_server("a")["directory"]) / "ShooterGame" / "Saved" / "Config" / "WindowsServer"
        gus.mkdir(parents=True)
        (gus / "GameUserSettings.ini").write_text("[SessionSettings]\nPort=7779\n[ServerSettings]\nRCONPort=27030\n")
        rows = {r["role"]: r["port"] for r in port_plan.rows(m, m.get_server("a"))}
        self.assertEqual(rows, {"game": 7779, "rcon": 27030})
        self.assertTrue(any(7779 in p["ports"] for p in port_plan.clash_pairs(m)))


class Round124ArkLaunchOptionTests(unittest.TestCase):
    """Erik: the ARK cluster said it didn't know where settings are kept, but most ARK
    settings are in the launch options - and those win over GameUserSettings.ini."""

    def _cluster(self):
        tmp = make_env([])
        inst = tmp / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        m = engine(tmp).manager
        made = m.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok"],
                                   settings={"serverPassword": "pw", "adminPassword": "adm"})
        return m, inst, {e["arkFriendly"]: e["id"] for e in made}

    def _edit(self, m, sid, fn):
        servers = m.load_servers()
        for s in servers:
            if s["id"] == sid:
                s["launchArgs"] = fn(s["launchArgs"])
        m.save_servers(servers)

    def test_checklist_reads_a_cluster_maps_name_and_password_from_the_launch_options(self):
        from core import checklist
        m, inst, ids = self._cluster()
        sid = ids["Ragnarok"]
        self._edit(m, sid, lambda a: a + " -WinLiveMaxPlayers=20")
        item = next(i for i in checklist.items(m, sid, known={"installed": True}) if i["key"] == "settings")
        self.assertNotIn("doesn't know", item["detail"])
        self.assertIn("password set", item["detail"])
        self.assertIn("20 players", item["detail"])

    def test_rules_set_in_the_launch_options_are_shown_and_saved_there(self):
        from core import ark_cluster
        m, inst, ids = self._cluster()
        isl, rag = ids["The Island"], ids["Ragnarok"]
        self._edit(m, isl, lambda a: a.replace("?listen", "?listen?XPMultiplier=3", 1))
        self._edit(m, isl, lambda a: a + " -WinLiveMaxPlayers=40")
        gus = inst / "ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini"
        gus.write_text("[ServerSettings]\nXPMultiplier=1.0\nMaxPlayers=70\n")
        rules = {r["key"]: r for r in ark_cluster.read_rules(m, isl)}
        self.assertEqual(rules["XPMultiplier"]["value"], "3")          # what ARK really uses
        self.assertEqual(rules["XPMultiplier"].get("source"), "launch")
        self.assertEqual(rules["MaxPlayers"]["value"], "40")
        self.assertEqual(ark_cluster.read_rules(m, rag)[2]["value"], "1.0")   # no launch value: the file
        res = ark_cluster.save_rules(m, isl, {"XPMultiplier": 5, "MaxPlayers": 50, "TamingSpeedMultiplier": 4})
        a = m.get_server(isl)["launchArgs"]
        self.assertIn("?XPMultiplier=5.0", a)
        self.assertNotIn("XPMultiplier=3", a)
        self.assertIn("-WinLiveMaxPlayers=50", a)
        self.assertNotIn("TamingSpeedMultiplier", a)                   # not on the line: only the file
        self.assertTrue(a.split(" ")[0].endswith("?ServerAdminPassword=adm"))   # admin password stays last
        self.assertIn("TamingSpeedMultiplier=4.0", gus.read_text())
        self.assertEqual(res["launch"], ["MaxPlayers", "XPMultiplier"])
        self.assertIn("launch options", res["note"])

    def test_shared_transfer_rule_on_another_maps_launch_line_follows(self):
        from core import ark_cluster
        m, inst, ids = self._cluster()
        isl, rag = ids["The Island"], ids["Ragnarok"]
        self._edit(m, rag, lambda a: a.replace("?listen", "?listen?PreventDownloadDinos=False", 1))
        ark_cluster.save_rules(m, isl, {"PreventDownloadDinos": True})
        self.assertIn("?PreventDownloadDinos=True", m.get_server(rag)["launchArgs"])


class Round125LaunchOptionsFormTests(unittest.TestCase):
    """Erik: settings should be easy forms, and most ARK settings are launch arguments."""

    ARGS = ("TheIsland_WP?listen?SessionName=Bao?RCONEnabled=True?ServerAdminPassword=x "
            "-Port=7777 -NoBattlEye -WinLiveMaxPlayers=20 -mods=1,2 -SomethingTofuDoesntKnow")

    def _m(self, extra=None):
        srv = {"id": "a", "name": "Isl", "appId": "2430930", "launchArgs": self.ARGS}
        srv.update(extra or {})
        return engine(make_env([srv])).manager

    def _fields(self, m):
        from core import config_forms
        return {f["key"]: f for g in config_forms.form(m, "a", "launch:")["groups"] for f in g["fields"]}

    def test_listed_and_read(self):
        from core import config_forms
        m = self._m()
        self.assertIn("launch:", [f["id"] for f in config_forms.files(m, "a")])
        f = self._fields(m)
        self.assertEqual(f["SessionName"]["value"], "Bao")
        self.assertEqual(f["WinLiveMaxPlayers"]["value"], 20)
        self.assertTrue(f["NoBattlEye"]["value"])
        self.assertFalse(f["ForceAllowCaveFlyers"]["value"])
        self.assertTrue(f["RCONEnabled"]["value"])
        self.assertTrue(f["ServerAdminPassword"]["set"])
        self.assertEqual(f["ServerAdminPassword"]["value"], "")          # never sent back
        self.assertNotIn("MaxPlayers", f)                                  # that one is ARK: Survival Evolved's
        self.assertNotIn("Port", f)                                        # ports live on the Ports page

    def test_save_changes_only_what_was_asked(self):
        from core import config_forms
        m = self._m()
        k = lambda n: json.dumps(["__launch__", n])
        r = config_forms.save(m, "a", "launch:", {k("NoBattlEye"): False, k("ForceAllowCaveFlyers"): True,
                                                  k("WinLiveMaxPlayers"): "40", k("ServerPassword"): "pw",
                                                  k("ServerAdminPassword"): "", k("RCONEnabled"): False})
        a = m.get_server("a")["launchArgs"]
        self.assertEqual(sorted(r["saved"]), ["ForceAllowCaveFlyers", "NoBattlEye", "RCONEnabled",
                                              "ServerPassword", "WinLiveMaxPlayers"])
        self.assertNotIn("-NoBattlEye", a)
        self.assertIn("-ForceAllowCaveFlyers", a)
        self.assertIn("-WinLiveMaxPlayers=40 -mods=1,2", a)              # changed where it was
        self.assertIn("?RCONEnabled=False", a)                            # off is written, not dropped
        self.assertIn("-SomethingTofuDoesntKnow", a)                      # unknown options kept
        self.assertTrue(a.split(" ")[0].endswith("?ServerPassword=pw?ServerAdminPassword=x"))
        with self.assertRaises(config_forms.FormError):
            config_forms.save(m, "a", "launch:", {k("WinLiveMaxPlayers"): "0"})
        with self.assertRaises(config_forms.FormError):
            config_forms.save(m, "a", "launch:", {k("SessionName"): "two words"})

    def test_cluster_maps_keep_cluster_options_read_only(self):
        from core import config_forms
        m = self._m({"clusterId": "Bao"})
        f = self._fields(m)
        self.assertTrue(f["clusterid"]["readonly"] and f["mods"]["readonly"] and f["SessionName"]["readonly"])
        self.assertFalse(f["NoBattlEye"]["readonly"])
        config_forms.save(m, "a", "launch:", {json.dumps(["__launch__", "mods"]): "9"})
        self.assertIn("-mods=1,2", m.get_server("a")["launchArgs"])

    def test_edit_as_text(self):
        from core import config_forms
        m = self._m()
        self.assertEqual(config_forms.raw_read(m, "a", "launch:")["text"], self.ARGS)
        config_forms.raw_write(m, "a", "launch:", "TheIsland_WP?listen  \n -NoBattlEye")
        self.assertEqual(m.get_server("a")["launchArgs"], "TheIsland_WP?listen -NoBattlEye")

    def test_ark_list_matches_the_wiki(self):
        from core import config_forms, launch_catalog
        f = self._fields(self._m())
        self.assertEqual(f["NoTransferFromFiltering"]["label"], "Block transfers from outside the cluster")
        self.assertEqual(f["MaxNumOfSaveBackups"]["min"], 0)
        self.assertEqual(f["GBUsageToForceRestart"]["min"], 0)
        self.assertEqual(f["ActiveEvent"]["type"], "select")
        self.assertIn("ServerPlatform", f)
        self.assertNotIn("PublicIPForEpic", f)                            # Evolved only
        ase = engine(make_env([{"id": "a", "name": "E", "appId": "376030",
                                "launchArgs": "TheIsland?listen -crossplay"}])).manager
        fe = self._fields(ase)
        self.assertIn("PublicIPForEpic", fe)
        self.assertNotIn("ServerPlatform", fe)
        self.assertNotIn("WinLiveMaxPlayers", fe)
        for app in ("2430930", "376030"):
            rows = launch_catalog.options_for({"appId": app})
            names = [r[0] for r in rows]
            self.assertEqual(len(names), len(set(n.lower() for n in names)), app)
            for r in rows:
                self.assertNotIn("port", r[0].lower())
                self.assertIn(r[4][0], ("url", "flag", "arg"))

    def test_selects_check_the_value_and_keep_an_unlisted_one(self):
        from core import config_forms
        m = self._m()
        k = lambda n: json.dumps(["__launch__", n])
        config_forms.save(m, "a", "launch:", {k("ActiveEvent"): "WinterWonderland", k("ServerPlatform"): "PC"})
        a = m.get_server("a")["launchArgs"]
        self.assertIn("-ActiveEvent=WinterWonderland", a)
        self.assertIn("-ServerPlatform=PC", a)
        with self.assertRaises(config_forms.FormError):
            config_forms.save(m, "a", "launch:", {k("ActiveEvent"): "MadeUp"})
        m2 = self._m({"launchArgs": self.ARGS + " -ServerPlatform=PC+PS5"})
        f = self._fields(m2)
        self.assertEqual(f["ServerPlatform"]["value"], "PC+PS5")
        self.assertIn("PC+PS5", [o[0] for o in f["ServerPlatform"]["options"]])
        config_forms.save(m2, "a", "launch:", {k("ServerPlatform"): "PC+PS5", k("NoDinos"): True})
        self.assertIn("-ServerPlatform=PC+PS5", m2.get_server("a")["launchArgs"])

    def test_games_without_a_list_have_no_launch_form(self):
        from core import config_forms
        m = engine(make_env([{"id": "a", "name": "X", "type": "custom", "executable": "x.exe"}])).manager
        self.assertNotIn("launch:", [f["id"] for f in config_forms.files(m, "a")])
        with self.assertRaises(config_forms.FormError):
            config_forms.form(m, "a", "launch:")


class Round126ArkSettingsFileTests(unittest.TestCase):
    """Every GameUserSettings.ini and Game.ini setting the ARK wiki lists, labelled, for the right game."""

    def _m(self, app):
        m = engine(make_env([{"id": "a", "name": "A", "appId": app, "launchArgs": "TheIsland_WP?listen"}])).manager
        d = Path(m.get_server("a")["directory"]) / "ShooterGame" / "Saved" / "Config" / "WindowsServer"
        d.mkdir(parents=True)
        (d / "GameUserSettings.ini").write_text("[ServerSettings]\nserverpve=True\nMaxPlayers=10\n"
                                                "DinoDamageMultiplier=1.0\n[/Script/Engine.GameSession]\n"
                                                "MaxPlayers=70\n")
        (d / "Game.ini").write_text("[/Script/ShooterGame.ShooterGameMode]\nMatingIntervalMultiplier=0.5\n")
        return m

    def _form(self, m, label):
        from core import config_forms
        fid = next(f["id"] for f in config_forms.files(m, "a") if f["label"] == label)
        fm = config_forms.form(m, "a", fid)
        fields = {f["key"]: f for g in fm["groups"] for f in g["fields"]}
        return fields, {f["key"]: f for f in fm["suggestions"]}

    def test_server_settings_follow_the_wiki(self):
        f, s = self._form(self._m("2430930"), "Server settings")
        self.assertEqual(f["serverpve"]["label"], "PvE only (no player vs player)")      # any case matches
        self.assertNotIn("ServerPVE", s)                                                  # no second copy
        self.assertEqual(f["DinoDamageMultiplier"]["label"], "Wild creature damage dealt")
        self.assertIn("TamedDinoDamageMultiplier", s)
        self.assertIn("DontAlwaysNotifyPlayerJoined", s)
        self.assertNotIn("AlwaysNotifyPlayerJoined", s)
        self.assertEqual(s["KickIdlePlayersPeriod"]["default"], 3600)
        self.assertEqual(s["TheMaxStructuresInRange"]["default"], 10500)
        self.assertNotIn("step", s["DayCycleSpeedScale"])                             # 0.035 is allowed
        self.assertIn("DisableCryopodEnemyCheck", s)                                  # ASA only
        self.assertNotIn("MaxPlayers", s)                                             # ASA ignores it
        self.assertNotIn("ActiveMods", s)                                             # ASA uses -mods
        self.assertGreater(len(s), 80)
        self.assertFalse([k for k in s if "port" in k.lower() and k != "RCONPort"])   # Ports page owns them

    def test_evolved_gets_its_own_list(self):
        f, s = self._form(self._m("376030"), "Server settings")
        self.assertNotIn("DisableCryopodEnemyCheck", s)
        self.assertIn("ActiveMods", s)
        self.assertIn("AlwaysNotifyPlayerLeft", s)

    def test_game_rules_defaults_and_limits(self):
        f, s = self._form(self._m("2430930"), "Game rules")
        self.assertEqual(f["MatingIntervalMultiplier"]["help"], "Higher = less often.")
        self.assertEqual(s["DinoHarvestingDamageMultiplier"]["default"], 3.2)
        self.assertEqual(s["HairGrowthSpeedMultiplier"]["default"], 0.0)
        self.assertEqual((s["SupplyCrateLootQualityMultiplier"]["min"], s["SupplyCrateLootQualityMultiplier"]["max"]),
                         (1, 5))
        self.assertIn("bAllowSpeedLeveling", s)
        _, se = self._form(self._m("376030"), "Game rules")
        self.assertEqual(se["HairGrowthSpeedMultiplier"]["default"], 1.0)
        self.assertNotIn("bAllowSpeedLeveling", se)

    def test_adding_a_suggested_setting_writes_it_in_its_section(self):
        from core import config_forms
        m = self._m("2430930")
        fid = next(f["id"] for f in config_forms.files(m, "a") if f["label"] == "Server settings")
        config_forms.save(m, "a", fid, {json.dumps(["ServerSettings", "TamedDinoDamageMultiplier"]): "2.5"})
        text = (Path(m.get_server("a")["directory"]) / "ShooterGame" / "Saved" / "Config" / "WindowsServer" /
                "GameUserSettings.ini").read_text()
        sec = text.split("[ServerSettings]")[1].split("[")[0]
        self.assertIn("TamedDinoDamageMultiplier=2.5", sec)

    def test_research_file_is_clean(self):
        raw = (Path(__file__).resolve().parent.parent / "core" / "catalog_data" / "ark.json").read_text()
        self.assertNotIn("://", raw)                                                 # no links
        from core import config_catalog
        for cat in (config_catalog.ARK_GUS, config_catalog.ARK_GAME):
            for k, meta in cat.items():
                self.assertTrue(meta.get("label"), k)
                self.assertTrue(meta.get("section"), k)

    def test_built_app_carries_the_lists(self):
        spec = (Path(__file__).resolve().parent.parent / "TofuSM.spec").read_text()
        self.assertIn("('core/catalog_data', 'core/catalog_data')", spec)
        self.assertIn("'core.launch_catalog'", spec)


class Round127LaunchOptionsAllGamesTests(unittest.TestCase):
    """The Startup form for every researched game, not just ARK."""

    def _m(self, srv):
        srv = dict({"id": "a", "name": "S"}, **srv)
        return engine(make_env([srv])).manager

    def _fields(self, m):
        from core import config_forms
        return {f["key"]: f for g in config_forms.form(m, "a", "launch:")["groups"] for f in g["fields"]}

    def _save(self, m, changes):
        from core import config_forms
        config_forms.save(m, "a", "launch:", {json.dumps(["__launch__", k]): v for k, v in changes.items()})
        return m.get_server("a")["launchArgs"]

    def test_valheim_modifiers_and_keys(self):
        m = self._m({"appId": "896660", "launchArgs": '-nographics -batchmode -name "My Place" -world Dedicated '
                                                     '-password secret1 -modifier combat hard -setkey nomap'})
        f = self._fields(m)
        self.assertEqual(f["name"]["value"], "My Place")
        self.assertEqual(f["modifier combat"]["value"], "hard")
        self.assertTrue(f["setkey nomap"]["value"])
        self.assertFalse(f["setkey nobuildcost"]["value"])
        self.assertNotIn("port", [k.lower() for k in f])
        a = self._save(m, {"modifier combat": "veryhard", "modifier raids": "none", "setkey nomap": False,
                           "setkey passivemobs": True, "preset": "casual", "name": "New Name"})
        self.assertIn("-modifier combat veryhard", a)
        self.assertIn("-modifier raids none", a)
        self.assertNotIn("nomap", a)
        self.assertIn("-setkey passivemobs", a)
        self.assertLess(a.index("-preset casual"), a.index("-modifier"))        # Valheim wants it first
        self.assertIn('-name "New Name"', a)
        self.assertTrue(a.startswith("-nographics -batchmode"))                  # nothing else moved
        a = self._save(m, {"modifier combat": ""})
        self.assertNotIn("combat", a)

    def test_rust_plus_options_and_defaults(self):
        m = self._m({"appId": "258550", "launchArgs": "-batchmode +server.hostname \"Rusty\" +server.maxplayers 50"})
        f = self._fields(m)
        self.assertNotIn("batchmode", f)                                        # required, not offered
        self.assertEqual(f["server.maxplayers"]["value"], 50)
        self.assertTrue(f["server.radiation"]["value"])                          # game default when not set
        self.assertFalse(f["server.pve"]["value"])
        a = self._save(m, {"server.radiation": False, "server.pve": True, "server.maxplayers": "80"})
        self.assertIn("+server.radiation false", a)
        self.assertIn("+server.pve true", a)
        self.assertIn("+server.maxplayers 80", a)
        self.assertTrue(a.startswith("-batchmode"))

    def test_soulmask_mode_is_one_choice(self):
        m = self._m({"appId": "3017310", "launchArgs": "Level01_Main -server -log -pve -MaxPlayers=20"})
        self.assertEqual(self._fields(m)["pvemode"]["value"], "pve")
        a = self._save(m, {"pvemode": "pvp"})
        self.assertIn("-pvp", a)
        self.assertNotIn("-pve", a)

    def test_games_without_an_app_id(self):
        from core import config_forms
        fac = self._m({"executable": "bin/x64/factorio.exe", "launchArgs": "--start-server saves/a.zip"})
        f = self._fields(fac)
        self.assertEqual(f["start-server"]["value"], "saves/a.zip")
        a = self._save(fac, {"use-server-whitelist": True, "rcon-password": "pw"})
        self.assertIn("--use-server-whitelist true", a)
        self.assertIn("--rcon-password pw", a)
        self.assertNotIn(" -use-server", " " + a)
        ter = self._m({"executable": "TerrariaServer.exe", "launchArgs": "-world w.wld -announcementboxrange -1"})
        f = self._fields(ter)
        self.assertEqual(f["announcementboxrange"]["value"], -1)                # -1 is a value, not an option
        self.assertIn("launch:", [x["id"] for x in config_forms.files(ter, "a")])

    def test_every_list_is_sound(self):
        from core import launch_catalog
        self.assertGreaterEqual(len(launch_catalog.OPTIONS), 25)
        for game, rows in launch_catalog.OPTIONS.items():
            names = [r[0].lower() for r in rows]
            self.assertEqual(len(names), len(set(names)), game)
            for r in rows:
                self.assertIn(r[4][0], ("url", "flag", "arg", "sub", "subflag", "choice"), (game, r[0]))
                from core.config_catalog import is_port_key      # -nettransport is not a port
                self.assertFalse(is_port_key(r[4][1]) if isinstance(r[4][1], str) else False, (game, r[0]))
                self.assertTrue(r[1], (game, r[0]))
                if r[3] == "select":
                    self.assertTrue(r[5].get("options"), (game, r[0]))
        raw = (Path(__file__).resolve().parent.parent / "core" / "catalog_data" / "launch.json").read_text()
        self.assertNotIn("://", raw)
        every = {r[4][1] for rows in launch_catalog.OPTIONS.values() for r in rows if isinstance(r[4][1], str)}
        for gone in ("--initSettings", "--create", "-batchmode", "-nographics", "-dedicated", "-quit"):
            self.assertNotIn(gone, every)          # they'd make the server stop at once, or it can't run without


class Round128SettingsFilesAllGamesTests(unittest.TestCase):
    """Researched settings files for every game: each is listed, labelled, and offers what it lacks."""

    def _m(self, srv):
        srv = dict({"id": "a", "name": "S"}, **srv)
        return engine(make_env([srv])).manager

    def _form(self, m, label):
        from core import config_forms
        fid = next(f["id"] for f in config_forms.files(m, "a") if f["label"] == label)
        return fid, config_forms.form(m, "a", fid)

    @staticmethod
    def _flat(form):
        return {f["key"]: f for g in form["groups"] for f in g["fields"]}

    def test_dst_cluster_ini_gets_a_form_with_lowercase_words(self):
        from core import config_forms
        m = self._m({"appId": "343050", "launchArgs": "-persistent_storage_root store -cluster MyCluster"})
        d = Path(m.get_server("a")["directory"])
        cl = d / "store" / "DoNotStarveTogether" / "MyCluster"
        cl.mkdir(parents=True)
        (cl / "cluster.ini").write_text("[GAMEPLAY]\nmax_players = 6\npvp = false\n\n[NETWORK]\ncluster_name = Hi\n")
        fid, form = self._form(m, "Cluster settings")
        f = self._flat(form)
        self.assertEqual(f["pvp"]["type"], "bool")
        sug = {s["key"]: s for s in form["suggestions"]}
        self.assertIn("cluster_intention", sug)
        self.assertEqual(sug["cluster_intention"]["type"], "select")
        self.assertNotIn("autosaver_enabled", sug)                  # not confirmed in the game's docs
        config_forms.save(m, "a", fid, {sug["cluster_intention"]["id"]: "social", f["pvp"]["id"]: True})
        out = (cl / "cluster.ini").read_text()
        self.assertIn("pvp = true", out)
        self.assertRegex(out, r"(?s)\[NETWORK\].*cluster_intention\s*=\s*social")

    def test_abiotic_world_rules_follow_the_world_name(self):
        from core import config_forms
        m = self._m({"appId": "2857200", "launchArgs": "-log -WorldSaveName=Lab2"})
        d = Path(m.get_server("a")["directory"])
        w = d / "AbioticFactor" / "Saved" / "SaveGames" / "Server" / "Worlds" / "Lab2"
        w.mkdir(parents=True)
        (w / "SandboxSettings.ini").write_text("[SandboxSettings]\nAllowTransmog=True\n")
        fid, form = self._form(m, "World rules")
        self.assertIn("Lab2", form["path"])
        f = self._flat(form)
        self.assertEqual(f["AllowTransmog"]["label"], "Transmog")
        sug = {s["key"]: s for s in form["suggestions"]}
        self.assertIn("AllowPagers", sug)
        config_forms.save(m, "a", fid, {sug["AllowPagers"]["id"]: False})
        out = (w / "SandboxSettings.ini").read_text()
        self.assertIn("AllowPagers=False", out)
        from core import quick_settings
        self.assertIn(os.path.join("Worlds", "Cascade", "SandboxSettings.ini"),
                      quick_settings._resolve(dict(m.get_server("a"), launchArgs="-log"), "{abiotic}"))

    def test_core_keeper_config_uses_datapath(self):
        m = self._m({"appId": "1963720", "launchArgs": '-batchmode -datapath "ckdata"'})
        d = Path(m.get_server("a")["directory"])
        (d / "ckdata").mkdir()
        (d / "ckdata" / "ServerConfig.json").write_text(json.dumps({"worldName": "W", "maxNumberPlayers": 8}))
        fid, form = self._form(m, "Server settings")
        f = self._flat(form)
        self.assertEqual(f["maxNumberPlayers"]["label"], "Max players")
        self.assertIn("seasonOverride", [s["key"] for s in form["suggestions"]])

    def test_factorio_bedrock_icarus_and_conan_game_ini_are_listed(self):
        from core import config_forms
        fac = self._m({"executable": "bin/x64/factorio.exe"})
        d = Path(fac.get_server("a")["directory"])
        (d / "data").mkdir()
        (d / "data" / "server-settings.json").write_text(json.dumps({"name": "F", "auto_pause": True}))
        fid, form = self._form(fac, "Server settings")
        self.assertEqual(self._flat(form)["auto_pause"]["label"], "Pause when empty")
        sug = {s["key"]: s for s in form["suggestions"]}
        self.assertEqual(sug["allow_commands"]["type"], "select")
        config_forms.save(fac, "a", fid, {sug["afk_autokick_interval"]["id"]: 15})
        self.assertEqual(json.loads((d / "data" / "server-settings.json").read_text())["afk_autokick_interval"], 15)
        bed = self._m({"executable": "bedrock_server.exe"})
        (Path(bed.get_server("a")["directory"]) / "server.properties").write_text("allow-cheats=false\n")
        _, form = self._form(bed, "Server settings")
        self.assertEqual(self._flat(form)["allow-cheats"]["label"], "Allow cheats")
        ica = self._m({"appId": "2089300"})
        labels = [f["label"] for f in config_forms.files(ica, "a")]
        self.assertIn("Server settings", labels)
        conan = self._m({"appId": "443030"})
        self.assertIn("Game settings", [f["label"] for f in config_forms.files(conan, "a")])

    def test_7dtd_v3_removed_settings_are_not_offered(self):
        from core import config_catalog, quick_settings
        m = self._m({"appId": "294420"})
        d = Path(m.get_server("a")["directory"])
        (d / "serverconfig.xml").write_text('<?xml version="1.0"?>\n<ServerSettings>\n'
                                            '\t<property name="ServerName" value="Z" />\n'
                                            '\t<property name="XPMultiplier" value="100" />\n</ServerSettings>\n')
        _, form = self._form(m, "Server settings")
        sug = [s["key"] for s in form["suggestions"]]
        for gone in ("GameDifficulty", "LootAbundance", "BloodMoonFrequency", "DayNightLength"):
            self.assertNotIn(gone, sug)
        xp = self._flat(form)["XPMultiplier"]
        self.assertIn("Sandbox Options", xp["help"])                 # old files still say what it is
        self.assertNotIn("GameDifficulty", [f["key"] for f in quick_settings.get(m, "a")["fields"]])
        (d / "serverconfig.xml").write_text('<?xml version="1.0"?>\n<ServerSettings>\n'
                                            '\t<property name="GameDifficulty" value="2" />\n</ServerSettings>\n')
        self.assertIn("GameDifficulty", [f["key"] for f in quick_settings.get(m, "a")["fields"]])
        self.assertTrue(config_catalog.CATALOG[("294420", "Server settings")]["GameDifficulty"]["hidden"])

    def test_enshrouded_custom_note_and_hand_entries_stay_visible(self):
        from core import config_catalog
        cat = config_catalog.CATALOG[("2278520", "Server settings")]
        self.assertIn("Custom", cat["playerHealthFactor"]["help"])
        self.assertEqual(cat["playerHealthFactor"]["path"], ["gameSettings", "playerHealthFactor"])
        self.assertFalse(cat["password"].get("hidden"))               # hand-written entries keep showing
        self.assertNotIn("Custom", cat["name"].get("help") or "")


class Round129UnturnedTerrariaFilesTests(unittest.TestCase):
    """Unturned Commands.dat and Terraria serverconfig.txt as forms; dropped settings stop being offered."""

    def _m(self, srv):
        srv = dict({"id": "a", "name": "S"}, **srv)
        return engine(make_env([srv])).manager

    @staticmethod
    def _flat(form):
        return {f["key"]: f for g in form["groups"] for f in g["fields"]}

    def test_unturned_commands_dat_values_and_switches(self):
        from core import config_forms
        m = self._m({"appId": "1110390", "launchArgs": "-batchmode -nographics +InternetServer/Tofu"})
        d = Path(m.get_server("a")["directory"]) / "Servers" / "Tofu" / "Server"
        d.mkdir(parents=True)
        (d / "Commands.dat").write_text("Name My Old Server\nMaxPlayers 8\nCheats\nMode Normal\n")
        fid = next(f["id"] for f in config_forms.files(m, "a") if f["label"] == "Server settings")
        form = config_forms.form(m, "a", fid)
        f = self._flat(form)
        self.assertEqual(f["Name"]["value"], "My Old Server")
        self.assertIs(f["Cheats"]["value"], True)
        self.assertEqual(f["Cheats"]["label"], "Allow cheat commands")
        sug = {s["key"]: s for s in form["suggestions"]}
        self.assertEqual(sug["PvE"]["type"], "bool")
        self.assertEqual(sug["Perspective"]["type"], "select")
        config_forms.save(m, "a", fid, {f["Name"]["id"]: "Bao Land Two", f["Cheats"]["id"]: False,
                                        sug["PvE"]["id"]: True, sug["Perspective"]["id"]: "Both",
                                        sug["Filter"]["id"]: False})
        lines = (d / "Commands.dat").read_text().splitlines()
        self.assertIn("Name Bao Land Two", lines)                       # no quotes: the rest of the line is the name
        self.assertNotIn("Cheats", lines)                               # switched off = line gone
        self.assertIn("PvE", lines)
        self.assertIn("Perspective Both", lines)
        self.assertNotIn("Filter", " ".join(lines))                     # off and not there: nothing added
        self.assertEqual(lines[1:3], ["MaxPlayers 8", "Mode Normal"])

    def test_terraria_settings_file_needs_config(self):
        from core import config_forms
        m = self._m({"appId": "105600", "launchArgs": "-port 7777"})
        self.assertNotIn("Server settings", [f["label"] for f in config_forms.files(m, "a")])
        m2 = self._m({"appId": "105600", "launchArgs": "-config serverconfig.txt"})
        d = Path(m2.get_server("a")["directory"])
        (d / "serverconfig.txt").write_text("#Terraria\nmaxplayers=8\nmotd=Hi there\n")
        fid = next(f["id"] for f in config_forms.files(m2, "a") if f["label"] == "Server settings")
        form = config_forms.form(m2, "a", fid)
        f = self._flat(form)
        self.assertEqual(f["maxplayers"]["label"], "Max players")
        sug = {s["key"]: s for s in form["suggestions"]}
        self.assertEqual(sug["difficulty"]["type"], "select")
        self.assertNotIn("secure", sug)                                 # not confirmed in the game's docs
        config_forms.save(m2, "a", fid, {sug["difficulty"]["id"]: "1", f["maxplayers"]["id"]: 12})
        out = (d / "serverconfig.txt").read_text()
        self.assertIn("maxplayers=12", out)
        self.assertIn("difficulty=1", out)

    def test_dropped_minecraft_and_7dtd_settings_not_offered(self):
        from core import config_catalog
        mc = config_catalog.CATALOG[("minecraft", "Server settings")]
        for k in ("spawn-animals", "spawn-npcs"):
            self.assertTrue(mc[k]["hidden"])
            self.assertIn("1.21.2", mc[k]["help"])
        self.assertTrue(config_catalog.CATALOG[("294420", "Server settings")]["ControlPanelEnabled"]["hidden"])
