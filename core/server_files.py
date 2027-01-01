"""Browse and change one server's files from the web panel.

Everything stays inside that server's own folder:
  * names with "..", drive letters, ":" streams, reserved Windows names or
    control characters are refused;
  * links and junctions that point outside the folder are refused;
  * other servers' folders and Tofu's own data folder are off limits, even
    when they sit inside this server's folder;
  * programs and scripts (.exe, .bat, .ps1 ...) can never be written, uploaded,
    unzipped or renamed into place. Mod and plugin code (.jar, .dll, .cs ...)
    only when the game PC's owner allows it in Tofu (setting
    ``web_files_allow_code``) - a web admin can't turn that on.

Deleted and overwritten files go to a ``.tofu-trash`` folder on the same drive
(instant, and restorable for a week). Edited text files also keep their last
ten versions under Tofu's runtime folder.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import uuid
import zipfile
from pathlib import Path
from core import safe_write

TRASH = ".tofu-trash"
UPLOAD_PREFIX = ".tofu-upload-"
MAX_EDIT = 2 * 1024 * 1024          # text editor limit
MAX_UPLOAD = 1024 * 1024 * 1024     # 1 GB per upload
MAX_LIST = 3000
MAX_ZIP_DOWNLOAD = 4 * 1024 ** 3    # folder downloads (uncompressed)
MAX_UNZIP = 20 * 1024 ** 3
MAX_UNZIP_FILES = 100000
TRASH_DAYS = 7
HISTORY_KEEP = 10

PROGRAMS = {
    ".exe", ".bat", ".cmd", ".com", ".ps1", ".psm1", ".psd1", ".ps1xml", ".vbs", ".vbe", ".js", ".jse",
    ".wsf", ".wsh", ".msi", ".msp", ".mst", ".scr", ".pif", ".lnk", ".url", ".reg", ".hta", ".cpl", ".msc",
    ".sys", ".drv", ".ocx", ".sh", ".appx", ".msix", ".appinstaller", ".application", ".gadget", ".inf",
    ".scf", ".jnlp", ".settingcontent-ms",
}
CODE = {".dll", ".jar", ".so", ".dylib", ".class", ".cs", ".lua", ".py", ".pyc", ".luac"}
_RESERVED = {"con", "prn", "aux", "nul", "conin$", "conout$"} | {"com%d" % i for i in range(1, 10)} \
    | {"lpt%d" % i for i in range(1, 10)}
_BAD_CHARS = set('<>"|?*:')
TEXT_HINT = {".ini", ".cfg", ".conf", ".config", ".json", ".jsonc", ".yml", ".yaml", ".toml", ".txt",
             ".properties", ".xml", ".log", ".md", ".csv", ".lua", ".cs", ".py", ".sql", ".env", ".lst", ".list",
             ".vdf", ".acf", ".html", ".css", ".kv", ".nut", ".tsv", ".ts", ".sii", ".cfgx"}


class FileError(Exception):
    def __init__(self, message: str, code: str = "bad_path"):
        super().__init__(message)
        self.code = code


# --------------------------------------------------------------------------- #
# paths
# --------------------------------------------------------------------------- #
def _real(p) -> str:
    return os.path.normcase(os.path.realpath(str(p)))


def _inside(child: str, parent: str) -> bool:
    child, parent = os.path.normcase(child), os.path.normcase(parent)
    if child == parent:
        return True
    return child.startswith(parent.rstrip("\\/") + os.sep)


def check_name(name: str) -> str:
    """One path part as typed by a user. Returns it or raises FileError."""
    name = str(name or "")
    if not name or name in (".", ".."):
        raise FileError("That name isn't allowed.")
    if len(name) > 200:
        raise FileError("That name is too long.")
    if any(ord(c) < 32 for c in name) or _BAD_CHARS & set(name) or "/" in name or "\\" in name:
        raise FileError('Names can\'t contain / \\ : * ? " < > |.')
    if name != name.rstrip(". "):
        raise FileError("Names can't end with a dot or a space.")
    if name.split(".")[0].lower() in _RESERVED:
        raise FileError("Windows reserves that name.")
    return name


def split(rel) -> list:
    rel = str(rel or "").replace("\\", "/")
    if len(rel) > 1000:
        raise FileError("That path is too long.")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    for p in parts:
        check_name(p)
        if p.lower() == TRASH:
            raise FileError("Use Restore to get things back from the trash.")
    return parts


def join(parts) -> str:
    return "/".join(parts)


def root_of(mgr, sid: str) -> str:
    srv = mgr.get_server(sid)
    if not srv:
        raise FileError("Server not found.", "not_found")
    d = str(srv.get("directory") or "")
    if not d or not os.path.isdir(d):
        raise FileError("This server's folder doesn't exist yet.", "not_found")
    root = _real(d)
    if len(Path(root).parts) <= 1:
        raise FileError("This server's folder is a whole drive, so the file browser is off for it.", "not_allowed")
    return root


def _blocked_dirs(mgr, sid: str, root: str) -> list:
    """Other servers' folders and Tofu's data folder that sit inside this one."""
    out = []
    try:
        others = mgr._other_server_dirs(sid)
    except Exception:
        others = [str(mgr.config_path.parent)]
    for o in others:
        try:
            ro = _real(o)
        except Exception:
            continue
        if ro != root and _inside(ro, root):
            out.append(ro)
    return out


class Box:
    """One server's folder, with every path checked."""

    def __init__(self, mgr, sid: str):
        self.mgr, self.sid = mgr, sid
        self.root = root_of(mgr, sid)
        self.blocked = _blocked_dirs(mgr, sid, self.root)

    def allowed(self, real: str) -> bool:
        if not _inside(real, self.root):
            return False
        return not any(_inside(real, b) for b in self.blocked)

    def path(self, rel, must_exist: bool = True) -> str:
        parts = split(rel)
        full = os.path.join(self.root, *parts) if parts else self.root
        real = _real(full)
        if not self.allowed(real):
            raise FileError("That's outside this server's folder.", "not_allowed")
        if must_exist and not os.path.lexists(full):
            raise FileError("That file or folder doesn't exist any more.", "not_found")
        return full

    def rel(self, full: str) -> str:
        r = os.path.relpath(full, self.root)
        return "" if r == "." else r.replace("\\", "/")

    @property
    def trash(self) -> str:
        return os.path.join(self.root, TRASH)


