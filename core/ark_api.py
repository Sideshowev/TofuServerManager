"""ARK: Survival Ascended server plugins (AsaApi).

AsaApi is the community plugin framework for ASA servers. Its zip is unpacked into
ShooterGame/Binaries/Win64, next to ArkAscendedServer.exe, and adds:

* AsaApiLoader.exe - started instead of the game, with the same launch options.
  It starts ArkAscendedServer.exe with the plugin framework loaded.
* ArkApi/Plugins/<Name>/ - one folder per plugin: <Name>.dll, usually a
  config.json, sometimes a PluginInfo.json with a description and version.
* logs/ - AsaApi's own log, where plugin load errors show up.

What Tofu does with it:

* use()        switch every map that runs from this install between the loader
               and the plain game (maps sharing an install share their plugins).
* set_plugin() turn one plugin off or on by moving its folder to
               ArkApi/DisabledPlugins and back, so its files and settings are kept.
* install_zip() add AsaApi itself or a plugin from a downloaded zip, keeping the
               settings files that are already there.
* config_files() the framework's and every plugin's config.json, so they show
               up as forms in the Settings tab.
* find_game()  the loader may close once the game is running; the watchdog uses
               this to keep watching the game instead of calling it a crash.

Nothing here runs while one of the maps using the install is running, because the
game holds the plugin files open.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
import zipfile
from typing import Callable, Iterable, List, Optional

LOADER = "AsaApiLoader.exe"
GAME = "ArkAscendedServer.exe"
ASA_ID = "2430930"
HELP_URL = "https://github.com/ArkServerApi/AsaApi/releases"
PLUGINS = ("ArkApi", "Plugins")
DISABLED = ("ArkApi", "DisabledPlugins")
_NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]{0,63}$")
_MAX_ZIP = 200 * 1024 * 1024
_KEEP = (".json", ".ini", ".txt", ".cfg")


def applies(srv: dict) -> bool:
    return str((srv or {}).get("appId") or "") == ASA_ID


def _norm(p: str) -> str:
    return os.path.normcase(os.path.normpath(p or ""))


def win64(srv: dict) -> str:
    """The folder ArkAscendedServer.exe (and AsaApi) lives in."""
    directory = srv.get("directory") or ""
    exe = srv.get("executable") or ""
    if exe:
        full = exe if os.path.isabs(exe) else os.path.join(directory, exe)
        return os.path.dirname(full)
    return os.path.join(directory, "ShooterGame", "Binaries", "Win64")


def uses_loader(srv: dict) -> bool:
    return os.path.basename(srv.get("executable") or "").lower() == LOADER.lower()


def _exe_for(srv: dict, name: str) -> str:
    """srv's executable pointed at `name`, kept relative when it was relative."""
    exe = srv.get("executable") or os.path.join("ShooterGame", "Binaries", "Win64", GAME)
    return os.path.join(os.path.dirname(exe), name)


def sharing(mgr, srv: dict) -> List[dict]:
    """Every ASA server (srv included) that runs from the same Win64 folder."""
    w = _norm(win64(srv))
    return [s for s in mgr.load_servers() if applies(s) and _norm(win64(s)) == w]


def _running(mgr, servers: Iterable[dict]) -> List[dict]:
    out = []
    for s in servers:
        try:
            if mgr.is_running(s["id"]):
                out.append(s)
        except Exception:
            pass
    return out


def _server(mgr, sid: str) -> dict:
    srv = mgr.get_server(sid)
    if not srv:
        raise ValueError("Server not found")
    if str(sid).startswith("@"):
        raise ValueError("Open this server on its own PC to manage its plugins")
    if not applies(srv):
        raise ValueError("Server plugins (AsaApi) are for ARK: Survival Ascended servers")
    return srv


def _not_running(mgr, srv: dict):
    busy = _running(mgr, sharing(mgr, srv))
    if busy:
        names = ", ".join(s.get("name", s["id"]) for s in busy)
        raise RuntimeError("Stop " + names + " first - the game keeps the plugin files open while it runs")


