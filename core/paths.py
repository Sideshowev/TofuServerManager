"""Central path resolution for Tofu (works from source and from the PyInstaller exe).

Everything that used to do ``Path(__file__).resolve().parents[1]`` should use
these helpers instead: inside a onefile exe ``__file__`` points into a temporary
extraction folder, so data files (servers.json, settings.json, ...) would be
looked up in the wrong place.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path


def base_dir() -> Path:
    """Folder that holds the user's data files (servers.json, settings.json, ...).

    Source: the project folder. Exe: the exe's folder, unless a ``data_dir.txt``
    next to the exe names another folder (relative paths are relative to the
    exe), so dist\\TofuSM.exe and start.bat can share one set of files. If the
    exe's folder can't be written to (e.g. Program Files), %LOCALAPPDATA%\\TofuSM.
    The TOFUSM_HOME environment variable overrides both.
    """
    env = os.environ.get("TOFUSM_HOME") or os.environ.get("BAOBUN_HOME")     # old name still read
    if env and Path(env).is_dir():
        return Path(env).resolve()
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        pointer = exe_dir / "data_dir.txt"
        if pointer.is_file():
            try:
                target = pointer.read_text(encoding="utf-8").strip().strip('"')
                if target:
                    cand = Path(target)
                    cand = (cand if cand.is_absolute() else exe_dir / cand).resolve()
                    if cand.is_dir():
                        return cand
            except OSError:
                pass
        if _writable(exe_dir):
            return exe_dir
        # e.g. installed under Program Files: keep the data in the user's own folder instead
        from core.rebrand import appdata_folder
        fallback = appdata_folder()          # moved over from %LOCALAPPDATA%\\BaoBun the first time
        try:
            fallback.mkdir(parents=True, exist_ok=True)
            return fallback
        except OSError:
            return exe_dir
    return Path(__file__).resolve().parents[1]


_WRITABLE: dict = {}


def _writable(folder: Path) -> bool:
    key = str(folder)
    if key not in _WRITABLE:
        _WRITABLE[key] = _try_write(folder)
    return _WRITABLE[key]


def _try_write(folder: Path) -> bool:
    try:
        fd, name = tempfile.mkstemp(prefix=".tofusm_write_test_", dir=str(folder))
        os.close(fd)
        os.remove(name)
        return True
    except OSError:
        return False


def bundle_dir() -> Path:
    """Folder that holds read-only bundled resources (assets, built-in plugins)."""
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", str(Path(sys.executable).resolve().parent)))
    return Path(__file__).resolve().parents[1]


def servers_path() -> Path:
    return base_dir() / "servers.json"


def db_path() -> Path:
    from core.rebrand import move_db
    return move_db(base_dir() / "settings")


def atomic_write_text(path, text: str, encoding: str = "utf-8") -> None:
    """Write a file so a crash mid-write can never leave it half-written."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding=encoding, newline="") as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        from core import safe_write
        safe_write.replace(tmp, str(path))      # waits out antivirus holding the file for a moment
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_json(path, data, keep_backup: bool = False) -> None:
    """Write JSON safely. keep_backup=True also refreshes "<name>.bak" with the same
    content, so there is always a last good copy to fall back on."""
    text = json.dumps(data, indent=2)
    atomic_write_text(path, text)
    if keep_backup:
        try:
            atomic_write_text(backup_path(path), text)
        except OSError:
            pass      # the real file is saved; a missing backup only matters later


def sqlite_read_only(path) -> str:
    """The address that makes SQLite open a database without changing it. Special characters in
    folder names (#, % and ?) are escaped: cut off at a #, SQLite made a new empty database
    instead. Network folders need two extra slashes, which Path.as_uri() leaves out."""
    # Do not use resolve(): it turns a mapped drive letter into a network path.
    from urllib.parse import quote
    p = os.path.abspath(str(path)).replace(os.sep, "/")
    return "file://" + ("" if p.startswith("/") else "/") + quote(p, safe="/:") + "?mode=ro"


def backup_path(path) -> Path:
    path = Path(path)
    return path.with_name(path.name + ".bak")


def set_aside(path) -> Path | None:
    """Keep a copy of a file Tofu couldn't read ("<name>.broken-<date>"), so saving
    over it never throws away what was in it. Returns the copy's path."""
    path = Path(path)
    if not path.exists():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = path.with_name("%s.broken-%s" % (path.name, stamp))
    n = 1
    while dest.exists():
        dest = path.with_name("%s.broken-%s-%d" % (path.name, stamp, n))
        n += 1
    shutil.copy2(str(path), str(dest))
    return dest


class FileUnreadable(OSError):
    """The file exists but couldn't be opened (locked, no permission). Nothing was
    changed; saving over it now would lose what's in it."""


def read_json_for_update(path, expect=dict, log=print):
    """Read a JSON settings file that is about to be changed and saved again.

    - missing file: an empty ``expect()``
    - can't be opened (locked by antivirus/backup software, no permission):
      raises FileUnreadable, so the caller doesn't save over it
    - damaged (not valid JSON, or the wrong shape): a copy is kept beside it
      (see set_aside), a plain warning is logged and an empty ``expect()`` is
      returned, so the save still works and nothing is silently lost
    """
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return expect()
    except OSError as e:
        raise FileUnreadable("Tofu couldn't open %s (%s). Nothing was changed - close any program "
                             "that has it open and try again." % (path.name, e.strerror or e)) from e
    try:
        data = json.loads(text) if text.strip() else expect()
    except ValueError:
        data = None
    if isinstance(data, expect):
        return data
    copy = None
    try:
        copy = set_aside(path)
    except OSError:
        pass
    kept = ("A copy was kept as %s. " % copy.name) if copy else ""
    good = _read_backup(path, expect)
    if good is not None:
        log("[WARN] %s was damaged and couldn't be read. %sTofu went back to the last good "
            "copy it saved (%s)." % (path.name, kept, backup_path(path).name))
        return good
    log("[WARN] %s was damaged and couldn't be read. %sTofu started a fresh one; settings saved "
        "before this may need setting again." % (path.name, kept))
    return expect()


def _read_backup(path, expect):
    try:
        data = json.loads(backup_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, expect) else None