def allow_code(mgr) -> bool:
    try:
        return mgr.get_setting("web_files_allow_code", False) is True
    except Exception:
        return False


def check_writable_name(mgr, name: str) -> None:
    ext = os.path.splitext(name)[1].lower()
    low = name.lower()
    if ext in PROGRAMS or any(low.endswith(x) for x in PROGRAMS):
        raise FileError("Programs and scripts (%s) can't be added or changed from the web panel." % ext,
                        "not_allowed")
    if ext in CODE and not allow_code(mgr):
        raise FileError("Mod and plugin code (%s) can only be added here if the game PC's owner turns on "
                        "\"Let web admins add mod and plugin files\" in Tofu's Web Panel settings." % ext,
                        "not_allowed")


def _running(mgr, sid) -> bool:
    try:
        return bool(mgr.is_running(sid))
    except Exception:
        return False


# --------------------------------------------------------------------------- #
# reading
# --------------------------------------------------------------------------- #
def list_dir(mgr, sid: str, rel: str = "") -> dict:
    box = Box(mgr, sid)
    full = box.path(rel)
    if not os.path.isdir(full):
        raise FileError("That's a file, not a folder.")
    entries, truncated = [], False
    code_ok = allow_code(mgr)
    try:
        it = sorted(os.scandir(full), key=lambda e: e.name.lower())
    except OSError as e:
        raise FileError("Couldn't open that folder: %s" % e.strerror, "io")
    for e in it:
        if e.name.lower() == TRASH or e.name.startswith(UPLOAD_PREFIX):
            continue
        if len(entries) >= MAX_LIST:
            truncated = True
            break
        try:
            real = _real(e.path)
            inside = box.allowed(real)
            is_dir = e.is_dir()
            st = e.stat() if inside else None
        except OSError:
            continue
        ext = os.path.splitext(e.name)[1].lower()
        entries.append({
            "name": e.name, "dir": is_dir,
            "size": (st.st_size if st and not is_dir else None),
            "modified": (int(st.st_mtime) if st else None),
            "locked": not inside,
            "program": (not is_dir) and ext in PROGRAMS,
            "code": (not is_dir) and ext in CODE,
            "editable": inside and not is_dir and ext not in PROGRAMS and (ext not in CODE or code_ok)
                        and (st.st_size if st else 0) <= MAX_EDIT,
        })
    entries.sort(key=lambda x: (not x["dir"], x["name"].lower()))
    parts = split(rel)
    try:
        in_trash = len(_trash_index(box))
    except FileError:          # only a number beside the button: the folder still opens
        in_trash = 0
    return {"path": join(parts), "parts": parts, "entries": entries, "truncated": truncated,
            "running": _running(mgr, sid), "allow_code": code_ok,
            "trash": in_trash, "max_upload": MAX_UPLOAD}


