"""Helpers for restoring a world backup so the world ends up exactly as it was.

A restore used to copy the backup's files over the current ones. Files the game made
after the backup (new map regions, a second save, a player who joined later) stayed,
so the restored world was a mix of old and new - which some games load as a broken
world. A restore now also removes those newer world files, but only files that the
safety backup made just before ("pre_restore_...") holds, so nothing is lost for good.

Only "world folders" inside the server's own folder are tidied: the game's save
folders (the plugin's or the server's savePaths) and folders with save-like names
(Saves, World, Saved ...). Config files elsewhere in the install are only ever
overwritten, never removed, and so is everything outside the server's folder (a
Windows user folder may hold other servers' worlds too).
"""

import json
import lzma
import re
import os
import zipfile
import zlib
from pathlib import PurePosixPath
from typing import Dict, Iterable, List, Optional, Set, Tuple

from core import safe_write

MANIFESTS = ("tofusm_backup.json", "baobun_backup.json")


def norm(p: str) -> str:
    return os.path.normcase(os.path.abspath(p))


# Exceptions that indicate a zip file is damaged (raised by testzip on corrupted data).
DAMAGED = (zlib.error, lzma.LZMAError, EOFError, NotImplementedError, RuntimeError)


def check_zip(path) -> None:
    """Raise a plain error when the backup file is damaged (before anything is changed)."""
    try:
        with zipfile.ZipFile(path, "r") as z:
            bad = z.testzip()
    except (zipfile.BadZipFile, OSError, EOFError, ValueError) + DAMAGED as e:
        raise RuntimeError("This backup file is damaged or isn't a backup (%s), so Tofu didn't restore it. "
                           "Nothing was changed. Pick another backup." % str(e)[:200])
    if bad:
        raise RuntimeError("This backup file is damaged (%s can't be read back), so Tofu didn't restore it. "
                           "Nothing was changed. Pick another backup." % bad)


def external_of(z: zipfile.ZipFile) -> Dict[str, str]:
    names = set(z.namelist())
    for m in MANIFESTS:
        if m in names:
            try:
                return dict(json.loads(z.read(m)).get("external", {}) or {})
            except Exception:
                return {}
    return {}


def _clean(name: str) -> Optional[str]:
    name = (name or "").replace("\\", "/")         # zips made with Windows' own tools use backslashes
    if not name or name.endswith("/") or name in MANIFESTS:
        return None
    p = PurePosixPath(name)
    if p.is_absolute() or ".." in p.parts or any(":" in part for part in p.parts):
        return None          # never write outside the server's folders (C:..., ../..., /...)
    return "/".join(part for part in p.parts if part not in ("", "."))


def _inside(path: str, base: str) -> bool:
    try:
        return os.path.commonpath([norm(path), norm(base)]) == norm(base)
    except ValueError:
        return False


def _base_and_rel(name: str, directory: str, external: Dict[str, str]):
    n = _clean(name)
    if not n:
        return None, None
    if n.startswith("_external/"):
        parts = n.split("/", 2)
        if len(parts) < 2:
            return None, None
        base = external.get(parts[0] + "/" + parts[1])
        if not base:
            return None, None
        return base, (parts[2] if len(parts) == 3 else "")
    return directory, n


def target_for(name: str, directory: str, external: Dict[str, str]) -> Optional[str]:
    """Where a zip entry goes, or None to skip it."""
    base, rel = _base_and_rel(name, directory, external)
    if base is None:
        return None
    target = os.path.normpath(os.path.join(base, rel)) if rel else os.path.normpath(base)
    return target if _inside(target, base) else None


def world_root(name: str, prefixes: Iterable[str]) -> Optional[str]:
    """The world folder an entry belongs to (as an entry-name prefix), or None for files
    outside any world folder (config files), which are never removed."""
    n = _clean(name)
    if not n:
        return None
    for p in sorted((p.strip("/") for p in prefixes if p and p.strip("/") not in ("", ".")),
                    key=len, reverse=True):
        if n == p or n.startswith(p + "/"):
            return p
    segs = n.split("/")
    if segs[0] == "_external":
        return "/".join(segs[:2])
    from server_manager import BACKUP_SAVE_DIRS
    for i, s in enumerate(segs[:-1]):
        if s.lower() in BACKUP_SAVE_DIRS:
            return "/".join(segs[:i + 1])
    return None


def _root_path(root: str, directory: str, external: Dict[str, str]) -> Optional[str]:
    if root.startswith("_external/"):
        base = external.get(root)
        return norm(base) if base else None
    return norm(os.path.join(directory, root))


def world_roots(names: Iterable[str], prefixes, directory: str = "", external=None) -> Set[str]:
    """The world folders (real paths) a backup covers."""
    out = set()
    for n in names:
        r = world_root(n, prefixes)
        if r:
            rp = _root_path(r, directory, external or {})
            if rp:
                out.add(rp)
    return out


