"""Save every world when Windows shuts down or restarts.

A Windows Update restart at 3 am, or someone pressing Restart, used to cut every game
server off mid-save: whatever was played since the last autosave was lost, and a save
written at that moment could be damaged. Now the Watchdog notices Windows closing,
asks Windows to wait ("Tofu: saving your game worlds" on the shutdown screen), tells
every running server to save, stops them cleanly within the time it has, and remembers
which ones were running so they all come back when the PC starts again.

Setting: save_on_windows_shutdown (default on).
The list of servers to bring back: runtime/shutdown.json (kept for 14 days).
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

BUDGET = 90.0           # seconds for saving and stopping everything (Windows shows our reason meanwhile)
SAVE_WAIT = 20.0        # of that, at most this long for the save commands
MAX_AGE = 14 * 86400    # an older "bring back" list is ignored
REASON = "Tofu: saving your game worlds before Windows closes"


def enabled(mgr) -> bool:
    try:
        return mgr.get_setting("save_on_windows_shutdown", True) is not False
    except Exception:
        return True


def _path(mgr) -> Path:
    p = Path(mgr.config_path).parent / "runtime"
    p.mkdir(parents=True, exist_ok=True)
    return p / "shutdown.json"


def remember(mgr, ids: List[str]) -> None:
    p = _path(mgr)
    from core import safe_write
    safe_write.write_text(str(p), json.dumps({"at": time.time(), "bring_back": list(ids)}))


def take(mgr, now: Optional[float] = None) -> List[str]:
    """The servers that were running when Windows closed, once (then forgotten)."""
    p = _path(mgr)
    from core import safe_write
    # antivirus reads everything at start-up: wait for it, or the servers stay off
    try:
        data = safe_write.patient(str(p), lambda: json.loads(p.read_text(encoding="utf-8")))
    except Exception:
        return []
    try:
        p.unlink()
    except OSError:
        pass
    now = time.time() if now is None else now
    if now - float(data.get("at") or 0) > MAX_AGE:
        return []
    return [str(x) for x in data.get("bring_back") or []]


def save_all(mgr, budget: float = BUDGET, log: Callable[[str], None] = print,
             stop: bool = True) -> Dict[str, list]:
    """Save every running server, then stop them cleanly, all at once, within budget seconds.
    Returns {"running", "saved", "stopped"}."""
    start = time.time()
    running = [s for s in mgr.load_servers() if s.get("id") and mgr.is_running(s["id"])]
    ids = [s["id"] for s in running]
    out: Dict[str, list] = {"running": ids, "saved": [], "stopped": []}
    if not ids:
        return out
    try:
        remember(mgr, ids)          # first, so they come back even if Windows doesn't wait for the rest
    except Exception as e:
        log("[WARN] shutdown: couldn't note the running servers: %s" % e)
    log("[SHUTDOWN] Windows is closing: saving %d server(s)" % len(ids))

    def save(srv):
        try:
            plugin = mgr.plugin_for(srv)
            if plugin is not None:
                plugin.pre_backup(srv)
            out["saved"].append(srv["id"])
        except Exception as e:
            log("[WARN] shutdown save %s: %s" % (srv.get("name"), e))
    threads = [threading.Thread(target=save, args=(s,), daemon=True) for s in running]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=max(0.0, min(SAVE_WAIT, budget) - (time.time() - start)))
    if not stop:
        return out

    def halt(sid):
        try:
            left = max(5.0, budget - (time.time() - start))
            mgr.stop_server(sid, user="windows-shutdown", timeout=left)
            out["stopped"].append(sid)
        except Exception as e:
            log("[WARN] shutdown stop %s: %s" % (sid, e))
    threads = [threading.Thread(target=halt, args=(sid,), daemon=True) for sid in ids]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=max(0.0, budget - (time.time() - start)))
    log("[SHUTDOWN] saved %d, stopped %d of %d" % (len(out["saved"]), len(out["stopped"]), len(ids)))
    return out


# --------------------------------------------------------------------------- #
# Hearing Windows close (Windows only; does nothing elsewhere)
# --------------------------------------------------------------------------- #
def watch_windows(on_close: Callable[[], None], log: Callable[[str], None] = print) -> bool:
    """Call on_close() once when Windows shuts down or restarts, or this Windows session ends (the
    servers would go with it). Returns True when
    listening. A hidden window gets WM_QUERYENDSESSION / WM_ENDSESSION (the agent runs without a
    console); a console handler covers running it in a console window."""
    if os.name != "nt":
        return False
    fired = threading.Lock()

    def once():
        if fired.acquire(blocking=False):
            try:
                on_close()
            except Exception as e:
                log("[WARN] shutdown handling: %s" % e)
    ok = False
    try:
        ok = _console_handler(once) or ok
    except Exception as e:
        log("[WARN] shutdown console handler: %s" % e)
    ready = threading.Event()
    state = {"ok": False}

    def window_thread():
        try:
            _hidden_window(once, ready, state)
        except Exception as e:
            log("[WARN] shutdown window: %s" % e)
        finally:
            ready.set()
    threading.Thread(target=window_thread, daemon=True, name="shutdown-watch").start()
    ready.wait(5)
    return ok or state["ok"]


_KEEP = []        # ctypes callbacks must outlive their registration


def _console_handler(once) -> bool:
    import ctypes
    from ctypes import wintypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    HANDLER = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.DWORD)

    def handler(event):
        if event == 6:        # CTRL_SHUTDOWN. Not CTRL_CLOSE (someone closed this console: servers keep
            once()            # running) or CTRL_LOGOFF (sent for *any* user signing out).
            return True
        return False
    cb = HANDLER(handler)
    _KEEP.append(cb)
    kernel32.SetConsoleCtrlHandler.argtypes = (HANDLER, wintypes.BOOL)
    return bool(kernel32.SetConsoleCtrlHandler(cb, True))


def _hidden_window(once, ready, state) -> None:
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    LRESULT = ctypes.c_ssize_t
    WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    WM_QUERYENDSESSION, WM_ENDSESSION = 0x0011, 0x0016

    class WNDCLASSW(ctypes.Structure):
        _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
                    ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
                    ("hIcon", wintypes.HICON), ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
                    ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]

    user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    user32.DefWindowProcW.restype = LRESULT
    user32.CreateWindowExW.argtypes = (wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                       wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID)
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.ShutdownBlockReasonCreate.argtypes = (wintypes.HWND, wintypes.LPCWSTR)
    user32.ShutdownBlockReasonDestroy.argtypes = (wintypes.HWND,)
    user32.GetMessageW.argtypes = (ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT)
    user32.TranslateMessage.argtypes = (ctypes.POINTER(wintypes.MSG),)
    user32.DispatchMessageW.argtypes = (ctypes.POINTER(wintypes.MSG),)
    kernel32.SetProcessShutdownParameters.argtypes = (wintypes.DWORD, wintypes.DWORD)

    def proc(hwnd, msg, wparam, lparam):
        if msg == WM_QUERYENDSESSION:
            user32.ShutdownBlockReasonCreate(hwnd, REASON)
            return 1                   # allow it - we only ask Windows to wait while we save
        if msg == WM_ENDSESSION:
            if wparam:
                once()
            user32.ShutdownBlockReasonDestroy(hwnd)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
    wndproc = WNDPROC(proc)
    _KEEP.append(wndproc)
    hinst = kernel32.GetModuleHandleW(None)
    wc = WNDCLASSW()
    wc.lpfnWndProc = wndproc
    wc.hInstance = hinst
    wc.lpszClassName = "TofuShutdownWatch"
    if not user32.RegisterClassW(ctypes.byref(wc)):
        return
    # a normal (hidden) top-level window: message-only windows don't hear about shutdowns
    hwnd = user32.CreateWindowExW(0, wc.lpszClassName, "Tofu", 0, 0, 0, 0, 0, None, None, hinst, None)
    if not hwnd:
        return
    try:
        kernel32.SetProcessShutdownParameters(0x3FF, 0)    # be told early, before the game servers close
    except Exception:
        pass
    state["ok"] = True
    ready.set()
    msg = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))