def _decode(raw: bytes):
    if raw.startswith(b"\xef\xbb\xbf"):
        return raw[3:].decode("utf-8"), "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16"), "utf-16"
    if b"\x00" in raw[:8192]:
        # UTF-16 without a BOM (some Unreal .ini files) or a binary file
        if len(raw) % 2 == 0 and raw[1:200:2].count(0) > 50 and raw[0:200:2].count(0) < 5:
            try:
                return raw.decode("utf-16-le"), "utf-16-le"
            except UnicodeDecodeError:
                pass
        raise FileError("That looks like a binary file, so it can only be downloaded.", "binary")
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace"), "cp1252"


def read_text(mgr, sid: str, rel: str) -> dict:
    box = Box(mgr, sid)
    full = box.path(rel)
    if os.path.isdir(full):
        raise FileError("That's a folder.")
    size = os.path.getsize(full)
    if size > MAX_EDIT:
        raise FileError("That file is too big to edit here (over 2 MB). Download it instead.", "too_big")
    with open(full, "rb") as f:
        raw = f.read()
    text, enc = _decode(raw)
    name = os.path.basename(full)
    ro = None
    try:
        check_writable_name(mgr, name)
    except FileError as e:
        ro = str(e)
    return {"path": box.rel(full), "name": name, "text": text.replace("\r\n", "\n"), "encoding": enc,
            "crlf": "\r\n" in text, "size": size, "version": str(os.stat(full).st_mtime_ns),
            "read_only": ro, "running": _running(mgr, sid)}


# --------------------------------------------------------------------------- #
# history and trash
# --------------------------------------------------------------------------- #
def _history_dir(mgr, sid: str, rel: str) -> Path:
    safe = rel.replace("/", "__")[:180]
    return Path(mgr.config_path.parent) / "runtime" / "file_history" / sid / safe


def _keep_history(mgr, sid: str, rel: str, full: str) -> None:
    try:
        d = _history_dir(mgr, sid, rel)
        d.mkdir(parents=True, exist_ok=True)
        shutil.copy2(full, d / ("%s-%03d-%s" % (time.strftime("%Y%m%d-%H%M%S"), int(time.time() * 1000) % 1000,
                                                uuid.uuid4().hex[:4])))
        old = sorted(d.iterdir())
        for p in old[:-HISTORY_KEEP]:
            p.unlink()
    except OSError:
        pass


def history(mgr, sid: str, rel: str) -> dict:
    box = Box(mgr, sid)
    full = box.path(rel, must_exist=False)
    r = box.rel(full)
    d = _history_dir(mgr, sid, r)
    out = []
    if d.is_dir():
        for p in sorted(d.iterdir(), reverse=True):
            st = p.stat()
            out.append({"id": p.name, "size": st.st_size, "saved": int(st.st_mtime)})
    return {"path": r, "versions": out}


