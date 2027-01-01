"""Round 131: the start file Tofu writes, and the launch line Tofu runs, are right for every game.

Every game in the catalog is added the way the Add Server form adds it, with a stand-in
program in a temporary folder. Nothing real is installed or started.
"""
import os
import re
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(__file__))
from test_engine import make_env, engine, wait_for  # noqa: E402
from core import game_catalog as gc, game_defaults as gd  # noqa: E402
import server_manager as sm  # noqa: E402


def add_like_the_form(m, preset, d):
    exe = gc.windows_exe(preset.get("executable"))
    entry = {"id": "a", "name": "My Server", "type": preset.get("type", "custom"), "directory": d,
             "executable": os.path.join(d, exe) if exe else None, "launchArgs": preset.get("args") or "",
             "appId": preset.get("appId"), "port": preset.get("port"), "autoRestart": True}
    entry["launchArgs"] = gd.new_server_args(entry, [])
    servers = m.load_servers()
    servers.append(entry)
    m.save_servers(servers)
    if exe:
        fp = os.path.join(d, exe)
        os.makedirs(os.path.dirname(fp), exist_ok=True)
        Path(fp).write_text("@echo off\n" if fp.lower().endswith(".bat") else "x")
    return exe


def bat_lines(path):
    return Path(path).read_bytes().decode("utf-8").split("\r\n")


class EveryGameStartFile(unittest.TestCase):

    def test_every_game_start_file_matches_what_tofu_runs(self):
        problems = []
        checked = 0
        for name, p in sorted(gc.GAME_PRESETS.items()):
            tmp = make_env([{"id": "x", "name": "x"}])
            m = engine(tmp).manager
            d = os.path.join(str(tmp), "srv")
            os.makedirs(d, exist_ok=True)
            exe = add_like_the_form(m, p, d)
            if exe == "hlds.exe":
                for mod in ("cstrike", "valve"):
                    os.makedirs(os.path.join(d, mod, "maps"), exist_ok=True)
                    Path(d, mod, "liblist.gam").write_text("x")
                    Path(d, mod, "maps", "de_dust2.bsp").write_text("x")
            try:
                m._fill_required_args(m.get_server("a"))
                srv = m.get_server("a")
                bat = m.generate_start_bat("a")
                if not os.path.isfile(bat):
                    continue          # Forge's own run.bat
                lines = bat_lines(bat)
                if os.path.basename(bat).lower() == "run.bat":
                    continue
                try:
                    plan = m.launch_plan(srv, windows=True)
                except RuntimeError:      # needs Java, which the test PC hasn't got
                    plan = None
                if plan is None:
                    checked += 1
                    continue
                cmd = plan["cmd"] if isinstance(plan["cmd"], str) else sm.subprocess.list2cmdline(plan["cmd"])
                cmd = re.sub(r'^cmd\.exe /d /c "(.*)"$', r"call \1", cmd).replace("%", "%%")
                if cmd not in lines:
                    problems.append("%s: start file doesn't run %r" % (name, cmd))
                for k, v in plan["env"].items():
                    if ("set %s=%s" % (k, v)) not in lines:
                        problems.append("%s: start file misses %s" % (name, k))
                if (plan["exe"] or "").lower().endswith(".bat") and not any(l.startswith("call ") for l in lines):
                    problems.append("%s: runs a .bat without call" % name)
                if lines[-2:] != ["if errorlevel 1 pause", ""]:
                    problems.append("%s: start file doesn't pause on an error" % name)
                checked += 1
            except Exception as e:
                problems.append("%s: %s: %s" % (name, type(e).__name__, e))
        self.assertEqual(problems, [])
        self.assertGreater(checked, 100)

    def test_every_map_first_game_gets_its_map(self):
        for app in ("2430930", "376030", "808040", "824360"):
            args, _ = gd.required({"appId": app, "name": "My Server", "port": 7777, "launchArgs": ""})
            self.assertTrue(args and not args.startswith("-"), (app, args))
        ark, _ = gd.required({"appId": "2430930", "name": "My Server", "port": 7777, "launchArgs": ""})
        self.assertIn("?SessionName=", ark)
        self.assertIn("-Port=7777", ark)
        ase, _ = gd.required({"appId": "376030", "name": "My Server", "port": 7777, "launchArgs": ""})
        self.assertIn("-server", ase)
        self.assertIn("-log", ase)
        kept, notes = gd.required({"appId": "2430930", "name": "x", "launchArgs": "Ragnarok_WP?listen -Port=7790"})
        self.assertTrue(kept.startswith("Ragnarok_WP?listen"), kept)    # a map already there is kept


