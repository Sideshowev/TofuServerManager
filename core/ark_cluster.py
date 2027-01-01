"""ARK clusters: keep every map in step so nobody loses creatures or items.

A cluster is every server with the same ``clusterId`` (Tofu's ARK Cluster
setup). Players upload creatures, items and survivors on one map and download them
on another. Things go wrong when the maps don't match:

* a mod missing on the destination map -> its creatures/items vanish on download
* separate install folders without a shared -ClusterDirOverride -> uploads are
  stored per install and can't be downloaded on the other maps at all
* two maps saving into the same -AltSaveDirectoryName -> they overwrite each other
* different game builds / different tame-level caps on different installs ->
  downloads refused, or high-level tames destroyed (DestroyTamesOverLevelClamp)

check() lists these with a fix, fix() applies one, preflight() quietly puts a map's
mod list back in line right before it starts.

Games settings (Game.ini / GameUserSettings.ini) live in each install folder, so
maps sharing one install already share them; with several installs Tofu writes
the same settings into every one of them.

Different rules per map: separate() gives one map its own copy of the install
(same game, mods and world), and points every map at one shared cluster folder so
transfers keep working. Its creature spawns, loot and most rules can then be set
for that map alone (where="this"); the settings transfers depend on (PARITY_KEYS)
are still written to every install.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
from typing import Callable, Dict, List, Optional

from core import ark_ini
from core import safe_write

ARK_IDS = ("2430930", "376030")
RULES = [
    # (key, label, kind, help, group)   GameUserSettings.ini [ServerSettings]
    ("DifficultyOffset", "Difficulty", "float", "Wild creature level and loot quality (1.0 = max level 150 on most maps).", "World"),
    ("DinoCountMultiplier", "Wild creature amount", "float", "How many wild creatures spawn (1.0 = normal).", "World"),
    ("XPMultiplier", "XP multiplier", "float", "Experience gain.", "Rates"),
    ("TamingSpeedMultiplier", "Taming speed", "float", "", "Rates"),
    ("HarvestAmountMultiplier", "Harvest amount", "float", "", "Rates"),
    ("MatingIntervalMultiplier", "Mating interval", "float", "Lower = breed more often.", "Rates"),
    ("EggHatchSpeedMultiplier", "Egg hatch speed", "float", "", "Rates"),
    ("BabyMatureSpeedMultiplier", "Baby mature speed", "float", "", "Rates"),
    ("BabyCuddleIntervalMultiplier", "Imprint interval", "float", "Lower = cuddle more often.", "Rates"),
    ("DayTimeSpeedScale", "Day length", "float", "Lower = longer days.", "World"),
    ("NightTimeSpeedScale", "Night length", "float", "Lower = longer nights.", "World"),
    ("MaxPlayers", "Max players", "int", "", "Players"),
    ("ServerPVE", "PvE (no player vs player damage)", "bool", "", "Players"),
    ("ServerHardcore", "Hardcore (start over on death)", "bool", "", "Players"),
    ("ShowMapPlayerLocation", "Show players on the map", "bool", "", "Players"),
    ("AllowThirdPersonPlayer", "Third-person camera", "bool", "", "Players"),
    ("MaxTamedDinos", "Max tamed creatures (whole server)", "int", "", "Tames"),
    ("MaxPersonalTamedDinos", "Max tamed creatures per tribe", "int", "0 = no limit.", "Tames"),
    ("DestroyTamesOverLevelClamp", "Destroy tames above level", "int",
     "0 = never. Must match on every map, or high-level creatures are destroyed when they arrive.", "Transfers"),
    ("PreventDownloadSurvivors", "Block downloading survivors", "bool", "", "Transfers"),
    ("PreventDownloadItems", "Block downloading items", "bool", "", "Transfers"),
    ("PreventDownloadDinos", "Block downloading creatures", "bool", "", "Transfers"),
    ("PreventUploadSurvivors", "Block uploading survivors", "bool", "", "Transfers"),
    ("PreventUploadItems", "Block uploading items", "bool", "", "Transfers"),
    ("PreventUploadDinos", "Block uploading creatures", "bool", "", "Transfers"),
    ("TributeItemExpirationSeconds", "Uploaded items kept for (seconds)", "int",
     "How long uploaded items wait to be downloaded before ARK deletes them.", "Transfers"),
    ("TributeDinoExpirationSeconds", "Uploaded creatures kept for (seconds)", "int", "", "Transfers"),
    ("TributeCharacterExpirationSeconds", "Uploaded survivors kept for (seconds)", "int", "", "Transfers"),
    ("ItemStackSizeMultiplier", "Stack size multiplier", "float",
     "Every item stacks this many times higher (1.0 = normal). Items set on the Stacks page with "
     "'ignore the multiplier' keep their own size.", "Items"),
    ("CrossARKAllowForeignDinoDownloads", "Allow creatures from other maps' DLC", "bool",
     "Lets map-specific creatures (e.g. from Aberration) be downloaded on other maps.", "Transfers"),
]
RULE_KEYS = {r[0] for r in RULES}
# settings that must be identical on every install of a cluster
PARITY_KEYS = ("DestroyTamesOverLevelClamp", "PreventDownloadDinos", "PreventDownloadItems",
               "PreventDownloadSurvivors", "PreventUploadDinos", "PreventUploadItems", "PreventUploadSurvivors",
               "TributeItemExpirationSeconds", "TributeDinoExpirationSeconds", "TributeCharacterExpirationSeconds",
               "CrossARKAllowForeignDinoDownloads", "MaxPersonalTamedDinos")
MONTH = 30 * 86400


def is_ark(srv: dict) -> bool:
    return str(srv.get("appId") or "") in ARK_IDS or str(srv.get("appId") or "") == "346110"


def _norm(d: str) -> str:
    return os.path.normcase(os.path.normpath(d or ""))


def _place(d: str) -> str:
    """Where an install folder really is (a junction, link or subst drive to the same folder is the
    same place, with one Game.ini); "" for none."""
    return _real(d) if d else ""


def own_install(members: List[dict], srv: dict) -> bool:
    """True when no other map in the cluster runs from srv's install folder."""
    d = _place(srv.get("directory") or "")
    return bool(d) and not any(_place(s.get("directory") or "") == d for s in members if s.get("id") != srv.get("id"))


def scope(mgr, server_id: str, where: str = "all") -> dict:
    """The servers that share settings with this one: its whole cluster, or just itself.
    where="this": only this map's own install (it must have one - see separate())."""
    srv = mgr.get_server(server_id)
    if not srv:
        raise ValueError("Server not found")
    if not is_ark(srv):
        raise ValueError("This is for ARK servers")
    cid = srv.get("clusterId")
    members = [s for s in mgr.load_servers() if cid and s.get("clusterId") == cid] if cid else [srv]
    installs, seen = [], set()
    for s in members:
        d = s.get("directory") or ""
        if d and _place(d) not in seen:
            seen.add(_place(d))
            installs.append(d)
    out = {"cluster": cid, "members": members, "installs": installs, "server": srv, "all_installs": installs,
           "name": ("Cluster " + cid) if cid else srv.get("name"), "where": "all",
           "own": own_install(members, srv)}
    if where == "this" and cid and len(members) > 1:
        if not out["own"]:
            others = [s.get("name") for s in members if s["id"] != srv["id"] and
                      _place(s.get("directory") or "") == _place(srv.get("directory") or "")]
            raise ValueError("%s shares its install folder with %s, so its settings are theirs too. Give it its own "
                             "install folder first (ARK World > Health)." % (srv.get("name"), ", ".join(others)))
        out.update(members=[srv], installs=[srv["directory"]], where="this",
                   name="%s only" % (srv.get("name") or server_id))
    return out


# --------------------------------------------------------------------------- #
# launch-option helpers
# --------------------------------------------------------------------------- #
def flag(args: str, name: str) -> Optional[str]:
    m = re.search(r'(?i)(?:^|\s)-%s=("[^"]*"|\S+)' % re.escape(name), args or "")
    return m.group(1).strip('"') if m else None


def set_flag(args: str, name: str, value: Optional[str]) -> str:
    rx = re.compile(r'(?i)(\s|^)-%s=(?:"[^"]*"|\S+)' % re.escape(name))
    args = rx.sub("", args or "").strip()
    if value:
        v = '"%s"' % value if " " in value else value
        args = (args + " -%s=%s" % (name, v)).strip()
    return args


# ARK reads ?Key=Value on the map in the launch options before GameUserSettings.ini, so a
# setting that's on the launch line has to be read from and saved to the launch line - a
# change written only to the file would do nothing.
LAUNCH_FLAGS = {"MaxPlayers": "WinLiveMaxPlayers"}     # ASA takes its player limit as a -flag


def url_opt(args: str, key: str) -> Optional[str]:
    """?Key=Value from the map part of the launch options (None when it isn't there)."""
    head = (args or "").strip().split(" ", 1)[0]
    if not head or head.startswith("-"):
        return None
    m = re.search(r"\?%s=([^?\s]*)" % re.escape(key), head, re.I)
    return m.group(1).strip('"') if m else None


def set_url_opt(args: str, key: str, value: Optional[str]) -> str:
    """Change ?Key=Value on the map (value None takes it off). Only changes a key that's there."""
    parts = (args or "").strip().split(" ", 1)
    head, rest = parts[0], (parts[1] if len(parts) > 1 else "")
    rx = re.compile(r"\?%s=[^?\s]*" % re.escape(key), re.I)
    if not rx.search(head):
        return args
    head = rx.sub(lambda m: "" if value is None else "?%s=%s" % (key, value), head, count=1)
    from server_manager import _admin_pw_last
    head = _admin_pw_last(head)
    return (head + (" " + rest if rest else "")).strip()


