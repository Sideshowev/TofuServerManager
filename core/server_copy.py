"""Copy a server: same game, settings, mods and (if wanted) world, in a new folder
with free ports - for a test server, an event map or a second world.

* plan(mgr, sid, name, target, world) - what copy() would do, or why it can't
* copy(mgr, sid, ...)                  - copy the files and add the new server
* start(...) / JOBS                    - the same in the background, with progress

The source should be stopped so its world files are consistent; a running server
is refused. ARK maps in a cluster are refused (adding a map is done from the ARK
world tab, which handles the cluster folder). A server whose world lives outside
its folder is refused too, because the copy would share that world.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
import time
from typing import Callable, Dict, Optional

JOBS: Dict[str, dict] = {}
# never copied: Tofu's own console capture and file-browser trash, crash dumps
SKIP_NAMES = {".tofu-trash"}
SKIP_FILE = re.compile(r"(?i)^(tofusm-.*\.log(\.\d+)?|\.tofu-upload-.*|.*\.dmp|.*\.mdmp)$")
DROP_KEYS = {"id", "ports", "portsPending", "pid", "lastStart", "lastStop", "lastCrash", "rconPassword_cache",
             "webAccess"}   # who may use it in the web panel is set again on purpose


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(os.path.realpath(p)))


def _inside(child: str, parent: str) -> bool:
    c, p = _norm(child), _norm(parent)
    return c == p or c.startswith(p.rstrip("\\/") + os.sep)


def _safe(name: str) -> str:
    return "".join(c if c.isalnum() or c in " -_.()" else "_" for c in name).strip(" .") or "server"


def default_name(mgr, srv: dict) -> str:
    names = {s.get("name") for s in mgr.load_servers()}
    base = "%s (copy)" % (srv.get("name") or "Server")
    n, out = 2, base
    while out in names:
        out = "%s (copy %d)" % (srv.get("name") or "Server", n)
        n += 1
    return out


def default_target(srv: dict, name: str) -> str:
    parent = os.path.dirname(os.path.normpath(srv.get("directory") or ""))
    cand = os.path.join(parent, _safe(name))
    n = 2
    while os.path.exists(cand) and os.listdir(cand):
        cand = os.path.join(parent, "%s %d" % (_safe(name), n))
        n += 1
    return cand


def world_parts(mgr, srv: dict) -> list:
    """(relative path, absolute path, inside the folder?) for the save data backups use."""
    out = []
    directory = srv.get("directory") or ""
    try:
        sources = mgr._backup_sources(srv)
    except Exception:
        sources = []
    for _arc, full in sources:
        try:
            rel = os.path.relpath(full, directory)
        except ValueError:
            rel = ".."
        out.append((rel, full, not rel.startswith("..")))
    return out


def _walk(src: str, skip_rel: set):
    for root, dirs, files in os.walk(src):
        rel_root = os.path.relpath(root, src)
        keep = []
        for d in dirs:
            rel = os.path.normcase(os.path.normpath(os.path.join(rel_root, d)))
            if d.lower() in SKIP_NAMES or rel in skip_rel or os.path.islink(os.path.join(root, d)):
                continue
            keep.append(d)
        dirs[:] = keep
        for f in files:
            p = os.path.join(root, f)
            rel = os.path.normcase(os.path.normpath(os.path.join(rel_root, f)))
            if SKIP_FILE.match(f) or rel in skip_rel or os.path.islink(p):
                continue
            try:
                yield p, os.path.getsize(p)
            except OSError:
                pass


def plan(mgr, server_id: str, name: Optional[str] = None, target: Optional[str] = None,
         world: bool = True) -> dict:
    srv = mgr.get_server(server_id)
    if not srv:
        raise ValueError("Server not found")
    src = srv.get("directory") or ""
    if not src or not os.path.isdir(src):
        raise ValueError("%s isn't installed yet, so there's nothing to copy." % srv.get("name"))
    if srv.get("clusterId"):
        raise ValueError("%s is a map in an ARK cluster. Add another map from its ARK world tab instead, so it "
                         "joins the cluster properly." % srv.get("name"))
    name = (name or "").strip() or default_name(mgr, srv)
    if len(name) > 80:
        raise ValueError("That name is too long.")
    if any(s.get("name") == name for s in mgr.load_servers()):
        raise ValueError("A server called %s already exists." % name)
    target = os.path.normpath(target or default_target(srv, name))
    if not os.path.isabs(target):
        raise ValueError("Pick a full folder path for the copy.")
    if _inside(target, src) or _inside(src, target):
        raise ValueError("Pick a folder outside %s's folder." % srv.get("name"))
    if _inside(target, str(mgr.config_path.parent)) and not _inside(src, str(mgr.config_path.parent)):
        raise ValueError("Pick a folder outside Tofu's own data folder.")
    for s in mgr.load_servers():
        d = s.get("directory")
        if d and s.get("id") != server_id and (_inside(target, d) or _inside(d, target)):
            raise ValueError("That folder is used by %s." % (s.get("name") or s.get("id")))
    if os.path.exists(target) and os.listdir(target):
        raise ValueError("%s isn't empty - pick a new folder." % target)
    parts = world_parts(mgr, srv)
    outside = [full for _rel, full, inside in parts if not inside]
    if outside:
        raise ValueError("%s keeps its world outside its own folder (%s), so a copy would share that world. "
                         "Copy it by hand or point the server at a world inside its folder first."
                         % (srv.get("name"), outside[0]))
    # other servers' folders (and Tofu's own data) inside this one stay behind
    nested = []
    for d in [s.get("directory") for s in mgr.load_servers() if s.get("id") != server_id] + [str(mgr.config_path.parent)]:
        if d and _inside(d, src) and not _inside(src, d):
            nested.append(os.path.relpath(os.path.realpath(d), os.path.realpath(src)))
    skip = {os.path.normcase(os.path.normpath(r)) for r in nested}
    if not world:
        skip |= {os.path.normcase(os.path.normpath(rel)) for rel, _f, inside in parts if inside}
    total = sum(sz for _p, sz in _walk(src, skip))
    probe = target
    while probe and not os.path.exists(probe):
        nxt = os.path.dirname(probe)
        if nxt == probe:
            break
        probe = nxt
    try:
        free = shutil.disk_usage(probe or src).free
    except OSError:
        free = None
    return {"source": src, "target": target, "name": name, "bytes": total, "free": free,
            "fits": free is None or free > total * 1.05 + 256 * 1024 ** 2,
            "running": bool(mgr.is_running(server_id)), "world": bool(world),
            "world_parts": [rel.replace("\\", "/") for rel, _f, inside in parts if inside],
            "left_out": [r.replace("\\", "/") for r in nested],
            "from": srv.get("name")}


def _path_pattern(folder: str) -> str:
    """A pattern for a folder however its separators were typed: a folder picked with
    Browse is often stored as D:/GameServers\\Reforger (both kinds of slash)."""
    lead = re.match(r"^[\\/]*", folder).group()
    parts = [p for p in re.split(r"[\\/]+", folder[len(lead):]) if p and p != "."]
    body = r"[\\/]+".join(re.escape(p) for p in parts)
    return (r"[\\/]{%d}" % len(lead) if lead else "") + body


def _remap(value, old: str, new: str):
    if isinstance(value, str):
        if os.path.isabs(value) and _inside(value, old):
            return os.path.normpath(os.path.join(new, os.path.relpath(value, old)))
        # paths inside launch options; stop at a separator, quote or space so
        # "D:\\Servers\\Rust" doesn't also match "D:\\Servers\\Rust2"
        pat = re.compile(_path_pattern(old) + r'(?=[\\/"\s]|$)', re.IGNORECASE if os.name == "nt" else 0)
        return pat.sub(lambda _m: os.path.normpath(new), value)
    if isinstance(value, list):
        return [_remap(v, old, new) for v in value]
    if isinstance(value, dict):
        return {k: _remap(v, old, new) for k, v in value.items()}
    return value


def copy(mgr, server_id: str, name: Optional[str] = None, target: Optional[str] = None, world: bool = True,
         schedules: bool = True, user: str = "system",
         progress: Optional[Callable[[float, str], None]] = None) -> dict:
    p = plan(mgr, server_id, name, target, world)
    if p["running"]:
        raise RuntimeError("Stop %s first, so its world is copied as it was saved." % p["from"])
    if not p["fits"]:
        raise RuntimeError("Not enough free space: the copy needs about %.1f GB." % (p["bytes"] / 1024 ** 3))
    srv = mgr.get_server(server_id)
    src, dst = p["source"], p["target"]
    skip = {os.path.normcase(os.path.normpath(r)) for r in p["left_out"]}
    if not world:
        skip |= {os.path.normcase(os.path.normpath(r)) for r in p["world_parts"]}
    done, total, last = 0, max(1, p["bytes"]), 0.0
    os.makedirs(dst, exist_ok=True)
    # while the files are copied nothing may start, restore or update the source (the Watchdog
    # sees this too), or the copy would pick up half-written saves
    mgr._set_state(server_id, "copying")
    try:
        for path, sz in _walk(src, skip):
            rel = os.path.relpath(path, src)
            out = os.path.join(dst, rel)
            os.makedirs(os.path.dirname(out), exist_ok=True)
            shutil.copy2(path, out)
            done += sz
            if progress and time.time() - last > 0.5:
                last = time.time()
                progress(100.0 * done / total, rel)
        if not world:
            for rel in p["world_parts"]:
                full = os.path.join(src, rel)
                if os.path.isdir(full):
                    os.makedirs(os.path.join(dst, rel), exist_ok=True)
    except Exception:
        shutil.rmtree(dst, ignore_errors=True)
        raise
    finally:
        if mgr._states.get(server_id) == "copying":
            mgr._states.pop(server_id, None)
            mgr._set_state(server_id, "stopped")
    new_id = "srv_%d" % int(time.time() * 1000)
    while mgr.get_server(new_id):
        new_id = "srv_%d" % (int(new_id[4:]) + 1)
    entry = {k: v for k, v in srv.items() if k not in DROP_KEYS}
    entry = _remap(entry, src, dst)
    entry.update({"id": new_id, "name": p["name"], "directory": dst, "manualStart": True,
                  "copiedFrom": server_id})
    servers = mgr.load_servers()
    servers.append(entry)
    mgr.save_servers(servers)
    note = []
    try:
        from core import port_plan
        r = port_plan.setup_new(mgr, new_id)
        if r and r.get("ports"):
            note.append("Ports: " + ", ".join("%s %s" % (k, v) for k, v in r["ports"].items()))
    except Exception as e:
        note.append("Couldn't pick new ports (%s) - check the Ports view." % e)
    copied_tasks = 0
    if schedules:
        copied_tasks = _copy_schedules(mgr, server_id, new_id)
    mgr._audit("server_copy", new_id, user=user, source=server_id, world=bool(world))
    if progress:
        progress(100.0, "done")
    return {"id": new_id, "name": p["name"], "target": dst, "world": bool(world), "tasks": copied_tasks,
            "note": "; ".join(note)}


def _copy_schedules(mgr, src_id: str, new_id: str) -> int:
    """Copy the scheduled tasks, switched off, so two servers don't restart at once by surprise."""
    try:
        from core import schedules
        base = mgr.config_path.parent
        n = 0
        for t in schedules.tasks(base, src_id):
            cfg = {k: v for k, v in t.items() if k not in ("id", "text_when", "next", "last", "kind")}
            cfg["enabled"] = False
            schedules.save(base, new_id, dict(cfg, kind=t["kind"]), None)
            n += 1
        return n
    except Exception as e:
        print("[WARN] copying scheduled tasks failed: %s" % e)
        return 0