def remove_newer(pre_zip: str, directory: str, covered: Set[str], written: Set[str], prefixes,
                 skip=None) -> int:
    """Remove world files that exist now (they're in the safety backup `pre_zip`) but
    weren't in the restored backup, inside the world folders that backup covers."""
    removed = 0
    try:
        z = zipfile.ZipFile(pre_zip, "r")
    except (zipfile.BadZipFile, OSError):
        return 0
    with z:
        external = external_of(z)
        for n in z.namelist():
            r = world_root(n, prefixes)
            if not r or r.startswith("_external/"):
                continue        # folders outside the server's own may be shared with other servers
            rp = _root_path(r, directory, external)
            if not rp or rp not in covered:
                continue
            target = target_for(n, directory, external)
            if not target or norm(target) in written or not os.path.isfile(target):
                continue
            if target.lower().endswith(NEVER_RESTORE):
                continue        # a restore never writes these back, so it must never remove them either
            if skip is not None and skip(n):
                continue        # another server's file (ARK: another map in the same install)
            try:
                safe_write.remove(target)
                removed += 1
            except OSError as e:
                print(f"[WARN] restore: could not remove newer file {target}: {e}")
    return removed


def _hand_made_root(cleaned: List[str], directory: str, prefixes, has_manifest: bool) -> Optional[str]:
    """A zip someone made by hand often wraps everything in one extra folder (zipping the
    server's folder instead of its contents). Return that folder as a prefix to drop, but
    only when what's inside it clearly matches this server's own layout."""
    if has_manifest or not cleaned or any("/" not in c for c in cleaned):
        return None
    tops = {c.split("/", 1)[0] for c in cleaned}
    if len(tops) != 1:
        return None
    top = tops.pop()
    own = {str(p).replace("\\", "/").strip("/").split("/", 1)[0].lower() for p in (prefixes or ()) if p}
    if top.lower() in own or (directory and os.path.exists(os.path.join(directory, top))):
        return None                       # the server really has a folder by that name
    inner = {c.split("/", 2)[1].lower() for c in cleaned}
    try:
        have = {x.lower() for x in os.listdir(directory)} if directory else set()
    except OSError:
        have = set()
    return top + "/" if inner & (have | own) else None


# Programs and scripts: Tofu's backups never hold them, and a restore never writes one
# (a zip someone else put in the backup folder could otherwise plant a program the server
# or Windows runs later).
NEVER_RESTORE = (".exe", ".dll", ".bat", ".cmd", ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf",
                 ".com", ".scr", ".msi", ".lnk", ".pif", ".hta", ".cpl", ".so", ".dylib", ".sys")


def entries(z: zipfile.ZipFile, directory: str, external: Dict[str, str],
            prefixes=()) -> List[Tuple[str, str, str]]:
    """[(name in the zip, cleaned name, where it goes)] for every file a restore writes."""
    names = [n for n in z.namelist() if n and not n.replace("\\", "/").endswith("/")]
    has_manifest = any(n in MANIFESTS for n in names)
    cleaned = {n: _clean(n) for n in names}
    strip = _hand_made_root([c for c in cleaned.values() if c], directory, prefixes, has_manifest)
    out = []
    for n in names:
        c = cleaned[n]
        if not c or c.lower().endswith(NEVER_RESTORE):
            continue
        if strip and c.startswith(strip):
            c = c[len(strip):]
        t = target_for(c, directory, external)
        if t is not None:
            out.append((n, c, t))
    return out


def ark_other_maps(mgr, srv: dict):
    """For an ARK map that shares its install with other maps: a test that says whether a file in a
    backup belongs to one of the other maps (its save folder or map name is in the path, and this
    map's isn't). None when nothing is shared. Restoring one map then leaves the others' saves alone."""
    try:
        from core.ark_cluster import is_ark, _norm
    except Exception:
        return None
    if not is_ark(srv):
        return None
    d = _norm(srv.get("directory") or "")
    others = [s for s in mgr.load_servers() if s.get("id") != srv.get("id") and is_ark(s)
              and _norm(s.get("directory") or "") == d]
    if not others:
        return None

    def marks(s):
        args = s.get("launchArgs") or ""
        out = set()
        m = re.search(r"(?i)-AltSaveDirectoryName=(\"[^\"]*\"|\S+)", args)
        if m:
            out.add(m.group(1).strip('"').lower())
        first = args.strip().split(" ", 1)[0].split("?", 1)[0].strip('"')
        if first:
            out.add(first.lower())
        return out
    mine = marks(srv)
    theirs = set().union(*(marks(s) for s in others)) - mine
    if not theirs:
        return None

    def other(name: str) -> bool:
        parts = {p.lower() for p in name.replace("\\", "/").split("/") if p}
        parts |= {os.path.splitext(p)[0] for p in list(parts)}
        return bool(parts & theirs) and not (parts & mine)
    return other
