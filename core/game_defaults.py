"""Launch options some games refuse to start without.

Most dedicated servers start with no options at all. A few exit straight away
unless they're told certain things - Valheim needs a server name, a world name
and a password of at least 5 characters (that isn't part of the server name).
Tofu fills in whatever is missing when the server is added and again before
each start (so servers added another way are fixed too), and says what it chose
in the console log; everything can be changed in the server's Settings tab.
"""

from __future__ import annotations

import os
import re
import secrets
from typing import List, Tuple

WORDS = ("amber", "birch", "cedar", "delta", "ember", "fjord", "grove", "harbor", "iris", "juniper",
         "kestrel", "lumen", "maple", "north", "otter", "pine", "quill", "raven", "stone", "tundra",
         "umber", "valley", "willow", "yarrow", "zephyr")


def make_password() -> str:
    """Easy to read out to friends: two words and two digits, e.g. "cedar-otter42"."""
    return "%s-%s%02d" % (secrets.choice(WORDS), secrets.choice(WORDS), secrets.randbelow(100))


def _has(args: str, flag: str) -> bool:
    return re.search(r'(?i)(^|\s)%s(\s|$)' % re.escape(flag), args or "") is not None


def _value(args: str, flag: str) -> str:
    m = re.search(r'(?i)(?:^|\s)%s\s+("([^"]*)"|(\S+))' % re.escape(flag), args or "")
    return (m.group(2) if m.group(2) is not None else m.group(3)) if m else ""


def _set(args: str, flag: str, value: str) -> str:
    quoted = '"%s"' % value if re.search(r"\s", value) else value
    if _has(args, flag):
        return re.sub(r'(?i)((?:^|\s)%s\s+)("[^"]*"|\S+)' % re.escape(flag), lambda m: m.group(1) + quoted, args,
                      count=1)
    return ("%s %s %s" % (args or "", flag, quoted)).strip()


