"""Take turns changing one of Tofu's own files, across threads and across Tofu's
processes (the window and the Watchdog both change settings.json and servers.json).

held(path) locks "<path>.lock" while a read-change-save runs, so two saves at the same
moment can't each start from the old file and undo the other's change. The system frees
the lock by itself if a process dies. If the lock can't be had within ``wait`` seconds
(something is badly stuck), the save goes ahead anyway: losing a save would be worse.
"""
from __future__ import annotations

import os
import threading
import time
from contextlib import contextmanager

from core.steamcmd_lock import _file_unlock, _try_file_lock

_guard = threading.Lock()
_locks: dict = {}
_local = threading.local()


def _thread_lock(path):
    key = os.path.normcase(os.path.abspath(str(path)))
    with _guard:
        return key, _locks.setdefault(key, threading.RLock())


@contextmanager
def held(path, wait: float = 5.0, poll: float = 0.05):
    key, lock = _thread_lock(path)
    depth = getattr(_local, "depth", None)
    if depth is None:
        depth = _local.depth = {}
    if depth.get(key):
        depth[key] += 1
        try:
            yield True
        finally:
            depth[key] -= 1
        return
    got_thread = lock.acquire(timeout=max(0.0, wait))
    f = None
    got_file = False
    try:
        try:
            f = open(str(path) + ".lock", "a+b")
            deadline = time.monotonic() + max(0.0, wait)
            while True:
                if _try_file_lock(f):
                    got_file = True
                    break
                if time.monotonic() >= deadline:
                    print("[WARN] %s stayed locked by another part of Tofu - saving anyway"
                          % os.path.basename(str(path)))
                    break
                time.sleep(poll)
        except OSError:
            pass                    # no lock file possible (read-only folder): save without it
        depth[key] = 1
        try:
            yield got_file
        finally:
            depth[key] = 0
    finally:
        if f is not None:
            if got_file:
                _file_unlock(f)
            f.close()
        if got_thread:
            lock.release()