def _read_json(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _plugin_row(folder: str, name: str, on: bool, base: str) -> dict:
    path = os.path.join(folder, name)
    files = []
    try:
        files = os.listdir(path)
    except OSError:
        pass
    low = {f.lower(): f for f in files}
    meta = _read_json(os.path.join(path, low["plugininfo.json"])) if "plugininfo.json" in low else {}
    cfg = low.get("config.json")
    return {
        "name": name,
        "on": on,
        "title": str(meta.get("FullName") or meta.get("Name") or name)[:80],
        "description": str(meta.get("Description") or "")[:240],
        "version": str(meta.get("Version") or "")[:20],
        "ok": any(f.lower().endswith(".dll") for f in files),
        "config": os.path.relpath(os.path.join(path, cfg), base).replace("\\", "/") if cfg else None,
    }


def plugins(srv: dict) -> List[dict]:
    w = win64(srv)
    base = srv.get("directory") or w
    rows = []
    for parts, on in ((PLUGINS, True), (DISABLED, False)):
        folder = os.path.join(w, *parts)
        try:
            names = sorted(os.listdir(folder), key=str.lower)
        except OSError:
            continue
        for n in names:
            if os.path.isdir(os.path.join(folder, n)):
                rows.append(_plugin_row(folder, n, on, base))
    return rows


def config_files(srv: dict) -> List[str]:
    """Relative paths (from the server folder) of AsaApi's settings files."""
    if not applies(srv):
        return []
    out = []
    base = srv.get("directory") or ""
    main = os.path.join(win64(srv), "ArkApi", "config.json")
    if os.path.isfile(main):
        out.append(os.path.relpath(main, base).replace("\\", "/"))
    out += [p["config"] for p in plugins(srv) if p.get("config")]
    return out


def log_tail(srv: dict, lines: int = 60) -> List[str]:
    folder = os.path.join(win64(srv), "logs")
    try:
        logs = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith((".log", ".txt"))]
    except OSError:
        return []
    if not logs:
        return []
    newest = max(logs, key=lambda p: os.path.getmtime(p))
    try:
        with open(newest, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 64 * 1024))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []
    return [l.rstrip("\r") for l in text.split("\n") if l.strip()][-lines:]


def info(mgr, sid: str, log: bool = False) -> dict:
    srv = _server(mgr, sid)
    w = win64(srv)
    maps = sharing(mgr, srv)
    out = {
        "supported": True,
        "installed": os.path.isfile(os.path.join(w, LOADER)),
        "game_found": os.path.isfile(os.path.join(w, GAME)),
        "in_use": uses_loader(srv),
        "maps": [s.get("name", s["id"]) for s in maps],
        "mixed": len({uses_loader(s) for s in maps}) > 1,
        "running": [s.get("name", s["id"]) for s in _running(mgr, maps)],
        "plugins": plugins(srv),
        "help": HELP_URL,
    }
    if log:
        out["log"] = log_tail(srv)
    return out


def _audit(mgr, action, sid, user, **kw):
    try:
        mgr._audit(action, sid, user=user, **kw)
    except Exception:
        pass


def use(mgr, sid: str, on: bool, user: str = "system") -> dict:
    """Start every map of this install through AsaApi (on) or as the plain game."""
    srv = _server(mgr, sid)
    w = win64(srv)
    if on and not os.path.isfile(os.path.join(w, LOADER)):
        raise ValueError("AsaApi isn't in this install yet - add its zip first")
    if not on and not os.path.isfile(os.path.join(w, GAME)):
        raise ValueError("ArkAscendedServer.exe is missing - use Install / repair first")
    _not_running(mgr, srv)
    want = LOADER if on else GAME
    ids = {s["id"] for s in sharing(mgr, srv)}
    servers = mgr.load_servers()
    changed = []
    for s in servers:
        if s.get("id") in ids and os.path.basename(s.get("executable") or "").lower() != want.lower():
            s["executable"] = _exe_for(s, want)
            changed.append(s.get("name", s["id"]))
    if changed:
        mgr.save_servers(servers)
    _audit(mgr, "asaapi_on" if on else "asaapi_off", sid, user, maps=changed)
    return {"in_use": on, "changed": changed}


def _check_name(name: str) -> str:
    name = str(name or "").strip()
    if not _NAME_RX.match(name) or name in (".", "..") or ".." in name:
        raise ValueError("Bad plugin name")
    return name