class HalfLifeEngine(unittest.TestCase):

    def _dir(self, mods, maps=("de_dust2",), cycle=None):
        d = Path(make_env([{"id": "x", "name": "x"}])) / "hl"
        for mod in mods:
            (d / mod / "maps").mkdir(parents=True, exist_ok=True)
            (d / mod / "liblist.gam").write_text("x")
            for mp in maps:
                (d / mod / "maps" / (mp + ".bsp")).write_text("x")
        if cycle:
            (d / mods[0] / "mapcycle.txt").write_text(cycle)
        return str(d)

    def test_game_map_players_and_port(self):
        d = self._dir(["valve", "cstrike"])
        args, _ = gd.required({"appId": "90", "directory": d, "port": 27016, "launchArgs": ""})
        self.assertTrue(args.startswith("-console"), args)
        self.assertEqual(gd._value(args, "-game"), "cstrike")
        self.assertEqual(gd._value(args, "+map"), "de_dust2")
        self.assertEqual(gd._value(args, "+maxplayers"), "16")
        self.assertEqual(gd._value(args, "-port"), "27016")
        again, notes = gd.required({"appId": "90", "directory": d, "port": 27016, "launchArgs": args})
        self.assertEqual((again, notes), (args, []))

    def test_mapcycle_map_used_when_it_exists(self):
        d = self._dir(["dod"], maps=("dod_avalanche", "dod_anzio"), cycle="// maps\ndod_avalanche\n")
        args, _ = gd.required({"appId": "90", "directory": d, "launchArgs": ""})
        self.assertEqual(gd._value(args, "+map"), "dod_avalanche")

    def test_steamcmd_downloads_the_named_game(self):
        tmp = make_env([{"id": "cs", "name": "CS", "appId": "90", "launchArgs": "-game cstrike +map de_dust2"}])
        m = engine(tmp).manager
        d = m.get_server("cs")["directory"]
        calls = []

        def fake(pre, post, acct, log_path=None, **k):
            calls.append(list(post))
            Path(log_path).write_text("Success! App '90' fully installed.")
            return mock.Mock(returncode=0)
        with mock.patch.object(m, "_steamcmd_run", side_effect=fake), mock.patch("time.sleep"):
            m._steamcmd_app_update_now("90", d, False, "", "", False)
        self.assertEqual(calls[0][:6], ["+app_set_config", "90", "mod", "cstrike", "+app_update", "90"])

    def test_half_life_itself_needs_no_mod(self):
        self.assertEqual(gd.goldsrc_mod_for([{"directory": "/x", "launchArgs": "-game valve"}], "/x"), "valve")
        self.assertEqual(gd.goldsrc_mod_for([{"directory": "/x", "launchArgs": "+map a"}], "/x"), "")

    def test_presets_name_the_game(self):
        hl = {n: p for n, p in gc.GAME_PRESETS.items() if str(p.get("appId")) == "90"}
        self.assertGreaterEqual(len(hl), 8)
        for n, p in hl.items():
            self.assertTrue(gd._value(p.get("args") or "", "-game"), n)


class OtherGamesNeedTheirOptions(unittest.TestCase):

    def test_unturned(self):
        args, _ = gd.required({"appId": "1110390", "launchArgs": ""})
        self.assertTrue(args.startswith("-nographics -batchmode") or args.startswith("-batchmode -nographics"), args)
        self.assertIn("+InternetServer/Tofu", args)

    def test_dayz(self):
        args, _ = gd.required({"appId": "223350", "port": 2402, "launchArgs": ""})
        for part in ("-config=serverDZ.cfg", "-port=2402", "-profiles=profiles"):
            self.assertIn(part, args)

    def test_batchmode_and_log_games(self):
        for app, flag in (("1963720", "-batchmode"), ("258550", "-batchmode"), ("443030", "-log"),
                          ("1690800", "-unattended"), ("3792580", "-log"), ("412680", "-log")):
            args, _ = gd.required({"appId": app, "launchArgs": ""})
            self.assertIn(flag, args.split(), app)

    def test_v_rising_keeps_saves_beside_the_server(self):
        args, _ = gd.required({"appId": "1829350", "launchArgs": ""})
        self.assertIn("-persistentDataPath", args)

    def test_moria_preset_knows_its_program(self):
        moria = [p for p in gc.GAME_PRESETS.values() if "moria" in str(p.get("name", "")).lower()
                 or str(p.get("appId")) == "3349480"]
        self.assertTrue(moria)
        for p in moria:
            self.assertTrue(p.get("executable"))