def required(srv: dict) -> Tuple[str, List[str]]:
    """(launch options with anything missing filled in, notes on what was added)."""
    app = str(srv.get("appId") or "")
    args = srv.get("launchArgs") or ""
    notes: List[str] = []
    if app == "896660":                                   # Valheim
        name = _value(args, "-name") or (srv.get("name") or "Tofu server")
        if not _value(args, "-name"):
            args = _set(args, "-name", name)
            notes.append('server name "%s"' % name)
        if not _value(args, "-port"):
            args = _set(args, "-port", str(srv.get("port") or 2456))
        if not _value(args, "-world"):
            args = _set(args, "-world", "Dedicated")
            notes.append('world "Dedicated"')
        pw = _value(args, "-password")
        if len(pw) < 5 or pw.lower() in name.lower():
            pw = make_password()
            while pw.lower() in name.lower():
                pw = make_password()
            args = _set(args, "-password", pw)
            notes.append("a password (Valheim needs one with at least 5 characters - it's shown in the Settings "
                         "tab; give it to your friends)")
        if not _has(args, "-nographics"):
            args = ("-nographics -batchmode " + args).strip()
        if not _value(args, "-public"):
            args = _set(args, "-public", "0")
    elif app not in SOURCE and _is_srcds(srv) and not _value(args, "-game"):
        # Any Source engine server (CS:S, HL2DM, DoD:S, mods ...) needs -game <its folder> and a map
        mod, mapname = _source_mod(srv.get("directory") or "")
        if mod:
            args = ("-game %s %s" % (mod, args)).strip()
            notes.append("game folder %s" % mod)
            if mapname and not _value(args, "+map"):
                args = _set(args, "+map", mapname)
                notes.append("start map %s" % mapname)
            if not _value(args, "-port"):
                args = _set(args, "-port", str(srv.get("port") or 27015))
            if not _has(args, "-console"):
                args = (args + " -console").strip()
    elif app == "90" or _exe(srv) == "hlds.exe":         # Half-Life engine (CS 1.6, DoD, TFC...)
        if not _value(args, "-game"):
            mod = _goldsrc_installed(srv.get("directory") or "")
            if mod:
                args = ("-game %s %s" % (mod, args)).strip()
                notes.append("game folder %s" % mod)
        mod = _value(args, "-game") or "valve"
        if not _value(args, "+map"):
            mapname = _goldsrc_map(srv.get("directory") or "", mod)
            args = _set(args, "+map", mapname)
            notes.append("start map %s" % mapname)
        if not _value(args, "+maxplayers"):
            args = _set(args, "+maxplayers", "16")
        if not _value(args, "-port"):
            args = _set(args, "-port", str(srv.get("port") or 27015))
        if not _has(args, "-console"):
            args = ("-console " + args).strip()
    elif app in ("2430930", "376030", "808040", "824360") and \
            (not args.strip() or args.lstrip().startswith(("-", "+"))):
        # ARK and the other Unreal games that start on a map: with no map on the line they
        # load nothing anyone can join.
        from core.quick_settings import FIRST_MAP
        first = FIRST_MAP[app]
        if app in ("2430930", "376030"):
            from server_manager import ark_session_token
            first += "?SessionName=" + ark_session_token(srv.get("name") or "Tofu")
        args = (first + " " + args).strip()
        notes.append("start map %s" % FIRST_MAP[app].split("?")[0].rsplit("/", 1)[-1])
        if app in ("2430930", "376030") and not re.search(r"(?i)(^|\s)-port=", args) and srv.get("port"):
            args += " -Port=%s" % srv["port"]
        if app == "376030":
            for f in ("-server", "-log"):
                if not _has(args, f):
                    args += " " + f
    elif app == "1110390":                                # Unturned hosts nothing without +InternetServer/<id>
        if not re.search(r"(?i)(^|\s)\+\w*server/\S+", args):
            sd = os.path.join(srv.get("directory") or "", "Servers")
            try:
                dirs = [n for n in os.listdir(sd) if os.path.isdir(os.path.join(sd, n))]
            except OSError:
                dirs = []
            sid = dirs[0] if len(dirs) == 1 else "Tofu"
            args = (args + " +InternetServer/" + sid).strip()
            notes.append("its server folder (Servers/%s)" % sid)
        for f in ("-nographics", "-batchmode"):
            if not _has(args, f):
                args = (f + " " + args).strip()
    elif app == "223350":                                 # DayZ: its settings file, port and profile folder
        if not re.search(r"(?i)(^|\s)-config=", args):
            args = (args + " -config=serverDZ.cfg").strip()
            notes.append("its settings file (serverDZ.cfg)")
        if not re.search(r"(?i)(^|\s)-port=", args):
            args += " -port=%s" % (srv.get("port") or 2302)
        if not re.search(r"(?i)(^|\s)-profiles=", args):
            args += " -profiles=profiles"
    elif app == "1829350":                                # V Rising
        # Like Sons of the Forest: its saves default to the Windows user's AppData, shared by
        # every V Rising server on the PC. A server with nothing there keeps them in its own folder.
        if not _either(args, "-persistentDataPath"):
            shared = os.path.join(os.path.expanduser("~"), "AppData", "LocalLow", "Stunlock Studios",
                                  "VRisingServer")
            if not os.path.isdir(os.path.join(shared, "Saves")):
                args = (args + " -persistentDataPath save-data").strip()
                notes.append("its own save folder (save-data, inside the server folder)")
    elif app in SOURCE:                                   # CS2 / TF2 / L4D2: no map, no server
        game, mapname = SOURCE[app]
        if app == "730" and not _has(args, "-dedicated"):
            args = ("-dedicated " + args).strip()
        if game and not _value(args, "-game"):
            args = ("-game %s " % game + args).strip()
        if not _value(args, "+map"):
            args = _set(args, "+map", mapname)
            notes.append("start map %s" % mapname)
        if not _value(args, "-port"):
            args = _set(args, "-port", str(srv.get("port") or 27015))
        if app != "730" and not _has(args, "-console"):
            args = (args + " -console").strip()
    elif not app and _exe(srv) == "factorio.exe":         # Factorio's own zip
        # It needs a start mode and its settings file named on the command line; without them
        # it opens as a game, not a server.
        if not any(_has(args, f) for f in ("--start-server-load-latest", "--start-server",
                                           "--start-server-load-scenario")):
            args = (args + " --start-server-load-latest").strip()
            notes.append("start with the newest save")
        if not _value(args, "--server-settings"):
            d = srv.get("directory") or "."
            sep = "\\" if "\\" in d or ":" in d else "/"
            args = _set(args, "--server-settings", d.rstrip("\\/") + sep + "data" + sep + "server-settings.json")
            notes.append("its settings file (data/server-settings.json)")
        if not _value(args, "--port"):
            args = _set(args, "--port", str(srv.get("port") or 34197))
    elif app == "105600" or (not app and _exe(srv) in TERRARIA_EXES):   # Terraria asks which world to load
        if not _value(args, "-config") and not _value(args, "-world"):
            d = srv.get("directory") or "."
            world = d.rstrip("\\/") + ("\\" if "\\" in d or ":" in d else "/") + "Worlds" + \
                ("\\" if "\\" in d or ":" in d else "/") + "Tofu.wld"
            args = _set(args, "-autocreate", "2")
            args = _set(args, "-worldname", "Tofu")
            args = _set(args, "-world", world)
            notes.append('a world called "Tofu" (made on the first start)')
        if not _value(args, "-port"):
            args = _set(args, "-port", str(srv.get("port") or 7777))
        if not _value(args, "-players") and not _value(args, "-maxplayers") and not _value(args, "-config"):
            args = _set(args, "-maxplayers", "8")  # as the Startup form writes it; with -config, its maxplayers= line counts (the line would win)
        if _exe(srv) == "start-tmodloaderserver.bat" and not _has(args, "-nosteam") \
                and not _has(args, "-steam"):
            # its start file otherwise stops to ask whether to use Steam
            args = ("-nosteam " + args).strip()
    elif _exe(srv) == "svends.exe":                       # Sven Co-op (Half-Life engine)
        if not _has(args, "-console"):
            args = ("-console " + args).strip()
        if not _value(args, "+map"):
            args = _set(args, "+map", "_server_start")
            notes.append("start map _server_start")
        if not _value(args, "+maxplayers"):
            args = _set(args, "+maxplayers", "12")
        if not _value(args, "-port"):
            args = _set(args, "-port", str(srv.get("port") or 27015))
    elif not app and _exe(srv) == "pathoftitansserver.exe":   # Path of Titans (Alderon's own download)
        for flag, value in (("-BranchKey", "production"), ("-Database", "Local")):
            if not _either(args, flag):
                args = (args + " %s=%s" % (flag, value)).strip()
        if not _either(args, "-ServerGUID"):
            # one id per server that stays the same every start (its saves are kept under it)
            import uuid
            key = os.path.normcase(os.path.abspath(srv.get("directory") or "")) + "|" + str(srv.get("id") or "")
            args = (args + " -ServerGUID=%s" % uuid.uuid5(uuid.NAMESPACE_URL, "tofu:" + key)).strip()
        if not _either(args, "-Port"):
            args = (args + " -Port=%s" % (srv.get("port") or 7777)).strip()
        if not _has(args, "-log"):
            args = (args + " -log").strip()
    elif app == "2465200":                                # Sons of the Forest
        # Its data folder defaults to the Windows user's AppData, shared by every server on the
        # PC. A server that has no data there yet keeps its settings and saves in its own folder.
        if not _either(args, "-userdatapath"):
            shared = os.path.join(os.path.expanduser("~"), "AppData", "LocalLow", "Endnight", "SonsOfTheForestDS")
            if not os.path.isdir(os.path.join(shared, "Saves")):       # no world there to keep using
                args = (args + " -userdatapath userdata").strip()
                notes.append("its own data folder (userdata, inside the server folder)")
    elif app in ("1874900", "1890870"):                   # Arma Reforger can't start without a config
        if not _either(args, "-config"):
            d = srv.get("directory") or ""        # full paths: the game doesn't find "config.json" by itself
            cfg, prof = (os.path.join(d, "config.json"), os.path.join(d, "profile")) if d else ("config.json", "profile")
            args = ('%s -config "%s" -profile "%s" -maxFPS 60' % (args, cfg, prof)).strip()
            notes.append("a settings file (config.json) - Tofu makes a basic one; choose the scenario and "
                         "passwords in the Settings tab")
    elif app == "232130":                                 # Killing Floor 2 needs a map first
        if "kf-" not in args.lower():
            args = ("KF-BioticsLab " + args).strip()
            notes.append("start map KF-BioticsLab")
        if "-port=" not in args.lower():
            args = (args + " -Port=%s" % (srv.get("port") or 7777)).strip()
    elif app in ("380870", "108600"):                     # Project Zomboid asks for an admin password on
        # its first start and waits for someone to type it; -adminpassword answers it. It goes first
        # because the game's StartServer64.bat may only pass its first two options on.
        if not _either(args, "-adminpassword") and not _zomboid_has_admin(args):
            args = ("-adminpassword %s %s" % (make_password(), args)).strip()
            notes.append("an admin password (Project Zomboid asks for one the first time it starts - it's "
                         "shown in the Settings tab; log in as \"admin\" with it)")
    elif app in PREFIX:                                   # start options checked against WindowsGSM
        port = str(srv.get("port") or "")
        lead, rules = PREFIX[app]
        need = _lead_missing(args, lead) if lead else ""
        if need:
            have = args.split(None, 1)
            if (not lead.startswith(("-", "+")) and have and not have[0].startswith(("-", "+"))
                    and not need.startswith(lead.split()[0])):
                # the owner's own map stays first; the options go right after it
                args = (have[0] + " " + need + " " + (have[1] if len(have) > 1 else "")).strip()
            else:
                args = (need + " " + args).strip()
            notes.append("the start options this game needs (%s)" % need.split("?")[0])
        for flag, value in rules:
            if "{port}" in value and not port:
                continue
            value = value.replace("{port}", port).replace("{name}", _quoted_name(srv))
            if not _flag_there(args, flag):
                args = (args + " " + (flag + value)).strip()
    if app == "298740" and not _either(args, "-path"):
        # Space Engineers keeps its settings and worlds in the Windows user's AppData unless told
        # otherwise. A server with no settings there yet keeps them in its own folder.
        shared = os.path.join(os.environ.get("APPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Roaming"),
                              "SpaceEngineersDedicated", "SpaceEngineers-Dedicated.cfg")
        d = srv.get("directory") or ""
        if d and not os.path.isfile(shared):
            args = ('%s -path "%s"' % (args, os.path.join(d, "Instance"))).strip()
            notes.append("its own settings and worlds folder (Instance, inside the server folder) and a first "
                         "world (Star System)")
    if app == "600760":
        args, more = _stationeers(srv, args)
        notes += more
    if app == "2227360" and not _value(args, "-config"):
        # Plains of Pain reads its settings file only when -config names it. A full path works
        # whether the game looks next to itself or in its configs folder.
        d = srv.get("directory") or ""
        if d and (os.path.isfile(os.path.join(d, "configs", "server.json"))
                  or os.path.isfile(os.path.join(d, "configs", "default.json"))):
            sep = "\\" if "\\" in d or ":" in d else "/"
            args = _set(args, "-config", d.rstrip("\\/") + sep + "configs" + sep + "server.json")
            notes.append("its settings file (configs/server.json)")
    if app == "405100":                                   # Hurtworld: no window, port and name in -exec
        for flag in ("-nographics", "-batchmode"):
            if not _has(args, flag):
                args = (flag + " " + args).strip()
        if not _value(args, "-logfile"):
            args = _set(args, "-logfile", "gamelog.txt")
        from core import quick_settings as _qs
        for key, value in (("host", str(srv.get("port") or 12871)),
                           ("servername", re.sub(r'[";]', "", str(srv.get("name") or "Tofu server")))):
            if _qs.read_value(dict(srv, launchArgs=args), ("exec", key)) in (None, ""):
                res = _qs.write_value(dict(srv, launchArgs=args), ("exec", key), value, "text")
                if res and res[0] == "args":
                    args = res[1]
    if app in ("2430930", "376030"):
        args, note = _ark_rcon_on(srv, args)
        if note:
            notes.append(note)
    if app == "294420" and _has(args, "-dedicated") and not args.rstrip().lower().endswith("-dedicated"):
        # the game's own start file: "-dedicated has to be the last option"
        args = (re.sub(r"(?i)(^|\s)-dedicated(?=\s|$)", " ", args).strip() + " -dedicated").strip()
        args = re.sub(r"  +", " ", args)
    if app in OWN_LOG and not _value(args, "-logfile"):
        # in front: 7 Days to Die wants -dedicated as the last option
        args = ("-logfile %s %s" % (OWN_LOG[app], args)).strip()
        notes.append("where the game writes its log (%s in the server folder), so Tofu's console shows it"
                     % OWN_LOG[app])
    return args, notes


