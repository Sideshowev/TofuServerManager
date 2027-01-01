"""Bring back one ARK player or one tribe from a backup, without rolling back the whole world.

ARK keeps each survivor's level, engrams and stats in ``<id>.arkprofile`` and each tribe in
``<tribe id>.arktribe``, next to the map's save. When one player loses their character (a
bug, a wrong wipe, a mod gone wrong) the old answer was to restore the whole map, which takes
everyone else back in time too. This restores just that one file.

* ``in_backup()`` lists the player and tribe files a backup holds, with a name where Tofu
  knows one: from the player list ARK gave while that player was online (the id ARK shows
  there is the file's name), or read from the file itself.
* ``restore()`` writes that one file back. The map must be stopped, because ARK writes these
  files again when it saves. The file it replaces goes into a small safety backup first
  ("pre_restore_..."), so a wrong pick can be undone.
"""

from __future__ import annotations

import json
import os
import re
import time
import zipfile
from pathlib import Path
from typing import Dict, List, Optional

KINDS = {".arkprofile": "player", ".arktribe": "tribe"}
MAX_IDS = 5000
_SAVED_AT = 0.0
_NAME_PROPS = {"player": (b"PlayerCharacterName", b"PlayerName"), "tribe": (b"TribeName",)}


def _ids_path(mgr) -> Path:
    return Path(mgr.config_path).parent / "runtime" / "ark_player_ids.json"