def restore_version(mgr, sid: str, rel: str, version_id: str, user: str = "api") -> dict:
    box = Box(mgr, sid)
    full = box.path(rel, must_exist=False)
    r = box.rel(full)
    check_name(version_id)
    src = _history_dir(mgr, sid, r) / version_id
    if not src.is_file():
        raise FileError("That saved version is gone.", "not_found")
    check_writable_name(mgr, os.path.basename(full))
    if os.path.exists(full):
        _keep_history(mgr, sid, r, full)
    shutil.copyfile(src, full)
    _audit(mgr, "file_restore_version", sid, user, path=r)
    return {"restored": r}


def _trash_index(box: Box) -> list:
    p = os.path.join(box.trash, "index.json")
    try:
        return safe_write.read_json(p, list)
    except OSError:
        raise FileError("The trash list is in use by another program. Try again in a moment.", "io") from None


def _trash_turn(box: Box):
    """One change to the trash at a time: two deletes at once must both stay in its list. The lock file is
    kept with Tofu's own files, not in the server's folder; servers that share a folder share it."""
    from core import file_lock
    d = Path(box.mgr.config_path.parent) / "runtime"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    where = hashlib.sha1(os.path.normcase(_real(box.root)).encode("utf-8", "replace")).hexdigest()[:16]
    return file_lock.held(d / ("trash_" + where))


def _save_trash_index(box: Box, items: list) -> None:
    os.makedirs(box.trash, exist_ok=True)
    from core import safe_write
    safe_write.write_text(os.path.join(box.trash, "index.json"), json.dumps(items, indent=1))


def _prune_trash(box: Box, items: list) -> list:
    cutoff = time.time() - TRASH_DAYS * 86400
    keep = []
    for it in items:
        held = os.path.join(box.trash, it.get("id", "?"))
        if it.get("when", 0) < cutoff or not os.path.lexists(held):
            if os.path.isdir(held) and not os.path.islink(held):
                shutil.rmtree(held, ignore_errors=True)
            elif os.path.lexists(held):
                try:
                    os.remove(held)
                except OSError:
                    keep.append(it)
                    continue
            continue
        keep.append(it)
    return keep


def _to_trash(box: Box, full: str, user: str) -> dict:
    os.makedirs(box.trash, exist_ok=True)
    tid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    is_dir = os.path.isdir(full) and not os.path.islink(full)
    size = None if is_dir else os.path.getsize(full)
    with _trash_turn(box):
        # first: a file is only moved when its list can be read
        items = _prune_trash(box, _trash_index(box))
        try:
            os.replace(full, os.path.join(box.trash, tid))
        except OSError as e:
            raise FileError("Couldn't move it to the trash (is the server using it?): %s" % (e.strerror or e), "io")
        item = {"id": tid, "path": box.rel(full), "dir": is_dir, "size": size, "when": int(time.time()), "by": user}
        items.append(item)
        try:
            _save_trash_index(box, items)
        except OSError as e:
            os.replace(os.path.join(box.trash, tid), full)
            raise FileError("Couldn't note it in the trash list, so it was left where it is: %s"
                            % (e.strerror or e), "io")
    return item


def trash_list(mgr, sid: str) -> dict:
    box = Box(mgr, sid)
    items = _prune_trash(box, _trash_index(box))
    return {"items": sorted(items, key=lambda i: -i.get("when", 0)), "days": TRASH_DAYS}