def launch_value(srv: dict, key: str) -> Optional[str]:
    """The value of a rule set in this map's launch options, or None when the file decides."""
    args = srv.get("launchArgs") or ""
    v = url_opt(args, key)
    if v is None and key in LAUNCH_FLAGS:
        v = flag(args, LAUNCH_FLAGS[key])
    return v


def _set_launch_value(srv: dict, key: str, value: Optional[str]) -> bool:
    """Write a rule into the launch options where they already set it. True if changed."""
    args = srv.get("launchArgs") or ""
    new = args
    if url_opt(args, key) is not None:
        new = set_url_opt(new, key, value)
    if key in LAUNCH_FLAGS and flag(new, LAUNCH_FLAGS[key]) is not None:
        new = set_flag(new, LAUNCH_FLAGS[key], value)
    if new != args:
        srv["launchArgs"] = new
        return True
    return False


def _own_mods(srv: dict) -> set:
    """The mod a map itself needs (Svartalfheim's, a mod map's own)."""
    from server_manager import ARK_REFORGE_MODS
    own = {str(srv.get("arkMapMod") or ""), str(ARK_REFORGE_MODS.get(srv.get("arkFriendly") or "", ""))}
    try:
        from server_manager import ARK_MAP_MODS
        own.add(str(ARK_MAP_MODS.get(srv.get("arkMap") or "", "")))
    except Exception:
        pass
    own.discard("")
    return own


def map_mods(srv: dict) -> List[str]:
    """The map's -mods list without its own map mod (e.g. Svartalfheim's)."""
    raw = flag(srv.get("launchArgs") or "", "mods") or ""
    own = _own_mods(srv)
    return [m for m in (x.strip() for x in raw.split(",")) if m and m not in own]


def wanted_here(srv: dict, want: List[str]) -> List[str]:
    """The cluster's mod list as map_mods() shows it for this map: a mod map whose own mod is in the
    cluster's list (so its creatures can travel) already loads it first."""
    own = _own_mods(srv)
    return [m for m in want if m not in own]


def cluster_mods(mgr, cid: str) -> List[str]:
    return [m.strip() for m in (mgr.get_cluster_settings(cid).get("mods") or "").split(",") if m.strip()]


def _build(directory: str) -> Optional[str]:
    from server_manager import ServerManager
    for app in ARK_IDS:
        try:
            b = ServerManager.installed_buildid(directory, app)
        except Exception:
            b = None
        if b:
            return b
    return None


def _gus(directory: str, key: str) -> Optional[str]:
    from core.mods_common import ini_get
    v = ini_get(ark_ini.gus_ini(directory), "ServerSettings", key)
    return v[-1].strip() if v else None


# --------------------------------------------------------------------------- #
# the check
# --------------------------------------------------------------------------- #
_CF: Dict[tuple, tuple] = {}


def _cf_cache(mgr, ids, ask, ttl: int = 1800):
    """CurseForge answers kept for half an hour so the health page stays quick."""
    key = tuple(sorted(ids))
    hit = _CF.get(key)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    found = ask(mgr, list(ids))
    if found is not None:
        _CF[key] = (time.time(), found)
    return found


def _admin_pw_not_last(args: str) -> bool:
    head = (args or "").split(" ", 1)[0]
    if head.startswith("-") or "?" not in head:
        return False
    keys = [p.split("=", 1)[0].lower() for p in head.split("?")[1:]]
    return "serveradminpassword" in keys and keys[-1] != "serveradminpassword"


def _issue(level, title, fix, action=None, servers=None):
    return {"level": level, "title": title, "fix": fix, "action": action, "servers": servers or []}


def check(mgr, server_id: str) -> dict:
    sc = scope(mgr, server_id)
    cid, members, installs = sc["cluster"], sc["members"], sc["installs"]
    issues: List[dict] = []
    names = {s["id"]: s.get("name") or s["id"] for s in members}
    maps = []
    want = cluster_mods(mgr, cid) if cid else None
    live = _live(mgr, [s["id"] for s in members])
    for s in members:
        args = s.get("launchArgs") or ""
        running = mgr.is_running(s["id"])
        mods = map_mods(s)
        row = {"id": s["id"], "name": names[s["id"]], "map": s.get("arkFriendly") or s.get("arkMap") or "",
               "running": running, "install": s.get("directory"), "mods": mods,
               "save_dir": flag(args, "AltSaveDirectoryName"), "cluster_dir": flag(args, "ClusterDirOverride"),
               "clusterid": flag(args, "clusterid"), "own_install": bool(cid) and len(installs) > 1 and
               own_install(members, s), "job": JOBS.get(s["id"])}
        row.update(live.get(s["id"]) or {})
        if running and row.get("state") in (None, "stopped", "crashed"):     # the two checks disagree
            row["state"] = "running"
        elif not running and row.get("state") == "running":
            row["state"] = "stopped"
        maps.append(row)
        if cid:
            if (row["clusterid"] or "") != cid:
                issues.append(_issue("problem", "%s isn't joined to the cluster" % row["name"],
                                     "Its launch options are missing -clusterid=%s, so players can't transfer to "
                                     "or from it." % cid, "sync_maps", [s["id"]]))
            if want is not None and mods != wanted_here(s, want):
                missing = [m for m in wanted_here(s, want) if m not in mods]
                extra = [m for m in mods if m not in want]
                bits = []
                if missing:
                    bits.append("missing " + ", ".join(missing))
                if extra:
                    bits.append("extra " + ", ".join(extra))
                if not bits:
                    bits.append("different load order")
                issues.append(_issue("problem", "%s has different mods (%s)" % (row["name"], "; ".join(bits)),
                                     "Creatures and items from a mod disappear when they're downloaded on a map "
                                     "without it. Sync puts the cluster's mod list on every map%s."
                                     % (" (restart it afterwards)" if running else ""), "sync_maps", [s["id"]]))
    if cid and want is not None and len(members) > 1:
        for s in members:
            only_here = sorted(m for m in _own_mods(s) if m not in want)
            if only_here and s.get("arkMapMod"):        # a map from a mod, added by hand or from CurseForge
                issues.append(_issue("tip", "%s's own mod (%s) isn't loaded on the other maps"
                                     % (names[s["id"]], ", ".join(only_here)),
                                     "Creatures and items that come from that map's mod can't be taken to the other "
                                     "maps - they disappear on download there. To let them travel, add %s to the "
                                     "cluster's mod list (Mods tab) and Sync." % ", ".join(only_here), None, [s["id"]]))
    # ports another server (or another map) also uses
    try:
        from core import port_plan
        mine = {s["id"] for s in members}
        for pair in port_plan.clash_pairs(mgr):
            if mine & set(pair["ids"]):
                issues.append(_issue("problem", "%s use the same port (%s)" % (" and ".join(pair["names"]),
                                                                          ", ".join(map(str, pair["ports"]))),
                                     "Only one of them can start. Fix moves the stopped ones to free ports "
                                     "(running ones keep theirs).", "fix_ports", pair["ids"]))
    except Exception as e:
        print("[WARN] ARK port check skipped: %s" % e)
    # ASA only reads the admin password reliably as the last ?option
    late = [r["name"] for s, r in zip(members, maps) if _admin_pw_not_last(s.get("launchArgs") or "")]
    if late:
        issues.append(_issue("warning", "Admin password isn't last on %s" % ", ".join(late),
                             "ARK can miss ?ServerAdminPassword when other ?options come after it, so admin "
                             "commands stop working. Sync puts it back at the end.", "sync_maps"))
    # mods CurseForge doesn't have stop a map from starting
    if cid and want:
        try:
            from core import ark_setup
            found = _cf_cache(mgr, want, ark_setup.curseforge_names)
        except Exception:
            found = None
        if found is not None:
            gone = [m for m in want if m not in found]
            if gone:
                issues.append(_issue("problem", "CurseForge has no mod %s" % ", ".join(gone),
                                     "ARK won't start a map with a mod it can't download (removed, or a typo in "
                                     "the ID). Remove it in the Mods tab - creatures and items from it vanish "
                                     "once the maps restart."))
    # save folders
    by_save: Dict[tuple, List[str]] = {}
    for r in maps:
        key = (_norm(r["install"]), (r["save_dir"] or "").lower())
        by_save.setdefault(key, []).append(r["name"])
    for (inst, save), who in by_save.items():
        if len(who) > 1:
            issues.append(_issue("problem", "%s save into the same world folder" % " and ".join(who),
                                 "They'd overwrite each other's world. Give each map its own "
                                 "-AltSaveDirectoryName (Settings > Launch options) - ask before changing it on a "
                                 "map people play on, its current world is in the old folder."))
    # several installs
    if cid and len(installs) > 1:
        dirs = {(_norm(r["cluster_dir"]) if r["cluster_dir"] else None) for r in maps}
        if len(dirs) != 1 or None in dirs:
            issues.append(_issue("problem", "Maps use different install folders without a shared cluster folder",
                                 "Uploads are stored per install folder, so a creature uploaded on one install "
                                 "can't be downloaded on the other. Fix points every map at one shared cluster "
                                 "folder (-ClusterDirOverride).", "cluster_dir"))
        builds = {d: _build(d) for d in installs}
        if len({b for b in builds.values() if b}) > 1:
            issues.append(_issue("warning", "Installs are on different game versions",
                                 "Transfers between different versions can be refused. Update all maps stops "
                                 "every map (players get a warning), updates each install folder and starts "
                                 "them again.", "update_all"))
        diffs = []
        for k in PARITY_KEYS:
            vals = {_gus(d, k) for d in installs}
            if len(vals) > 1:
                diffs.append(k)
        if diffs:
            issues.append(_issue("warning", "Transfer settings differ between install folders",
                                 "Different: %s. These must match on every map or transfers fail / creatures are "
                                 "destroyed. Copy puts the values from %s on every install (each map keeps its own "
                                 "spawns, loot and other rules)." % (", ".join(diffs), installs[0]), "copy_settings"))
    # server plugins (AsaApi) on some maps but not others
    if cid:
        try:
            from core import ark_api
            asa = [s for s in members if ark_api.applies(s)]
            on = [names[s["id"]] for s in asa if ark_api.uses_loader(s)]
            off = [names[s["id"]] for s in asa if not ark_api.uses_loader(s)]
            for r in maps:
                r["plugins"] = r["name"] in on
            if on and off:
                ready = [names[s["id"]] for s in asa if not ark_api.uses_loader(s)
                         and os.path.isfile(os.path.join(ark_api.win64(s), ark_api.LOADER))]
                issues.append(_issue("warning", "Server plugins are on for %s but not for %s"
                                     % (", ".join(on), ", ".join(off)),
                                     "Plugins that work across the cluster (shops, points, kits) need AsaApi on "
                                     "every map. %s" % ("Turn it on starts the other maps through AsaApi from "
                                                        "their next start." if ready else
                                     "Add AsaApi to the other install folders on their Plugins page first."),
                                     "plugins_all" if ready else None))
        except Exception as e:
            print("[WARN] ARK plugin check skipped: %s" % e)
    # how long uploads wait
    if cid and installs:
        short = []
        for k, label in (("TributeDinoExpirationSeconds", "creatures"), ("TributeItemExpirationSeconds", "items"),
                         ("TributeCharacterExpirationSeconds", "survivors")):
            v = _gus(installs[0], k)
            try:
                if v is None or 0 < float(v) < 7 * 86400:
                    short.append(label)
            except ValueError:
                pass
        if short:
            issues.append(_issue("tip", "Uploaded %s expire quickly" % ", ".join(short),
                                 "ARK deletes uploads that sit too long (the default is short). Keep them for "
                                 "30 days so nothing is lost between play sessions.", "long_uploads"))
    try:
        from core import rcon_config
        deaf = [s for s in members if not rcon_config.info(s)]
    except Exception:
        deaf = []
    if deaf:
        issues.append(_issue("warning", "Tofu can't talk to %s" % ", ".join(names[s["id"]] for s in deaf),
                             "ARK only takes commands over RCON, which needs an admin password and must not be "
                             "switched off. Without it Tofu can't warn players, save the world before a stop, or "
                             "see who is playing. Set an admin password in Passwords & names, then restart the map.", None,
                             [s["id"] for s in deaf]))
    for inst in installs:
        try:
            extra = not_arks(mgr, inst)
        except Exception:
            extra = []
        if not extra:
            continue
        here = [s["id"] for s in members if _norm(s.get("directory") or "") == _norm(inst)]
        used = [r for r in extra if r["servers"]]
        loose = [r for r in extra if not r["servers"]]
        bits = []
        if used:
            bits.append("Other servers run from folders inside it: %s." % _names(used))
        if loose:
            bits.append("These folders hold another game's files, and no server in Tofu runs from them: %s. "
                        "If Tofu 1.1.4 or older copied this install for a map, they may be copies of your other "
                        "games that came along." % _names(loose))
        bits.append("ARK doesn't use any of them. From 1.1.5 on, Tofu leaves them out when it copies the install "
                    "for a map.")
        copies = copied_games(mgr, inst, installs) if len(installs) > 1 else []
        if copies:
            names_c = ", ".join(c["name"] for c in copies[:8]) + (" and %d more" % (len(copies) - 8)
                                                                  if len(copies) > 8 else "")
            issues.append(_issue("warning", "Copies of other games are taking space in %s" % inst,
                                 "%s %s copied here when this map got its own install folder (Tofu 1.1.4 and older "
                                 "did that). The originals are still in the other install, where your servers run "
                                 "from. ARK doesn't use the copies, so removing them frees the space and changes "
                                 "nothing else." % (names_c, "was" if len(copies) == 1 else "were"),
                                 "remove_copies", here))
            copied = {c["name"] for c in copies}
            extra = [r for r in extra if r["name"] not in copied]
            if not extra:
                continue
            used = [r for r in extra if r["servers"]]
            loose = [r for r in extra if not r["servers"]]
            bits = []
            if used:
                bits.append("Other servers run from folders inside it: %s." % _names(used))
            if loose:
                bits.append("These folders hold another game's files, and no server in Tofu runs from them: %s." %
                            _names(loose))
            bits.append("ARK doesn't use any of them.")
        issues.append(_issue("warning", "%s also holds things that aren't ARK's" % inst, " ".join(bits), None, here))
    order = {"problem": 0, "warning": 1, "tip": 2}
    issues.sort(key=lambda i: order.get(i["level"], 3))
    pw = POWER.get(cid or server_id)
    if pw and pw.get("state") == "working":
        pw["text"] = power_text(pw)
    return {"cluster": cid, "name": sc["name"], "maps": maps, "installs": installs, "issues": issues,
            "mods": want if cid else None, "power": pw,
            "players": sum(m.get("players") or 0 for m in maps)}


