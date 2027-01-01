"""One Watchdog per Tofu folder.

The Watchdog can be started by the desktop app, by the start-at-boot task and by hand. It only
writes runtime/agent.json once it is fully up, which can take a while on a slow disk or while
antivirus scans the program, so "is agent.json there?" can't keep a second one from starting.
A lock held for as long as the process lives does:

  * a lock on runtime/agent.lock (flock, or a byte lock on Windows), freed by the OS when the
    process ends, even after a crash. Every Windows session sees it, so the start-at-boot task's
    Watchdog (which runs in session 0) and one started from the desktop can't both run.
  * Windows also: a named mutex in the Local namespace, as before (it only covers one sign-in session)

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


def _lock_file(f) -> bool:
    """Lock an open file without waiting. False when another process has it."""
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock_file(f) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _mutex_take(name: str):
    """Windows only: the named mutex. Returns its handle, False if another process has it, None if
    it can't be told."""
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    h = k32.CreateMutexW(None, False, name)
    if not h:
        return None
    if ctypes.get_last_error() == 183:       # ERROR_ALREADY_EXISTS
        k32.CloseHandle(ctypes.c_void_p(h))
        return False
    return h


def _mutex_close(h) -> None:
    import ctypes
    ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(h))


def _mutex_seen(name: str) -> bool:
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenMutexW.restype = ctypes.c_void_p
    h = k32.OpenMutexW(0x00100000, False, name)      # SYNCHRONIZE
    if h:
        k32.CloseHandle(ctypes.c_void_p(h))
        return True
    return False


def acquire(base_dir, what: str = "agent") -> bool:
    """Take the lock for this Tofu folder. False when another process already has it."""
    name = _name(base_dir, what)
    if name in _held:
        return True
    mutex = None
    if os.name == "nt":
        mutex = _mutex_take(name)
        if mutex is False:
            return False
    f = None
    p = _lock_path(base_dir, what)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        f = open(p, "a+")
    except OSError:
        f = None                   # can't tell: don't stop the Watchdog over it
    if f is not None and not _lock_file(f):
        f.close()
        if mutex:
            _mutex_close(mutex)
        return False
    _held[name] = (mutex, f)
    return True


def release(base_dir, what: str = "agent") -> None:
    got = _held.pop(_name(base_dir, what), None)
    if got is None:
        return
    mutex, f = got
    if f is not None:
        _unlock_file(f)
        try:
            f.close()
        except OSError:
            pass
    if mutex:
        _mutex_close(mutex)


def held(base_dir, what: str = "agent") -> bool:
    """Does another process hold the lock (e.g. a Watchdog that is still starting)?"""
    name = _name(base_dir, what)
    if name in _held:
        return False                # it's this process
    if os.name == "nt" and _mutex_seen(name):
        return True
    p = _lock_path(base_dir, what)
    if not p.exists():
        return False
    try:
        with open(p, "a+") as f:
            if not _lock_file(f):
                return True
            _unlock_file(f)
        return False
    except OSError:
        return True
