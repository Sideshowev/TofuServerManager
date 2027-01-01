"""Games whose mods sit in a folder AND have to be named in a settings file before the
server loads them. After every add, remove or on/off in the Mods tab, Tofu writes the
list of mods that are on into the place the game reads it.

Each writer keeps everything else in the file as it was. Lines Tofu writes sit in one
block marked as Tofu's (or, for JSON lists, only the entries of mods in the folder
change), so hand-made lines stay.
"""

from __future__ import annotations

import json
import os
import re
from typing import List, Optional

from core import safe_write
from core.mods_common import get_arg, rel_or_abs, _read_lines, _write_lines

BEGIN = "# --- mods turned on in Tofu's Mods tab (Tofu rewrites these lines) ---"
END = "# --- end of Tofu's mods ---"


def _mods_on(folder: str, keep=lambda n: True) -> List[str]:
    """Names of the mods in the (turned on) folder, in name order."""
    if not os.path.isdir(folder):
        return []
    return [n for n in sorted(os.listdir(folder), key=str.lower)
            if not n.startswith(".") and keep(n)]


def _replace_block(lines: List[str], body: List[str], begin=BEGIN, end=END) -> List[str]:
    out, skipping = [], False
    for line in lines:
        s = line.strip()
        if s == begin:
            skipping = True
            continue
        if skipping:
            if s == end:
                skipping = False
            continue
        out.append(line)
    while out and not out[-1].strip():
        out.pop()
    if body:
        out += ([""] if out else []) + [begin] + body + [end]
    return out


def _write_json(path: str, data):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    if os.path.isfile(path):
        safe_write.backup(path)
    safe_write.write_text(path, json.dumps(data, indent=2) + "\n")


def _read_json(path: str, default):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


# --------------------------------------------------------------------------- #
# FiveM / RedM: "ensure <resource>" in server.cfg
# --------------------------------------------------------------------------- #
def fivem_cfg(srv, folder, profile) -> Optional[str]:
    d = srv.get("directory") or ""
    cfg = rel_or_abs(d, get_arg(srv.get("launchArgs") or "", "exec") or "server.cfg")
    names = _mods_on(folder, lambda n: os.path.isdir(os.path.join(folder, n)) and not n.startswith("["))
    lines = _read_lines(cfg)
    started = set()
    in_block = False
    for line in lines:
        s = line.strip()
        if s == BEGIN:
            in_block = True
        elif s == END:
            in_block = False
        elif not in_block:
            m = re.match(r"(?i)^(?:ensure|start)\s+(\S+)", s)
            if m:
                started.add(m.group(1).strip('"'))
    body = ["ensure " + n for n in names if n not in started]
    if not os.path.isfile(cfg):
        return ("server.cfg wasn't found, so the new resources aren't started yet. Make server.cfg "
                "(FiveM's example config), then turn the resource off and on again here.")
    _write_lines(cfg, _replace_block(lines, body))
    return None


# --------------------------------------------------------------------------- #
# alt:V: resources = [...] in server.toml
# --------------------------------------------------------------------------- #
def altv_toml(srv, folder, profile) -> Optional[str]:
    d = srv.get("directory") or ""
    path = os.path.join(d, "server.toml")
    names = _mods_on(folder, lambda n: os.path.isdir(os.path.join(folder, n)))
    text = "\n".join(_read_lines(path)) if os.path.isfile(path) else ""
    value = "resources = [%s]" % ", ".join(json.dumps(n) for n in names)
    pat = re.compile(r"(?m)^resources\s*=\s*\[[^\]]*\]")
    if pat.search(text):
        text = pat.sub(lambda _m: value, text, count=1)
    else:
        first_table = re.search(r"(?m)^\[", text)      # top-level keys must come before any [table]
        if first_table:
            text = text[:first_table.start()] + value + "\n" + text[first_table.start():]
        else:
            text = (text.rstrip("\n") + "\n" if text.strip() else "") + value
    _write_lines(path, text.split("\n"))
    return None


# --------------------------------------------------------------------------- #
# Luanti: load_mod_<name> = true in worlds/<world>/world.mt
# --------------------------------------------------------------------------- #
def _luanti_mod_names(folder) -> List[str]:
    out = []
    for n in _mods_on(folder, lambda x: os.path.isdir(os.path.join(folder, x))):
        p = os.path.join(folder, n)
        conf = os.path.join(p, "mod.conf")
        if os.path.isfile(os.path.join(p, "modpack.conf")) or os.path.isfile(os.path.join(p, "modpack.txt")):
            out += _luanti_mod_names(p)           # a modpack: each mod inside it is turned on
            continue
        name = n
        for line in _read_lines(conf):
            m = re.match(r"\s*name\s*=\s*(\S+)", line)
            if m:
                name = m.group(1)
                break
        out.append(name)
    return out


