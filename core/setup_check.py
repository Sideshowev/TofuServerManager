"""Checks for a server right after it's added or edited, so problems show up then
- not hours later when someone tries to start it from Discord.

check(mgr, srv) -> list of {"level": "problem" | "warning", "title", "fix"} in plain
words. Nothing here changes any file; an empty list means it looks ready to start.
Problems are things that will stop it starting; warnings are things that will
bite later (a shared folder, a port clash, a folder that's far too big to scan).
"""

from __future__ import annotations

import os
from typing import List


def _item(level, title, fix):
    return {"level": level, "title": title, "fix": fix}


def _norm(path: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(path)).rstrip("\\/")
    except (TypeError, ValueError):
        return ""


def start_program(srv: dict) -> str:
    """Where Tofu will look for the server's start program (no searching, no saving)."""
    d = srv.get("directory") or ""
    exe = str(srv.get("executable") or "")
    if exe:
        return exe if os.path.isabs(exe) else os.path.join(d, exe)
    t = (srv.get("type") or "custom").lower()
    if t == "vintage-story":
        return os.path.join(d, "VintagestoryServer.exe")
    if t == "steamcmd":
        return os.path.join(d, "srcds.exe")
    return os.path.join(d, "server.exe")


def check(mgr, srv: dict, fresh: bool = False) -> List[dict]:
    """fresh=True: the server was just made from a game in the list and installs next,
    so an empty folder is expected - only folder sharing, ports and the like are checked."""
    items: List[dict] = []
    name = srv.get("name") or "This server"
    d = (srv.get("directory") or "").strip()
    installs_itself = bool(srv.get("appId")) or (srv.get("type") or "").lower() in ("vintage-story", "minecraft",
                                                                                    "hytale")

    if not d:
        items.append(_item("problem", "No game folder", "Pick the folder the game is installed in (or will "
                                                         "be installed in) in Edit Server."))
        return items

    try:
        from server_manager import broad_folder
        why = broad_folder(d)
    except Exception:
        why = None
    if why:
        items.append(_item("warning", "The game folder is %s" % why,
                           "Give the server a folder of its own (for example a new folder inside this "
                           "one). Backups and settings searches would otherwise go through everything in %s."
                           % why))

    if fresh:
        pass
    elif not os.path.isdir(d):
        share = d.startswith("\\\\") or d.startswith("//")
        if share:
            items.append(_item("warning", "The game folder is on another PC",
                               "%s can only start while that PC is on and the share is available." % name))
        elif installs_itself:
            items.append(_item("warning", "The game isn't installed yet",
                               "Run Install/Update for %s before starting it." % name))
        else:
            items.append(_item("problem", "The game folder doesn't exist",
                               "%s doesn't exist. Check the folder in Edit Server, or copy the game's "
                               "server files there." % d))
    else:
        exe = start_program(srv)
        if not os.path.isfile(exe):
            found = None
            try:
                from core.game_catalog import find_server_exe
                found = find_server_exe(d, os.path.basename(exe))
            except Exception:
                found = None
            if found and _norm(found) != _norm(exe):
                shown = os.path.relpath(found, d) if _norm(found).startswith(_norm(d)) else found
                items.append(_item("problem", "Start program not found where expected",
                                   "Tofu found %s instead. Pick it as the start program in Edit Server."
                                   % shown))
            elif installs_itself:
                items.append(_item("warning", "The game isn't installed yet",
                                   "Run Install/Update for %s before starting it." % name))
            else:
                items.append(_item("problem", "Start program not found",
                                   "%s isn't in the game folder. Pick the game's server program in Edit "
                                   "Server." % os.path.basename(exe)))

    # Something the game needs from its maker before it will start (a token or an account).
    try:
        from core import game_defaults
        from core.quick_settings import game_key
        need = game_defaults.FIRST_NEEDS.get(str(srv.get("appId") or game_key(srv) or "")) \
            if fresh or not os.path.isdir(d) \
            else game_defaults.start_blocker(srv)
    except Exception:
        need = ""
    if need:
        items.append(_item("warning", "Needs one more thing before it starts", need))

    # Two servers in one folder overwrite each other's worlds and settings.
    me = srv.get("id")
    here = _norm(d)
    try:
        others = [s for s in mgr.load_servers() if s.get("id") != me]
    except Exception:
        others = []
    for s in others:
        if here and _norm(s.get("directory") or "") == here:
            items.append(_item("problem", "Same folder as %s" % (s.get("name") or "another server"),
                               "Two servers in one folder overwrite each other's worlds and settings. "
                               "Give %s a folder of its own." % name))
            break

    try:
        from core import port_plan
        for pair in port_plan.clash_pairs(mgr):
            if me and me in pair["ids"]:
                other = [n for i, n in zip(pair["ids"], pair["names"]) if i != me]
                ports = ", ".join(str(p) for p in pair["ports"][:4])
                items.append(_item("warning", "Shares port%s %s with %s" % (
                    "s" if len(pair["ports"]) > 1 else "", ports, " and ".join(other) or "another server"),
                    "They can't run at the same time. Use Fix ports to give this server its own."))
    except Exception:
        pass
    return items