class SettingsTheGameNeedsAtStart(unittest.TestCase):

    def test_steam_app_id_set_for_valheim_v_rising_7_days(self):
        self.assertEqual(gd.game_env({"appId": "896660"}), {"SteamAppId": "892970"})
        self.assertEqual(gd.game_env({"appId": "1829350"}), {"SteamAppId": "1604030"})
        self.assertEqual(gd.game_env({"appId": "294420"})["SteamGameId"], "251570")
        self.assertEqual(gd.game_env({"appId": "730"}), {})

    def test_the_running_game_sees_them(self):
        code = "import os;open('env.txt','w').write(os.environ.get('SteamAppId',''))"
        tmp = make_env([{"id": "v", "name": "V", "_mode": "normal"}])
        m = engine(tmp).manager
        servers = m.load_servers()
        servers[0]["launchArgs"] = '-c "%s"' % code
        servers[0]["appId"] = "896660"
        servers[0]["autoRestart"] = False
        m.save_servers(servers)
        with mock.patch.object(gd, "required", side_effect=lambda s: (s.get("launchArgs") or "", [])), \
                mock.patch.object(gd, "start_blocker", return_value=""):
            m.start_server("v")
        d = m.get_server("v")["directory"]
        self.assertTrue(wait_for(lambda: os.path.isfile(os.path.join(d, "env.txt"))))
        time.sleep(0.3)
        self.assertEqual(Path(d, "env.txt").read_text(), "892970")
        try:
            m.stop_server("v")
        except Exception:
            pass

    def test_valheim_start_file_sets_them(self):
        tmp = make_env([{"id": "v", "name": "V"}])
        m = engine(tmp).manager
        s = m.load_servers()
        s[0].update(appId="896660", executable=os.path.join(s[0]["directory"], "valheim_server.exe"),
                    launchArgs="-name x")
        m.save_servers(s)
        Path(s[0]["directory"], "valheim_server.exe").write_text("x")
        lines = bat_lines(m.generate_start_bat("v"))
        self.assertIn("set SteamAppId=892970", lines)
        self.assertLess(lines.index("set SteamAppId=892970"),
                        [i for i, l in enumerate(lines) if "valheim_server.exe" in l][0])


class StartFileSteamCmdLine(unittest.TestCase):
    def test_folder_first_then_login_with_the_branch(self):
        from unittest import mock
        tmp = make_env([{"id": "v", "name": "V"}])
        m = engine(tmp).manager
        s = m.load_servers()
        s[0].update(appId="896660", updateBeforeStart=True, steamBranch="public-test",
                    executable=os.path.join(s[0]["directory"], "valheim_server.exe"))
        s[0]["directory"] = s[0]["directory"] + os.sep
        m.save_servers(s)
        Path(s[0]["directory"], "valheim_server.exe").write_text("x")
        with mock.patch.object(m, "_steamcmd_path", lambda download=False: "C:\\S\\steamcmd.exe"):
            lines = bat_lines(m.generate_start_bat("v"))
        line = next(l for l in lines if "steamcmd.exe" in l)
        self.assertLess(line.index("+force_install_dir"), line.index("+login"))
        self.assertIn("-beta public-test", line)
        self.assertNotIn(os.sep + '"', line)              # no backslash right before a closing quote


class StartFileUsesTheSameLauncher(unittest.TestCase):

    def test_bat_program_is_called(self):
        tmp = make_env([{"id": "b", "name": "B"}])
        m = engine(tmp).manager
        s = m.load_servers()
        fp = os.path.join(s[0]["directory"], "StartServer.bat")
        Path(fp).write_text("@echo off\n")
        s[0].update(executable=fp, launchArgs="-x 1")
        m.save_servers(s)
        lines = bat_lines(m.generate_start_bat("b"))
        self.assertTrue(any(l.startswith("call ") and "StartServer.bat" in l for l in lines), lines)

    def test_windows_command_shape_is_used_on_any_pc(self):
        cmd = sm.build_launch_command("C:\\g\\run.bat", "-a", windows=True)
        text = cmd if isinstance(cmd, str) else sm.subprocess.list2cmdline(cmd)
        self.assertTrue(text.lower().startswith("cmd.exe"), text)
