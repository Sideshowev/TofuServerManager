"""Keep every window's background work on the right thread.

Tk isn't thread-safe. Windows load things in background threads (mod lists, players,
ports, other PCs) and hand the result back with ``some_window.after(0, show)``. The main
window already queued those calls; a dialog's own ``after`` went straight to Tk from the
worker thread, which can hang or crash Tofu now and then, and raised "main thread is not
in main loop" when the window had just closed.

install(root) makes ``after`` on *any* widget, called from a worker thread, go through
one queue that the main thread empties every 50 ms. A callback for a window that has
been closed by then is dropped quietly instead of raising.
"""

from __future__ import annotations

import queue
import threading
import tkinter

_orig_after = tkinter.Misc.after
_queue: "queue.Queue | None" = None


def _main() -> bool:
    return threading.current_thread() is threading.main_thread()


def _alive(widget) -> bool:
    try:
        return bool(widget.winfo_exists())
    except Exception:
        return False


def _safe_after(self, ms, func=None, *args):
    q = _queue
    if func is None or q is None or _main():
        return _orig_after(self, ms, func, *args)

    def run():
        if not _alive(self):
            return                       # the window closed while the work ran
        if ms:
            _orig_after(self, ms, func, *args)
        else:
            func(*args)
    q.put(run)
    return None


def call(fn, *args) -> None:
    """Run fn(*args) on the UI thread (right away when already on it)."""
    if _main() or _queue is None:
        fn(*args)
    else:
        _queue.put(lambda: fn(*args))


def pump(limit: int = 200) -> int:
    """Run the queued callbacks (main thread only); how many ran."""
    q, n = _queue, 0
    if q is None:
        return 0
    while n < limit:
        try:
            fn = q.get_nowait()
        except queue.Empty:
            break
        n += 1
        try:
            fn()
        except Exception as e:
            print("[WARN] UI callback:", e)
    return n


def install(root, every_ms: int = 50) -> None:
    """Route worker-thread ``after`` calls through the queue and empty it every few ms."""
    global _queue
    if _queue is None:
        _queue = queue.Queue()
    tkinter.Misc.after = _safe_after

    def tick():
        pump()
        if _alive(root):
            _orig_after(root, every_ms, tick)
    _orig_after(root, every_ms, tick)


def uninstall() -> None:
    global _queue
    tkinter.Misc.after = _orig_after
    _queue = None