def set_plugin(mgr, sid: str, name: str, on: bool, user: str = "system") -> dict:
    """Turn one plugin on or off. Its folder moves; nothing is deleted."""
    srv = _server(mgr, sid)
    name = _check_name(name)
    w = win64(srv)
    src = os.path.join(w, *(DISABLED if on else PLUGINS), name)
    dst = os.path.join(w, *(PLUGINS if on else DISABLED), name)
    if os.path.isdir(dst) and not os.path.isdir(src):
        return {"name": name, "on": on, "changed": False}
    if not os.path.isdir(src):
        raise ValueError("Plugin not found: " + name)
    if os.path.exists(dst):
        raise ValueError(name + " is in both the on and off folders - remove one copy with the Files tab")
    _not_running(mgr, srv)
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.move(src, dst)
    _audit(mgr, "plugin_on" if on else "plugin_off", sid, user, plugin=name)
    return {"name": name, "on": on, "changed": True}


def remove_plugin(mgr, sid: str, name: str, user: str = "system") -> dict:
    """Delete a plugin that is turned off (turn it off first, so this takes two steps)."""
    srv = _server(mgr, sid)
    name = _check_name(name)
    path = os.path.join(win64(srv), *DISABLED, name)
    if not os.path.isdir(path):
        raise ValueError("Turn the plugin off before removing it")
    _not_running(mgr, srv)
    shutil.rmtree(path)
    _audit(mgr, "plugin_remove", sid, user, plugin=name)
    return {"removed": name}


# --------------------------------------------------------------------------- #
# zips
# --------------------------------------------------------------------------- #
def _members(z: zipfile.ZipFile) -> List[zipfile.ZipInfo]:
    out, total = [], 0
    for m in z.infolist():
        n = m.filename.replace("\\", "/")
        if n.startswith("/") or re.match(r"^[A-Za-z]:", n) or any(p == ".." for p in n.split("/")):
            raise ValueError("The zip has unsafe file paths - Tofu won't unpack it")
        total += m.file_size
        if total > _MAX_ZIP:
            raise ValueError("The zip is too big to be a plugin")
        out.append(m)
    return out


def _common_root(names: List[str]) -> str:
    """'Folder/' when every file sits inside one top folder, else ''."""
    tops = {n.split("/", 1)[0] for n in names if n}
    if len(tops) == 1 and all("/" in n for n in names if n):
        return tops.pop() + "/"
    return ""


def inspect_zip(path: str) -> dict:
    """What a zip holds: 'asaapi', 'plugin' or raise ValueError."""
    with zipfile.ZipFile(path) as z:
        files = [m.filename.replace("\\", "/") for m in _members(z) if not m.is_dir()]
    low = [f.lower() for f in files]
    if any(f.split("/")[-1] == LOADER.lower() for f in low):
        return {"kind": "asaapi"}
    dlls = [f for f in files if f.lower().endswith(".dll")]
    if not dlls:
        raise ValueError("This zip has no plugin in it (no .dll file)")
    # A plugin's folder: the folder holding its dll, usually ArkApi/Plugins/<Name>/ or <Name>/
    folders = {os.path.dirname(d) for d in dlls}
    if len(folders) > 1:
        raise ValueError("This zip holds several plugins - unpack them one at a time")
    folder = folders.pop()
    name = folder.split("/")[-1] if folder else os.path.splitext(os.path.basename(dlls[0]))[0]
    return {"kind": "plugin", "name": _check_name(name), "folder": folder}


def _extract(z: zipfile.ZipFile, members, strip: str, dest: str, keep_existing: bool):
    dest_real = os.path.realpath(dest)
    written = 0
    for m in members:
        n = m.filename.replace("\\", "/")
        if strip:
            if not n.startswith(strip):
                continue
            n = n[len(strip):]
        if not n or m.is_dir():
            continue
        target = os.path.realpath(os.path.join(dest, *n.split("/")))
        if os.path.commonpath([dest_real, target]) != dest_real:
            raise ValueError("The zip has unsafe file paths - Tofu won't unpack it")
        if keep_existing and os.path.isfile(target) and target.lower().endswith(_KEEP):
            continue  # keep the settings already there
        os.makedirs(os.path.dirname(target), exist_ok=True)
        tmp = target + ".tofu-new"
        with z.open(m) as src, open(tmp, "wb") as out:
            shutil.copyfileobj(src, out)
        os.replace(tmp, target)
        written += 1
    return written


