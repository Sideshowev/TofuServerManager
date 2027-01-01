"""Per-server panel access: let a Discord person or role use only some servers.

The panel's own roles (core/web_auth.py) cover every server. This adds a narrower grant,
like the "sub-users" of other panels: on one server, a Discord user ID or role ID can
view it, start / stop / restart it and use its console - nothing else, and no other
server. People who only have such grants sign in as "member" and see just their servers.

Only operator-level access is offered on purpose: Tofu runs games straight on the PC (no
containers), so anyone who could edit a server's files or settings could run any program
on it. Those stay with the panel's admins.

Stored on each server in servers.json as  webAccess = {"operators": ["<discord id>", ...]}.
Servers on linked PCs are not covered (their access is kept on their own PC).
"""

from __future__ import annotations

import re
from typing import Dict, Iterable, List

# what a member may do on a server they were given (each also needs the level's role permissions)
SCOPED = {
    "server.get", "server.status", "server.players", "server.connect_info", "server.reach",
    "server.quick_commands", "server.check_update", "metrics.history", "metrics.series",
    "logs.sources", "logs.search", "logs.read", "logs.download", "mods.list",
    "schedules.get",
    "server.start", "server.stop", "server.restart", "console.send", "console.history", "server.broadcast",
    "players.kick",
}
# harmless reads that name no server, for members
MEMBER_GLOBAL = {"games.list", "app.version", "activity.list", "metrics.sparklines"}   # last two: filtered
LEVELS = ("operator",)
MAX_IDS = 50
_ID = re.compile(r"^\d{15,21}$")


def clean_ids(values) -> List[str]:
    """Discord IDs from a list or text ("123, 456" or one per line). Raises ValueError on anything else."""
    if isinstance(values, str):
        values = re.split(r"[\s,;]+", values)
    if not isinstance(values, (list, tuple)):
        raise ValueError("Give Discord IDs as a list")
    out: List[str] = []
    for v in values:
        v = str(v).strip().strip("<@&>!")
        if not v:
            continue
        if not _ID.match(v):
            raise ValueError("'%s' isn't a Discord ID. In Discord, turn on Developer Mode, then right-click a "
                             "person or role and choose Copy ID." % v[:40])
        if v not in out:
            out.append(v)
    if len(out) > MAX_IDS:
        raise ValueError("Up to %d people or roles per server" % MAX_IDS)
    return out


def read(srv: dict) -> Dict[str, List[str]]:
    acc = srv.get("webAccess") if isinstance(srv, dict) else None
    acc = acc if isinstance(acc, dict) else {}
    out = {}
    for lvl in LEVELS:
        try:
            out[lvl + "s"] = clean_ids(acc.get(lvl + "s") or [])
        except ValueError:
            out[lvl + "s"] = []
    return out


def grants(servers: Iterable[dict], user_id: str, role_ids: Iterable[str]) -> Dict[str, str]:
    """{server_id: level} for one person, from their Discord user ID and role IDs."""
    mine = {str(user_id)} | {str(r) for r in role_ids or []}
    out: Dict[str, str] = {}
    for srv in servers or []:
        sid = srv.get("id")
        if not sid or str(sid).startswith("@"):
            continue
        for lvl in LEVELS:
            if mine & set(read(srv)[lvl + "s"]):
                out[sid] = lvl
    return out


def save(mgr, server_id: str, operators, user: str = "system") -> dict:
    ids = clean_ids(operators)
    servers = mgr.load_servers()
    srv = next((s for s in servers if s.get("id") == server_id), None)
    if srv is None:
        raise ValueError("Server not found")
    if ids:
        srv["webAccess"] = {"operators": ids}
    else:
        srv.pop("webAccess", None)
    mgr.save_servers(servers)
    mgr._audit("web_access", server_id, user=user, operators=len(ids))
    note = ("%d Discord %s can now start, stop and use the console of %s in the web panel." %
            (len(ids), "ID" if len(ids) == 1 else "IDs", srv.get("name") or server_id)) if ids else \
        "Only the panel's admins and operators can use %s now." % (srv.get("name") or server_id)
    return {"operators": ids, "note": note}
