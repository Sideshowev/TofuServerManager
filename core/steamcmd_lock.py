"""One SteamCMD run at a time.

SteamCMD keeps one shared set of files (its package cache and app info). Two copies
running from the same folder at once - say two servers' nightly updates at 4 AM, or an
install while the web panel checks for updates - trip over each other: one fails, or
the cache ends up half-written and the next run fails too.

hold() makes runs take turns, across threads and across Tofu's own processes (the app
and the Watchdog). It uses a lock file next to steamcmd.exe that the system frees by
itself if a process dies, so a crash can never leave SteamCMD locked.
"""

import os
import threading
import time
from contextlib import contextmanager


class SteamCmdBusy(RuntimeError):
    pass


_guard = threading.Lock()
_locks = {}
_local = threading.local()

LOCK_NAME = ".tofusm_steamcmd.lock"


def _thread_lock(folder):
    key = os.path.normcase(os.path.abspath(folder or "."))
    with _guard:
        return key, _locks.setdefault(key, threading.Lock())


def _try_file_lock(f) -> bool:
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


def _file_unlock(f):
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


@contextmanager
def hold(folder: str, wait: float, on_wait=None, poll: float = 2.0):
    """Wait (up to `wait` seconds) until no other SteamCMD run is using `folder`, then
    hold it for the duration of the with-block. on_wait() is called once if it has to
    wait. Raises SteamCmdBusy when the wait runs out. Re-entrant within one thread."""
    key, lock = _thread_lock(folder)
    held = getattr(_local, "held", None)
    if held is None:
        held = _local.held = {}
    if held.get(key):
        held[key] += 1
        try:
            yield
        finally:
            held[key] -= 1
        return
    deadline = time.monotonic() + max(0.0, wait)
    told = False

    def waiting():
        nonlocal told
        if not told and on_wait:
            told = True
            try:
                on_wait()
            except Exception:
                pass

    while not lock.acquire(timeout=min(poll, max(0.0, deadline - time.monotonic())) or 0.01):
        waiting()
        if time.monotonic() >= deadline:
            raise SteamCmdBusy("SteamCMD is busy with another download. Try again when it has finished.")
    f = None
    try:
        try:
            os.makedirs(folder, exist_ok=True)
            f = open(os.path.join(folder, LOCK_NAME), "a+b")
        except OSError:
            f = None            # can't make the lock file (read-only folder): threads still take turns
        if f is not None:
            while not _try_file_lock(f):
                waiting()
                if time.monotonic() >= deadline:
                    raise SteamCmdBusy("SteamCMD is busy with another download (in another Tofu window or "
                                       "the Watchdog). Try again when it has finished.")
                time.sleep(poll)
        held[key] = 1
        try:
            yield
        finally:
            held.pop(key, None)
            if f is not None:
                _file_unlock(f)
    finally:
        if f is not None:
            try:
                f.close()
            except OSError:
                pass
        lock.release()
