"""Launch options as a form.

Many games take most of their settings on the launch line (ARK above all: ?Key=Value on
the map and -Flags after it, which ARK uses instead of GameUserSettings.ini). This catalog
says which options each game understands, so the Game settings page can show them as
plain fields instead of one long line of text. Options Tofu doesn't list are kept as they
are - a form save only touches the options it shows.

OPTIONS[game key] = [(name, label, help, type, where, extras)]
  type   bool / int / float / text / password / select (extras["options"] = [(value, label)])
  where  ("url", Key)            ?Key=Value on the map (ARK)
         ("flag", "-Name")       present = on, absent = off
         ("arg", "-Name", sep)   -Name=value (sep "=") or -Name value (sep " "), "+name" and "--name" too;
                                 a 4th item names an option this one must stay in front of
         ("sub", "-Name", "word") -Name word value (Valheim's -modifier combat hard)
         ("subflag", "-Name", "word") -Name word present = on (Valheim's -setkey nomap)
         ("choice", ("-a", "-b"))  one of several flags (select; the value is the flag without its dash)
  extras group, min, max, default, step, games (app ids it's for, when a list is shared),
         cluster (an ARK cluster map gets it from ARK Cluster Settings, so it's shown read only),
         on / off (what a bool -Name value writes, for example "true" / "false")
ARK's list is here; the other games' lists are in catalog_data/launch.json (from each game's docs).
Ports aren't here: the Ports page moves them and keeps every server apart.
Each list was checked against the game's own documentation (see the source note on each). Where a setting
can be set both here and in a settings file, the game's docs don't always say which wins, so Tofu's ARK
Cluster Settings writes both.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional, Tuple

from core.mods_common import has_flag

B, I, F, T, P, S = "bool", "int", "float", "text", "password", "select"


def _x(**kw):
    return kw


# --------------------------------------------------------------------------- #
# ARK: Survival Ascended (2430930) and Evolved (376030)
# source: ark.wiki.gg/wiki/Server_configuration (Command line options), checked Dec 2026
# --------------------------------------------------------------------------- #
ASA, ASE = "2430930", "376030"
_EVENTS = [("", "Not set"), ("None", "Turn off the current event"), ("WinterWonderland", "Winter Wonderland"),
           ("Easter", "Eggcellent Adventure (Easter)"), ("FearEvolved", "Fear Evolved"),
           ("TurkeyTrial", "Turkey Trial"), ("Summer", "Summer Bash"), ("vday", "Valentine's"),
           ("birthday", "Anniversary"), ("ark7th", "7th anniversary"), ("ARKaeology", "ARKaeology"),
           ("ExtinctionChronicles", "Extinction Chronicles"), ("PAX", "PAX Party")]
_CULTURES = [("", "Not set")] + [(c, c) for c in (
    "ca cs da de en es eu fi fr hu it ja ka ko nl pl pt_BR ru sv th tr zh zh-Hans-CN zh-TW").split()]
_PLATFORMS = [("", "Not set (everyone)"), ("ALL", "Everyone (crossplay)"), ("PC", "Steam only"),
              ("PC+WINGDK", "PC (Steam and Microsoft Store)"), ("PC+XSX+PS5", "PC, Xbox and PlayStation"),
              ("XSX", "Xbox"), ("PS5", "PlayStation 5"), ("WINGDK", "Microsoft Store")]
_ARK = [
    # --- Basics
    ("SessionName", "Server name", "One word here; a name with spaces is kept in GameUserSettings.ini.", T,
     ("url", "SessionName"), _x(cluster=True, group="Basics")),
    ("ServerPassword", "Password to join", "Leave blank to keep the current one.", P, ("url", "ServerPassword"),
     _x(cluster=True, group="Basics")),
    ("ServerAdminPassword", "Admin password", "For admin commands and RCON. Leave blank to keep the current one.", P,
     ("url", "ServerAdminPassword"), _x(cluster=True, group="Basics")),
    ("WinLiveMaxPlayers", "Max players", "ARK: Survival Ascended's player limit. MaxPlayers in the settings file "
     "is ignored on this game.", I, ("arg", "-WinLiveMaxPlayers", "="),
     _x(group="Basics", min=1, max=255, default=70, games=(ASA,))),
    ("MaxPlayers", "Max players", "", I, ("url", "MaxPlayers"), _x(group="Basics", min=1, max=255, default=70,
                                                                   games=(ASE,))),
    # --- Players
    ("ServerPlatform", "Platforms that can join", "Without it, every platform can join (crossplay).", S,
     ("arg", "-ServerPlatform", "="), _x(group="Players", options=_PLATFORMS, games=(ASA,))),
    ("crossplay", "Crossplay (Epic players)", "Lets Epic Games players join ARK: Survival Evolved. Also set the "
     "public IP for Epic players.", B, ("flag", "-crossplay"), _x(group="Players", games=(ASE,))),
    ("PublicIPForEpic", "Public IP for Epic players", "Your internet IP address. Epic players need it to join a "
     "crossplay server.", T, ("arg", "-PublicIPForEpic", "="), _x(group="Players", games=(ASE,))),
    ("epiconly", "Epic players only", "Only Epic Games Store players can join.", B, ("flag", "-epiconly"),
     _x(group="Players", games=(ASE,))),
    ("NoBattlEye", "Turn off BattlEye", "Anti-cheat off. Players without BattlEye can join.", B,
     ("flag", "-NoBattlEye"), _x(group="Players")),
    ("insecure", "Turn off VAC", "Turns off Valve Anti-Cheat.", B, ("flag", "-insecure"),
     _x(group="Players", games=(ASE,))),
    ("EnableIdlePlayerKick", "Kick idle players", "How long counts as idle is KickIdlePlayersPeriod in "
     "GameUserSettings.ini.", B, ("flag", "-EnableIdlePlayerKick"), _x(group="Players")),
    ("exclusivejoin", "Only allow listed players", "Only players in PlayersExclusiveJoinList.txt can join.", B,
     ("flag", "-exclusivejoin"), _x(group="Players")),
    ("MaxConnectionsPerIP", "Max players from one IP address", "-1 means no limit.", I,
     ("arg", "-MaxConnectionsPerIP", "="), _x(group="Players", min=-1, max=255, default=-1)),
    ("UseVivox", "Vivox voice chat", "Turns on Vivox voice chat on a Steam-only server.", B, ("flag", "-UseVivox"),
     _x(group="Players", games=(ASE,))),
    ("ServerAllowAnsel", "Allow NVIDIA Ansel", "Lets players use the NVIDIA Ansel photo mode.", B,
     ("flag", "-ServerAllowAnsel"), _x(group="Players", games=(ASE,))),
    # --- Network
    ("RCONEnabled", "RCON on", "Lets Tofu and other tools send admin commands.", B, ("url", "RCONEnabled"),
     _x(group="Network")),
    ("MULTIHOME", "Use one IP address", "Only for PCs with more than one IP address. Set the address below too.",
     B, ("flag", "-MULTIHOME"), _x(group="Network")),
    ("MultiHomeAddress", "IP address to use", "Used when \"Use one IP address\" is on.", T, ("url", "MultiHome"),
     _x(group="Network")),
    # --- Cluster
    ("clusterid", "Cluster ID", "Maps with the same ID share uploads. Leave blank for no cluster.", T,
     ("arg", "-clusterid", "="), _x(cluster=True, group="Cluster")),
    ("ClusterDirOverride", "Cluster folder", "Where uploaded survivors, items and creatures wait. Every map in a "
     "cluster must use the same folder.", T, ("arg", "-ClusterDirOverride", "="), _x(cluster=True, group="Cluster")),
    ("NoTransferFromFiltering", "Block transfers from outside the cluster", "Only maps with the same cluster ID "
     "can send survivors, items and creatures here.", B, ("flag", "-NoTransferFromFiltering"),
     _x(group="Cluster")),
    ("SecureSendArKPayload", "Protect creature uploads", "Guards against a creature upload exploit. Some mods may "
     "not like it.", B, ("flag", "-SecureSendArKPayload"), _x(group="Cluster")),
    # --- Mods
    ("mods", "Mods", "CurseForge mod IDs, separated by commas. The Mods page manages this for you.", T,
     ("arg", "-mods", "="), _x(cluster=True, group="Mods", games=(ASA,))),
    ("passivemods", "Passive mods", "Mods whose content is loaded but not active.", T,
     ("arg", "-passivemods", "="), _x(group="Mods", games=(ASA,))),
    ("automanagedmods", "Download mods automatically", "Downloads and updates the mods in ActiveMods when the "
     "server starts (Steam only).", B, ("flag", "-automanagedmods"), _x(group="Mods", games=(ASE,))),
    ("MapModID", "Custom map mod", "Steam Workshop ID of a map mod. It must also be in ActiveMods.", T,
     ("arg", "-MapModID", "="), _x(group="Mods", games=(ASE,))),
    ("TotalConversionMod", "Total conversion mod", "Mod ID of a total conversion, such as Primitive Plus.", T,
     ("arg", "-TotalConversionMod", "="), _x(group="Mods")),
    ("DisableCustomCosmetics", "Turn off custom cosmetics", "Stops skin mods that players' games download "
     "on their own.", B, ("flag", "-DisableCustomCosmetics"), _x(group="Mods", games=(ASA,))),
    ("DoCustomCosmeticValidation", "Check custom cosmetics", "", B, ("flag", "-DoCustomCosmeticValidation"),
     _x(group="Mods", games=(ASA,))),
    # --- World
    ("ForceAllowCaveFlyers", "Flyers in caves", "Lets flying creatures into caves.", B,
     ("flag", "-ForceAllowCaveFlyers"), _x(group="World")),
    ("NoWildBabies", "No wild babies", "Wild creatures don't spawn as babies.", B, ("flag", "-NoWildBabies"),
     _x(group="World", games=(ASA,))),
    ("ForceRespawnDinos", "Respawn wild creatures at start", "Removes every wild creature when the map starts.",
     B, ("flag", "-ForceRespawnDinos"), _x(group="World")),
    ("NoDinos", "No wild creatures", "", B, ("flag", "-NoDinos"), _x(group="World")),
    ("AutoDestroyStructures", "Clean up abandoned buildings", "How long they last is "
     "AutoDestroyOldStructuresMultiplier in GameUserSettings.ini.", B, ("flag", "-AutoDestroyStructures"),
     _x(group="World")),
    ("AllowFlyerSpeedLeveling", "Flyer speed levelling", "", B, ("flag", "-AllowFlyerSpeedLeveling"),
     _x(group="World", games=(ASE,))),
    ("DisableRailgunPVP", "No Tek Railgun in PvP", "", B, ("flag", "-DisableRailgunPVP"), _x(group="World")),
    ("pvedisallowtribewar", "No tribe wars in PvE", "Tribes can't declare war on each other in PvE.", B,
     ("flag", "-pvedisallowtribewar"), _x(group="World")),
    ("imprintlimit", "Remove tames imprinted above (%)", "Deletes creatures whose imprint is above this. The wiki "
     "suggests 101 to remove only cheated ones. Blank = off.", I, ("arg", "-imprintlimit", "="),
     _x(group="World", min=0, max=10000)),
    ("MinimumTimeBetweenInventoryRetrieval", "Fjordhawk retrieval cooldown (seconds)", "", I,
     ("arg", "-MinimumTimeBetweenInventoryRetrieval", "="), _x(group="World", min=0)),
    ("noundermeshchecking", "Turn off anti-meshing", "Players can get under the map without being stopped.", B,
     ("flag", "-noundermeshchecking"), _x(group="World")),
    ("noundermeshkilling", "Anti-meshing doesn't kill", "Players under the map are moved back, not killed.", B,
     ("flag", "-noundermeshkilling"), _x(group="World")),
    ("UseSecureSpawnRules", "Secure spawn rules", "Extra protection for item and creature spawning.", B,
     ("flag", "-UseSecureSpawnRules"), _x(group="World")),
    # --- Events
    ("ActiveEvent", "Active event", "Only Winter Wonderland still works fully; the others mostly add colours.", S,
     ("arg", "-ActiveEvent", "="), _x(group="Events", options=_EVENTS)),
    ("ServerUseEventColors", "Event colours on creatures", "", B, ("flag", "-ServerUseEventColors"),
     _x(group="Events", games=(ASA,))),
    ("EasterColors", "Easter colours", "Chance of Easter colours on new creatures.", B, ("flag", "-EasterColors"),
     _x(group="Events", games=(ASA,))),
    ("EventColorsChanceOverride", "Event colour chance", "0 to 1: how many new wild creatures get event colours.",
     F, ("url", "EventColorsChanceOverride"), _x(group="Events", min=0, max=1, step=0.05)),
    ("UseDynamicConfig", "Use dynamic config", "Rates can be changed without a restart, the way official "
     "servers do it.", B, ("flag", "-UseDynamicConfig"), _x(group="Events")),
    # --- Saves
    ("AltSaveDirectoryName", "Save folder name", "Changing it starts a new world (the old one stays on disk).", T,
     ("url", "AltSaveDirectoryName"), _x(cluster=True, group="Saves")),
    ("MaxNumOfSaveBackups", "Save backups kept", "", I, ("arg", "-MaxNumOfSaveBackups", "="),
     _x(group="Saves", min=0, max=1000, default=20)),
    ("usestore", "Store players' data with the save", "", B, ("flag", "-usestore"), _x(group="Saves")),
    ("BackupTransferPlayerDatas", "Keep character backups", "Needs \"Store players' data with the save\".", B,
     ("flag", "-BackupTransferPlayerDatas"), _x(group="Saves")),
    ("converttostore", "Convert old character files", "At the next save, moves separate character files into "
     "the save. Turn it off afterwards.", B, ("flag", "-converttostore"), _x(group="Saves")),
    # --- Logs
    ("servergamelog", "Game log", "Writes admin commands and tribe events to a log.", B,
     ("flag", "-servergamelog"), _x(group="Logs")),
    ("servergamelogincludetribelogs", "Tribe logs in the game log", "", B,
     ("flag", "-servergamelogincludetribelogs"), _x(group="Logs")),
    ("ServerRCONOutputTribeLogs", "Tribe logs over RCON", "", B, ("flag", "-ServerRCONOutputTribeLogs"),
     _x(group="Logs")),
    ("NotifyAdminCommandsInChat", "Show admin commands in chat", "", B, ("flag", "-NotifyAdminCommandsInChat"),
     _x(group="Logs")),
    ("culture", "Server language", "Language of the server's own messages. Players keep their own.", S,
     ("arg", "-culture", "="), _x(group="Logs", options=_CULTURES)),
    # --- Performance
    ("GBUsageToForceRestart", "Restart when memory passes (GB)", "ARK: Survival Ascended restarts itself above "
     "this. 35 when not set, 0 turns it off.", I, ("arg", "-GBUsageToForceRestart", "="),
     _x(group="Performance", min=0, max=1024, default=35, games=(ASA,))),
    ("StasisKeepControllers", "Keep creature AI loaded", "Areas wake up faster, but it uses more memory.", B,
     ("flag", "-StasisKeepControllers"), _x(group="Performance")),
    ("UseStructureStasisGrid", "Structure stasis grid", "Helps big bases with many players.", B,
     ("flag", "-UseStructureStasisGrid"), _x(group="Performance")),
    ("structurememopts", "Structure memory savings", "Uses less memory. Can break snap points of building mods.",
     B, ("flag", "-structurememopts"), _x(group="Performance")),
    ("NoHangDetection", "Allow slow start-up", "Stops the server closing itself when loading takes over 45 "
     "minutes.", B, ("flag", "-NoHangDetection"), _x(group="Performance")),
    ("AlwaysTickDedicatedSkeletalMeshes", "Always animate idle creatures", "Fixes odd collisions with idle "
     "creatures; costs some speed.", B, ("flag", "-AlwaysTickDedicatedSkeletalMeshes"),
     _x(group="Performance", games=(ASA,))),
    ("disabledinonetrangescaling", "Fixed creature view range", "Creatures stay visible as far away when more "
     "players join.", B, ("flag", "-disabledinonetrangescaling"), _x(group="Performance", games=(ASA,))),
    ("disableCharacterTracker", "Turn off character tracking", "", B, ("flag", "-disableCharacterTracker"),
     _x(group="Performance", games=(ASA,))),
    ("UseItemDupeCheck", "Item dupe check", "", B, ("flag", "-UseItemDupeCheck"), _x(group="Performance")),
]

OPTIONS: Dict[str, list] = {ASA: _ARK, ASE: _ARK}


def _load_data() -> None:
    import json
    import os
    try:
        from core.paths import bundle_dir
        path = os.path.join(str(bundle_dir()), "core", "catalog_data", "launch.json")
    except Exception:
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "catalog_data", "launch.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh).get("launch") or {}
    except (OSError, ValueError):
        return
    keep = ("group", "min", "max", "default", "step", "options", "on", "off")
    for key, rows in data.items():
        if key in OPTIONS or not isinstance(rows, list):
            continue
        out = []
        for r in rows:
            try:
                where = tuple(tuple(x) if isinstance(x, list) else x for x in r["where"])
                if where[0] not in ("url", "flag", "arg", "sub", "subflag", "choice"):
                    continue
                ex = {k: (tuple(tuple(o) for o in r[k]) if k == "options" else r[k]) for k in keep if k in r}
                out.append((str(r["name"]), str(r["label"]), str(r.get("help") or ""), str(r["type"]), where, ex))
            except (KeyError, TypeError, IndexError):
                continue
        OPTIONS[str(key)] = out


_load_data()


# --------------------------------------------------------------------------- #
# reading and writing
# --------------------------------------------------------------------------- #
def _head(args: str) -> str:
    h = (args or "").strip().split(" ", 1)[0]
    return "" if h.startswith(("-", "+")) else h


def read(args: str, where) -> Optional[str]:
    kind = where[0]
    if kind == "url":
        m = re.search(r"\?%s=([^?\s]*)" % re.escape(where[1]), _head(args), re.I)
        return m.group(1).strip('"') if m else None
    if kind == "flag":
        return "true" if has_flag(args, where[1]) else None
    if kind == "arg":
        name = where[1]
        if where[2] == "=":
            m = re.search(r'(?i)(?:^|\s)%s=("([^"]*)"|(\S*))' % re.escape(name), args or "")
            if not m:
                return None
            return m.group(2) if m.group(2) is not None else m.group(3)
        m = _space_rx(name).search(args or "")
        if not m:
            return None
        return m.group(3) if m.group(3) is not None else m.group(4)
    if kind == "sub":
        m = _sub_rx(where[1], where[2]).search(args or "")
        return None if not m else (m.group(3) if m.group(3) is not None else m.group(4))
    if kind == "subflag":
        return "true" if re.search(r"(?i)(^|\s)%s\s+%s(?=\s|$)" % (re.escape(where[1]), re.escape(where[2])),
                                   args or "") else None
    if kind == "choice":
        for flag in where[1]:
            if has_flag(args, flag):
                return flag.lstrip("-+")
        return None
    raise ValueError("Unknown launch option kind")


_VALUE = r'(?:"([^"]*)"|((?![-+][A-Za-z])\S+))'       # a value, but not the next -option (-1 is a value)


def _space_rx(name: str):
    return re.compile(r"(?i)(^|\s)(%s)\s+%s" % (re.escape(name), _VALUE))


def _sub_rx(name: str, word: str):
    return re.compile(r"(?i)(^|\s)(%s\s+%s)\s+%s" % (re.escape(name), re.escape(word), _VALUE))


def _quote(value: str) -> str:
    return '"%s"' % value if " " in value else value


def _put(args: str, rx, token: str, value: Optional[str], before: Optional[str] = None) -> str:
    """Replace token+value where it is, add it (in front of `before` if that's there), or take it off."""
    if value in (None, ""):
        return re.sub(r"\s{2,}", " ", rx.sub(r"\1", args)).strip()
    new = "%s %s" % (token, _quote(value))
    if rx.search(args):
        return rx.sub(lambda m: m.group(1) + new, args, count=1)
    if before:
        m = re.search(r"(?i)(^|\s)%s(?=\s|$)" % re.escape(before), args)
        if m:
            i = m.start() + len(m.group(1))
            return (args[:i] + new + " " + args[i:]).strip()
    return (args + " " + new).strip()


def write(args: str, where, value: Optional[str]) -> str:
    """value None or "" removes the option (a flag is removed for False)."""
    kind = where[0]
    args = args or ""
    if kind == "flag":
        flag = where[1]
        args = re.sub(r"(?i)(^|\s)%s(?=\s|$)" % re.escape(flag), r"\1", args)
        args = re.sub(r"\s{2,}", " ", args).strip()
        return (args + " " + flag).strip() if value else args
    if kind == "url":
        key = where[1]
        head = _head(args)
        rest = args.strip()[len(head):].strip() if head else args.strip()
        rx = re.compile(r"\?%s=[^?\s]*" % re.escape(key), re.I)
        if value in (None, ""):
            head = rx.sub("", head)
        elif rx.search(head):
            head = rx.sub(lambda m: "?%s=%s" % (key, value), head, count=1)
        else:
            if not head:
                raise ValueError("The launch options have no map yet, so %s can't be added." % key)
            head += "?%s=%s" % (key, value)
        from server_manager import _admin_pw_last
        head = _admin_pw_last(head)
        return (head + " " + rest).strip()
    if kind == "arg":
        name, sep = where[1], where[2]
        if sep == "=":
            rx = re.compile(r'(?i)(^|\s)%s=(?:"[^"]*"|\S*)' % re.escape(name))
            if value in (None, ""):
                return re.sub(r"\s{2,}", " ", rx.sub(r"\1", args)).strip()
            v = '"%s"' % value if " " in value else value
            if rx.search(args):         # changed where it is, so the line keeps its order
                return rx.sub(lambda m: "%s%s=%s" % (m.group(1), name, v), args, count=1)
            return (args + " %s=%s" % (name, v)).strip()
        before = where[3] if len(where) > 3 else None
        return _put(args, _space_rx(name), name, value, before)
    if kind == "sub":
        return _put(args, _sub_rx(where[1], where[2]), "%s %s" % (where[1], where[2]), value)
    if kind == "subflag":
        rx = re.compile(r"(?i)(^|\s)%s\s+%s(?=\s|$)" % (re.escape(where[1]), re.escape(where[2])))
        args = re.sub(r"\s{2,}", " ", rx.sub(r"\1", args)).strip()
        return (args + " %s %s" % (where[1], where[2])).strip() if value else args
    if kind == "choice":
        for flag in where[1]:
            args = re.sub(r"(?i)(^|\s)%s(?=\s|$)" % re.escape(flag), r"\1", args)
        args = re.sub(r"\s{2,}", " ", args).strip()
        if value:
            flag = next((f for f in where[1] if f.lstrip("-+").lower() == str(value).lower()), None)
            if not flag:
                raise ValueError("Unknown choice %s" % value)
            args = (args + " " + flag).strip()
        return args
    raise ValueError("Unknown launch option kind")


def game_of(srv: dict) -> str:
    from core.quick_settings import ALIASES, EXE_KEYS, _exe_name
    a = str(srv.get("appId") or "")
    if a:
        return ALIASES.get(a, a)
    if _exe_name(srv) in EXE_KEYS:
        return EXE_KEYS[_exe_name(srv)]
    try:
        from core.minecraft import looks_minecraft
        if looks_minecraft(srv):
            return "minecraft"
    except Exception:
        pass
    return ""


def options_for(srv: dict) -> List[tuple]:
    a = game_of(srv)
    out = []
    for row in OPTIONS.get(a, []):
        ex = row[5] if len(row) > 5 else {}
        if ex.get("games") and a not in ex["games"]:
            continue
        out.append(row)
    return out


def has_options(srv: dict) -> bool:
    return bool(options_for(srv))