def _live(mgr, ids) -> Dict[str, dict]:
    """State, players, uptime, ports and pending update for each map (empty if the manager can't say)."""
    out: Dict[str, dict] = {}
    try:
        statuses = {x.get("id"): x for x in mgr.get_all_statuses()}
    except Exception:
        statuses = {}
    for sid in ids:
        st = statuses.get(sid) or {}
        row = {"state": st.get("state") or ("running" if st.get("isRunning") else "stopped"),
               "players": st.get("playerCount"), "max_players": st.get("maxPlayers"),
               "uptime": st.get("uptimeSeconds"), "update": bool(st.get("updateAvailable"))}
        try:
            row["ports"] = {p["name"].lower(): p["port"] for p in mgr.get_server_ports(sid) or []}
        except Exception:
            row["ports"] = {}
        out[sid] = row
    return out


# --------------------------------------------------------------------------- #
# start, stop or restart the whole cluster
# --------------------------------------------------------------------------- #
POWER: Dict[str, dict] = {}
POWER_OPS = ("start", "stop", "restart")


ARK_UP_LINE = "advertising for join"       # "Server has completed startup and is now advertising for join."
_ARK_STAMP = re.compile(r"^\[(\d{4})\.(\d\d)\.(\d\d)-(\d\d)\.(\d\d)\.(\d\d)")
SETTLE_AFTER = 5 * 60        # a map nobody can ask counts as loaded this long after its start at the earliest...
SETTLE_FOR = 120             # ...once its memory has stopped growing for this long
SETTLE_GROWTH = 0.015


def _ark_log_says_up(srv: dict, started: float) -> bool:
    """True when ARK's own log (ShooterGame/Saved/Logs) has the "server is up" line from this run.
    Tofu's console capture stays empty for ARK, and without RCON the map can't be asked, so its
    log is the one place that always says when a map can be joined."""
    import calendar
    folder = os.path.join(srv.get("directory") or "", "ShooterGame", "Saved", "Logs")
    try:
        names = [n for n in os.listdir(folder) if n.lower().startswith("shootergame") and n.lower().endswith(".log")]
    except OSError:
        return False
    for n in names:
        path = os.path.join(folder, n)
        try:
            if os.path.getmtime(path) < started - 5:
                continue                        # not written since this map started
            with open(path, "rb") as f:
                f.seek(0, 2)
                f.seek(max(0, f.tell() - 512 * 1024))
                text = f.read().decode("utf-8", "replace")
        except OSError:
            continue
        for line in text.splitlines():
            if ARK_UP_LINE not in line:
                continue
            m = _ARK_STAMP.match(line.strip())
            if not m:
                return True                     # no time on the line: the file is from this run, good enough
            try:                                # ARK stamps its log lines in UTC
                at = calendar.timegm(tuple(int(x) for x in m.groups()) + (0, 0, 0))
            except (ValueError, OverflowError):
                return True
            if at >= started - 5:
                return True
    return False


def _up_how(mgr, sid: str, mem: list, now: Optional[float] = None) -> Optional[str]:
    """How Tofu can tell this map has finished loading, or None while it can't:
    "answered" (it answered Tofu's question for its players), "ready" (this run is marked ready),
    "log" (ARK's own log says so) or "settled" (nobody can ask it, and it stopped loading)."""
    now = time.time() if now is None else now
    try:
        if mgr.poll_players(sid) is not None:
            return "answered"
    except Exception:
        pass
    srv = mgr.get_server(sid) or {}
    try:
        rec = mgr._read_registry(sid) or {}
    except Exception:
        rec = {}
    started = rec.get("started_at")
    try:
        from core import ready
        if ready.is_ready(rec, started):
            return "ready"
    except Exception:
        pass
    try:
        if started and _ark_log_says_up(srv, float(started)):
            return "log"
    except Exception:
        pass
    # last resort, for a map with RCON off whose log says nothing: loading makes a map's memory
    # climb the whole time, so memory that has stood still for a while means it is done
    try:
        st = next((x for x in mgr.get_all_statuses() if x.get("id") == sid), None) or {}
        mb = st.get("memUsageMB")
    except Exception:
        mb = None
    if mb:
        mem.append((now, float(mb)))
        while len(mem) > 2 and mem[1][0] <= now - SETTLE_FOR:
            mem.pop(0)
        if started and now - float(started) >= SETTLE_AFTER and now - mem[0][0] >= SETTLE_FOR \
                and max(m for _t, m in mem) <= min(m for _t, m in mem) * (1 + SETTLE_GROWTH):
            return "settled"
    return None