TERRARIA_EXES = ("terrariaserver.exe", "tshock.server.exe", "start-tmodloaderserver.bat")


def _stationeers(srv: dict, args: str):
    """Stationeers sits at a "Ready" prompt and hosts nothing until told which world to load.
    Since its September 2025 update that is "-file start <save> <world>", which loads the
    newest save or makes the world the first time (the old "-load <save> <world>" is changed
    to it). -settings must come last on the line."""
    notes: List[str] = []
    old = re.search(r"(?i)(^|\s)-load\s+(\S+)(\s+(?!-)\S+)?", args)
    if old and not re.search(r"(?i)(^|\s)-file\b", args):
        world = (old.group(3) or " Lunar").strip()
        args = args[:old.start()] + "%s-file start %s %s" % (old.group(1), old.group(2), world) + args[old.end():]
        notes.append("the new way Stationeers loads a world (-file start)")
    if not re.search(r"(?i)(^|\s)-(file|new|loadlatest)\b", args):
        save = re.sub(r"[^A-Za-z0-9]", "", str(srv.get("name") or "")) or "Tofu"
        before, sep, after = args.partition(" -settings ") if " -settings " in " " + args else (args, "", "")
        if args.strip().lower().startswith("-settings "):
            before, sep, after = "", " -settings ", args.strip()[len("-settings "):]
        args = ("%s -file start %s Lunar%s%s" % (before, save, sep, after)).strip()
        notes.append('a world to host ("%s", on the Moon)' % save)
    for flag in ("-batchmode", "-nographics"):
        if not _has(args, flag):
            args = (flag + " " + args).strip()
    if not re.search(r"(?i)(^|\s)-settings\b", args):
        port = int(srv.get("port") or 27016)
        # the game's own setting.xml pairs GamePort 27016 with UpdatePort 27015
        args = ("%s -settings StartLocalHost true ServerVisible true GamePort %d UpdatePort %d"
                % (args, port, port - 1)).strip()
    return args, notes


