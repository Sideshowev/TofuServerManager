"""When a running server can actually be joined.

A game's program starts in a second, but loading the world can take minutes (ARK,
Conan, Rust...). Until then the apps say "Starting - loading the world" instead of
"Running", so nobody tries to join early, and Discord waits before saying it's up.

A run counts as ready once either:
  * the game answered a player query (RCON / Steam query / the game's own API), or
  * a "server is up" line appeared in Tofu's console capture of this run.

Games Tofu has never seen ready (no query, no known line) show "Starting" for the
first minute only, because Tofu can't tell. After 30 minutes it stops guessing; the
frozen-server check (core/hang_guard.py) takes over from there.
"""

from __future__ import annotations

import os
import re
import time
from typing import Optional

LIMIT = 30 * 60
UNKNOWN_WAIT = 60
_SCAN_BYTES = 256 * 1024

# Lines games print once players can join. Kept specific so a line about something
# else starting doesn't count.
READY_RX = re.compile(
    r"Done \(\d+[.,]\d+s\)!"                              # Minecraft Java
    r"|Game server connected"                              # Valheim
    r"|now advertising for join"                           # ARK
    r"|Dedicated Server now running"                       # Vintage Story
    r"|Server startup complete"                            # Rust
    r"|^\s*Server started\b"                               # Terraria
    r"|changing state from\(CreatingGame\) to\(InGame\)"   # Factorio
    r"|\bSERVER STARTED\b"                                 # Project Zomboid
    r"|Running Palworld dedicated server"                  # Palworld
    r"|'HostOnline' \(up\)"                                # Enshrouded
    r"|\bStartGame done\b|GameServer\.LogOn successful"      # 7 Days to Die (from its own log, core/game_log.py)
    r"|\bServer (?:is )?(?:now )?(?:ready|online)\b(?! *:)",
    re.MULTILINE)


# Games whose "up" line above Tofu can read from its first run (7 Days to Die from its own log). For
# these a long run that never got that far isn't taken as a good run, even before Tofu has seen
# one ready: a new 7 Days to Die server that loads its world for six minutes and closes would
# otherwise be restarted for ever.
EXPECTS_LINE = {"294420", "2430930", "896660", "258550", "380870", "2394010", "2278520", "minecraft",
                "7dtd", "ark", "valheim", "rust", "zomboid", "palworld", "enshrouded"}


def expects_ready(srv: dict) -> bool:
    try:
        from core.launch_catalog import game_of
        return game_of(srv or {}) in EXPECTS_LINE
    except Exception:
        return False


def is_ready(rec: dict, started: Optional[float]) -> bool:
    return bool(started) and float(rec.get("ready_at") or 0) >= float(started) - 1


def starting_for(rec: dict, started: Optional[float], now: Optional[float] = None) -> Optional[float]:
    """Seconds this run has been starting, or None when it counts as running."""
    if not started:
        return None
    now = time.time() if now is None else now
    up = now - float(started)
    if up < 0 or up > LIMIT or is_ready(rec, started):
        return None
    if not rec.get("ready_known") and up > UNKNOWN_WAIT:
        return None
    return up


_MARKERS = ("==== Tofu: starting", "==== BaoBun: starting")
_FIRST_LOOK = 32 * 1024 * 1024      # how far back the first look goes for this run's start line
_seen = {}                           # (server id, started_at) -> how far this run's console was read


def _console_since_start(path: str, key=None) -> str:
    """This run's console text not read yet. Each look only read the last 256 KB before, so a game
    that wrote more than that after its "up" line between two looks (7 Days to Die with big mods)
    was never marked up. Now each look carries on where the last one stopped."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            pos = _seen.get(key) if key is not None else None
            if pos is None or pos > size:
                # first look at this run: go back until its start line is found
                start, text = size, ""
                while start > 0 and size - start < _FIRST_LOOK:
                    start = max(0, start - _SCAN_BYTES)
                    f.seek(start)
                    text = f.read(size - start).decode("utf-8", "replace")
                    if any(m in text for m in _MARKERS):
                        break
            else:
                f.seek(max(0, pos - 4096))          # a line split across two looks is read whole
                text = f.read(size - max(0, pos - 4096)).decode("utf-8", "replace")
    except OSError:
        return ""
    if key is not None:
        if len(_seen) > 500:
            _seen.clear()
        _seen[key] = size
    i = max(text.rfind(m) for m in _MARKERS)
    return text[i:] if i >= 0 else text


def note(mgr, server_id: str, answered: bool, now: Optional[float] = None) -> bool:
    """Called with every player poll. Marks the run ready when the game answered or
    printed its "up" line. Returns True when this call marked it."""
    rec = mgr._read_registry(server_id)
    started = rec.get("started_at")
    if not started or is_ready(rec, started):
        return False
    now = time.time() if now is None else now
    how = "query" if answered else None
    if how is None:
        srv = mgr.get_server(server_id) or {}
        path = os.path.join(srv.get("directory") or "", "logs", "tofusm-%s.log" % server_id)
        if os.path.isfile(path) and os.path.getmtime(path) >= float(started) - 1 \
                and READY_RX.search(_console_since_start(path, (server_id, started))):
            how = "log"
    if how is None:
        return False
    mgr._write_registry(server_id, ready_at=now, ready_by=how, ready_known=True,
                        ready_after=round(now - float(started)))
    return True