def luanti_worldmt(srv, folder, profile) -> Optional[str]:
    d = srv.get("directory") or ""
    world = get_arg(srv.get("launchArgs") or "", "world")
    if world:
        wdir = rel_or_abs(d, world)
    else:
        wroot = os.path.join(d, "worlds")
        worlds = [w for w in (os.listdir(wroot) if os.path.isdir(wroot) else [])
                  if os.path.isfile(os.path.join(wroot, w, "world.mt"))]
        if len(worlds) != 1:
            return ("The mod is in place. Luanti turns new mods off in each world, so Tofu turns them "
                    "on in world.mt once the server has made its world%s." %
                    (" (more than one world: set --world in the launch options)" if worlds else ""))
        wdir = os.path.join(wroot, worlds[0])
    path = os.path.join(wdir, "world.mt")
    if not os.path.isfile(path):
        return "world.mt wasn't found in %s yet - start the server once so it makes the world." % wdir
    names = set(_luanti_mod_names(folder))
    off_dir = profile.get("_off") or ""
    off = set(_luanti_mod_names(off_dir)) - names if off_dir else set()
    out = []
    for line in _read_lines(path):
        m = re.match(r"\s*load_mod_(\S+)\s*=", line)
        if m and (m.group(1) in names or m.group(1) in off):
            continue
        out.append(line)
    out += ["load_mod_%s = true" % n for n in sorted(names)]
    out += ["load_mod_%s = false" % n for n in sorted(off)]
    _write_lines(path, out)
    return None


# --------------------------------------------------------------------------- #
# Multi Theft Auto: <resource src="..." startup="1"/> in mtaserver.conf
# --------------------------------------------------------------------------- #
def mta_conf(srv, folder, profile) -> Optional[str]:
    conf = os.path.join(os.path.dirname(folder), "mtaserver.conf")
    if not os.path.isfile(conf):
        return "mtaserver.conf wasn't found next to the resources folder, so the resource isn't started yet."
    names = [os.path.splitext(n)[0] if n.lower().endswith(".zip") else n for n in _mods_on(folder)
             if not n.startswith("[")]
    with open(conf, encoding="utf-8-sig", errors="replace") as f:
        text = f.read()
    b, e = "<!-- %s -->" % BEGIN.strip("# -"), "<!-- %s -->" % END.strip("# -")
    text = re.sub(r"\s*%s.*?%s" % (re.escape(b), re.escape(e)), "", text, flags=re.S)
    listed = set(re.findall(r'<resource\s+src="([^"]+)"', text))
    rows = ['    <resource src="%s" startup="1" protected="0" />' % n for n in names if n not in listed]
    if rows:
        block = "\n    %s\n%s\n    %s\n" % (b, "\n".join(rows), e)
        if "</config>" in text:
            i = text.rindex("</config>")
            text = text[:i].rstrip() + "\n" + block + text[i:]
        else:
            text = text.rstrip() + "\n" + block
    if os.path.isfile(conf):
        safe_write.backup(conf)
    safe_write.write_text(conf, text)
    return None


# --------------------------------------------------------------------------- #
# Factorio: mods/mod-list.json (mods stay zipped as name_version.zip)
# --------------------------------------------------------------------------- #
def _factorio_name(fn: str, folder: str) -> Optional[str]:
    if fn.lower().endswith(".zip"):
        import zipfile
        try:
            with zipfile.ZipFile(os.path.join(folder, fn)) as z:
                info = [n for n in z.namelist() if n.count("/") <= 1 and n.endswith("info.json")]
                if info:
                    return json.loads(z.read(sorted(info, key=len)[0]).decode("utf-8-sig"))["name"]
        except Exception:
            pass
        m = re.match(r"^(.+)_\d+\.\d+\.\d+\.zip$", fn)
        return m.group(1) if m else None
    if os.path.isdir(os.path.join(folder, fn)):
        data = _read_json(os.path.join(folder, fn, "info.json"), {})
        return data.get("name") or re.sub(r"_\d+\.\d+\.\d+$", "", fn)
    return None


def factorio_modlist(srv, folder, profile) -> Optional[str]:
    path = os.path.join(folder, "mod-list.json")
    data = _read_json(path, {}) or {}
    rows = [r for r in data.get("mods") or [] if isinstance(r, dict) and r.get("name")]
    on = {n for n in (_factorio_name(f, folder) for f in _mods_on(folder)) if n}
    off_dir = profile.get("_off") or ""
    off = {n for n in (_factorio_name(f, off_dir) for f in _mods_on(off_dir)) if n} - on
    seen = set()
    for r in rows:
        seen.add(r["name"])
        if r["name"] in on:
            r["enabled"] = True
        elif r["name"] in off:
            r["enabled"] = False
    for n in sorted(on - seen - {"base"}):
        rows.append({"name": n, "enabled": True})
    if "base" not in seen:
        rows.insert(0, {"name": "base", "enabled": True})
    _write_json(path, {"mods": rows})
    return None


