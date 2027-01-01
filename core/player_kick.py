"""Kick or ban a player who is online right now, straight from the player list.

Most games kick by name through their console (the "Kick a player" quick command).
ARK and Palworld kick and ban by the player's ID, which Tofu now keeps from the game's
own player list (ListPlayers / ShowPlayers), so nobody has to look an ID up.

Bans go through core/player_access.py, so they show in the Banned list and its history.
"""

from __future__ import annotations

import re
from typing import Optional

# games that kick and ban by ID over RCON: (kick, ban) - {id} is filled in
BY_ID = {
    "2430930": ("KickPlayer {id}", None),       # ARK: Survival Ascended (ban through player_access: BanPlayer)
    "376030": ("KickPlayer {id}", None),        # ARK: Survival Evolved
    "2394010": ("KickPlayer {id}", "BanPlayer {id}"),   # Palworld
}
# a kick reason is only passed on where the game shows it to the kicked player
REASON = {"minecraft": "kick {player} {text}", "vintage-story": "/kick {player} {text}"}


class KickError(Exception):
    pass


def _key(srv: dict) -> str:
    from core import quick_commands
    from core.hytale import is_hytale
    if (srv.get("type") or "").lower() == "vintage-story":
        return "vintage-story"
    if is_hytale(srv):
        return "hytale"
    if not srv.get("appId") and quick_commands._is_mc(srv):
        return "minecraft"
    a = str(srv.get("appId") or "") or ("2430930" if srv.get("clusterId") else "")
    return quick_commands.ALIASES.get(a, a)


def _quick(srv: dict) -> dict:
    from core import quick_commands
    try:
        return {c["label"]: c["command"] for c in quick_commands.for_server(srv)}
    except Exception:
        return {}


def options(mgr, srv: dict) -> dict:
    """What the player list can offer for this server: {"kick": bool, "ban": bool, "by": "name" | "id"}."""
    k = _key(srv)
    if k in BY_ID:
        return {"kick": True, "ban": True, "by": "id"}
    q = _quick(srv)
    from core import player_access
    try:
        a = player_access.adapter_for(mgr, srv)
    except Exception:
        a = None
    ban = bool(a and "ban" in a.lists and getattr(a, "id_kind", "name") == "name")
    return {"kick": "Kick a player" in q, "ban": ban, "by": "name"}


def _clean(text: str, limit: int) -> str:
    return re.sub(r"[\x00-\x1f\"]", " ", str(text or "")).strip()[:limit]


def _who(srv: dict, by: str, name: str, pid: str) -> str:
    if by == "id":
        pid = str(pid or "").strip()
        if not re.fullmatch(r"[0-9a-fA-F]{32}|\d{17}", pid):
            raise KickError("Tofu doesn't have this player's ID yet - wait for the player list to refresh, "
                            "or use the Banned list with their ID.")
        return pid
    name = _clean(name, 64)
    if not name:
        raise KickError("Pick a player first.")
    return name


def kick(mgr, sid: str, name: str = "", pid: str = "", reason: str = "", by: str = "system") -> dict:
    srv = mgr.get_server(sid)
    if not srv:
        raise KickError("Server not found")
    if not mgr.is_running(sid):
        raise KickError("The server isn't running.")
    opts = options(mgr, srv)
    if not opts["kick"]:
        raise KickError("Tofu doesn't know how to kick players in this game yet.")
    who = _who(srv, opts["by"], name, pid)
    k = _key(srv)
    reason = _clean(reason, 120)
    if k in BY_ID:
        cmd = BY_ID[k][0].replace("{id}", who)
    elif reason and k in REASON:
        cmd = REASON[k].replace("{player}", who).replace("{text}", reason)
    else:
        from core import quick_commands
        cmd = quick_commands.fill(_quick(srv)["Kick a player"], player=who, text=reason)
    try:
        res = mgr.send_console_command(sid, cmd, user=by)
    except RuntimeError as e:
        raise KickError(str(e))
    if isinstance(res, dict) and res.get("success") is False:
        raise KickError(res.get("error") or "The server didn't take the command.")
    if res is False:
        raise KickError("The server didn't take the command (is RCON or the console set up?).")
    shown = _clean(name, 64) or who
    try:
        mgr._audit("player_kick", sid, user=by, who=shown, reason=reason)
    except Exception:
        pass
    return {"text": "%s was kicked from %s" % (shown, srv.get("name") or sid)}


def ban(mgr, sid: str, name: str = "", pid: str = "", reason: str = "", by: str = "system") -> dict:
    """Ban an online player (kicks them too where the game's ban doesn't)."""
    from core import player_access
    srv = mgr.get_server(sid)
    if not srv:
        raise KickError("Server not found")
    opts = options(mgr, srv)
    if not opts["ban"]:
        raise KickError("Tofu can't ban players in this game yet.")
    who = _who(srv, opts["by"], name, pid)
    try:
        res = player_access.change(mgr, sid, "ban", "add", who, _clean(reason, 200), by=by)
    except player_access.AccessError as e:
        raise KickError(str(e))
    if name and opts["by"] == "id":
        res["text"] = res.get("text", "").replace(who, "%s (%s)" % (_clean(name, 64), who[:8] + "…"), 1)
    return res


def safe_options(mgr, sid: str) -> Optional[dict]:
    srv = mgr.get_server(sid)
    return options(mgr, srv) if srv else None
