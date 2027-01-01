"""Where games keep their worlds when it isn't inside the server's own folder.

Several popular games save into the Windows user's folders (AppData, Documents,
the user folder itself) unless told otherwise: Valheim, Project Zomboid, Don't Starve
Together, Satisfactory, V Rising, 7 Days to Die, Core Keeper, Sons of the Forest, Space
Engineers, and Terraria run from its own download. Backups only looked inside the
server's folder, so for these a "backup" held the settings but not the world.

paths(srv) lists those places for one server (only ones that exist), following the
launch options that move them (-savedir, -cachedir, -persistentDataPath ...). Where the
folder is shared by every server of that game on the PC, the list names this server's
own world files when the game makes that possible (Valheim, Project Zomboid).
"""

import os
import re
from typing import List

from core.mods_common import appdata, documents_dir, get_arg, rel_or_abs, user_home


def _local_low(*parts) -> str:
    return os.path.join(user_home(), "AppData", "LocalLow", *parts)


def _local(*parts) -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.join(user_home(), "AppData", "Local")
    return os.path.join(base, *parts)


def _valheim(d, args) -> List[str]:
    root = get_arg(args, "savedir")
    root = rel_or_abs(d, root) if root else _local_low("IronGate", "Valheim")
    world = get_arg(args, "world") or "Dedicated"
    out = []
    for sub in ("worlds_local", "worlds"):
        for ext in (".db", ".fwl", ".db.old", ".fwl.old"):
            out.append(os.path.join(root, sub, world + ext))
    out += [os.path.join(root, n) for n in ("adminlist.txt", "bannedlist.txt", "permittedlist.txt")]
    return out


def _zomboid(d, args) -> List[str]:
    root = get_arg(args, "cachedir")
    root = rel_or_abs(d, root) if root else os.path.join(user_home(), "Zomboid")
    name = get_arg(args, "servername") or "servertest"
    out = [os.path.join(root, "Saves", "Multiplayer", name),
           os.path.join(root, "Saves", "Multiplayer", name + "_player"),
           os.path.join(root, "db", name + ".db")]
    out += [os.path.join(root, "Server", name + suffix)
            for suffix in (".ini", "_SandboxVars.lua", "_spawnregions.lua", "_spawnpoints.lua")]
    return out


def _dst(d, args) -> List[str]:
    root = get_arg(args, "persistent_storage_root") or os.path.join(documents_dir(), "Klei")
    return [os.path.join(rel_or_abs(d, root), get_arg(args, "conf_dir") or "DoNotStarveTogether",
                         get_arg(args, "cluster") or "Cluster_1")]


def _satisfactory(d, args) -> List[str]:
    return [_local("FactoryGame", "Saved", "SaveGames", "server")]


def _vrising(d, args) -> List[str]:
    root = get_arg(args, "persistentDataPath")
    root = rel_or_abs(d, root) if root else _local_low("Stunlock Studios", "VRisingServer")
    return [os.path.join(root, "Saves"), os.path.join(root, "Settings")]


def _seven_days(d, args) -> List[str]:
    cfg = get_arg(args, "configfile") or "serverconfig.xml"
    cfg = rel_or_abs(d, cfg)
    folder = None
    user_data = os.path.join(appdata(), "7DaysToDie")
    try:
        with open(cfg, encoding="utf-8", errors="replace") as f:
            text = f.read()
        from core.xml_comments import blank
        text = blank(text)
        m = re.search(r'(?i)<property\s+name="UserDataFolder"\s+value="([^"]+)"', text)
        if m and m.group(1).strip():
            user_data = rel_or_abs(d, m.group(1).strip())
        m = re.search(r'(?i)<property\s+name="SaveGameFolder"\s+value="([^"]+)"', text)
        if m and m.group(1).strip():
            folder = rel_or_abs(d, m.group(1).strip())
    except OSError:
        pass
    saves = folder or os.path.join(user_data, "Saves")
    out = [saves]
    # A random world (GameWorld=RWG) is made once into GeneratedWorlds\<world>; its save in
    # Saves\<world>\ is no use without it. Only the worlds this server has saves for go in.
    gen = os.path.join(user_data, "GeneratedWorlds")
    try:
        for w in sorted(os.listdir(saves)):
            if os.path.isdir(os.path.join(saves, w)) and os.path.isdir(os.path.join(gen, w)):
                out.append(os.path.join(gen, w))
    except OSError:
        pass
    return out


def _core_keeper(d, args) -> List[str]:
    return [_local_low("Pugstorm", "Core Keeper", "DedicatedServer")]


def _sotf(d, args) -> List[str]:
    root = get_arg(args, "userdatapath")
    if root:
        return [rel_or_abs(d, root)]
    return [_local_low("Endnight", "SonsOfTheForestDS")]


def _space_engineers(d, args) -> List[str]:
    root = get_arg(args, "path")
    root = rel_or_abs(d, root) if root else os.path.join(appdata(), "SpaceEngineersDedicated")
    return [os.path.join(root, "Saves"), os.path.join(root, "SpaceEngineers-Dedicated.cfg")]


def _terraria(d, args) -> List[str]:
    if get_arg(args, "world") or get_arg(args, "config"):
        return []         # the world (or a config naming it) is given; a world inside the folder is backed up anyway
    return [os.path.join(documents_dir(), "My Games", "Terraria", "Worlds")]


BY_APP = {
    "896660": _valheim,
    "380870": _zomboid, "108600": _zomboid,
    "343050": _dst,
    "1690800": _satisfactory,
    "1829350": _vrising,
    "294420": _seven_days,
    "1963720": _core_keeper,
    "2465200": _sotf,
    "298740": _space_engineers,
    "105600": _terraria,
}
BY_EXE = {"terrariaserver.exe": _terraria}


def paths(srv: dict) -> List[str]:
    """This server's save places outside its own folder that exist (absolute paths)."""
    app = str(srv.get("appId") or "")
    fn = BY_APP.get(app)
    if fn is None and not app:
        exe = str(srv.get("executable") or "").replace("\\", "/").rsplit("/", 1)[-1].lower()
        fn = BY_EXE.get(exe)
    if fn is None:
        return []
    d = srv.get("directory") or ""
    try:
        found = fn(d, srv.get("launchArgs") or "")
    except Exception:
        return []
    out = []
    for p in found:
        p = os.path.normpath(p)
        if p not in out and os.path.exists(p):
            out.append(p)
    return out
