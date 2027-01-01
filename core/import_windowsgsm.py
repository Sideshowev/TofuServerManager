"""Bring servers over from WindowsGSM with their settings.

WindowsGSM keeps each server in its own numbered folder: the game files in
``serverfiles`` and the settings in ``configs/WindowsGSM.cfg`` (lines like
``servername="My server"``). Pointing Tofu's "Find existing servers" at the
WindowsGSM folder now picks those up as servers *with* their settings instead of
bare folders:

* name, game port and query port, extra start parameters;
* CPU priority, auto restart on crash, start with Tofu, update before start /
  update by itself;
* the restart schedule (when on, its cron line, e.g. ``0 6 * * *``) becomes a
  Tofu restart schedule when it's a plain daily / weekly / every-N-hours one;
* a Source game's Steam server token (GSLT) is added to the start options.

What doesn't carry over is said in the import list (the map, max players, the CPU core
pinning, Discord webhooks - Tofu uses its own Discord bot), so nothing changes
silently. WindowsGSM's own files are only read, never changed.
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional

CFG = "WindowsGSM.cfg"
LINE = re.compile(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*"?(.*?)"?\s*$')
YES = {"1", "true", "yes", "on"}
PRIORITY = {"normal": "normal", "abovenormal": "above_normal", "high": "high", "realtime": "high",
            "belownormal": "below_normal", "low": "below_normal", "idle": "below_normal",
            # .NET ProcessPriorityClass numbers
            "32": "normal", "32768": "above_normal", "128": "high", "256": "high", "16384": "below_normal",
            "64": "below_normal"}
SOURCE_EXES = ("srcds.exe", "srcds_win64.exe")


def read_cfg(path: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as f:
            for raw in f:
                if raw.lstrip().startswith(("#", ";", "//")):
                    continue
                m = LINE.match(raw.rstrip("\r\n"))
                if m:
                    out[m.group(1).lower()] = m.group(2).strip()
    except OSError:
        pass
    return out


def cfg_path(d: str) -> Optional[str]:
    for p in (os.path.join(d, "configs", CFG), os.path.join(d, CFG)):
        if os.path.isfile(p):
            return p
    return None


def _num_list(field: str, lo: int, hi: int) -> Optional[List[int]]:
    out = set()
    for part in field.split(","):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part.strip())
        if not m:
            return None
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        if not (lo <= a <= hi and lo <= b <= hi and a <= b):
            return None
        out.update(range(a, b + 1))
    return sorted(out)


def cron_to_schedule(expr: str) -> Optional[dict]:
    """A Tofu restart schedule for a plain cron line, or None when it can't be
    said as daily times on some weekdays or "every N hours"."""
    parts = str(expr or "").split()
    if len(parts) != 5:
        return None
    minute, hour, dom, month, dow = parts
    if dom != "*" or month != "*":
        return None
    mins = _num_list(minute, 0, 59)
    if not mins or len(mins) != 1:
        return None
    m = re.fullmatch(r"\*/(\d+)", hour)
    if m:
        n = int(m.group(1))
        if not 1 <= n <= 24 or dow != "*":
            return None
        return {"enabled": True, "mode": "interval", "hours": n}
    hours = _num_list(hour, 0, 23)
    if not hours:
        return None
    days: List[int] = []
    if dow != "*":
        cron_days = _num_list(dow.replace("7", "0"), 0, 6)
        if cron_days is None:
            return None
        days = sorted({(d - 1) % 7 for d in cron_days})      # cron 0 = Sunday, Tofu 0 = Monday
    return {"enabled": True, "mode": "daily", "times": ["%02d:%02d" % (h, mins[0]) for h in hours], "days": days}


def _int(v) -> Optional[int]:
    try:
        n = int(str(v).strip())
        return n if n > 0 else None
    except (TypeError, ValueError):
        return None


def detect(d: str, presets, by_first, match_dir) -> Optional[dict]:
    """A server found in a WindowsGSM server folder, with its settings, or None."""
    path = cfg_path(d)
    if not path:
        return None
    cfg = read_cfg(path)
    if not cfg.get("servergame") and not cfg.get("servername"):
        return None
    files = os.path.join(d, "serverfiles")
    if not os.path.isdir(files):
        files = d
    try:
        entries = {n.lower(): n for n in os.listdir(files)}
    except OSError:
        entries = {}
    hit = match_dir(files, entries, presets, by_first)
    game = cfg.get("servergame") or "Unknown game"
    if not hit:
        return {"game": game, "directory": files, "from": "WindowsGSM", "name": cfg.get("servername") or "",
                "not_recognized": True,
                "notes": ["Tofu doesn't know this game yet - add it with Add Server > Custom / Other."]}
    item = dict(hit)
    item["from"] = "WindowsGSM"
    item["name"] = cfg.get("servername") or ""
    settings: dict = {}
    notes: List[str] = []
    for key, field in (("serverport", "port"), ("serverqueryport", "queryPort")):
        n = _int(cfg.get(key))
        if n and n <= 65535:
            settings[field] = n
    players = _int(cfg.get("servermaxplayer"))
    if players:
        item["max_players"] = players
        notes.append("Max players was %d in WindowsGSM: check it in the server's game settings." % players)
    args = " ".join((cfg.get("serverparam") or "").split())
    gslt = (cfg.get("servergslt") or "").strip()
    if gslt:
        if os.path.basename(item.get("executable") or "").lower() in SOURCE_EXES:
            if "sv_setsteamaccount" not in args.lower():
                args = (args + " +sv_setsteamaccount " + gslt).strip()
        else:
            notes.append("Its Steam server token (GSLT) wasn't copied - add it to the start options if the game needs one.")
    if args:
        settings["launchArgs"] = args
    pr = re.sub(r"[\s_]", "", (cfg.get("cpupriority") or "")).lower()
    if pr:
        if pr in PRIORITY:
            settings["priority"] = PRIORITY[pr]
        else:
            notes.append("CPU priority \"%s\" wasn't copied." % cfg.get("cpupriority"))
    for key, field, flip in (("autorestart", "autoRestart", False), ("autostart", "manualStart", True),
                             ("updateonstart", "updateBeforeStart", False), ("autoupdate", "autoUpdateWhenEmpty", False)):
        if key in cfg:
            on = cfg[key].strip().lower() in YES
            settings[field] = (not on) if flip else on
    if cfg.get("servermap"):
        notes.append("Map \"%s\": check it in the server's game settings (WindowsGSM added it by itself)."
                     % cfg["servermap"])
    aff = (cfg.get("cpuaffinity") or "").strip()
    if aff and set(aff) - {"1"}:
        notes.append("CPU core pinning wasn't copied - set it in Edit Server if you still want it.")
    if (cfg.get("discordwebhook") or "").strip():
        notes.append("Discord alerts come from Tofu's own Discord bot, not the WindowsGSM webhook.")
    item["settings"] = settings
    cron = (cfg.get("crontabformat") or "").strip()
    if cron and (cfg.get("restartcrontab") or "").strip().lower() in YES:
        sched = cron_to_schedule(cron)
        if sched:
            item["schedule"] = sched
        else:
            notes.append("Restart schedule \"%s\" couldn't be read - set it in Schedules." % cron)
    item["notes"] = notes
    return item