def trash_restore(mgr, sid: str, item_id: str, user: str = "api") -> dict:
    box = Box(mgr, sid)
    items = _trash_index(box)
    it = next((i for i in items if i.get("id") == item_id), None)
    held = os.path.join(box.trash, str(item_id))
    if not it or not os.path.lexists(held):
        raise FileError("That item isn't in the trash any more.", "not_found")
    dest = box.path(it["path"], must_exist=False)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if os.path.lexists(dest):
        stem, ext = os.path.splitext(dest)
        n = 1
        while os.path.lexists("%s (restored %d)%s" % (stem, n, ext)):
            n += 1
        dest = "%s (restored %d)%s" % (stem, n, ext)
    with _trash_turn(box):
        left = [i for i in _trash_index(box) if i.get("id") != item_id]
        os.replace(held, dest)
        _save_trash_index(box, left)
    _audit(mgr, "file_restore", sid, user, path=box.rel(dest))
    return {"restored": box.rel(dest)}


# --------------------------------------------------------------------------- #
# changing
# --------------------------------------------------------------------------- #
def _audit(mgr, action, sid, user, **details):
    try:
        mgr._audit(action, sid, user=user, **details)
    except Exception:
        pass


def _check_typo(name: str, old: str, new: str) -> None:
    """Refuse a JSON, YAML, XML or TOML file that was fine before this edit and doesn't parse any more.
    A file that never parsed (some games have their own odd format) is saved without a question."""
    kinds = {".json": "json", ".yaml": "yaml", ".yml": "yaml", ".xml": "xmlprop", ".toml": "toml"}
    fmt = kinds.get(os.path.splitext(name)[1].lower())
    if fmt is None or not old.strip():
        return
    from core.config_forms import _check_syntax
    try:
        _check_syntax(fmt, old)
    except Exception:
        return
    try:
        _check_syntax(fmt, new)
    except Exception as e:
        mark = getattr(e, "problem_mark", None)
        if mark is not None:
            why = "%s, line %d" % (getattr(e, "problem", "") or "typo", mark.line + 1)
        else:
            why = str(e)[:160]
        label = "XML" if fmt == "xmlprop" else fmt.upper()
        raise FileError("This doesn't look like valid %s (%s). Save anyway?" % (label, why), "typo") from None


def write_text(mgr, sid: str, rel: str, text: str, version=None, create: bool = False, user: str = "api",
               force: bool = False) -> dict:
    box = Box(mgr, sid)
    full = box.path(rel, must_exist=not create)
    name = os.path.basename(full)
    check_writable_name(mgr, name)
    text = str(text if text is not None else "")
    exists = os.path.exists(full)
    if create and exists:
        raise FileError("A file called %s is already there." % name, "exists")
    if exists and os.path.isdir(full):
        raise FileError("That's a folder.")
    enc, crlf = "utf-8", os.name == "nt"
    if exists:
        if version is not None and str(os.stat(full).st_mtime_ns) != str(version):
            raise FileError("This file changed since you opened it (the game may have rewritten it). "
                            "Reopen it to see the new version, then make your change again.", "changed")
        with open(full, "rb") as f:
            raw = f.read()
        try:
            old_text, enc = _decode(raw)
            crlf = "\r\n" in old_text
        except FileError:
            raise FileError("That's a binary file, so it can't be edited as text.", "binary")
        if not force:
            _check_typo(name, old_text, text)
    data = text.replace("\r\n", "\n")
    if crlf:
        data = data.replace("\n", "\r\n")
    raw_new = data.encode(enc, errors="strict") if enc != "cp1252" else data.encode("cp1252", errors="replace")
    if len(raw_new) > MAX_EDIT:
        raise FileError("That's over 2 MB, which is more than the editor saves.", "too_big")
    r = box.rel(full)
    if exists:
        _keep_history(mgr, sid, r, full)
    tmp = full + ".tofu-tmp"
    with open(tmp, "wb") as f:
        f.write(raw_new)
    safe_write.replace(tmp, full)
    _audit(mgr, "file_edit" if exists else "file_create", sid, user, path=r)
    return {"saved": r, "version": str(os.stat(full).st_mtime_ns), "running": _running(mgr, sid)}


