"""Access keys: let a bot or a script use the web panel's API without a Discord sign-in.

A Discord bot that posts "server is up", a stream deck button that restarts the
server, an uptime checker on another PC - these can't click "Log in with
Discord". An admin makes an access key for them in the web panel (Server PC >
Access keys):

* a key can do what an **operator** can (status, start, stop, restart, console,
  players) - on every server, or only on the servers picked for it. It can never
  change settings, files, mods, backups or keys, even if it leaks;
* the key is shown once. Tofu keeps only a hash of it (``api_keys.json``), so a
  copy of Tofu's folder doesn't hand anyone a key;
* each key shows when and from where it was last used; deleting it stops it at once;
* the panel's own rules still apply: only this PC, Tailscale and (if allowed)
  the home network can reach it, and 10 wrong keys from one address in
  10 minutes lock that address out for a while.

Use it:  POST /api/action   Authorization: Bearer tofu_...
         {"action": "server.restart", "params": {"server_id": "..."}}
         GET  /api/status   Authorization: Bearer tofu_...
"""

from __future__ import annotations

import hashlib
import json
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

PREFIX = "tofu_"
MAX_KEYS = 25
MAX_NAME = 40
SEEN_EVERY = 60            # write "last used" at most once a minute per key
FAIL_LIMIT = 10
FAIL_WINDOW = 600
KEY_RX = re.compile(r"^tofu_([0-9a-f]{8})_([A-Za-z0-9_\-]{20,64})$")
# what a key may call: reading and running servers, never changing them
PATHS = ("/api/action", "/api/status", "/api/me", "/api/logs")

_lock = threading.Lock()
_fails: Dict[str, List[float]] = {}


def _path(mgr) -> Path:
    return Path(mgr.config_path).parent / "api_keys.json"


def _load(mgr) -> List[dict]:
    try:
        data = json.loads(_path(mgr).read_text(encoding="utf-8"))
        return [k for k in data.get("keys", []) if isinstance(k, dict) and k.get("id")]
    except Exception:
        return []


def _save(mgr, keys: List[dict]) -> None:
    from core.paths import atomic_write_json
    atomic_write_json(_path(mgr), {"keys": keys})


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


def _public(k: dict) -> dict:
    return {x: k.get(x) for x in ("id", "name", "servers", "created", "created_by", "last_used", "last_ip")}


def listing(mgr) -> List[dict]:
    with _lock:
        return [_public(k) for k in _load(mgr)]


def create(mgr, name: str, servers: Optional[List[str]] = None, by: str = "") -> Tuple[str, dict]:
    """Make a key. Returns (the key - shown once, its public entry).
    servers: ids it may use; None or empty = every server."""
    name = " ".join(str(name or "").split())[:MAX_NAME]
    if not name:
        raise ValueError("Give the key a name, e.g. \"Status bot\"")
    known = {s.get("id") for s in mgr.load_servers() if s.get("id")}
    picked = []
    for sid in servers or []:
        sid = str(sid)
        if sid.startswith("@") or sid not in known:
            raise ValueError("Unknown server: %s" % sid)
        if sid not in picked:
            picked.append(sid)
    with _lock:
        keys = _load(mgr)
        if len(keys) >= MAX_KEYS:
            raise ValueError("There are already %d keys - delete one you don't use first" % MAX_KEYS)
        if any(k.get("name", "").lower() == name.lower() for k in keys):
            raise ValueError("A key called \"%s\" already exists" % name)
        kid = secrets.token_hex(4)
        while any(k["id"] == kid for k in keys):
            kid = secrets.token_hex(4)
        secret = secrets.token_urlsafe(32)
        entry = {"id": kid, "name": name, "servers": picked, "hash": _hash(secret),
                 "created": time.time(), "created_by": by, "last_used": None, "last_ip": ""}
        keys.append(entry)
        _save(mgr, keys)
    return "%s%s_%s" % (PREFIX, kid, secret), _public(entry)


def delete(mgr, kid: str) -> Optional[str]:
    """Delete a key. Returns its name, or None when there was no such key."""
    with _lock:
        keys = _load(mgr)
        gone = next((k for k in keys if k["id"] == str(kid)), None)
        if not gone:
            return None
        _save(mgr, [k for k in keys if k is not gone])
        return gone.get("name")


def locked_out(ip: str, now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    with _lock:
        recent = [t for t in _fails.get(ip, []) if now - t < FAIL_WINDOW]
        _fails[ip] = recent
        return len(recent) >= FAIL_LIMIT


def _failed(ip: str, now: float) -> None:
    with _lock:
        _fails.setdefault(ip, []).append(now)
        if len(_fails) > 1000:          # don't grow forever
            for k in list(_fails)[:500]:
                _fails.pop(k, None)


def check(mgr, key: str, ip: str = "", now: Optional[float] = None) -> Optional[dict]:
    """The key's session for the web panel, or None. Counts wrong keys per address."""
    now = time.time() if now is None else now
    if locked_out(ip, now):
        return None
    m = KEY_RX.match(str(key or "").strip())
    entry = None
    if m:
        with _lock:
            keys = _load(mgr)
            k = next((x for x in keys if x["id"] == m.group(1)), None)
            if k and secrets.compare_digest(k.get("hash", ""), _hash(m.group(2))):
                entry = k
                if now - float(k.get("last_used") or 0) >= SEEN_EVERY or k.get("last_ip") != ip:
                    k["last_used"], k["last_ip"] = now, ip
                    try:
                        _save(mgr, keys)
                    except OSError:
                        pass
    if entry is None:
        _failed(ip, now)
        return None
    servers = [s for s in entry.get("servers") or []]
    sess = {"token": "", "csrf": "", "id": "key-" + entry["id"], "user_id": "key:" + entry["id"],
            "name": "key:" + entry["name"], "avatar": "", "note": "", "ip": ip, "key": entry["id"],
            "since": now, "seen": now, "expires": now + 60}
    if servers:
        sess["role"] = "member"
        sess["servers"] = {sid: "operator" for sid in servers}
    else:
        sess["role"] = "operator"
    return sess