# --------------------------------------------------------------------------- #
# tModLoader: Mods/enabled.json (a list of mod names = .tmod file names)
# --------------------------------------------------------------------------- #
def tmod_enabled(srv, folder, profile) -> Optional[str]:
    names = [os.path.splitext(n)[0] for n in _mods_on(folder, lambda n: n.lower().endswith(".tmod"))]
    _write_json(os.path.join(folder, "enabled.json"), names)
    args = srv.get("launchArgs") or ""
    if not get_arg(args, "modpath") and profile.get("_save_args"):
        profile["_save_args"]((args + " -modpath Mods").strip())   # this server's own Mods folder
    return None


# --------------------------------------------------------------------------- #
# AMX Mod X (Half-Life engine games): addons/amxmodx/configs/plugins.ini
# --------------------------------------------------------------------------- #
def amxx_plugins(srv, folder, profile) -> Optional[str]:
    ini = os.path.join(os.path.dirname(folder), "configs", "plugins.ini")
    names = _mods_on(folder, lambda n: n.lower().endswith(".amxx"))
    lines = _read_lines(ini)
    listed = {l.split(";")[0].strip().split()[0].lower() for l in lines if l.split(";")[0].strip()}
    tofu = set(n.lower() for n in names)
    block_old = []
    in_block = False
    for l in lines:
        if l.strip() == BEGIN.replace("#", ";", 1):
            in_block = True
        elif l.strip() == END.replace("#", ";", 1):
            in_block = False
        elif in_block:
            block_old.append(l.strip().lower())
    listed -= set(block_old)
    body = [n for n in names if n.lower() not in listed]
    _write_lines(ini, _replace_block(lines, body, BEGIN.replace("#", ";", 1), END.replace("#", ";", 1)))
    if not os.path.isdir(os.path.join(os.path.dirname(folder), "dlls")) and tofu:
        return ("AMX Mod X itself isn't installed in this server yet - add the AMX Mod X and Metamod "
                "zips here first (Tofu unpacks them into the game folder), then the plugins load.")
    return None


# --------------------------------------------------------------------------- #
# Counter-Strike 2: Metamod has to be the first Game path in game/csgo/gameinfo.gi
# --------------------------------------------------------------------------- #
CS2_LINE = "Game\tcsgo/addons/metamod"


def cs2_gameinfo(srv, folder=None, profile=None) -> Optional[str]:
    """Adds Metamod's line when Metamod is installed. CS2 updates put the file back, so
    Tofu also runs this before every start."""
    d = srv.get("directory") or ""
    csgo = os.path.join(d, "game", "csgo")
    gi = os.path.join(csgo, "gameinfo.gi")
    if not os.path.isdir(os.path.join(csgo, "addons", "metamod")) or not os.path.isfile(gi):
        return None
    with open(gi, encoding="utf-8", errors="replace", newline="") as f:
        text = f.read()
    if re.search(r"(?im)^\s*Game\s+csgo/addons/metamod\s*$", text):
        return None
    m = re.search(r"(?im)^(\s*)Game_LowViolence\s+csgo_lv[^\n]*\n", text)
    if not m:
        m2 = re.search(r"(?is)SearchPaths\s*\{[^\n]*\n", text)
        if not m2:
            return "Metamod is installed, but Tofu couldn't find where to add it in gameinfo.gi."
        at, indent = m2.end(), "\t\t\t"
    else:
        at, indent = m.end(), m.group(1).lstrip("\r\n") or "\t\t\t"
    nl = "\r\n" if "\r\n" in text else "\n"
    text = text[:at] + indent + CS2_LINE + nl + text[at:]
    safe_write.backup(gi)
    with open(gi, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    return None


WRITERS = {"fivem_cfg": fivem_cfg, "altv_toml": altv_toml, "luanti_worldmt": luanti_worldmt,
           "mta_conf": mta_conf, "factorio_modlist": factorio_modlist, "tmod_enabled": tmod_enabled,
           "amxx_plugins": amxx_plugins, "cs2_gameinfo": cs2_gameinfo}


def write(name: str, srv: dict, folder: str, profile: dict) -> Optional[str]:
    fn = WRITERS.get(name)
    return fn(srv, folder, profile) if fn else None