def make_folder(mgr, sid: str, rel_dir: str, name: str, user: str = "api") -> dict:
    box = Box(mgr, sid)
    parent = box.path(rel_dir)
    check_name(name)
    if name.lower() == TRASH:
        raise FileError("That name is used by Tofu.")
    full = box.path(join(split(rel_dir) + [name]), must_exist=False)
    if os.path.lexists(full):
        raise FileError("Something called %s is already there." % name, "exists")
    os.mkdir(full)
    _audit(mgr, "file_mkdir", sid, user, path=box.rel(full))
    return {"created": box.rel(full)}


def rename(mgr, sid: str, rel: str, new_name: str, user: str = "api") -> dict:
    box = Box(mgr, sid)
    parts = split(rel)
    if not parts:
        raise FileError("The server's own folder can't be renamed here.")
    full = box.path(rel)
    check_name(new_name)
    if new_name.lower() == TRASH or new_name.startswith(UPLOAD_PREFIX):
        raise FileError("That name is used by Tofu.")
    if not os.path.isdir(full):
        check_writable_name(mgr, new_name)
    dest = box.path(join(parts[:-1] + [new_name]), must_exist=False)
    if os.path.lexists(dest) and os.path.normcase(dest) != os.path.normcase(full):
        raise FileError("Something called %s is already there." % new_name, "exists")
    os.replace(full, dest)
    _audit(mgr, "file_rename", sid, user, path=box.rel(full), to=box.rel(dest))
    return {"renamed": box.rel(dest)}


def move(mgr, sid: str, rels: list, dest_dir: str, user: str = "api") -> dict:
    box = Box(mgr, sid)
    dest = box.path(dest_dir)
    if not os.path.isdir(dest):
        raise FileError("Pick a folder to move into.")
    moved = []
    for rel in rels or []:
        parts = split(rel)
        if not parts:
            raise FileError("The server's own folder can't be moved.")
        full = box.path(rel)
        if os.path.isdir(full) and _inside(_real(dest), _real(full)):
            raise FileError("A folder can't be moved into itself.")
        if not os.path.isdir(full):
            check_writable_name(mgr, parts[-1])
        target = os.path.join(dest, parts[-1])
        if os.path.lexists(target):
            raise FileError("%s is already in that folder." % parts[-1], "exists")
        os.replace(full, target)
        moved.append(box.rel(target))
    _audit(mgr, "file_move", sid, user, count=len(moved), to=box.rel(dest))
    return {"moved": moved}


def delete(mgr, sid: str, rels: list, user: str = "api") -> dict:
    box = Box(mgr, sid)
    done = []
    for rel in rels or []:
        if not split(rel):
            raise FileError("The server's own folder can't be deleted here.")
        full = box.path(rel)
        done.append(_to_trash(box, full, user)["path"])
    _audit(mgr, "file_delete", sid, user, count=len(done), first=(done[0] if done else ""))
    return {"deleted": done, "days": TRASH_DAYS}


# --------------------------------------------------------------------------- #
# upload / download / unzip
# --------------------------------------------------------------------------- #
def upload_target(mgr, sid: str, rel_dir: str, name: str, overwrite: bool = False):
    """Check an upload before reading its body. Returns (box, final path)."""
    box = Box(mgr, sid)
    folder = box.path(rel_dir)
    if not os.path.isdir(folder):
        raise FileError("Pick a folder to upload into.")
    check_name(name)
    if name.lower() == TRASH or name.startswith(UPLOAD_PREFIX):
        raise FileError("That name is used by Tofu.")
    check_writable_name(mgr, name)
    dest = box.path(join(split(rel_dir) + [name]), must_exist=False)
    if os.path.isdir(dest):
        raise FileError("There's a folder called %s there already." % name, "exists")
    if os.path.lexists(dest) and not overwrite:
        raise FileError("%s is already there." % name, "exists")
    return box, dest


