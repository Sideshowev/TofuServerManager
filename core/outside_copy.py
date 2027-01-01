"""A server that is already running, but not under Tofu.

The old BaoBun Watchdog, a start.bat someone double-clicked, or a second Tofu with its own
data folder can each keep a copy of a game server running that this Tofu doesn't know
about. Starting the same server again then makes a second copy: it can't use the same
ports or save files, closes after a few seconds (7 Days to Die prints its memory report
and quits), Tofu sees a crash and starts it again, and the server looks stuck in a
restart loop while the first copy quietly keeps running.

``find(mgr, srv, exe)`` lists processes that run this server's own program file (one that
sits in the server's folder, so a shared java.exe or cmd.exe never counts) and that no
Tofu server owns. ``message()`` says it in plain words, naming the program that started
the copy when Windows says.
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional

# Programs that start a game through a shared runtime: their process is never "this server".
_SHARED = {"java.exe", "javaw.exe", "java", "cmd.exe", "powershell.exe", "pwsh.exe", "python.exe",
           "pythonw.exe", "python", "python3", "dotnet.exe", "dotnet", "wine", "wine64", "bash", "sh"}


def _norm(path: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.abspath(path or "")))


def _inside(path: str, folder: str) -> bool:
    p, f = _norm(path), _norm(folder)
    return bool(f) and (p == f or p.startswith(f.rstrip("\\/") + os.sep))


def _tofu_pids(mgr) -> set:
    """Every process a Tofu server owns: its own pid and its children."""
    try:
        from core.process_manager import psutil
    except Exception:
        psutil = None
    pids = set()
    for s in mgr.load_servers():
        sid = s.get("id")
        if not sid or str(sid).startswith("@"):
            continue
        try:
            pid = mgr._server_pid(sid)
        except Exception:
            pid = None
        if not pid:
            continue
        pids.add(pid)
        if psutil is not None:
            try:
                pids |= {c.pid for c in psutil.Process(pid).children(recursive=True)}
            except Exception:
                pass
    return pids


def applies(srv: dict, exe: str) -> bool:
    """Only a program file of the game's own, inside its folder."""
    if not exe or os.path.basename(exe).lower() in _SHARED:
        return False
    return _inside(exe, srv.get("directory") or "")


LAUNCHERS = (".bat", ".cmd")


def _deeper_server(mgr, srv: dict, path: str) -> bool:
    """path is inside another Tofu server's own folder that sits inside this server's folder."""
    mine = _norm(srv.get("directory") or "")
    for s in mgr.load_servers():
        d = s.get("directory") or ""
        if s.get("id") == srv.get("id") or not d:
            continue
        nd = _norm(d)
        if nd != mine and _inside(nd, mine) and _inside(path, d):
            return True
    return False


def game_programs(mgr, srv: dict, processes=None, since: Optional[float] = None,
                  skip_pids=()) -> List[Dict]:
    """Programs running from this server's folder that no Tofu server owns: what a .bat start file
    (or a launcher that closes) left running. [{pid, name, exe, parent_pid, started}], oldest first.
    since: only those started at or after this time."""
    folder = srv.get("directory") or ""
    if not folder:
        return []
    try:
        from core.process_manager import psutil
    except Exception:
        psutil = None
    if processes is None:
        if psutil is None:
            return []
        try:
            processes = list(psutil.process_iter(["pid", "exe", "name", "ppid", "create_time"]))
        except Exception:
            return []
    tofu = _tofu_pids(mgr) - set(skip_pids or ())
    me = os.getpid()
    out = []
    for p in processes:
        info = getattr(p, "info", None) or {}
        path = info.get("exe")
        pid = info.get("pid") or getattr(p, "pid", None)
        if not path or not pid or pid in tofu or pid == me:
            continue
        if os.path.basename(path).lower() in _SHARED or not _inside(path, folder) or _deeper_server(mgr, srv, path):
            continue
        started = info.get("create_time")
        if since is not None and started is not None and started < since - 2:
            continue
        out.append({"pid": pid, "name": info.get("name") or os.path.basename(path), "exe": path,
                    "parent_pid": info.get("ppid"), "started": started})
    out.sort(key=lambda c: c.get("started") or 0)
    return out