def _wait_ready(mgr, sid: str, limit: float, poll: float, job: Optional[dict] = None) -> bool:
    """Wait until the map has finished loading (see _up_how) or stops; False if Tofu never saw it."""
    end = time.time() + limit
    mem: list = []
    if job is not None:
        job["phase"], job["phase_since"] = "loading", time.time()
    try:
        while time.time() < end:
            if not mgr.is_running(sid):
                return False
            how = _up_how(mgr, sid, mem)
            if how:
                if job is not None:
                    job.setdefault("how", {})[sid] = how
                return True
            time.sleep(poll)
        return False
    finally:
        if job is not None:
            job["phase"] = None


def power_text(pw: dict) -> str:
    """One line on a running start, stop or restart of the cluster, for both apps."""
    verbs = {"start": "Starting", "stop": "Stopping", "restart": "Restarting"}
    text = "%s maps: %d of %d done" % (verbs.get(pw.get("op"), "Working on"), pw.get("done") or 0, pw.get("total") or 0)
    if pw.get("current"):
        text += " - now " + pw["current"]
        if pw.get("phase") == "loading":
            mins = int((time.time() - float(pw.get("phase_since") or time.time())) // 60)
            text += ", waiting until it has loaded" + (" (%d min so far)" % mins if mins else "")
            text += ". The next map starts then."
    return text


def power(mgr, server_id: str, op: str, user: str = "system", background: bool = True,
          wait_ready: float = 900.0, poll: float = 10.0, warn_minutes=None, only=None) -> dict:
    """Start, stop or restart every map of the cluster.

    start   - starts stopped maps one at a time, each once the last can be joined, so the PC isn't
              loading every map at once (ARK maps use a lot of memory while they load).
    stop    - warns players on running maps, then stops them all.
    restart - one map at a time: warns that map, restarts it and waits until it can be joined before
              the next, so players can hop to another map instead of everyone being kicked at once.
    Progress is in POWER[cluster id] and shown by check()."""
    if op not in POWER_OPS:
        raise ValueError("Unknown action")
    sc = scope(mgr, server_id)
    key = sc["cluster"] or server_id
    if (POWER.get(key) or {}).get("state") == "working":
        raise ValueError("The cluster is already being %s - wait for that to finish" % {
            "start": "started", "stop": "stopped", "restart": "restarted"}[POWER[key]["op"]])
    members = sc["members"]
    if only is not None:               # e.g. Discord's Start ARK: only the maps shown on Discord
        members = [s for s in members if s["id"] in set(only)]
    if op == "start":
        todo = [s for s in members if not mgr.is_running(s["id"])]
    else:
        todo = [s for s in members if mgr.is_running(s["id"])]
    if not todo:
        return {"note": "Every map is already %s." % ("running" if op == "start" else "stopped"), "maps": 0}
    job = {"op": op, "state": "working", "done": 0, "total": len(todo), "current": None, "failed": [],
           "slow": [], "started": time.time(), "phase": None}
    POWER[key] = job
    names = {s["id"]: s.get("name") or s["id"] for s in todo}
    mgr._audit("ark_power", server_id, user=user, op=op, maps=len(todo))

    def ok(res) -> bool:
        return not (isinstance(res, dict) and (res.get("status") == "error" or res.get("error")))

    def run():
        try:
            if op == "stop":
                job["current"] = "warning players"
                mgr.warn_players([s["id"] for s in todo], action="stopping", minutes=warn_minutes)
                for s in todo:
                    job["current"] = names[s["id"]]
                    try:
                        if not ok(mgr.stop_server(s["id"], user=user)):
                            job["failed"].append(names[s["id"]])
                    except Exception as e:
                        job["failed"].append("%s (%s)" % (names[s["id"]], e))
                    job["done"] += 1
            else:
                for n, s in enumerate(todo):
                    sid = s["id"]
                    job["current"], job["phase"] = names[sid], "starting"
                    try:
                        if op == "restart":
                            mgr.warn_players([sid], action="restarting", minutes=warn_minutes)
                            res = mgr.restart_server(sid, user=user)
                        else:
                            res = mgr.start_server(sid, user=user)
                        if not ok(res):
                            job["failed"].append(names[sid])
                        elif n < len(todo) - 1 and not _wait_ready(mgr, sid, wait_ready, poll, job):
                            job["slow"].append(names[sid])
                    except Exception as e:
                        job["failed"].append("%s (%s)" % (names[sid], e))
                    job["done"] += 1
            job["state"] = "failed" if job["failed"] and len(job["failed"]) == len(todo) else "done"
        except Exception as e:
            job.update(state="failed", error=str(e))
        job["current"] = job["phase"] = None
        job["finished"] = time.time()
        bits = ["%s %d of %d map%s" % ({"start": "Started", "stop": "Stopped", "restart": "Restarted"}[op],
                                       len(todo) - len(job["failed"]), len(todo), "" if len(todo) == 1 else "s")]
        if job["failed"]:
            bits.append("couldn't %s %s" % (op, ", ".join(job["failed"])))
        if job["slow"]:
            bits.append("Tofu couldn't tell when %s had loaded, so it waited %d minutes and moved on"
                        % (", ".join(job["slow"]), round(wait_ready / 60)))
        job["note"] = "; ".join(bits) + "."

    if background:
        threading.Thread(target=run, daemon=True, name="ark-power").start()
        verb = {"start": "Starting %d map%s one at a time",
                "stop": "Warning players, then stopping %d map%s",
                "restart": "Restarting %d map%s one at a time, so players can move to another map"}[op]
        return {"note": verb % (len(todo), "" if len(todo) == 1 else "s") + ". This page shows the progress.",
                "maps": len(todo)}
    run()
    return {"note": job["note"], "maps": len(todo), "failed": job["failed"], "slow": job["slow"]}


# --------------------------------------------------------------------------- #
# fixes
# --------------------------------------------------------------------------- #
def fix(mgr, server_id: str, action: str, user: str = "system") -> dict:
    sc = scope(mgr, server_id)
    cid = sc["cluster"]
    if action == "sync_maps":
        if not cid:
            raise ValueError("Not a cluster")
        n = mgr.apply_cluster_settings(cid, dict(mgr.get_cluster_settings(cid)))
        mgr._audit("ark_cluster_sync", server_id, user=user, cluster=cid)
        running = [s.get("name") for s in sc["members"] if mgr.is_running(s["id"])]
        note = "Put the cluster's mods and settings on all %d maps." % n
        if running:
            note += " Restart %s to use them." % ", ".join(running)
        return {"note": note}
    if action == "cluster_dir":
        if not cid:
            raise ValueError("Not a cluster")
        target = mgr.get_cluster_settings(cid).get("clusterDir") or os.path.join(
            sc["installs"][0], "ShooterGame", "Saved", "clusters")
        os.makedirs(target, exist_ok=True)
        servers = mgr.load_servers()
        for s in servers:
            if s.get("clusterId") == cid:
                s["launchArgs"] = set_flag(s.get("launchArgs") or "", "ClusterDirOverride", target)
        mgr.save_servers(servers)
        st = dict(mgr.get_cluster_settings(cid))
        st["clusterDir"] = target
        mgr._save_cluster_settings(cid, st)
        mgr._audit("ark_cluster_dir", server_id, user=user, cluster=cid, folder=target)
        return {"note": "Every map now keeps uploads in %s. Restart running maps to use it. Uploads made "
                        "before this are still in each install's own clusters folder." % target}
    if action == "copy_settings":
        return copy_settings(mgr, server_id, user=user)
    if action == "fix_ports":
        from core import port_plan
        res = port_plan.fix_all(mgr, user=user)
        moved = [m.get("name") or m.get("id") for m in res.get("moved") or []]
        note = ("Moved %s to free ports. Forward the new game ports on your router." % ", ".join(moved)) \
            if moved else "Nothing could be moved."
        skipped = ["%s (%s)" % (x.get("name"), x.get("reason")) for x in res.get("skipped") or []]
        if skipped:
            note += " Left as they are: %s." % "; ".join(skipped)
        return {"note": note}
    if action == "update_all":
        import threading

        def run():
            try:
                mgr.update_server(server_id, user=user, force=True)
            except Exception as e:
                print("[WARN] cluster update failed: %s" % e)
        threading.Thread(target=run, daemon=True, name="cluster-update").start()
        return {"note": "Updating every map of the cluster: running maps get a warning, stop, update and start "
                        "again. This can take a while."}
    if action == "remove_copies":
        return remove_copied_games(mgr, server_id, user=user)
    if action == "long_uploads":
        save_rules(mgr, server_id, {"TributeDinoExpirationSeconds": MONTH, "TributeItemExpirationSeconds": MONTH,
                                    "TributeCharacterExpirationSeconds": MONTH}, user=user)
        return {"note": "Uploads are now kept for 30 days on every map. Restart running maps to use it."}
    if action == "plugins_all":
        from core import ark_api
        done, left = [], []
        for srv in sc["members"]:
            if not ark_api.applies(srv) or ark_api.uses_loader(mgr.get_server(srv["id"]) or srv):
                continue
            try:
                done += ark_api.use(mgr, srv["id"], True, user=user)["changed"]
            except (ValueError, RuntimeError) as e:
                left.append("%s (%s)" % (srv.get("name"), e))
        note = ("%s now start%s through AsaApi from the next start." % (", ".join(done), "" if len(done) > 1 else "s")
                ) if done else "No map was changed."
        if left:
            note += " Not changed: %s." % "; ".join(left)
        return {"note": note}
    raise ValueError("Unknown fix")


def copy_settings(mgr, server_id: str, user: str = "system") -> dict:
    """Put the transfer settings (PARITY_KEYS) from the first install on every other
    install. Spawns, loot and other rules stay as each install has them."""
    from core.mods_common import ini_set
    sc = scope(mgr, server_id)
    src = sc["installs"][0]
    vals = {k: _gus(src, k) for k in PARITY_KEYS}
    done = 0
    queued = []
    _flush_waiting(mgr, sc)
    for d in sc["installs"][1:]:
        p = ark_ini.gus_ini(d)
        todo = {k: v for k, v in vals.items() if v is not None or _gus(d, k) is not None}
        live = _running_on(mgr, sc, d)
        if todo and live:
            # a running map rewrites GameUserSettings.ini when it stops, which would undo the copy:
            # it goes in right before that map's next start instead
            from core import config_forms
            for sid in live:
                config_forms.queue_ini(mgr, sid, p, "ServerSettings", todo)
            queued += live
            done += 1
            continue
        if os.path.isfile(p):
            safe_write.backup(p)
        else:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "a").close()
        for k, v in todo.items():
            ini_set(p, "ServerSettings", k, v)
        done += 1
    mgr._audit("ark_copy_settings", server_id, user=user, source=src)
    note = "Transfer settings from %s are now on %d other install(s)." % (src, done)
    if queued:
        note += (" %s %s running, so the copy is applied right before the next start." % (
            ", ".join(sorted({(mgr.get_server(i) or {}).get("name") or i for i in queued})),
            "is" if len(set(queued)) == 1 else "are"))
    return {"note": note, "files": done, "pending": bool(queued)}