# app id -> (what must come first, [(flag, value) added when missing])
# Unity games that print next to nothing and write their log to a file: without -logfile that
# file lands in the Windows user's AppData, where neither the owner nor Tofu looks. The game's own
# startdedicated.bat names a file in the server folder; Tofu does the same and shows it in its
# console (core/game_log.py). Relative, so it still fits when the server folder is moved.
OWN_LOG = {"294420": os.path.join("logs", "output_log_dedi.txt")}       # 7 Days to Die


SEVEN_DAYS_PROGRAMS = ("7DaysToDieServer.exe", "7DaysToDieServer.x86_64")


def seven_days_direct(srv: dict, exe: str) -> str:
    """For 7 Days to Die set to start through a .bat/.cmd/.sh file (its startdedicated.bat): the
    game's own program beside it, to start instead. "" for anything else."""
    if str(srv.get("appId") or "") != "294420" or not exe:
        return ""
    if os.path.splitext(exe)[1].lower() not in (".bat", ".cmd", ".sh"):
        return ""
    folder = os.path.dirname(exe) or (srv.get("directory") or "")
    for name in SEVEN_DAYS_PROGRAMS:
        p = os.path.join(folder, name)
        if os.path.isfile(p):
            return p
    return ""


def own_log(srv: dict) -> str:
    """The file this game writes its own log to (from -logfile on its launch line), or ""."""
    if str(srv.get("appId") or "") not in OWN_LOG:
        return ""
    path = _value(srv.get("launchArgs") or "", "-logfile")
    if not path or path == "-":
        return ""
    if not os.path.isabs(path) and not re.match(r"^[A-Za-z]:[\\/]", path):
        path = os.path.join(srv.get("directory") or "", path)
    return os.path.normpath(path)


def _ark_rcon_on(srv: dict, args: str):
    """ARK takes commands only over RCON: Tofu's warnings to players, saving the world before a stop,
    the player list and "this map is up" all go through it. An RCON port on the launch line doesn't
    switch it on - the game wants RCONEnabled=True as well. Tofu adds that when there is an admin
    password (RCON needs one) and nobody has said otherwise on the line or in the settings file."""
    url = args.split(None, 1)[0] if args.strip() and not args.lstrip().startswith(("-", "+")) else ""
    if not url or re.search(r"(?i)[?]RCONEnabled=", url):
        return args, ""
    pw = re.search(r"(?i)[?]ServerAdminPassword=([^?\s]+)", url)
    if not pw:
        return args, ""
    try:
        from core.quick_settings import read_value, write_value
        from core.rcon_config import GUS
        probe = dict(srv, launchArgs=args)
        if read_value(probe, ("ini", GUS, "ServerSettings", "RCONEnabled")) not in (None, ""):
            return args, ""                         # the settings file already says on or off
        res = write_value(probe, ("ark_url", "RCONEnabled"), "True", "text")
    except Exception:
        return args, ""
    if not res or res[0] != "args":
        return args, ""
    return res[1], "RCON on (Tofu uses it to warn players, save before a stop and see when the map is up)"


def _lead_missing(args: str, lead: str) -> str:
    """What of a game's leading options isn't on the line yet ("" when all of it is).
    A lead that starts with a map (or the word "server" of an Unreal 2 game) counts as there
    when the line already starts with a map, so a map the owner picked isn't pushed back by
    the default one. A lead of options adds only the options that are missing."""
    words = lead.split()
    have = args.strip().split()
    missing = []
    if not words[0].startswith(("-", "+")):
        head = []
        while words and not words[0].startswith(("-", "+")):
            head.append(words.pop(0))
        if not have:
            there = False
        elif head[0].lower() == "server":
            there = have[0].lower() == "server"
        else:
            there = not have[0].startswith(("-", "+"))
        if not there:
            missing.append(" ".join(head))
    groups, i = [], 0
    while i < len(words):
        g = [words[i]]
        i += 1
        # "+set name value" and "-flag value" travel together
        while i < len(words) and not words[i].startswith(("-", "+")):
            g.append(words[i])
            i += 1
        groups.append(g)
    for g in groups:
        key = " ".join(g[:2]) if g[0].lower() == "+set" else g[0]
        if "=" in g[0] and len(g) == 1:
            # "-configfile=serverconfig.xml": there when the line names any file, so an owner's own
            # -configfile=mine.xml doesn't get the default one put in front of it
            if re.search(r"(?i)(^|\s)%s" % re.escape(g[0].split("=", 1)[0] + "="), args or ""):
                continue
        if not _flag_there(args, key):
            missing.append(" ".join(g))
    return " ".join(missing)


def _flag_there(args: str, flag: str) -> bool:
    """-Port= / -log / +exec on the line (as its own word, any case)."""
    f = flag.strip()
    if not f:
        return True
    low = args.lower()
    if f.endswith("="):
        return re.search(r"(?:^|\s)" + re.escape(f.lower()), low) is not None
    return re.search(r"(?:^|\s)" + re.escape(f.lower()) + r"(?=$|\s|=)", low) is not None


def _quoted_name(srv: dict) -> str:
    name = re.sub(r'["\r\n]', "", str(srv.get("name") or "Tofu server")).strip() or "Tofu server"
    return '"%s"' % name