def known_names(mgr) -> Dict[str, dict]:
    try:
        data = json.loads(_ids_path(mgr).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def remember(mgr, statuses: List[dict], now: Optional[float] = None) -> int:
    """Keep the ARK id -> name pairs from the player lists (the Watchdog calls this every minute).
    Returns how many were new or renamed."""
    now = time.time() if now is None else now
    seen = {}
    for st in statuses or []:
        for p in st.get("players") or []:
            if isinstance(p, dict) and p.get("id") and p.get("name"):
                pid = re.sub(r"[^0-9A-Za-z]", "", str(p["id"]))[:64].lower()
                if pid:
                    seen[pid] = str(p["name"])[:60]
    if not seen:
        return 0
    data = known_names(mgr)
    changed = 0
    for pid, name in seen.items():
        old = data.get(pid) or {}
        if old.get("name") != name:
            changed += 1
        data[pid] = {"name": name, "seen": now}
    if len(data) > MAX_IDS:
        data = dict(sorted(data.items(), key=lambda kv: -(kv[1].get("seen") or 0))[:MAX_IDS])
    global _SAVED_AT
    if changed or now - _SAVED_AT > 3600:          # "seen" times kept fresh, at most once an hour
        _SAVED_AT = now
        try:
            from core import safe_write
            p = _ids_path(mgr)
            p.parent.mkdir(parents=True, exist_ok=True)
            safe_write.write_text(str(p), json.dumps(data))
        except Exception:
            pass
    return changed


def _name_in(data: bytes, kind: str) -> Optional[str]:
    """The player's or tribe's name written in the file, when it can be found. ARK stores it as a
    text property; the bytes after the property's name hold its length and then the text."""
    for prop in _NAME_PROPS.get(kind, ()):
        at = data.find(prop + b"\x00")
        while at >= 0:
            tail = data[at + len(prop) + 1: at + len(prop) + 160]
            t = tail.find(b"StrProperty\x00")
            if t >= 0:
                tail = tail[t + 12:]
                for off in range(0, min(40, len(tail) - 4)):
                    n = int.from_bytes(tail[off:off + 4], "little", signed=True)
                    if 2 <= n <= 64:
                        raw = tail[off + 4: off + 4 + n]
                        if len(raw) == n and raw.endswith(b"\x00"):
                            txt = raw[:-1]
                            try:
                                s = txt.decode("utf-8")
                            except UnicodeDecodeError:
                                continue
                            if s.isprintable() and s.strip():
                                return s.strip()[:60]
                    elif -64 <= n <= -2:
                        raw = tail[off + 4: off + 4 + (-n) * 2]
                        if len(raw) == -n * 2 and raw.endswith(b"\x00\x00"):
                            try:
                                s = raw[:-2].decode("utf-16-le")
                            except UnicodeDecodeError:
                                continue
                            if s.isprintable() and s.strip():
                                return s.strip()[:60]
            at = data.find(prop + b"\x00", at + 1)
    return None


def _entries(mgr, srv: dict, zp: Path):
    from core import restore_plan
    with zipfile.ZipFile(zp, "r") as z:
        external = mgr._restore_external(zp, z, srv, None)
        ents = restore_plan.entries(z, srv.get("directory") or "", external, mgr._backup_source_prefixes(srv))
        out = []
        for name, clean, target in ents:
            ext = os.path.splitext(clean)[1].lower()
            if ext in KINDS:
                out.append((name, clean, target, KINDS[ext], z.getinfo(name)))
        return out


def _backup(mgr, sid: str, path: str) -> Path:
    """The backup file, checked to be one of this server's."""
    wanted = os.path.realpath(path or "")
    known = {os.path.realpath(b["path"]) for b in mgr.list_server_backups(sid, include_mirror=True)}
    if wanted not in known:
        raise ValueError("That backup doesn't belong to this server.")
    return Path(wanted)


def in_backup(mgr, server_id: str, backup_path: str) -> dict:
    """{"players": [...], "tribes": [...]} - each {"file", "id", "name", "bytes", "when", "now"}:
    now is whether the map has this file today (False: the player or tribe is gone)."""
    from core.ark_cluster import is_ark
    srv = mgr.get_server(server_id)
    if not srv or not is_ark(srv):
        raise ValueError("This is for ARK servers.")
    zp = _backup(mgr, server_id, backup_path)
    names = known_names(mgr)
    out = {"players": [], "tribes": []}
    with zipfile.ZipFile(zp, "r") as z:
        for name, clean, target, kind, info in _entries(mgr, srv, zp):
            fid = os.path.splitext(os.path.basename(clean))[0]
            label = (names.get(fid.lower()) or {}).get("name")
            if not label and info.file_size <= 8 * 1024 ** 2:
                try:
                    label = _name_in(z.read(name), kind)
                except Exception:
                    label = None
            row = {"file": clean, "id": fid, "name": label or "", "bytes": info.file_size,
                   "when": "%04d-%02d-%02d %02d:%02d" % info.date_time[:5], "now": os.path.isfile(target)}
            out["players" if kind == "player" else "tribes"].append(row)
    for k in out:
        out[k].sort(key=lambda r: ((r["name"] or "~").lower(), r["id"]))
    return out


def restore(mgr, server_id: str, backup_path: str, file: str, user: str = "system") -> dict:
    """Put one .arkprofile or .arktribe back from the backup."""
    from core.ark_cluster import is_ark
    from core import safe_write
    srv = mgr.get_server(server_id)
    if not srv or not is_ark(srv):
        raise ValueError("This is for ARK servers.")
    if mgr.is_running(server_id):
        raise RuntimeError("Stop %s first - ARK writes player and tribe files again when it saves, so a file "
                           "put back while it runs would be overwritten." % (srv.get("name") or "the map"))
    zp = _backup(mgr, server_id, backup_path)
    hit = next((e for e in _entries(mgr, srv, zp) if e[1] == file), None)
    if hit is None:
        raise ValueError("That file isn't in this backup.")
    name, clean, target, kind, _info = hit
    with zipfile.ZipFile(zp, "r") as z:
        data = z.read(name)
    safety = None
    if os.path.isfile(target):
        folder = Path(mgr.config_path).parent / "backups" / server_id
        folder.mkdir(parents=True, exist_ok=True)
        safety = folder / ("pre_restore_one_%s_%s.zip" % (time.strftime("%Y%m%d_%H%M%S"),
                                                       re.sub(r"[^\w.-]", "_", os.path.basename(target))))
        with zipfile.ZipFile(safety, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(target, arcname=clean)
    os.makedirs(os.path.dirname(target), exist_ok=True)
    safe_write.write_bytes(target, data)
    fid = os.path.splitext(os.path.basename(clean))[0]
    label = (known_names(mgr).get(fid.lower()) or {}).get("name") or _name_in(data, kind) or fid
    mgr._audit("ark_restore_%s" % kind, server_id, user=user, file=clean, backup=zp.name)
    note = "Put %s %s back from %s." % ("player" if kind == "player" else "tribe", label, zp.name)
    if safety:
        note += " The file it replaced is kept in %s." % safety.name
    if kind == "player":
        note += (" Their level, engrams and stats come back when they join. Their body and what it carried "
                 "are part of the world save, so those stay as they are now.")
    return {"note": note, "target": target, "safety": str(safety) if safety else None}