def preflight(mgr, srv: dict) -> List[str]:
    """Right before a cluster map starts: put the cluster's mod list (and -clusterid)
    back on it if its launch options drifted. Returns what was changed."""
    cid = srv.get("clusterId")
    if not cid or not srv.get("arkMap") or not is_ark(srv):
        return []
    st = mgr.get_cluster_settings(cid)
    if not st:
        return []
    want = cluster_mods(mgr, cid)
    args = srv.get("launchArgs") or ""
    changed = []
    shared = st.get("clusterDir")
    if shared and _norm(flag(args, "ClusterDirOverride") or "") != _norm(shared):
        # a map added after the cluster got its shared uploads folder started without it, so what was
        # uploaded on the other maps wasn't there to download
        servers = mgr.load_servers()
        for s in servers:
            if s.get("id") == srv.get("id"):
                s["launchArgs"] = set_flag(s.get("launchArgs") or "", "ClusterDirOverride", shared)
                srv["launchArgs"] = args = s["launchArgs"]
        mgr.save_servers(servers)
        changed.append("shared cluster folder put on it")
    if map_mods(srv) == wanted_here(srv, want) and (flag(args, "clusterid") or "") == cid:
        return changed
    mgr.apply_cluster_settings(cid, dict(st))
    fresh = mgr.get_server(srv["id"]) or srv
    srv.update(fresh)
    return changed + ["mods / cluster ID put back in line with the cluster"]


# --------------------------------------------------------------------------- #
# rules, spawns, loot across every install
# --------------------------------------------------------------------------- #
def read_rules(mgr, server_id: str, where: str = "all") -> List[dict]:
    sc = scope(mgr, server_id, where)
    d = sc["installs"][0] if sc["installs"] else ""
    out = []
    for key, label, kind, help_text, group in RULES:
        on_line = launch_value(sc["server"], key)
        row = {"key": key, "label": label, "kind": kind, "help": help_text, "group": group,
               "value": on_line if on_line is not None else _gus(d, key)}
        if on_line is not None:
            row["source"] = "launch"        # set in the launch options, which win over the file
            row["help"] = ((help_text + " ") if help_text else "") + \
                "Set in this map's launch options, which ARK uses instead of the settings file."
        out.append(row)
    nums = ark_ini.read_numbers(ark_ini.game_ini(d))
    out.append({"key": "SupplyCrateLootQualityMultiplier", "label": "Supply drop loot quality", "kind": "float",
                "help": "Higher = better items in drops and crates.", "group": "Loot",
                "value": None if nums["SupplyCrateLootQualityMultiplier"] is None
                else str(nums["SupplyCrateLootQualityMultiplier"])})
    out.append({"key": "FishingLootQualityMultiplier", "label": "Fishing loot quality", "kind": "float",
                "help": "", "group": "Loot", "value": None if nums["FishingLootQualityMultiplier"] is None
                else str(nums["FishingLootQualityMultiplier"])})
    return out


def _clean(kind: str, v):
    if v is None or str(v).strip() == "":
        return None
    s = str(v).strip()
    if kind == "bool":
        return "True" if s.lower() in ("1", "true", "yes", "on") else "False"
    if kind == "int":
        n = int(float(s))
        if n < 0:
            raise ValueError("Use 0 or more")
        return str(n)
    f = float(s)
    if f < 0:
        raise ValueError("Use 0 or more")
    return ("%.4f" % f).rstrip("0").rstrip(".") if f != int(f) else "%.1f" % f


def save_rules(mgr, server_id: str, values: Dict[str, object], user: str = "system", where: str = "all") -> dict:
    from core.mods_common import ini_set
    sc = scope(mgr, server_id, where)
    kinds = {r[0]: r[2] for r in RULES}
    gus, nums = {}, {}
    for k, v in values.items():
        if k in kinds:
            try:
                gus[k] = _clean(kinds[k], v)
            except ValueError as e:
                raise ValueError("%s: %s" % (k, e))
        elif k in ark_ini.NUM_KEYS:
            nums[k] = None if _clean("float", v) is None else float(_clean("float", v))
    shared = {k: v for k, v in gus.items() if k in PARITY_KEYS}
    on_line = _save_to_launch(mgr, sc, gus, shared)
    _flush_waiting(mgr, sc)
    queued = []
    for d in sc["all_installs"]:
        mine = d in sc["installs"]
        todo = gus if mine else shared
        p = ark_ini.gus_ini(d)
        live = _running_on(mgr, sc, d)
        if todo and live:
            # ARK writes GameUserSettings.ini when it stops, which would undo these: apply them before the next start
            from core import config_forms
            for sid in live:
                config_forms.queue_ini(mgr, sid, p, "ServerSettings", todo)
            queued += live
            todo = {}
        if todo:
            if os.path.isfile(p):
                safe_write.backup(p)
            else:
                os.makedirs(os.path.dirname(p), exist_ok=True)
                open(p, "a").close()
            for k, v in todo.items():
                ini_set(p, "ServerSettings", k, v)
        if nums and mine:
            ark_ini.save(ark_ini.game_ini(d), numbers=nums)
    mgr._audit("ark_rules", server_id, user=user, keys=sorted(list(gus) + list(nums)), where=sc["where"])
    note = _restart_note(mgr, sc)
    if on_line:
        note += (" %s %s set in the launch options, so %s changed there too (the launch options win "
                 "over the settings file)." % (", ".join(on_line), "is" if len(on_line) == 1 else "are",
                                               "it was" if len(on_line) == 1 else "they were"))
    if sc["where"] == "this" and shared:
        note += " Transfer settings (%s) went to every map so transfers keep working." % ", ".join(sorted(shared))
    if queued:
        note += (" ARK rewrites its settings file when it stops, so the changes for %s will be applied right "
                 "before the next start." % ", ".join(sorted({(mgr.get_server(i) or {}).get("name") or i
                                                               for i in queued})))
    return {"saved": len(gus) + len(nums), "installs": len(sc["installs"]), "note": note,
            "pending": bool(queued), "launch": on_line}


def _save_to_launch(mgr, sc, gus: dict, shared: dict) -> List[str]:
    """Rules that a map sets in its launch options are changed there. Shared transfer rules
    go to every map in the cluster, the rest to the maps in scope. Returns the keys changed."""
    if not gus:
        return []
    ids = {s["id"] for s in sc["members"]}
    cid = sc.get("cluster")
    changed_keys = set()
    with mgr._lock:
        servers = mgr.load_servers()
        for s in servers:
            mine = s.get("id") in ids
            if not mine and not (cid and s.get("clusterId") == cid and shared):
                continue
            for k, v in (gus if mine else shared).items():
                if _set_launch_value(s, k, v):
                    changed_keys.add(k)
        if changed_keys:
            mgr.save_servers(servers)
    return sorted(changed_keys)


def _running_on(mgr, sc, directory: str) -> List[str]:
    """Running servers that use this install folder (any of them rewrites its settings on exit)."""
    out = []
    for s in mgr.load_servers():
        if _norm(s.get("directory") or "") == _norm(directory):
            try:
                if mgr.is_running(s["id"]):
                    out.append(s["id"])
            except Exception:
                pass
    return out


def _flush_waiting(mgr, sc):
    """Changes still waiting from while a map ran go in before a direct save, so they can't be
    applied at the next start on top of this newer one."""
    from core import config_forms
    for s in sc["members"]:
        try:
            config_forms.flush_pending(mgr, s["id"])
        except Exception as e:
            print(f"[WARN] waiting settings changes: {e}")


def _restart_note(mgr, sc) -> str:
    running = [s.get("name") for s in sc["members"] if mgr.is_running(s["id"])]
    where = ("%s only" % sc["server"].get("name")) if sc.get("where") == "this" else \
        "every map in the cluster" if sc["cluster"] else "the server"
    if running:
        return "Saved for %s. Restart %s to use it." % (where, ", ".join(running))
    return "Saved for %s - used from the next start." % where


def _scope_info(sc) -> dict:
    return {"scope": sc["name"], "shared": len(sc["members"]) > 1, "where": sc["where"], "own": sc["own"],
            "can_split": bool(sc["cluster"]) and len(sc["all_installs"]) > 1 and sc["own"]}