PREFIX = {
    "581330": ("Oilfield?Scenario=Scenario_Refinery_Push_Security?MaxPlayers=28",   # Insurgency: Sandstorm
               [("-Port=", "{port}"), ("-log", "")]),
    "530870": ("-batchmode -nographics -dedicated dedicated.yaml", []),              # Empyrion
    "298740": ("-console", []),                                                       # Space Engineers (no setup window)
    "1180760": ("-batchmode -nographics", []),                                        # Risk of Rain 2
    "739590": ("-batchmode -nographics -nogui", []),                                  # Eco (-nogui: LinuxGSM)
    "2857200": ("-log -useperfthreads -NoAsyncLoadingThread", [("-PORT=", "{port}")]),  # Abiotic Factor
    "3017310": ("Level01_Main -server -log -UTF8Output -forcepassthrough",           # Soulmask
                [("-Port=", "{port}"), ("-EchoPort=", "18888")]),
    "565060": ("--galaxy-name avorion_galaxy", []),                                   # Avorion
    "294420": ("-quit -batchmode -nographics -configfile=serverconfig.xml -dedicated", []),  # 7 Days to Die
    "2089300": ("-log", [("-Port=", "{port}"), ("-SteamServerName=", "{name}")]),                                       # Icarus
    # Necesse: its own .bat opens the game in a second window and ends, so Tofu thought it had
    # crashed. Tofu runs the game's Java itself; without -world it stops to ask which world.
    "1169370": ("-jar Server.jar -nogui", [("-world ", "Tofu"), ("-port ", "{port}")]),
    # Checked against each game's own start file or official server guide:
    "1963720": ("", [("-batchmode", "")]),              # Core Keeper: required (its Launch.bat)
    "258550": ("", [("-batchmode", "")]),               # Rust: no game window
    "443030": ("", [("-log", "")]),                     # Conan Exiles
    "1690800": ("", [("-log", ""), ("-unattended", "")]),   # Satisfactory: no dialogs that wait
    "3792580": ("", [("-log", "")]),                    # SCUM
    "412680": ("", [("-log", "")]),                     # The Isle
    # Round 133: checked against each game's own server guide, its Steam launch settings or LinuxGSM
    "220070": ("AOCTO-Hillside_p?steamsockets -seekfreeloadingserver", [("-Port=", "{port}")]),  # Chivalry
    "418480": ("VNTE-CuChi?MaxPlayers=64", [("-log", "")]),            # Rising Storm 2
    "4940": ("", [("-name ", "{name}"), ("-port ", "{port}"), ("-map ", "ns2_summit"),
                  ("-limit ", "24")]),                                  # Natural Selection 2
    "367970": ("-console", []),                                        # Medieval Engineers (no setup window)
    "3809400": ("", [("-Log", ""), ("-port=", "{port}")]),              # StarRupture
    "2533070": ("", [("-log", "")]),                                   # TerraTech Worlds
    "3937860": ("", [("-log", ""), ("-Port=", "{port}")]),              # Voyagers of Nera
    "1420710": ("?listen", [("-log", ""), ("-Port=", "{port}")]),       # Night of the Dead
    "2728330": ("", [("-log", ""), ("-port=", "{port}")]),              # HumanitZ
    "2329680": ("", [("-log", ""), ("-Port=", "{port}")]),              # No One Survived
    "1348640": ("", [("-log", ""), ("-port=", "{port}")]),              # Frozen Flame
    "489650": ("-nosteamclient -game -server -log", []),               # Citadel
    "439660": ("", [("-log", ""), ("-Port=", "{port}")]),               # Tower Unite
    "2662210": ("", [("-log", ""), ("-Port=", "{port}")]),              # Astro Colony
    "476400": ("", [("-log", ""), ("Port=", "{port}")]),                # Ground Branch
    "3796810": ("", [("-log", ""), ("-port=", "{port}")]),              # Nightingale
    "2584780": ("", [("-log", "")]),                                   # Dead Matter
    "1512690": ("", [("-log", ""), ("-PORT=", "{port}")]),              # Renown
    "920720": ("", [("-log", ""), ("-port=", "{port}")]),               # Last Oasis
    "400300": ('+path=".."', []),                                      # rFactor 2 finds its content
    "1670340": ("-batchmode -showlogs", []),                           # Craftopia
    "2227360": ("-batchmode -nographics -ignorecompilererrors", [("-port ", "{port}")]),     # Plains of Pain
    # Myth of Empires: a map first, then the private-server options its own server tool writes
    "1794810": ("LargeTerrain_Central_Main -game -server -DataLocalFile -NotCheckServerSteamAuth "
                "-LOCALLOGTIMES -PrivateServer -log", [("-Port=", "{port}")]),
    "2667530": ("-nographics -batchmode", []),                         # Sunkenland
    "748090": ("-batchmode -nographics", []),                          # Colony Survival
    "556450": ("-batchmode -nographics -nosteamclient", []),           # The Forest
    "320850": ("-worldID 1", []),                                      # Life is Feudal (world_1.xml)
    "72780": ("+set net_serverDedicated 1", [("+set net_serverPort ", "{port}")]),   # Brink
    "33905": ("", [("-config=", "server.cfg"), ("-port=", "{port}")]),                              # Arma 2
    "33935": ("", [("-config=", "server.cfg"), ("-port=", "{port}")]),
    "233780": ("", [("-config=", "server.cfg"), ("-port=", "{port}")]),           # Arma 3 reads only -config                              # Arma 2: Operation Arrowhead
    "227780": ("DefaultCoop", []),                                     # Serious Sam Classics: Revolution
    "215350": ("server KF-BioticsLab.rom?game=KFmod.KFGameType?VACSecured=true?MaxPlayers=6", []),  # Killing Floor
    "223240": ("server RO-Arad.rom?game=ROGame.ROTeamGame?VACSecured=true", []),  # Red Orchestra
    "374040": ("-config server_config.json", [("-log ", "server.log")]),  # Portal Knights
    "2131400": ("", [("-log", ""), ("-Port=", "{port}")]),              # VEIN
    "2612550": ("ProjectWar_Start?DedicatedServer", [("-server", ""), ("-log", ""),
                                                     ("-port=", "{port}")]),   # The Front
}

