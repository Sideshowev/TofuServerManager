"""The console log a server writes into (logs/tofusm-<id>.log).

The game writes straight into this file, so its output keeps going even while Tofu
itself restarts. The file used to be trimmed only when the server started, so a chatty
modded server left up for weeks could grow it to many GB.

Tofu now opens it so that every write the game makes lands at the end of the file
(on Windows: a handle with append-only access that also lets other programs rename or
shorten the file). With that, Tofu can keep the newest part while the server runs:
it copies the log to .1 (older copies move to .2, .3) and empties the live file, and
the game simply carries on writing at the new end.
"""

from __future__ import annotations

import os
import shutil
import time
from typing import Tuple


def open_append_only(path: str) -> Tuple[object, bool]:
    """(binary file to hand to the game as its output, True if writes always go to the end)."""
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    if os.name == "nt":
        try:
            return _open_windows(path), True
        except Exception as e:                       # fall back to the old way
            print(f"[WARN] console log opened the plain way ({e})")
            return open(path, "ab", buffering=0), False
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    return os.fdopen(fd, "ab", buffering=0), True


def _open_windows(path: str):
    import ctypes
    import msvcrt
    from ctypes import wintypes
    FILE_APPEND_DATA, FILE_READ_ATTRIBUTES, SYNCHRONIZE = 0x4, 0x80, 0x100000
    SHARE_ALL = 0x1 | 0x2 | 0x4                      # read, write, delete (rename)
    OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL = 4, 0x80
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    k32.CreateFileW.restype = wintypes.HANDLE
    h = k32.CreateFileW(os.path.abspath(path), FILE_APPEND_DATA | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                        SHARE_ALL, None, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, None)
    if h in (None, wintypes.HANDLE(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    fd = msvcrt.open_osfhandle(h, os.O_APPEND)
    return os.fdopen(fd, "ab", buffering=0)


def trim(path: str, max_bytes: int, keep: int) -> bool:
    """While the server runs: when the log has reached max_bytes, keep its contents as .1
    (older copies shift to .2, .3; the oldest goes) and empty the live file. Only safe for
    a log opened with open_append_only."""
    try:
        if not os.path.isfile(path) or os.path.getsize(path) < max_bytes:
            return False
        for i in range(keep, 1, -1):
            src, dst = "%s.%d" % (path, i - 1), "%s.%d" % (path, i)
            if os.path.exists(src):
                if os.path.exists(dst):
                    os.remove(dst)
                os.replace(src, dst)
        tmp = path + ".1.tmp"
        shutil.copyfile(path, tmp)
        os.replace(tmp, path + ".1")
        os.truncate(path, 0)
        with open(path, "ab") as f:
            f.write(("==== Tofu: the log reached %d MB, so earlier lines were moved to %s.1 at %s ====\n"
                     % (max_bytes // (1024 * 1024), os.path.basename(path),
                        time.strftime("%Y-%m-%d %H:%M:%S"))).encode("utf-8"))
        return True
    except OSError as e:
        print(f"[WARN] could not trim {path}: {e}")
        return False