def read_spawns(mgr, server_id: str, where: str = "all") -> dict:
    """The spawn rules of the first install folder in scope. ``by_map`` lists the creatures
    whose rule isn't the same in every install folder (set on the By map page, core/ark_homes.py)."""
    from core import ark_catalog
    sc = scope(mgr, server_id, where)
    per = [ark_ini.read_spawns(ark_ini.game_ini(d)) for d in sc["installs"]]
    rules = per[0] if per else []
    by_map = []
    if len(per) > 1:
        tables = [{r["from"].lower(): r["to"] for r in rs} for rs in per]
        spelled = {r["from"].lower(): r["from"] for rs in per for r in rs}
        by_map = sorted(cls for k, cls in spelled.items() if len({t.get(k) for t in tables}) > 1)
    mods = _mod_names(mgr, server_id)
    for r in rules:
        r["from_name"] = mods.get(r["from"].lower()) or ark_catalog.creature_name(r["from"])
        r["to_name"] = (mods.get(r["to"].lower()) or ark_catalog.creature_name(r["to"])) if r["to"] else ""
    return dict(_scope_info(sc), rules=rules, by_map=by_map,
                by_map_names={c: mods.get(c.lower()) or ark_catalog.creature_name(c) for c in by_map})


def save_spawns(mgr, server_id: str, rules: List[dict], user: str = "system", where: str = "all",
                touched: Optional[List[str]] = None) -> dict:
    """Save the page's rules. With one install folder they simply become its rules. With several,
    only what this save changes is put on every install, so creatures set apart per map (By map)
    stay apart: ``touched`` names the creatures changed on the page; without it, the change is
    worked out against the first install folder - the one the page was showing."""
    sc = scope(mgr, server_id, where)
    _flush_waiting(mgr, sc)
    installs = sc["installs"]
    if len(installs) <= 1:
        for d in installs:
            ark_ini.save(ark_ini.game_ini(d), spawns=rules)
    else:
        want = {}
        for r in rules:
            f = ark_ini._cls(r.get("from")) if isinstance(r, dict) else ""
            if f and f.lower() not in want:
                want[f.lower()] = {"from": f, "to": ark_ini._cls(r.get("to"), True)}
        if touched is None:
            base = {r["from"].lower(): r["to"] for r in ark_ini.read_spawns(ark_ini.game_ini(installs[0]))}
            changed = {k for k in set(base) | set(want)
                       if (k in base) != (k in want) or (k in want and want[k]["to"] != base[k])}
        else:
            changed = {str(c or "").lower() for c in touched}
        for d in installs:
            path = ark_ini.game_ini(d)
            cur = ark_ini.read_spawns(path)
            out = [r for r in cur if r["from"].lower() not in changed]
            out += [dict(want[k]) for k in want if k in changed]
            if [(r["from"].lower(), r["to"]) for r in out] != [(r["from"].lower(), r["to"]) for r in cur]:
                ark_ini.save(path, spawns=out)
    mgr._audit("ark_spawns", server_id, user=user, rules=len(rules))
    note = _restart_note(mgr, sc) + " Creatures already in the world stay until they die or you wipe wild creatures."
    return {"saved": len(rules), "note": note}


def _mod_names(mgr, server_id: str) -> Dict[str, str]:
    """Names from the cluster's own mod list (core/ark_modlib.py), by class name in lower case."""
    from core import ark_modlib
    return ark_modlib.names(mgr, server_id)


def _name_loot(r: dict, mods: Optional[Dict[str, str]] = None) -> dict:
    from core import ark_catalog
    mods = mods or {}
    r["crate_name"] = ark_catalog.crate_name(r.get("crate"))
    for st in r.get("sets") or []:
        for e in st.get("entries") or []:
            for i in e.get("items") or []:
                i["name"] = mods.get(str(i["cls"]).lower()) or ark_catalog.item_name(i["cls"])
    return r


def _merge_rows(base: List[dict], new: List[dict], cur: List[dict], key, sig) -> List[dict]:
    """An install's own table after a save for every map: the rows the page changed (against
    ``base``, the first install's table the page showed) replace or join this install's rows, and
    rows the page didn't touch stay as this install has them. A map with its own install keeps its
    own drops, stacks and costs."""
    def index(rows):
        out = {}
        for r in rows or []:
            k = key(r)
            if k and k not in out:
                out[k] = r
        return out
    b, n = index(base), index(new)
    changed = {k for k in set(b) | set(n) if (k in b) != (k in n) or (k in n and sig(n[k]) != sig(b[k]))}
    out = [r for r in cur if key(r) not in changed]
    out += [n[k] for k in n if k in changed]
    return out


def _sig(fn):
    def go(r):
        try:
            return fn(r)
        except Exception:
            return repr(sorted((k, repr(v)) for k, v in (r or {}).items() if k not in ("name", "crate_name")))
    return go


def _same_everywhere(installs: List[str], read) -> List[str]:
    """Install folders whose current value differs from the first one (the one the page showed)."""
    if len(installs) <= 1:
        return []
    first = read(installs[0])
    return [d for d in installs[1:] if read(d) != first]


def _own_note(mgr, sc, own: List[str], what: str) -> str:
    if not own:
        return ""
    names = [s.get("name") for s in sc["members"] if any(_norm(s.get("directory") or "") == _norm(d) for d in own)]
    return (" %s %s %s of %s own, so %s left as %s - change %s with \"This map only\"." % (
        ", ".join(n for n in names if n), "has" if len(names) == 1 else "have", what,
        "its" if len(names) == 1 else "their", "it was" if len(names) == 1 else "they were",
        "it was" if len(names) == 1 else "they were", "it" if len(names) == 1 else "them"))


def read_loot(mgr, server_id: str, where: str = "all") -> dict:
    sc = scope(mgr, server_id, where)
    loot = ark_ini.read_loot(ark_ini.game_ini(sc["installs"][0])) if sc["installs"] else []
    mods = _mod_names(mgr, server_id)
    return dict(_scope_info(sc), loot=[_name_loot(r, mods) for r in loot])


def save_loot(mgr, server_id: str, loot: List[dict], user: str = "system", where: str = "all") -> dict:
    sc = scope(mgr, server_id, where)
    _flush_waiting(mgr, sc)
    for r in loot:          # validate before touching any file
        ark_ini.loot_to_struct(r)
    installs = sc["installs"]
    key = lambda r: (str(r.get("crate") or "") or ("raw:" + str(r.get("raw") or ""))).lower()   # noqa: E731
    base = ark_ini.read_loot(ark_ini.game_ini(installs[0])) if len(installs) > 1 else []
    for n, d in enumerate(installs):
        path = ark_ini.game_ini(d)
        rows = loot if n == 0 else _merge_rows(base, loot, ark_ini.read_loot(path), key,
                                               _sig(ark_ini.loot_to_struct))
        ark_ini.save(path, loot=rows)
    mgr._audit("ark_loot", server_id, user=user, crates=len(loot))
    return {"saved": len(loot), "note": _restart_note(mgr, sc)}


def loot_tools(op: str, crate: Optional[dict] = None, text: str = "") -> dict:
    """Helpers the loot editors use (no files touched):
    odds  - about how often each item comes out of one opening of ``crate``
    line  - the Game.ini line for ``crate`` (to paste into another server or tool)
    paste - crates read from pasted Game.ini lines (from a guide or another tool)"""
    from core import ark_catalog
    if op == "odds":
        rows = ark_ini.loot_odds(crate or {})
        for x in rows:
            x["name"] = ark_catalog.item_name(x["cls"])
        return {"odds": rows, "add": (crate or {}).get("mode") == "add"}
    if op == "line":
        return {"line": ark_ini.LOOT_KEY + "=" + ark_ini.loot_to_struct(crate or {})}
    if op == "paste":
        return {"loot": [_name_loot(r) for r in ark_ini.loot_lines_from_text(text)]}
    raise ValueError("Unknown loot tool")


def read_stacks(mgr, server_id: str, where: str = "all") -> dict:
    from core import ark_catalog
    sc = scope(mgr, server_id, where)
    rows = ark_ini.read_stacks(ark_ini.game_ini(sc["installs"][0])) if sc["installs"] else []
    for r in rows:
        r["name"] = ark_catalog.item_name(r["cls"])
    mult = _gus(sc["installs"][0], "ItemStackSizeMultiplier") if sc["installs"] else None
    return dict(_scope_info(sc), rows=rows, multiplier=mult)


def save_stacks(mgr, server_id: str, rows: List[dict], user: str = "system", where: str = "all") -> dict:
    sc = scope(mgr, server_id, where)
    _flush_waiting(mgr, sc)
    ark_ini.stack_lines(rows)        # validate before touching any file
    installs = sc["installs"]
    key = lambda r: str(r.get("cls") or "").lower()       # noqa: E731
    base = ark_ini.read_stacks(ark_ini.game_ini(installs[0])) if len(installs) > 1 else []
    for n, d in enumerate(installs):
        path = ark_ini.game_ini(d)
        mine = rows if n == 0 else _merge_rows(base, rows, ark_ini.read_stacks(path), key,
                                               _sig(lambda r: ark_ini.stack_lines([r])))
        ark_ini.save(path, stacks=mine)
    mgr._audit("ark_stacks", server_id, user=user, items=len(rows))
    return {"saved": len(rows), "note": _restart_note(mgr, sc)}


def read_engrams(mgr, server_id: str, where: str = "all") -> dict:
    from core import ark_engrams
    sc = scope(mgr, server_id, where)
    data = ark_engrams.read(ark_ini.game_ini(sc["installs"][0])) if sc["installs"] else ark_engrams.read("")
    return dict(_scope_info(sc), **data)


def save_engrams(mgr, server_id: str, model: dict, user: str = "system", where: str = "all") -> dict:
    """model: {"rows", "only_listed", "unlock_all", "points_per_level"} - a missing key is left alone."""
    from core import ark_engrams
    sc = scope(mgr, server_id, where)
    _flush_waiting(mgr, sc)
    model = {k: model[k] for k in ("rows", "only_listed", "unlock_all", "points_per_level") if k in (model or {})}
    ark_engrams.lines(model)          # validate before touching any file
    n = 0
    own = _same_everywhere(sc["installs"], lambda d: ark_engrams.read(ark_ini.game_ini(d)))
    for d in sc["installs"]:
        if d in own:
            continue            # this map's install has engram rules of its own: left as they are
        n = ark_engrams.save(ark_ini.game_ini(d), model)
    mgr._audit("ark_engrams", server_id, user=user, engrams=n, where=sc["where"])
    note = _restart_note(mgr, sc) + _own_note(mgr, sc, own, "engram rules")
    if model.get("only_listed"):
        note += " Only the engrams in your list can be learned now."
    return {"saved": n, "note": note}


