"""One Watchdog per Tofu folder.

The Watchdog can be started by the desktop app, by the start-at-boot task and by hand. It only
writes runtime/agent.json once it is fully up, which can take a while on a slow disk or while
antivirus scans the program, so "is agent.json there?" can't keep a second one from starting.
A lock held for as long as the process lives does:

  * Windows: a named mutex (Windows frees it when the process ends, even after a crash)
  * elsewhere: an flock on runtime/agent.lock (also freed by the OS when the process ends)

The desktop app uses held() to tell "the Watchdog is still starting" apart from "there is no
Watchdog", so it doesn't start servers and a Discord bot of its own at the same time.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

_held = {}          # name -> handle / open file, kept for the life of the process


def _name(base_dir, what: str) -> str:
    key = os.path.normcase(os.path.abspath(str(base_dir)))
    return "Local\\TofuSM-%s-%s" % (what, hashlib.sha1(key.encode("utf-8", "replace")).hexdigest()[:16])


def _lock_path(base_dir, what: str) -> Path:
    return Path(base_dir) / "runtime" / ("%s.lock" % what)


def acquire(base_dir, what: str = "agent") -> bool:
    """Take the lock for this Tofu folder. False when another process already has it."""
    name = _name(base_dir, what)
    if name in _held:
        return True
    if os.name == "nt":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        h = k32.CreateMutexW(None, False, name)
        if not h:
            return True             # can't tell: don't stop the Watchdog over it
        if ctypes.get_last_error() == 183:       # ERROR_ALREADY_EXISTS
            k32.CloseHandle(ctypes.c_void_p(h))
            return False
        _held[name] = h
        return True
    import fcntl
    p = _lock_path(base_dir, what)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        f = open(p, "a+")
    except OSError:
        return True
    try:
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _held[name] = f
    return True


def release(base_dir, what: str = "agent") -> None:
    h = _held.pop(_name(base_dir, what), None)
    if h is None:
        return
    if os.name == "nt":
        import ctypes
        ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(h))
    else:
        try:
            h.close()
        except OSError:
            pass


def held(base_dir, what: str = "agent") -> bool:
    """Does another process hold the lock (e.g. a Watchdog that is still starting)?"""
    name = _name(base_dir, what)
    if name in _held:
        return False                # it's this process
    if os.name == "nt":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenMutexW.restype = ctypes.c_void_p
        h = k32.OpenMutexW(0x00100000, False, name)      # SYNCHRONIZE
        if h:
            k32.CloseHandle(ctypes.c_void_p(h))
            return True
        return False
    import fcntl
    p = _lock_path(base_dir, what)
    if not p.exists():
        return False
    try:
        with open(p, "a+") as f:
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        return False
    except OSError:
        return True
