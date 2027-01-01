"""Saving game files that Windows makes awkward to save.

Two things often stop a save on Windows:

- The owner marked the file read-only. ARK owners do this to GameUserSettings.ini so
  the game can't wipe their settings, and Windows then refuses to replace the file.
  Tofu saves through it (the owner asked for the change) and marks the new file
  read-only again, so the protection stays.
- Something holds the file for a moment: antivirus scanning it, the game reading it,
  cloud sync. That passes within a second or two, so Tofu tries again before giving up.

If the file stays busy, the error says so in plain words and the half-made copy is
cleaned up.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
import time

WAITS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.0)       # about 2.5 s in all
_WRITE_BITS = stat.S_IWRITE | stat.S_IWGRP | stat.S_IWOTH


class FileBusy(PermissionError):
    """The file couldn't be saved because another program kept it."""

    def __init__(self, path: str, cause: BaseException = None):
        self.path = path
        self.cause = cause
        super().__init__(13, self.message(path), path)

    @staticmethod
    def message(path: str) -> str:
        return ("Couldn't save %s: another program is holding the file (the game itself, an "
                "editor, cloud sync or antivirus). Stop the server or close that program, then "
                "try again." % os.path.basename(path))

    def __str__(self):
        return self.message(self.path)


def is_read_only(path: str) -> bool:
    try:
        return not (os.stat(path).st_mode & stat.S_IWRITE)
    except OSError:
        return False


def _set_writable(path: str, writable: bool) -> None:
    try:
        mode = os.stat(path).st_mode
        os.chmod(path, (mode | stat.S_IWRITE) if writable else (mode & ~_WRITE_BITS))
    except OSError:
        pass


def patient(path: str, action):
    """Run action(), trying again for about 2.5 seconds while another program (or
    another save) holds the file for a moment."""
    last = None
    for wait in (0,) + tuple(WAITS):
        if wait:
            time.sleep(wait)
        try:
            return action()
        except FileNotFoundError:
            raise
        except OSError as e:
            if isinstance(e, PermissionError) or getattr(e, "winerror", None) in (5, 32, 33):
                last = e
                continue
            raise
    raise FileBusy(path, last)


def read_json(path: str, kind=dict):
    """The dict (or the list, with kind=list) in a JSON file Tofu is about to change: an empty one when there
    is no file or it is damaged. Waits while another program holds the file, then raises OSError: taken for
    empty, the next save would wipe the rest."""
    def read():
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    try:
        data = patient(path, read)
    except (FileNotFoundError, ValueError):
        return kind()
    return data if isinstance(data, kind) else kind()


def backup(path: str, bak: str = None) -> str:
    """Copy path to path.bak (or bak). The copy is left writable, so the next backup can
    replace it even when the original is read-only."""
    bak = bak or path + ".bak"
    if is_read_only(bak):
        _set_writable(bak, True)
    patient(path, lambda: shutil.copy2(path, bak))
    if is_read_only(bak):
        _set_writable(bak, True)
    return bak


def replace(tmp: str, path: str) -> None:
    """os.replace(tmp, path), but through a read-only flag and a brief hold by another
    program. A file that was read-only is read-only again afterwards."""
    was_ro = os.path.isfile(path) and is_read_only(path)
    last = None
    for wait in (0,) + tuple(WAITS):
        if wait:
            time.sleep(wait)
        try:
            if os.path.isfile(path) and is_read_only(path):
                _set_writable(path, True)
            os.replace(tmp, path)
            if was_ro:
                _set_writable(path, False)
            return
        except PermissionError as e:
            last = e
        except OSError as e:                     # Windows: sharing violation comes as winerror 32
            if getattr(e, "winerror", None) not in (5, 32, 33):
                _cleanup(tmp, path, was_ro)
                raise
            last = e
    _cleanup(tmp, path, was_ro)
    raise FileBusy(path, last)


def _cleanup(tmp: str, path: str, was_ro: bool) -> None:
    try:
        if os.path.exists(tmp):
            os.unlink(tmp)
    except OSError:
        pass
    if was_ro and os.path.isfile(path):
        _set_writable(path, False)


def write_bytes(path: str, data: bytes) -> None:
    """Write a whole file so a crash or a busy file never leaves it half-written."""
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    replace(tmp, path)


def write_stream(path: str, src) -> None:
    """Copy an open file (like a member of a backup zip) to ``path`` the same careful way:
    through a read-only flag (kept afterwards) and a brief hold by another program, and
    never leaving a half-written file behind."""
    folder = os.path.dirname(path) or "."
    os.makedirs(folder, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="." + os.path.basename(path) + ".", suffix=".tmp", dir=folder)
    os.close(fd)
    try:
        with open(tmp, "wb") as f:
            shutil.copyfileobj(src, f, 1024 * 1024)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    replace(tmp, path)


def remove(path: str) -> None:
    """os.remove, also for a file the owner marked read-only."""
    try:
        os.remove(path)
    except PermissionError:
        if not is_read_only(path):
            raise
        _set_writable(path, True)
        os.remove(path)


def write_text(path: str, text: str, encoding: str = "utf-8", newline: str = None) -> None:
    if newline:
        text = text.replace("\r\n", "\n").replace("\n", newline)
    write_bytes(path, text.encode(encoding))