def install_zip(mgr, sid: str, path: str, user: str = "system") -> dict:
    """Add AsaApi or one plugin from a zip. Settings files already there are kept."""
    srv = _server(mgr, sid)
    if not path or not os.path.isfile(path) or not path.lower().endswith(".zip"):
        raise ValueError("Pick a .zip file")
    kind = inspect_zip(path)
    w = win64(srv)
    if not os.path.isdir(w):
        raise ValueError("The game isn't installed yet - use Install / repair first")
    _not_running(mgr, srv)
    with zipfile.ZipFile(path) as z:
        members = _members(z)
        files = [m.filename.replace("\\", "/") for m in members if not m.is_dir()]
        if kind["kind"] == "asaapi":
            loader = next(f for f in files if f.split("/")[-1].lower() == LOADER.lower())
            strip = loader[: -len(loader.split("/")[-1])]
            n = _extract(z, members, strip, w, keep_existing=True)
            _audit(mgr, "asaapi_install", sid, user, files=n)
            return {"kind": "asaapi", "files": n}
        name = kind["name"]
        if os.path.isdir(os.path.join(w, *DISABLED, name)):
            dest = os.path.join(w, *DISABLED, name)
        else:
            dest = os.path.join(w, *PLUGINS, name)
        strip = kind["folder"] + "/" if kind["folder"] else ""
        n = _extract(z, members, strip, dest, keep_existing=True)
    _audit(mgr, "plugin_install", sid, user, plugin=name, files=n)
    return {"kind": "plugin", "name": name, "files": n,
            "on": _norm(os.path.dirname(dest)) == _norm(os.path.join(w, *PLUGINS))}


def zips(mgr, sid: str) -> List[dict]:
    """Zip files uploaded to the server folder (top level and Win64), newest first."""
    srv = _server(mgr, sid)
    out = []
    base = srv.get("directory") or ""
    for folder in {base, win64(srv)}:
        try:
            names = os.listdir(folder)
        except OSError:
            continue
        for n in names:
            full = os.path.join(folder, n)
            if n.lower().endswith(".zip") and os.path.isfile(full):
                out.append({"file": os.path.relpath(full, base).replace("\\", "/"),
                            "size": os.path.getsize(full), "mtime": os.path.getmtime(full)})
    return sorted(out, key=lambda r: -r["mtime"])[:20]


def install_uploaded(mgr, sid: str, rel: str, user: str = "system") -> dict:
    """install_zip for a zip that was uploaded into the server folder (web panel)."""
    srv = _server(mgr, sid)
    allowed = {z["file"] for z in zips(mgr, sid)}
    rel = str(rel or "").replace("\\", "/")
    if rel not in allowed:
        raise ValueError("Upload the zip to the server folder with the Files tab first")
    return install_zip(mgr, sid, os.path.join(srv.get("directory") or "", *rel.split("/")), user=user)


# --------------------------------------------------------------------------- #
# watchdog hand-off
# --------------------------------------------------------------------------- #
def _list_processes():
    try:
        import psutil
    except Exception:
        return []
    out = []
    for p in psutil.process_iter(["pid", "ppid", "name", "exe", "create_time"]):
        try:
            out.append(dict(p.info))
        except Exception:
            pass
    return out


def find_game(srv: dict, loader_pid: int, started: float, wait: float = 15.0,
              lister: Callable[[], list] = _list_processes, sleep: Callable[[float], None] = time.sleep) -> Optional[dict]:
    """The ArkAscendedServer.exe that the loader started, if the loader handed off to it.

    Matches a process named like the game that the loader started (its parent pid),
    or failing that one running from this install that was started after the loader.
    """
    w = _norm(win64(srv))
    deadline = time.time() + wait
    while True:
        procs = [p for p in lister() if str(p.get("name") or "").lower() == GAME.lower()
                 and float(p.get("create_time") or 0) >= started - 2]
        child = next((p for p in procs if p.get("ppid") == loader_pid), None)
        if child is None:
            child = next((p for p in procs if p.get("exe") and _norm(os.path.dirname(p["exe"])) == w), None)
        if child is not None or time.time() >= deadline:
            return child
        sleep(1.0)


def crash_hint(srv: dict, uptime: Optional[float]) -> Optional[dict]:
    """Why a server started through AsaApi may have stopped."""
    if not applies(srv) or not uses_loader(srv):
        return None
    if uptime is not None and uptime < 60:
        return {"key": "asaapi", "title": "The server stopped while starting with plugins (AsaApi)",
                "fix": "After an ARK update AsaApi or a plugin often needs updating too. Turn plugins off "
                       "in the ARK tab's Plugins page to start without them, and check AsaApi's log there. "
                       "AsaApi also needs the Microsoft Visual C++ Redistributable (x64).",
                "link": HELP_URL}
    return None
