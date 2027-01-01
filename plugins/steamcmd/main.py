"""Generic SteamCMD game plugin (CS2, Rust, Valheim, Palworld, Enshrouded, ...).

Games differ a lot in how they shut down cleanly, so this plugin only knows a
few safe defaults by Steam App ID. Any server can override with the
"stopCommand" field (sent to the console) in servers.json / Edit Server.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any, Dict, List

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.plugin_bridge import ManagedServerPlugin  # noqa: E402

# App ID -> console command that saves and exits (sent to stdin).
# Unsupported commands are harmless: the server is force-stopped after the
# grace period. Add more here, or set "stopCommand" on a single server.
KNOWN_STOP_COMMANDS = {
    "740": ["quit"],       # CS:GO dedicated (srcds)
    "730": ["quit"],       # CS2
    "232250": ["quit"],    # TF2 (srcds)
    "222860": ["quit"],    # Left 4 Dead 2 (srcds)
    "258550": ["quit"],    # Rust
    "105600": ["exit"],    # Terraria: "exit" saves the world first ("exit-nosave" wouldn't)
    "343050": ["c_shutdown(true)"],   # Don't Starve Together: save, then shut down
}
# Server programs run without a Steam App ID (the game's own download) -> the key used above.
EXE_GAMES = {"terrariaserver.exe": "105600", "factorio.exe": "factorio"}
KNOWN_STOP_COMMANDS["factorio"] = ["/quit"]       # saves the map, then stops

# Source-engine servers (srcds) all take "quit" and "say", whatever the game.
SRCDS_EXES = ("srcds.exe", "srcds_win64.exe")

# App ID -> console command that saves the world without stopping (before a backup).
KNOWN_SAVE_COMMAND = {"105600": "save", "343050": "c_save()", "factorio": "/server-save"}

# App ID -> seconds a clean stop may take before Tofu force-stops it (big worlds save slowly).
KNOWN_STOP_TIMEOUT = {"380870": 120, "108600": 120,   # Project Zomboid
                      "294420": 120}                    # 7 Days to Die: big maps save slowly

# App ID -> save folders (relative to the install directory). Servers not listed
# fall back to Tofu's folder-name heuristics; set "savePaths" on a server to override.
KNOWN_SAVE_PATHS = {
    "2394010": ["Pal/Saved"],   # Palworld
    "2278520": ["savegame"],    # Enshrouded
    "258550": ["server"],       # Rust (server/<identity>)
}


# App ID -> console command template for an in-game message.
KNOWN_BROADCAST = {
    "740": "say {message}", "730": "say {message}", "232250": "say {message}",
    "222860": "say {message}", "258550": "say {message}",
    "105600": "say {message}", "343050": 'c_announce("{message}")',
}


def _exe(srv: Dict[str, Any]) -> str:
    try:
        from core.quick_settings import _exe_name
        return _exe_name(srv)
    except Exception:
        return str(srv.get("executable") or "").replace("\\", "/").rsplit("/", 1)[-1].lower()


def _key(srv: Dict[str, Any]) -> str:
    """Steam App ID, or for a game started from its own download, the key in EXE_GAMES."""
    return str(srv.get("appId") or "") or EXE_GAMES.get(_exe(srv), "")


def _is_srcds(srv: Dict[str, Any]) -> bool:
    exe = str(srv.get("executable") or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
    return exe in SRCDS_EXES


def _ports_from_args(args: str):
    """(game_port, query_port) found in a launch-argument string."""
    import re
    def find(*pats):
        for pat in pats:
            m = re.search(pat, args or "", re.IGNORECASE)
            if m:
                return int(m.group(1))
        return None
    query = find(r"-QueryPort[= ](\d+)", r"\+sv_queryport[= ](\d+)", r"\+server\.queryport[= ](\d+)",
                 r"[?&]QueryPort=(\d+)")
    game = find(r"-Port[= ](\d+)", r"\+port[= ](\d+)", r"\+server\.port[= ](\d+)",
                r"-port[= ](\d+)", r"[?&]Port=(\d+)")
    return game, query


def _rcon_profile(srv: Dict[str, Any]):
    try:
        from core import rcon_config
        return rcon_config.profile(srv)
    except Exception:
        return None


class SteamCmdPlugin(ManagedServerPlugin):

    def handles(self, srv: Dict[str, Any]) -> bool:
        return ((srv.get("type") or "").lower() == "steamcmd" or bool(srv.get("appId"))
                or (srv.get("type") or "").lower() not in ("minecraft", "vintage-story") and _exe(srv) in EXE_GAMES)

    def stop_commands(self, srv: Dict[str, Any]) -> List[str]:
        known = KNOWN_STOP_COMMANDS.get(_key(srv))
        if known:
            return list(known)
        prof = _rcon_profile(srv)   # e.g. Palworld: Save + DoExit over RCON
        if prof and prof.get("stop"):
            return list(prof["stop"])
        return ["quit"] if _is_srcds(srv) else []

    def pre_backup(self, srv: Dict[str, Any]) -> None:
        prof = _rcon_profile(srv)
        mgr = self.manager
        cmd = (prof or {}).get("save") or KNOWN_SAVE_COMMAND.get(_key(srv))
        if cmd and mgr and mgr.is_running(srv["id"]):
            try:
                if mgr.send_console_command(srv["id"], cmd).get("status") == "sent":
                    import time
                    time.sleep(5)
            except Exception:
                pass

    def stop_timeout(self, srv: Dict[str, Any]) -> int:
        return KNOWN_STOP_TIMEOUT.get(str(srv.get("appId") or ""), 60)

    def save_paths(self, srv: Dict[str, Any]) -> List[str]:
        out = list(KNOWN_SAVE_PATHS.get(str(srv.get("appId") or ""), []))
        try:        # worlds kept in the Windows user's folders (Valheim, Project Zomboid ...)
            from core import save_places
            out += save_places.paths(srv)
        except Exception as e:          # never silent: a backup without the world looks like a backup
            print("[WARN] couldn't find where %s keeps its world: %s" % (srv.get("name") or "a server", e))
        return out

    def log_candidates(self, srv: Dict[str, Any]) -> List[str]:
        d = srv.get("directory") or ""
        return [os.path.join(d, n) for n in ("server.log", "console-output.log", "output_log.txt")]

    def broadcast(self, srv: Dict[str, Any], message: str) -> bool:
        tmpl = KNOWN_BROADCAST.get(_key(srv))
        if not tmpl:
            prof = _rcon_profile(srv)
            tmpl = prof.get("broadcast") if prof else None
        if not tmpl and _is_srcds(srv):
            tmpl = "say {message}"
        mgr = self.manager
        if not tmpl or not mgr:
            return False
        text = " ".join(str(message).split())
        if '"{message}"' in tmpl:
            text = text.replace('"', "'")         # the message sits inside quotes in this command
        try:
            return mgr.send_console_command(srv["id"], tmpl.replace("{message}", text)).get("status") == "sent"
        except Exception:
            return False

    def query_players(self, srv: Dict[str, Any]):
        """Steam A2S query on the server's query port (tries the usual candidates)."""
        from core.a2s import query_info
        game, query = _ports_from_args(srv.get("launchArgs") or "")
        game = srv.get("port") or game
        try:
            # the game port as the game reads it (7 Days to Die's ServerPort in serverconfig.xml): the
            # port saved in Tofu can be blank or out of date when the owner changed the file
            from core import port_plan
            real = next((r.get("port") for r in port_plan.rows(self.manager, srv)
                         if r.get("role") == "game" and r.get("port")), None) if self.manager else None
            if real:
                game = int(real)
        except Exception:
            pass
        candidates = []
        own = [p for p in (srv.get("queryPort"), query) if p]
        others = self._ports_of_other_servers(srv)
        for p in own + [(game + 1) if game else None, game, 27015]:
            if not p or int(p) in candidates:
                continue
            if p not in own and int(p) in others:
                continue    # a guess that is another server's port would read that server's players
            candidates.append(int(p))
        known = (self._query_port_cache or {}).get(srv["id"])
        if known in candidates:
            candidates.remove(known)
            candidates.insert(0, known)
        # Most games answer on 127.0.0.1. Source engine servers only listen on this PC's
        # network address, so that is asked too - but only after an answer was found there
        # once, or for a Source server, so other games don't wait twice as long for nothing.
        from core.a2s import local_hosts
        hosts = local_hosts(srv.get("launchArgs") or "")
        if not hasattr(self, "_query_host_cache"):
            self._query_host_cache = {}
        host0 = self._query_host_cache.get(srv["id"])
        exe = str(srv.get("executable") or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
        if host0 in hosts:
            hosts = [host0]
        elif exe not in ("srcds.exe", "srcds_win64.exe", "hlds.exe"):
            hosts = hosts[:1] if hosts[0] != "127.0.0.1" else ["127.0.0.1"]
        for host in hosts:
            for port in candidates[:4]:
                info = query_info(host, port, timeout=1.0)
                if info:
                    self._query_port_cache[srv["id"]] = port
                    self._query_host_cache[srv["id"]] = host
                    names = None
                    if info["players"]:
                        from core.a2s import query_players as a2s_players
                        lst = a2s_players(host, port, timeout=1.0)
                        if lst is not None:
                            names = [{"name": p["name"], "seconds": p["seconds"]} for p in lst]
                    return {"count": info["players"], "max": info["max_players"], "names": names}
        return self._rcon_players(srv)

    def _ports_of_other_servers(self, srv: Dict[str, Any]) -> set:
        """Ports the other servers on this PC use (their game and query ports)."""
        out = set()
        try:
            servers = self.manager.load_servers() if self.manager else []
        except Exception:
            servers = []
        for o in servers:
            if not isinstance(o, dict) or o.get("id") == srv.get("id"):
                continue
            g, q = _ports_from_args(o.get("launchArgs") or "")
            g = o.get("port") or g
            for p in (o.get("queryPort"), q, g, (int(g) + 1) if g else None):
                try:
                    if p:
                        out.add(int(p))
                except (TypeError, ValueError):
                    pass
        return out

    def _rcon_players(self, srv: Dict[str, Any]):
        """No Steam query answer: ask over RCON (ListPlayers / ShowPlayers) if it's set up."""
        from core import rcon_config
        prof = rcon_config.profile(srv)
        if not prof or not prof.get("players") or not rcon_config.info(srv):
            return None
        try:
            rows = rcon_config.parse_player_rows(rcon_config.key_for(srv),
                                                 rcon_config.send(srv, prof["players"], timeout=5))
        except Exception:
            return None
        if rows is None:
            return None
        mx = srv.get("maxPlayers")
        if mx is None:
            from core.quick_settings import max_players
            mx = max_players(srv)
        return {"count": len(rows), "max": mx, "names": rows}

    _query_port_cache: Dict[str, int] = {}

    def player_join_patterns(self, srv: Dict[str, Any]) -> List[str]:
        return [r"player_connect", r"User .+ connected", r"Player .+ (joined|connected)"]