# What a game's own start file sets before it runs the server (Steam has to know which game
# it is): start_headless_server.bat (Valheim), start_server_example.bat (V Rising),
# startdedicated.bat (7 Days to Die). Tofu sets the same, and so does the start file it writes.
GAME_ENV = {
    "896660": {"SteamAppId": "892970"},
    "1829350": {"SteamAppId": "1604030"},
    "294420": {"SteamAppId": "251570", "SteamGameId": "251570"},
}


def game_env(srv: dict) -> dict:
    return dict(GAME_ENV.get(str(srv.get("appId") or ""), {}))


# Half-Life engine games: the folder SteamCMD's "mod" names and a map every install has.
GOLDSRC = {"cstrike": "de_dust2", "czero": "de_dust2_cz", "dod": "dod_anzio", "tfc": "2fort",
           "dmc": "dmc_dm2", "gearbox": "op4_bootcamp", "ricochet": "rc_arena", "valve": "crossfire"}


def _goldsrc_installed(directory: str) -> str:
    """The game folder of a Half-Life engine install (cstrike, dod ...), Half-Life's own last."""
    try:
        found = [n for n in os.listdir(directory) if os.path.isfile(os.path.join(directory, n, "liblist.gam"))]
    except OSError:
        return ""
    found.sort(key=lambda n: (n.lower() == "valve", n.lower()))
    return found[0] if found else ""


def _goldsrc_map(directory: str, mod: str) -> str:
    """A map the game has: the first one in its mapcycle, or its usual one."""
    folder = os.path.join(directory or "", mod)
    for name in ("mapcycle.txt",):
        try:
            with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
                for line in f:
                    m = line.split("//")[0].strip()
                    if m and os.path.isfile(os.path.join(folder, "maps", m + ".bsp")):
                        return m
        except OSError:
            pass
    usual = GOLDSRC.get(mod.lower(), "crossfire")
    try:
        maps = sorted(n[:-4] for n in os.listdir(os.path.join(folder, "maps")) if n.lower().endswith(".bsp"))
    except OSError:
        maps = []
    return usual if not maps or usual in maps else maps[0]


def goldsrc_mod_for(servers: list, directory: str) -> str:
    """The -game of the Half-Life engine server installed in ``directory`` (for SteamCMD's mod)."""
    norm = os.path.normcase(os.path.abspath(directory or ""))
    for s in servers or []:
        if os.path.normcase(os.path.abspath(s.get("directory") or "")) == norm:
            mod = _value(s.get("launchArgs") or "", "-game")
            if mod:
                return mod
    return ""


SOURCE = {"730": ("", "de_dust2"), "232250": ("tf", "ctf_2fort"), "222860": ("left4dead2", "c1m1_hotel")}

# Games that only find their own files when started from the folder their program is in.
# Don't Starve Together looks for ..\data from there ("Could not load lua file scripts/main.lua").
# Killing Floor and Red Orchestra: ucc.exe looks for its packages next to itself (System).
STARTS_IN_OWN_FOLDER = {"343050", "215350", "223240", "374040", "1430110"}  # + Portal Knights, ACC (reads server/cfg next to itself)


def working_dir(srv: dict, exe: str, directory: str) -> str:
    """The folder to start a game in: its install folder, except for the few games
    that have to be started from the folder their program is in."""
    import os
    if str(srv.get("appId") or "") in STARTS_IN_OWN_FOLDER or \
            os.path.basename(exe or "").lower() == "asaapiloader.exe":  # AsaApi looks for the game next to itself
        own = os.path.dirname(exe or "")
        if own and os.path.isdir(own):
            return own
    return directory


def new_server_args(srv: dict, others: list) -> str:
    """Launch options for a server that is being added right now (never for one that exists).
    Project Zomboid keeps every server's settings and world in one folder per Windows user,
    told apart only by -servername - and without it every server is "servertest", so a
    second server would share (and overwrite) the first one's settings and world. A new
    server gets a name of its own."""
    args = srv.get("launchArgs") or ""
    zomboid = ("380870", "108600")
    if str(srv.get("appId") or "") in zomboid and not _either(args, "-servername"):
        base = re.sub(r"[^A-Za-z0-9]", "", str(srv.get("name") or "")) or "server"
        used = {"servertest"} | {(_either(o.get("launchArgs") or "", "-servername") or "servertest").lower()
                                 for o in others or [] if str(o.get("appId") or "") in zomboid}
        name, i = base, 2
        while name.lower() in used:
            name, i = "%s%d" % (base, i), i + 1
        args = ("%s -servername %s" % (args, name)).strip()
    if str(srv.get("appId") or "") == "896660" and srv.get("directory") and not _either(args, "-savedir"):
        # Valheim keeps every server's worlds (and admin/ban lists) in one folder per Windows user,
        # told apart only by the world's name, and Tofu names every world "Dedicated": a second
        # server loaded and overwrote the first one's world. A new server keeps its own in its folder
        # - unless the shared folder already holds this world and no other Tofu server uses it
        # (then it is the owner's own world, added here).
        from core.save_places import _valheim
        world = _either(args, "-world") or "Dedicated"
        shared = _valheim(srv["directory"], "-world %s" % world)[0]
        others_there = any(str(o.get("appId") or "") == "896660" and not _either(o.get("launchArgs") or "", "-savedir")
                           and (_either(o.get("launchArgs") or "", "-world") or "Dedicated").lower() == world.lower()
                           for o in others or [] if o.get("id") != srv.get("id"))
        if others_there or not os.path.isfile(shared):
            args = ('%s -savedir "%s"' % (args, os.path.join(srv["directory"], "save"))).strip()
    if (srv.get("type") or "") == "vintage-story" and srv.get("directory") \
            and not _either(args, "--dataPath"):
        # Without --dataPath every Vintage Story server on the PC (and the owner's own game)
        # uses %APPDATA%\VintagestoryData: one world, one serverconfig.json, one Mods folder.
        data = os.path.join(srv["directory"], "Data")
        args = ('%s --dataPath "%s"' % (args, data)).strip()
    return args