def start(mgr, server_id: str, name: Optional[str] = None, target: Optional[str] = None, world: bool = True,
          schedules: bool = True, user: str = "system") -> dict:
    p = plan(mgr, server_id, name, target, world)
    if p["running"]:
        raise RuntimeError("Stop %s first, so its world is copied as it was saved." % p["from"])
    if not p["fits"]:
        raise RuntimeError("Not enough free space: the copy needs about %.1f GB." % (p["bytes"] / 1024 ** 3))
    if (JOBS.get(server_id) or {}).get("state") == "copying":
        raise RuntimeError("Already copying this server.")
    JOBS[server_id] = {"state": "copying", "pct": 0.0, "name": p["name"], "target": p["target"],
                       "started": time.time()}

    def prog(pct, _what):
        JOBS[server_id]["pct"] = round(pct, 1)

    def work():
        try:
            r = copy(mgr, server_id, p["name"], p["target"], world, schedules, user, prog)
            JOBS[server_id] = dict(r, state="done", pct=100.0, at=time.time())
        except Exception as e:
            JOBS[server_id] = {"state": "failed", "error": str(e), "at": time.time()}
    threading.Thread(target=work, daemon=True, name="server-copy").start()
    return dict(p, state="copying")


def job(server_id: str) -> dict:
    return dict(JOBS.get(server_id) or {"state": "idle"})