def read_levels(mgr, server_id: str, where: str = "all") -> dict:
    from core import ark_levels
    sc = scope(mgr, server_id, where)
    data = ark_levels.read(ark_ini.game_ini(sc["installs"][0]) if sc["installs"] else "")
    return dict(_scope_info(sc), **data)


def save_levels(mgr, server_id: str, model: dict, user: str = "system", where: str = "all") -> dict:
    from core import ark_levels
    sc = scope(mgr, server_id, where)
    _flush_waiting(mgr, sc)
    model = {k: (model or {}).get(k) for k in ("player", "dino", "max_xp_player", "max_xp_dino")}
    ark_levels.lines(model)          # validate before touching any file
    own = _same_everywhere(sc["installs"], lambda d: ark_levels.read(ark_ini.game_ini(d)))
    for d in sc["installs"]:
        if d in own:
            continue            # this map's install has levels of its own: left as they are
        ark_levels.save(ark_ini.game_ini(d), model)
    n = len(model["player"] or [])
    mgr._audit("ark_levels", server_id, user=user, player_levels=n + 1 if n else 0,
               dino_levels=len(model["dino"] or []), where=sc["where"])
    note = _restart_note(mgr, sc) + _own_note(mgr, sc, own, "levels")
    if n:
        note += " Players can reach level %d (plus any ascension levels)." % (n + 1)
    return {"saved": n, "note": note}


def read_crafting(mgr, server_id: str, where: str = "all") -> dict:
    from core import ark_catalog, ark_engrams
    sc = scope(mgr, server_id, where)
    rows = ark_engrams.read_crafting(ark_ini.game_ini(sc["installs"][0])) if sc["installs"] else []
    for r in rows:
        r["name"] = ark_catalog.item_name(r["cls"]) if r.get("cls") else "Line from another tool"
        for x in r.get("resources") or []:
            x["name"] = ark_catalog.item_name(x["cls"])
    return dict(_scope_info(sc), rows=rows)


def save_crafting(mgr, server_id: str, rows: List[dict], user: str = "system", where: str = "all") -> dict:
    from core import ark_catalog, ark_engrams
    sc = scope(mgr, server_id, where)
    _flush_waiting(mgr, sc)
    ark_engrams.crafting_lines(rows, ark_catalog.item_name)      # validate before touching any file
    n = 0
    installs = sc["installs"]
    key = lambda r: (str(r.get("cls") or "") or ("raw:" + str(r.get("raw") or ""))).lower()   # noqa: E731
    base = ark_engrams.read_crafting(ark_ini.game_ini(installs[0])) if len(installs) > 1 else []
    for i, d in enumerate(installs):
        path = ark_ini.game_ini(d)
        mine = rows if i == 0 else _merge_rows(base, rows, ark_engrams.read_crafting(path), key,
                                               _sig(lambda r: ark_engrams.crafting_lines([r])))
        c = ark_engrams.save_crafting(path, mine, ark_catalog.item_name)
        n = c if i == 0 else n
    mgr._audit("ark_crafting", server_id, user=user, items=n, where=sc["where"])
    return {"saved": n, "note": _restart_note(mgr, sc)}


def rules_info(mgr, server_id: str, where: str = "all") -> dict:
    sc = scope(mgr, server_id, where)
    return dict(_scope_info(sc), rules=read_rules(mgr, server_id, where))


def wipe_wild(mgr, server_id: str, user: str = "system", where: str = "all") -> dict:
    """DestroyWildDinos on every running map (new spawn rules then take over)."""
    sc = scope(mgr, server_id, where)
    done, failed = [], []
    for s in sc["members"]:
        if not mgr.is_running(s["id"]):
            continue
        try:
            mgr.send_console_command(s["id"], "DestroyWildDinos", user=user)
            done.append(s.get("name"))
        except Exception as e:
            failed.append("%s (%s)" % (s.get("name"), e))
    mgr._audit("ark_wipe_wild", server_id, user=user, maps=done)
    if not done and not failed:
        return {"note": "No map is running - nothing to wipe. New spawn rules apply as they start."}
    note = "Wiped wild creatures on %s." % (", ".join(done) or "no map")
    if failed:
        note += " Failed: " + "; ".join(failed)
    return {"note": note, "done": done, "failed": failed}


# --------------------------------------------------------------------------- #
# one map, its own install
# --------------------------------------------------------------------------- #
JOBS: Dict[str, dict] = {}
SKIP_DIRS = {os.path.normcase(os.path.join("ShooterGame", "Saved", x)) for x in ("Logs", "clusters", "Crashes")}


def default_target(srv: dict) -> str:
    base = os.path.normpath(srv.get("directory") or "")
    tag = re.sub(r"[^A-Za-z0-9]+", "", str(srv.get("arkFriendly") or srv.get("arkMap") or srv.get("name") or "map"))
    cand = "%s-%s" % (base, tag or "map")
    n = 2
    while os.path.exists(cand) and os.listdir(cand):
        cand = "%s-%s%d" % (base, tag or "map", n)
        n += 1
    return cand


# What an ARK: Survival Ascended install holds at its top: these three folders and a few
# loose files. Anything else in the folder was put there by someone or something else.
ARK_TOP = {"engine", "shootergame", "steamapps"}
# inside steamapps: other games' files and half-finished downloads never belong in a copy
STEAMAPPS_SKIP = {"common", "downloading", "temp", "shadercache"}
PROGRAM_ENDS = (".exe", ".jar")


def not_arks(mgr, install: str) -> List[dict]:
    """Folders at the top of an ARK install folder that aren't ARK's own files: another
    server's folder, or another game. [{"name", "servers": [names of Tofu servers that
    run from it]}], sorted by name. Empty for an install that holds only ARK.

    A folder counts when a server in Tofu runs from it (or from a folder inside it), or
    when it looks like a game of its own: a steamapps folder, a steam_appid.txt, its own
    ShooterGame, or a program right at its top. Plain folders (notes, pictures) don't."""
    install = os.path.normpath(install or "")
    try:
        names = sorted(os.listdir(install), key=str.lower)
    except OSError:
        return []
    base = _norm(install)
    others: Dict[str, List[str]] = {}
    try:
        servers = mgr.load_servers() if mgr is not None else []
    except Exception:
        servers = []
    for s in servers:
        d = _norm(s.get("directory") or "")
        if d and d != base and d.startswith(base + os.sep):
            top = d[len(base) + 1:].split(os.sep)[0]
            others.setdefault(top, []).append(s.get("name") or s.get("id") or "a server")
    out = []
    for name in names:
        full = os.path.join(install, name)
        if name.lower() in ARK_TOP or not os.path.isdir(full):
            continue
        used = others.get(os.path.normcase(name)) or []
        game = False
        if not used:
            try:
                inside = os.listdir(full)
            except OSError:
                inside = []
            low = {x.lower() for x in inside}
            game = bool(low & {"steamapps", "steam_appid.txt", "shootergame"}) or any(
                x.endswith(PROGRAM_ENDS) and os.path.isfile(os.path.join(full, y))
                for x, y in ((i.lower(), i) for i in inside))
        if used or game:
            out.append({"name": name, "servers": sorted(used)})
    return out


def _maps_in(mgr, inst: str) -> int:
    d = _norm(inst)
    return sum(1 for s in mgr.load_servers() if is_ark(s) and _norm(s.get("directory") or "") == d)


def _is_source(mgr, inst: str) -> bool:
    """An install other copies were made from: two or more maps still run from it, or other servers
    run from folders inside it (the other games are really there)."""
    return _maps_in(mgr, inst) >= 2 or any(r["servers"] for r in not_arks(mgr, inst))


def copied_games(mgr, inst: str, installs: List[str]) -> List[dict]:
    """Folders in one ARK install that are copies of another game's folder: Tofu 1.1.4 and older
    copied the whole install when it gave a map its own, other games included. Only a map's own
    install (one map runs from it, no other server inside) can hold such copies, and a folder counts
    only when no Tofu server runs from it, it isn't a link, and a folder of the same name is still in
    the install it was copied from (where two or more maps, or other servers, still run), so
    removing it loses nothing. [{"name", "path", "original"}]."""
    if _maps_in(mgr, inst) != 1 or _is_source(mgr, inst) or _aliased(inst):
        return []
    sources = [o for o in installs if _norm(o) != _norm(inst) and not _same_place(o, inst)
               and _is_source(mgr, o)]
    if not sources:
        return []
    out = []
    for r in not_arks(mgr, inst):
        if r["servers"]:
            continue
        path = os.path.join(inst, r["name"])
        if os.path.islink(path) or _is_junction(path):
            continue
        for other in sources:
            orig = os.path.join(other, r["name"])
            if os.path.isdir(orig) and _norm(orig) != _norm(path) and not _same_place(orig, path) \
                    and _looks_copied(path, orig):
                out.append({"name": r["name"], "path": path, "original": orig})
                break
    return out


def _real(path: str) -> str:
    try:
        return os.path.normcase(os.path.realpath(path))
    except OSError:
        return _norm(path)


def _aliased(path: str) -> bool:
    """A folder reached through a link, junction, subst drive or share name: the real place differs
    from the written one, so it may be another install seen twice."""
    return _real(path) != os.path.normcase(os.path.abspath(path))


def _same_place(a: str, b: str) -> bool:
    try:
        if os.path.samefile(a, b):
            return True
    except OSError:
        pass
    return _real(a) == _real(b)