# What a new server of these games needs from the game's maker before it can start
# (shown when the server is added, before anything is installed).
FIRST_NEEDS = {
    "3246670": "ASKA needs a Steam game server token. Make one at https://steamcommunity.com/dev/managegameservers "
               "with app ID 1898300, then paste it into Steam game server token on this server's Settings tab.",
    "fivem": "FiveM needs a server.cfg and a Cfx.re license key from https://keymaster.fivem.net before it "
             "can start.",
    "pathoftitans": "Path of Titans needs a hosting token from https://alderongames.com/oauth/hosting-token "
                    "(you must own the game). Paste it into Hosting token on this server's Settings tab.",
    "343050": "Don't Starve Together needs a server token from Klei. Sign in at "
              "https://accounts.klei.com/account/game/servers?game=DontStarveTogether and add a server; Tofu "
              "tells you where to put it when you first start.",
    "2239530": "American Truck Simulator's server needs server_packages.sii and server_packages.dat. Start "
               "the game itself, open its console and type export_server_packages; it saves both in "
               "Documents\\American Truck Simulator.",
    "1948160": "Euro Truck Simulator 2's server needs server_packages.sii and server_packages.dat. Start the "
               "game itself, open its console and type export_server_packages; it saves both in "
               "Documents\\Euro Truck Simulator 2.",
    "920720": "Last Oasis needs your own realm's Customer key and Provider key from https://myrealm.lastoasis.gg. "
              "Add -identifier=YourServerName -CustomerKey=... -ProviderKey=... to this server's start options.",
    "320850": "Life is Feudal: Your Own needs a MariaDB (or MySQL) database. Install one, then put its "
              "address, name and password in config_local.cs in the server folder.",
    "3017590": "Brickadia needs a hosting token from your Brickadia account. Add it to this server's start "
               "options as it shows on the account page.",
    "2667530": "Sunkenland's server only runs a world made in the game. Make a world in Sunkenland on this PC; "
               "it is saved in AppData\\LocalLow\\Vector3 Studio\\Sunkenland\\Worlds as a folder named "
               "World name~ID. Add -worldGuid followed by the ID (the part after ~) to this server's start "
               "options.",
    "996560": "SCP: Secret Laboratory asks you to accept its EULA on the first start. Read it at "
              "https://scpslgame.com/EULA and, if you agree, add --acceptEULA to this server's start options.",
}

# Euro Truck / American Truck read their exported packages from the Windows user's Documents
TRUCK_HOMES = {"2239530": "American Truck Simulator", "1948160": "Euro Truck Simulator 2"}


def start_blocker(srv: dict) -> str:
    """Why this server can't work yet, in plain words ("" when nothing is in the way).
    Don't Starve Together runs but lets nobody in without a server token from Klei.
    ASKA stops at once without a Steam game server token."""
    import os
    if str(srv.get("appId") or "") == "3246670":
        return _aska_blocker(srv)
    if not srv.get("appId") and _exe(srv) == "fxserver.exe":
        return _fivem_blocker(srv)
    if not srv.get("appId") and _exe(srv) == "pathoftitansserver.exe":
        if _either(srv.get("launchArgs") or "", "-AuthToken"):
            return ""
        return ("Path of Titans needs a hosting token from Alderon Games before it can start. Get it at "
                "https://alderongames.com/oauth/hosting-token (you must own the game), then paste it into "
                "Hosting token on this server's Settings tab.")
    app = str(srv.get("appId") or "")
    if app in TRUCK_HOMES:
        return _truck_blocker(srv, app)
    if app == "920720" and not _either(srv.get("launchArgs") or "", "-CustomerKey"):
        return FIRST_NEEDS["920720"]
    if app == "2667530" and not _either(srv.get("launchArgs") or "", "-worldGuid"):
        return FIRST_NEEDS["2667530"]
    if app != "343050":
        return ""
    try:
        from core.quick_settings import _resolve
        token = _resolve(srv, "{dst}/cluster_token.txt")
    except Exception:
        return ""
    try:
        if os.path.isfile(token) and os.path.getsize(token) > 0:
            return ""
    except OSError:
        return ""
    return ("Don't Starve Together needs a server token from Klei before it can start. Sign in at "
            "https://accounts.klei.com/account/game/servers?game=DontStarveTogether , add a server, and "
            "either download its settings and put them in %s , or copy the token into a file called "
            "cluster_token.txt in that folder." % os.path.dirname(token))


def _truck_blocker(srv: dict, app: str) -> str:
    """The truck servers stop at once without the packages exported from the game."""
    args = srv.get("launchArgs") or ""
    from core.mods_common import documents_dir
    places = [os.path.join(documents_dir(), TRUCK_HOMES[app])]
    home = _value(args, "-homedir")
    if home:
        places.insert(0, home)
    d = srv.get("directory") or ""
    if d:
        places.append(d)
    for p in places:
        if os.path.isfile(os.path.join(p, "server_packages.sii")) and \
                os.path.isfile(os.path.join(p, "server_packages.dat")):
            return ""
    return FIRST_NEEDS[app]


def _exe(srv: dict) -> str:
    from core.quick_settings import _exe_name
    return _exe_name(srv)


def _fivem_blocker(srv: dict) -> str:
    from core import quick_settings as qs
    try:
        cfg = qs._resolve(srv, "{fivemcfg}")
        if not os.path.isfile(cfg):
            return ("FiveM can't start without its settings file %s. Make one with FiveM's server guide at "
                    "https://docs.fivem.net/docs/server-manual/setting-up-a-server-vanilla/ , or remove "
                    "+exec from the launch options to let FiveM's own setup page (txAdmin) make it." % cfg)
        key = qs.read_value(srv, ("convar", "{fivemcfg}", "sv_licenseKey")) or ""
    except Exception:
        return ""
    if key and key.lower() not in ("changeme", "licensekeygoeshere"):
        return ""
    return ("FiveM needs your Cfx.re license key before it can start. Get one at https://keymaster.fivem.net , "
            "then paste it into Cfx.re license key on this server's Settings tab.")


