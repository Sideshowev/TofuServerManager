"""Notes on backups: why each one was made, a short note from an admin, and
"keep this one" so the clean-up of old backups never deletes it.

The notes live next to the zips in ``backups/<server id>/tofusm_backups.json``
({zip name: {"reason", "note", "keep", "missing"}}), so nothing about a backup has to be
re-read from inside the zip just to list it. Other managers (AMP's sticky
backups, Pterodactyl's locked backups) have the same idea; here a kept backup
doesn't count towards "keep the newest N", so the clean-up never has to choose
between a kept world and the newest ones.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Dict, Optional

from core import file_lock, safe_write

FILE = "tofusm_backups.json"
NOTE_MAX = 120

REASONS = {
    "manual": "Made by hand",
    "scheduled": "Scheduled",
    "nightly": "Nightly",
    "before-update": "Before a game update",
    "before-mods": "Before a mod change",
    "pre_restore": "Saved before a restore",
}


def folder(mgr, server_id: str) -> Path:
    return mgr.config_path.parent / "backups" / server_id


def _turn(where: Path):
    """One change to the notes at a time. The lock file sits beside the folder, which holds only backups."""
    where = Path(where)
    return file_lock.held(where.parent / (where.name + ".notes"))


def _load(where: Path) -> Dict[str, dict]:
    """The notes, for a change or a clean-up. A file another program holds for a moment is read again; if it
    stays held this raises OSError: taken for empty, every "keep this one" would be gone."""
    path = Path(where) / FILE
    try:
        data = safe_write.patient(str(path), lambda: json.loads(path.read_text(encoding="utf-8")))
    except (FileNotFoundError, ValueError):
        return {}
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if isinstance(v, dict)}
    return {}


def read(where: Path) -> Dict[str, dict]:
    """The notes, to show them."""
    try:
        return _load(where)
    except OSError:
        return {}


def _write(where: Path, data: Dict[str, dict]) -> None:
    from core.paths import atomic_write_json
    where = Path(where)
    live = {p.name for p in where.glob("*.zip")}
    atomic_write_json(where / FILE, {k: v for k, v in data.items() if k in live and v})


def kept(where: Path) -> set:
    """Names marked "keep". Raises OSError when the notes can't be read, so nothing is cleaned up then."""
    return {k for k, v in _load(where).items() if v.get("keep")}


def record(where: Path, name: str, reason: str, whole: bool = True) -> None:
    """Called when a backup is made."""
    try:
        with _turn(where):
            data = _load(where)
            entry = data.setdefault(name, {})
            entry["reason"] = str(reason or "manual")[:40]
            if whole:
                entry.pop("missing", None)
            else:
                entry["missing"] = True
            _write(where, data)
    except OSError:
        pass


def last_whole(zips: Path, notes: Path) -> set:
    """The newest backup in zips that isn't missing anything, as a set of one name (empty when there is none).
    The clean-up never removes it: a run of backups without the world must not push out the last real one."""
    data = read(notes)
    now = time.time()
    candidates = []
    for p in Path(zips).glob("*.zip"):
        name = p.name
        if name.startswith("pre_restore_"):
            continue
        entry = data.get(name, {})
        if entry.get("missing"):
            continue
        try:
            mtime = p.stat().st_mtime
        except OSError:
            continue
        # one dated in the future (the PC clock was ahead) counts as older than all others
        candidates.append((mtime <= now + 300, mtime, name))
    return {max(candidates)[2]} if candidates else set()


def tidy(where: Path) -> None:
    """Drop notes of backups the clean-up removed."""
    try:
        with _turn(where):
            data = _load(where)
            if data:
                _write(where, data)
    except OSError:
        pass


def describe(entry: dict) -> str:
    text = REASONS.get(entry.get("reason") or "", "")
    if entry.get("missing"):
        return text + ", incomplete" if text else "Incomplete"
    return text


def _find(mgr, server_id: str, name: str) -> Path:
    """Only a backup on this PC (not a copy on the other PC) by its plain file name."""
    if not isinstance(name, str) or not name.endswith(".zip") or "/" in name or "\\" in name \
            or name.startswith(".") or len(name) > 200:
        raise ValueError("Pick a backup from the list.")
    p = folder(mgr, server_id) / name
    if not p.is_file():
        raise ValueError("That backup isn't on this PC any more. Refresh the list.")
    return p


def set_note(mgr, server_id: str, name: str, note: Optional[str] = None, keep: Optional[bool] = None,
             user: str = "system") -> dict:
    if not mgr.get_server(server_id):
        raise ValueError("Server not found")
    p = _find(mgr, server_id, name)
    with _turn(p.parent):
        data = _load(p.parent)
        entry = data.setdefault(name, {})
        if note is not None:
            note = " ".join(str(note).split())
            if len(note) > NOTE_MAX:
                raise ValueError("Keep the note to %d characters." % NOTE_MAX)
            if note:
                entry["note"] = note
            else:
                entry.pop("note", None)
        if keep is not None:
            if keep:
                entry["keep"] = True
            else:
                entry.pop("keep", None)
        _write(p.parent, data)
    mgr._audit("backup_note", server_id, user=user, backup=name,
               **({"keep": bool(keep)} if keep is not None else {}))
    return {"name": name, "note": entry.get("note", ""), "keep": bool(entry.get("keep"))}


def delete(mgr, server_id: str, name: str, user: str = "system") -> dict:
    if not mgr.get_server(server_id):
        raise ValueError("Server not found")
    p = _find(mgr, server_id, name)
    with _turn(p.parent):
        data = _load(p.parent)
        if (data.get(name) or {}).get("keep"):
            raise ValueError("This backup is marked to keep. Untick Keep first if you really want it gone.")
        size = p.stat().st_size
        os.unlink(p)
        data.pop(name, None)
        _write(p.parent, data)
    mgr._audit("backup_delete", server_id, user=user, backup=name)
    return {"deleted": name, "freed": size}