def _looks_copied(copy: str, orig: str, limit: int = 50000) -> bool:
    """Every file in the copy is also in the original, with the same size: what a copy made by Tofu
    looks like. A folder with files of its own (or too many to check) is never counted."""
    seen = 0
    for root, _dirs, files in os.walk(copy):
        for f in files:
            seen += 1
            if seen > limit:
                return False
            p = os.path.join(root, f)
            twin = os.path.join(orig, os.path.relpath(p, copy))
            try:
                if os.path.getsize(p) != os.path.getsize(twin):
                    return False
            except OSError:
                return False
    return seen > 0


def _is_junction(path: str) -> bool:
    try:
        return bool(getattr(os.path, "isjunction", lambda p: False)(path))
    except OSError:
        return True


def _folder_bytes(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for f in files:
            try:
                total += os.path.getsize(os.path.join(root, f))
            except OSError:
                pass
    return total


def remove_copied_games(mgr, server_id: str, user: str = "system") -> dict:
    """Delete the copies copied_games() finds in every install of the cluster. Maps that run from
    an install with copies must be stopped first."""
    sc = scope(mgr, server_id)
    installs = sc["installs"]
    found = {inst: copied_games(mgr, inst, installs) for inst in installs}
    found = {k: v for k, v in found.items() if v}
    if not found:
        return {"note": "There are no copied game folders to remove.", "removed": [], "freed": 0}
    running = [s.get("name") for s in sc["members"] if mgr.is_running(s["id"])
               and any(_norm(s.get("directory") or "") == _norm(k) for k in found)]
    if running:
        raise RuntimeError("Stop %s first - Tofu only removes the copies while no map runs from that folder."
                           % ", ".join(running))
    removed, freed, failed = [], 0, []

    def unlock(fn, p, _exc):
        try:
            os.chmod(p, 0o666)
            fn(p)
        except OSError:
            pass
    for inst, rows in found.items():
        for r in rows:
            size = _folder_bytes(r["path"])
            shutil.rmtree(r["path"], onerror=unlock)
            if os.path.exists(r["path"]):
                failed.append(r["name"])
            else:
                removed.append(r["path"])
                freed += size
    mgr._audit("ark_remove_copies", server_id, user=user, removed=len(removed), freed_gb=round(freed / 1024 ** 3, 1))
    note = "Removed %d copied folder%s (%.1f GB freed). The originals weren't touched." % (
        len(removed), "" if len(removed) == 1 else "s", freed / 1024 ** 3)
    if failed:
        note += " Couldn't fully remove %s - a file in it is probably open. Close it and try again." % ", ".join(failed)
    return {"note": note, "removed": removed, "freed": freed, "failed": failed}


def _names(rows: List[dict], limit: int = 8) -> str:
    names = [r["name"] for r in rows]
    more = len(names) - limit
    return ", ".join(names[:limit]) + (" and %d more" % more if more > 0 else "")


def _walk(src: str, leave=(), app_id: str = "2430930"):
    """(path, size) for every file to copy: ARK's own files only. Skipped: logs, crash dumps,
    the old uploads folder, the top folders named in ``leave`` (other games - see not_arks),
    and in steamapps other games' files and half-finished downloads."""
    leave = {os.path.normcase(x) for x in leave}
    steamapps = os.path.normcase("steamapps")
    mine = "appmanifest_%s.acf" % app_id
    for root, dirs, files in os.walk(src):
        rel_root = os.path.normcase(os.path.relpath(root, src))
        top = rel_root == os.curdir
        keep = []
        for d in dirs:
            rel = os.path.normcase(os.path.relpath(os.path.join(root, d), src))
            if rel in SKIP_DIRS or (top and os.path.normcase(d) in leave):
                continue
            if rel_root == steamapps and d.lower() in STEAMAPPS_SKIP:
                continue
            keep.append(d)
        dirs[:] = keep
        for f in files:
            if rel_root == steamapps and f.lower().startswith("appmanifest_") and f.lower() != mine:
                continue
            p = os.path.join(root, f)
            try:
                yield p, os.path.getsize(p)
            except OSError:
                pass


def separate_plan(mgr, server_id: str, target: Optional[str] = None) -> dict:
    """What separate() would do (and whether it can)."""
    sc = scope(mgr, server_id)
    srv = sc["server"]
    if not sc["cluster"]:
        raise ValueError("Only maps in a cluster share an install - this server already has its own.")
    if sc["own"]:
        raise ValueError("%s already has its own install folder." % srv.get("name"))
    target = os.path.normpath(target or default_target(srv))
    src = srv["directory"]
    if _norm(target).startswith(_norm(src) + os.sep) or _norm(target) == _norm(src):
        raise ValueError("Pick a folder outside the current install.")
    if os.path.exists(target) and os.listdir(target):
        raise ValueError("%s isn't empty - pick a new folder." % target)
    left = not_arks(mgr, src)
    app_id = str(srv.get("appId") or "2430930")
    total = sum(sz for _p, sz in _walk(src, [r["name"] for r in left], app_id))
    probe = target
    while probe and not os.path.exists(probe):
        probe = os.path.dirname(probe)
    try:
        free = shutil.disk_usage(probe or src).free
    except OSError:
        free = None
    return {"source": src, "target": target, "bytes": total, "free": free,
            "fits": free is None or free > total * 1.05 + 256 * 1024 ** 2,
            "running": mgr.is_running(server_id), "name": srv.get("name"),
            # other games that sit in the same folder: never part of the copy
            "left_out": [r["name"] for r in left], "app_id": app_id,
            "left_out_note": ("Left out of the copy, because they aren't ARK's files: %s." % _names(left))
            if left else ""}


def separate(mgr, server_id: str, target: Optional[str] = None, user: str = "system",
             progress: Optional[Callable[[float, str], None]] = None) -> dict:
    """Copy the shared install to target and move this map onto it. The map must be
    stopped. Every map is pointed at one shared cluster folder so uploads still
    work both ways. The old install keeps its files (and this map's old world copy)."""
    plan = separate_plan(mgr, server_id, target)
    if plan["running"]:
        raise RuntimeError("Stop %s first." % plan["name"])
    if not plan["fits"]:
        raise RuntimeError("Not enough free space: the copy needs about %.0f GB." % (plan["bytes"] / 1024 ** 3))
    src, dst = plan["source"], plan["target"]
    sc = scope(mgr, server_id)
    cid = sc["cluster"]
    # 1. one shared cluster folder for every map (before the installs split)
    st = dict(mgr.get_cluster_settings(cid))
    shared = st.get("clusterDir") or next((r for r in (flag(s.get("launchArgs") or "", "ClusterDirOverride")
                                                       for s in sc["members"]) if r), None) \
        or os.path.join(src, "ShooterGame", "Saved", "clusters")
    os.makedirs(shared, exist_ok=True)
    # 2. copy
    done, total = 0, max(1, plan["bytes"])
    os.makedirs(dst, exist_ok=True)
    last = 0.0
    for p, sz in _walk(src, plan["left_out"], plan["app_id"]):
        rel = os.path.relpath(p, src)
        out = os.path.join(dst, rel)
        os.makedirs(os.path.dirname(out), exist_ok=True)
        shutil.copy2(p, out)
        done += sz
        if progress and time.time() - last > 0.5:
            last = time.time()
            progress(100.0 * done / total, rel)
    # 3. point the map at the copy, and every map at the shared cluster folder
    servers = mgr.load_servers()
    old = os.path.normpath(src)
    for s in servers:
        if s.get("clusterId") == cid:
            s["launchArgs"] = set_flag(s.get("launchArgs") or "", "ClusterDirOverride", shared)
        if s.get("id") == server_id:
            for k, v in list(s.items()):
                if isinstance(v, str) and _norm(v).startswith(_norm(old) + os.sep):
                    s[k] = os.path.join(dst, os.path.relpath(v, old))
            s["directory"] = dst
    mgr.save_servers(servers)
    st["clusterDir"] = shared
    mgr._save_cluster_settings(cid, st)
    mgr._audit("ark_separate", server_id, user=user, source=src, target=dst)
    if progress:
        progress(100.0, "done")
    return {"target": dst, "cluster_dir": shared, "left_out": plan["left_out"],
            "note": "%s now runs from %s with its own settings. Uploads for every map are in %s. Its old world "
                    "copy stays in %s as a backup. Use Open Firewall on it again, and update both installs when "
                    "ARK updates.%s" % (plan["name"], dst, shared, src,
                                        (" " + plan["left_out_note"]) if plan["left_out_note"] else "")}


def start_separate(mgr, server_id: str, target: Optional[str] = None, user: str = "system") -> dict:
    """separate() in the background; progress in JOBS[server_id] (shown by check())."""
    plan = separate_plan(mgr, server_id, target)
    if plan["running"]:
        raise RuntimeError("Stop %s first." % plan["name"])
    if not plan["fits"]:
        raise RuntimeError("Not enough free space: the copy needs about %.0f GB." % (plan["bytes"] / 1024 ** 3))
    if (JOBS.get(server_id) or {}).get("state") == "copying":
        raise RuntimeError("Already copying.")
    JOBS[server_id] = {"state": "copying", "pct": 0.0, "target": plan["target"], "started": time.time()}

    def prog(pct, _what):
        JOBS[server_id]["pct"] = round(pct, 1)

    def work():
        try:
            r = separate(mgr, server_id, plan["target"], user=user, progress=prog)
            JOBS[server_id] = {"state": "done", "pct": 100.0, "note": r["note"], "at": time.time()}
        except Exception as e:
            JOBS[server_id] = {"state": "failed", "error": str(e), "at": time.time()}
    threading.Thread(target=work, daemon=True, name="ark-separate").start()
    return dict(plan, state="copying")