def _aska_blocker(srv: dict) -> str:
    from core import quick_settings as qs
    try:
        if not os.path.isfile(qs._resolve(srv, qs.ASKA_PROPS)):
            return ""                       # nothing to check yet - the game's own message will say
        token = qs.read_value(srv, ("kv", qs.ASKA_PROPS, "authentication token", False))
    except Exception:
        return ""
    if token:
        return ""
    return ("ASKA needs a Steam game server token before it can start. Make one at "
            "https://steamcommunity.com/dev/managegameservers with app ID 1898300, then paste it into "
            "Steam game server token on this server's Settings tab.")


def _either(args: str, flag: str) -> str:
    """Value of "-flag value" or "-flag=value"."""
    m = re.search(r'(?i)(?:^|\s)%s(?:=|\s+)("([^"]*)"|(\S+))' % re.escape(flag), args or "")
    return (m.group(2) if m.group(2) is not None else m.group(3)) if m else ""


def _zomboid_has_admin(args: str) -> bool:
    """True once Project Zomboid's accounts file has its "admin" account (which then has a password).
    The file alone isn't enough: the game makes it, empty, before it asks for the password."""
    import os
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    cache = _either(args, "-cachedir") or os.path.join(home, "Zomboid")
    name = _either(args, "-servername") or "servertest"
    db = os.path.join(cache, "db", name + ".db")
    if not os.path.isfile(db):
        return False
    try:
        import sqlite3
        from pathlib import Path
        con = sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True, timeout=2)
        try:
            return con.execute("SELECT 1 FROM whitelist WHERE username = 'admin' LIMIT 1").fetchone() is not None
        finally:
            con.close()
    except Exception:
        return True       # can't read it: leave a server that may already be set up alone


def full_launcher(srv: dict, exe: str) -> str:
    """The program to really start. Project Zomboid's StartServer64.bat hands only its first
    two options to the game ("%1 %2") and then waits for a key press, so later options (port,
    server name...) were lost and Tofu couldn't see the server stop. This writes a copy next
    to it that passes every option on and doesn't wait - redone whenever the game's own file
    changes (game updates) - and returns it. Any other program is returned as it is."""
    import os
    if str(srv.get("appId") or "") not in ("380870", "108600") or not (exe or "").lower().endswith(".bat"):
        return exe
    try:
        with open(exe, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
        if not re.search(r"(?i)zombie\.network\.GameServer", text):
            return exe
        lines = text.splitlines()
        while lines and lines[-1].strip().lower() in ("", "pause"):
            lines.pop()
        new = "\r\n".join(re.sub(r"\s%1(?:\s+%[2-9])*\s*$", " %*", ln) if "GameServer" in ln else ln
                          for ln in lines) + "\r\n"
        if "%*" not in new:
            return exe
        base, ext = os.path.splitext(exe)
        copy = base + "-Tofu" + ext
        try:
            with open(copy, "r", encoding="utf-8", errors="replace", newline="") as f:
                same = f.read() == new
        except OSError:
            same = False
        if not same:
            with open(copy, "w", encoding="utf-8", newline="") as f:
                f.write(new)
        return copy
    except OSError:
        return exe


def _is_srcds(srv: dict) -> bool:
    exe = str(srv.get("executable") or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return exe in SRCDS_EXES


# Source engine server programs. Most mods use srcds.exe; a few ship their own copy.
SRCDS_EXES = ("srcds.exe", "srcds_win64.exe", "contagionds.exe", "ndsrv.exe")


MAP_PREFERENCE = ("gm_construct", "de_dust2", "cs_office", "dm_lockdown", "dod_anzio", "ctf_2fort", "c1m1_hotel")


def _source_mod(directory: str):
    """(game folder with gameinfo.txt, a map from its maps folder) inside a Source install."""
    import os
    if not directory or not os.path.isdir(directory):
        return None, None
    skip = {"hl2", "platform", "bin", "steamapps", "sourcetest", "logs"}
    mods = []
    try:
        for d in sorted(os.listdir(directory)):
            full = os.path.join(directory, d)
            if d.lower() not in skip and os.path.isfile(os.path.join(full, "gameinfo.txt")):
                mods.append(d)
    except OSError:
        return None, None
    if not mods:                                   # some mods sit one folder deeper (Dystopia)
        try:
            for d in sorted(os.listdir(directory)):
                top = os.path.join(directory, d)
                if d.lower() in skip or not os.path.isdir(top):
                    continue
                for e in sorted(os.listdir(top)):
                    if e.lower() not in skip and os.path.isfile(os.path.join(top, e, "gameinfo.txt")):
                        mods.append(d + "/" + e)
        except OSError:
            pass
    if not mods:
        return None, None
    mod = mods[0]
    maps = []
    try:
        maps = sorted(f[:-4] for f in os.listdir(os.path.join(directory, mod, "maps")) if f.lower().endswith(".bsp"))
    except OSError:
        pass
    pick = next((m for m in MAP_PREFERENCE if m in maps), maps[0] if maps else None)
    return mod, pick


# The game folder of Source and Half-Life engine servers when -game isn't set (srcds games
# whose own -game Tofu fills at start, and their usual folder).
SOURCE_GAME_FOLDER = {"232250": "tf", "222860": "left4dead2", "232330": "cstrike", "740": "csgo",
                      "232290": "dod", "232370": "hl2mp", "222840": "left4dead", "4020": "garrysmod"}


def game_folder_for(srv: dict) -> str:
    """The folder inside the install that holds a Source or Half-Life game's files (cstrike, tf ...)."""
    d = srv.get("directory") or ""
    app = str(srv.get("appId") or "")
    if app == "90" or str(srv.get("executable") or "").lower().endswith("hlds.exe"):
        return _goldsrc_installed(d) or ""
    mod, _m = _source_mod(d)
    return mod or SOURCE_GAME_FOLDER.get(app, "")