def save_upload(mgr, sid: str, rel_dir: str, name: str, stream, length: int, overwrite: bool = False,
                user: str = "api") -> dict:
    """Copy ``length`` bytes from ``stream`` into the folder. The old file, if
    replaced, goes to the trash."""
    if length < 0 or length > MAX_UPLOAD:
        raise FileError("Uploads can be up to 1 GB each.", "too_big")
    box, dest = upload_target(mgr, sid, rel_dir, name, overwrite)
    tmp = os.path.join(os.path.dirname(dest), UPLOAD_PREFIX + uuid.uuid4().hex[:8])
    left = length
    try:
        with open(tmp, "wb") as f:
            while left > 0:
                chunk = stream.read(min(1 << 20, left))
                if not chunk:
                    raise FileError("The upload stopped part way. Try again.", "io")
                f.write(chunk)
                left -= len(chunk)
        replaced = None
        if os.path.lexists(dest):
            replaced = _to_trash(box, dest, user)["id"]
        safe_write.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass
    r = box.rel(dest)
    _audit(mgr, "file_upload", sid, user, path=r, size=length)
    return {"uploaded": r, "size": length, "replaced": bool(replaced)}


def download_source(mgr, sid: str, rel: str):
    """(full path, is_folder, download name). Folders are zipped by zip_folder."""
    box = Box(mgr, sid)
    full = box.path(rel)
    name = os.path.basename(full) or "server"
    return box, full, os.path.isdir(full), name


def zip_folder(box: Box, folder: str, out_path: str) -> int:
    total, count = 0, 0
    with zipfile.ZipFile(out_path, "w", zipfile.ZIP_DEFLATED, allowZip64=True, strict_timestamps=False) as z:
        for dirpath, dirnames, filenames in os.walk(folder):
            dirnames[:] = [d for d in dirnames if d.lower() != TRASH
                           and box.allowed(_real(os.path.join(dirpath, d)))]
            for fn in filenames:
                p = os.path.join(dirpath, fn)
                if fn.startswith(UPLOAD_PREFIX) or not box.allowed(_real(p)):
                    continue
                try:
                    total += os.path.getsize(p)
                except OSError:
                    continue
                if total > MAX_ZIP_DOWNLOAD:
                    raise FileError("That folder is over 4 GB. Make a backup instead and download that.", "too_big")
                count += 1
                try:
                    z.write(p, os.path.relpath(p, folder))
                except OSError:
                    pass   # file in use by the game; skip it
    return count


def unzip(mgr, sid: str, rel: str, overwrite: bool = False, user: str = "api") -> dict:
    """Unpack a .zip into the folder it sits in. Programs, links and anything
    that would land outside the server's folder are skipped and listed."""
    box = Box(mgr, sid)
    full = box.path(rel)
    if not zipfile.is_zipfile(full):
        raise FileError("That isn't a .zip file.")
    folder = os.path.dirname(full)
    skipped, writes = [], []
    with zipfile.ZipFile(full) as z:
        infos = z.infolist()
        if len(infos) > MAX_UNZIP_FILES:
            raise FileError("That zip has too many files.", "too_big")
        if sum(i.file_size for i in infos) > MAX_UNZIP:
            raise FileError("That zip unpacks to over 20 GB.", "too_big")
        for info in infos:
            name = info.filename.replace("\\", "/")
            if name.endswith("/"):
                continue
            try:
                parts = split(name)
                if not parts or name.startswith("/") or (len(name) > 1 and name[1] == ":"):
                    raise FileError("absolute")
                check_writable_name(mgr, parts[-1])
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise FileError("link")
                dest = box.path(join(split(box.rel(folder)) + parts), must_exist=False)
            except FileError:
                skipped.append(name)
                continue
            if os.path.lexists(dest) and not overwrite:
                raise FileError("%s is already there. Tick \"Replace files\" to overwrite." % "/".join(parts),
                                "exists")
            writes.append((info, dest))
        for info, dest in writes:
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            if os.path.lexists(dest):
                _to_trash(box, dest, user)
            with z.open(info) as src, open(dest, "wb") as out:
                shutil.copyfileobj(src, out, 1 << 20)
    _audit(mgr, "file_unzip", sid, user, path=box.rel(full), count=len(writes))
    return {"unpacked": len(writes), "skipped": skipped[:50], "skipped_count": len(skipped)}