def find(mgr, srv: dict, exe: str, processes=None) -> List[Dict]:
    """[{pid, name, parent}] - copies of this server's program running outside Tofu.
    processes: for tests, an iterable of objects with .pid and .info {exe, name, ppid}.
    A server started through a .bat: any program from its folder counts (the .bat itself is
    never a running program)."""
    if exe and exe.lower().endswith(LAUNCHERS) and _inside(exe, srv.get("directory") or ""):
        try:
            from core.process_manager import psutil
        except Exception:
            psutil = None
        return [{"pid": c["pid"], "name": c["name"], "parent": _parent_name(c.get("parent_pid"), psutil)}
                for c in game_programs(mgr, srv, processes)]
    if not applies(srv, exe):
        return []
    try:
        from core.process_manager import psutil
    except Exception:
        psutil = None
    if processes is None:
        if psutil is None:
            return []
        try:
            processes = list(psutil.process_iter(["pid", "exe", "name", "ppid"]))
        except Exception:
            return []
    mine = _norm(exe)
    tofu = _tofu_pids(mgr)
    me = os.getpid()
    out = []
    for p in processes:
        info = getattr(p, "info", None) or {}
        path = info.get("exe")
        if not path or _norm(path) != mine:
            continue
        pid = info.get("pid") or getattr(p, "pid", None)
        if not pid or pid in tofu or pid == me:
            continue
        out.append({"pid": pid, "name": info.get("name") or os.path.basename(path),
                    "parent": _parent_name(info.get("ppid"), psutil)})
    return out


def command_line(pid) -> List[str]:
    """What a program was started with, without the program itself; [] when Windows won't say."""
    try:
        from core.process_manager import psutil
        return list(psutil.Process(pid).cmdline()[1:])
    except Exception:
        return []


def same_server(mine: List[str], theirs: List[str]) -> bool:
    """Both command lines run the same server: the same map, and the same world folder or game port. Servers that
    share one install folder (the maps of an ARK cluster) can only be told apart this way."""
    if not mine or not theirs:
        return False

    def first(args):
        return str(args[0]).split("?")[0].strip().lower()

    if first(mine) != first(theirs):
        return False

    def value(args, name):
        text = " ".join(args)
        m = re.search(r'(?:^|[\s?])-?%s=("[^"]*"|[^\s?]+)' % name, text, re.IGNORECASE)
        if not m:
            return None
        result = m.group(1)
        if result.startswith('"') and result.endswith('"'):
            result = result[1:-1]
        return result.lower()

    for name in ("AltSaveDirectoryName", "Port"):
        a = value(mine, name)
        b = value(theirs, name)
        if a and b:
            return a == b
    return False


def _parent_name(ppid, psutil) -> Optional[str]:
    if not ppid or psutil is None:
        return None
    try:
        return psutil.Process(ppid).name()
    except Exception:
        return None


def message(srv: dict, copies: List[Dict]) -> str:
    c = copies[0]
    by = c.get("parent") or ""
    hint = ""
    low = by.lower()
    if low.startswith("baobun"):
        hint = (" It was started by the old BaoBun program (%s), which still runs its own copy of your servers. "
                "Setting up start at boot in Tofu's Nightly restart window closes it for good." % by)
    elif low in ("explorer.exe", "cmd.exe", "powershell.exe"):
        hint = " It looks like it was started by hand (%s)." % by
    elif by:
        hint = " It was started by %s." % by
    more = " (%d copies)" % len(copies) if len(copies) > 1 else ""
    return ("%s is already running outside Tofu: %s, process %s%s.%s A second copy can't use the same ports "
            "and save, so it would close again and again. Close that copy first (Task Manager > End task, or "
            "stop the program that started it), then start the server from Tofu." % (
                srv.get("name") or "This server", c["name"], c["pid"], more, hint))
