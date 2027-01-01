"""Find game servers that are already installed and add them to Tofu.

scan(root) walks a few folder levels looking for known server programs (from the
game catalog), Steam app manifests, Vintage Story and Minecraft servers.
Desktop-only: the web panel can't scan or add arbitrary folders.

What a found server is called (the person can still change it before adding):
the name another manager gave it, else the name in the server's own settings, else
the game's name - never just the folder's name, which says nothing in Tofu's list.

When the scan comes across the servers.json of an earlier Tofu (or of BaoBun Control
Panel, its old name) it offers the servers on that list as they were: their names,
start options, ports and ARK cluster. That list beats guessing from the files.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Dict, List, Optional

SKIP_DIRS = {"windows", "program files", "program files (x86)", "$recycle.bin", "system volume information",
             "programdata", "appdata", "node_modules", ".git", "steamapps", "logs", "saves", "backups",
             "__pycache__", "mods", "plugins", "bin", "engine", "content", "binaries"}
EXTRA = {
    "vintagestoryserver.exe": ("Vintage Story", "vintage-story"),
    "stratumserver.exe": ("Vintage Story", "vintage-story"),
}


def _catalog():
    from core.game_catalog import GAME_PRESETS
    by_first: Dict[str, List[tuple]] = {}
    for name, p in GAME_PRESETS.items():
        exe = (p.get("executable") or "").replace("\\", "/")
        if not exe or name == "Custom / Other":
            continue
        first = exe.split("/")[0].lower()
        by_first.setdefault(first, []).append((name, p, exe))
    return GAME_PRESETS, by_first


def _manifest_app_ids(d: str) -> List[str]:
    sa = os.path.join(d, "steamapps")
    try:
        return [m.group(1) for f in os.listdir(sa) for m in [re.match(r"appmanifest_(\d+)\.acf$", f)] if m]
    except OSError:
        return []


# Source games all run srcds.exe; the folder with the game's gameinfo.txt says which game it is
SOURCE_GAMES = {"garrysmod": "4020", "tf": "232250", "cstrike": "232330", "dod": "232290", "hl2mp": "232370",
                "left4dead2": "222860", "left4dead": "222840", "csgo": "740", "doi": "462310", "bms": "346680",
                "reactivedrop": "582400", "nmrih": "317670", "hl1mp": "255470"}


def _source_app(d: str, entries: Dict[str, str]) -> str:
    """The app id of the Source game installed in d, or ""."""
    for folder, app_id in SOURCE_GAMES.items():
        real_name = entries.get(folder)
        if real_name is None:
            continue
        if os.path.isfile(os.path.join(d, real_name, "gameinfo.txt")):
            return app_id
    return ""


def _minecraft_program(d: str, entries: Dict[str, str]) -> tuple:
    """(file name, {"mcVersion", "mcLoader"} as far as known) of the program that starts a Minecraft
    server: the mod loader's own, never an installer or the plain game beside it."""
    jars = [n for n in sorted(entries) if n.endswith(".jar") and "installer" not in n]

    # NeoForge or Forge 1.17+
    if "run.bat" in entries:
        try:
            with open(os.path.join(d, entries["run.bat"]), encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            text = ""
        m = re.search(r"(?i)libraries[\\/]net[\\/](neoforged|minecraftforge)[\\/](?:neo)?forge[\\/]"
                      r"([\w.\-]+)[\\/]win_args\.txt", text)
        if m:
            loader_name = m.group(1)
            if loader_name.lower() == "neoforged":
                return (entries["run.bat"], {"mcLoader": "neoforge"})
            # minecraftforge
            version = m.group(2).split("-")[0]
            return (entries["run.bat"], {"mcLoader": "forge", "mcVersion": version})

    # Fabric
    for n in jars:
        m = re.match(r"fabric-server-mc\.([\d.]+)-loader", n)
        if m:
            return (entries[n], {"mcLoader": "fabric", "mcVersion": m.group(1)})
    if "fabric-server-launch.jar" in entries:
        return (entries["fabric-server-launch.jar"], {"mcLoader": "fabric"})

    # Old Forge
    for n in reversed(jars):
        m = re.match(r"forge-(\d+\.\d+(?:\.\d+)?)-", n)
        if m:
            return (entries[n], {"mcLoader": "forge", "mcVersion": m.group(1)})

    # fallback
    if "server.jar" in entries:
        return (entries["server.jar"], {})
    if jars:
        return (entries[jars[0]], {})
    return ("server.jar", {})


def _match_dir(d: str, entries: Dict[str, str], presets, by_first) -> Optional[dict]:
    app_ids = _manifest_app_ids(d)
    hits = []
    for low, real in entries.items():
        for name, p, exe in by_first.get(low, []):
            full = os.path.join(d, *exe.split("/"))
            if os.path.isfile(full):
                hits.append((name, p, full))
    for low, (name, typ) in EXTRA.items():
        if low in entries:
            hits.append((name, presets.get(name) or {"type": typ, "port": 42420}, os.path.join(d, entries[low])))
    if all(full.lower().endswith(".jar") for _n, _p, full in hits):      # nothing, or a Minecraft server.jar
        if "server.properties" in entries and ("eula.txt" in entries or any(e.endswith(".jar") for e in entries)):
            jar, info = _minecraft_program(d, entries)
            p = presets.get("Minecraft (Java)") or {"type": "custom", "port": 25565}
            return {"game": "Minecraft (Java)", "type": p.get("type", "custom"), "appId": None,
                    "executable": os.path.join(d, jar), "port": p.get("port"), "directory": d,
                    **({"settings": info} if info else {})}
    if not hits:
        return None
    # several games share an exe name (srcds.exe): prefer the one the Steam manifest names
    which = app_ids or [_source_app(d, entries)]
    if len(hits) > 1:
        for name, p, full in hits:
            if p.get("appId") and str(p["appId"]) in which:
                hits = [(name, p, full)]
                break
    name, p, full = hits[0]
    ambiguous = len({h[0] for h in hits}) > 1
    return {"game": name if not ambiguous else name + " (or similar)", "type": p.get("type", "steamcmd"),
            "appId": p.get("appId") or (app_ids[0] if app_ids else None), "executable": full,
            "port": p.get("port"), "directory": d, "ambiguous": ambiguous}


# --------------------------------------------------------------------------- #
# names
# --------------------------------------------------------------------------- #
# names a game ships with: they say no more than the game's own name does
STOCK_NAMES = {"my game host", "default palworld server", "my server", "dedicated server", "unnamed server",
               "a minecraft server", "server", "my world", "ark server"}
NAME_MAX = 60


def _tidy_name(v) -> str:
    v = " ".join(v.split()) if isinstance(v, str) else ""
    return v[:NAME_MAX].strip()


def own_name(hit: dict) -> str:
    """The name in the server's own settings ("" when it has none, or only the one the game ships with)."""
    try:
        from core import quick_settings as qs
        srv = {"directory": hit.get("directory") or "", "executable": hit.get("executable") or "",
               "appId": hit.get("appId"), "type": hit.get("type") or "",
               "launchArgs": (hit.get("settings") or {}).get("launchArgs") or "", "name": ""}
        key = qs.game_key(srv)
        if not key:
            return ""
        for _fkey, label, _typ, where in qs.GAMES[key]["fields"]:
            if label == "Server name":
                name = _tidy_name(qs.read_value(srv, where))
                return "" if name.lower() in STOCK_NAMES else name
    except Exception:
        pass
    return ""


def _ark_map_label(hit: dict) -> str:
    """"The Island" for an ARK server whose start options name its map, else ""."""
    if str(hit.get("appId") or "") not in ("2430930", "376030"):
        return ""
    args = (hit.get("settings") or {}).get("launchArgs") or ""
    m = re.match(r"\s*([A-Za-z][A-Za-z0-9_]*)(?=[?\s]|$)", args)
    if not m:
        return ""
    try:
        from server_manager import ARK_MAPS
        friendly = {mid.lower(): name for name, mid in ARK_MAPS}
    except Exception:
        friendly = {}
    mid = m.group(1)
    return friendly.get(mid.lower()) or re.sub(r"_WP$", "", mid).replace("_", " ")


def suggest_name(hit: dict) -> str:
    """What to call a found server in Tofu."""
    if _tidy_name(hit.get("name")):
        return _tidy_name(hit["name"])                      # another manager's own name for it
    own = own_name(hit)
    if own:
        return own
    game = re.sub(r"\s*\(or similar\)$", "", str(hit.get("game") or "")).strip()
    mp = _ark_map_label(hit)
    if mp:
        return _tidy_name("ARK - " + mp)
    return _tidy_name(game) or _tidy_name(os.path.basename(os.path.normpath(hit.get("directory") or ""))) or "Server"


def _name_rows(found: List[dict]) -> None:
    """Give every new row its name; rows that would share one get their folder's name added."""
    rows = [f for f in found if not f.get("already_added") and not f.get("not_recognized")]
    for f in rows:
        f["name"] = suggest_name(f)
    seen: Dict[str, int] = {}
    for f in rows:
        seen[f["name"].lower()] = seen.get(f["name"].lower(), 0) + 1
    for f in rows:
        if seen[f["name"].lower()] > 1 and not f.get("from"):
            folder = os.path.basename(os.path.normpath(f.get("directory") or ""))
            if folder and folder.lower() not in f["name"].lower():
                f["name"] = _tidy_name("%s (%s)" % (f["name"][:NAME_MAX - len(folder) - 3], folder))


# --------------------------------------------------------------------------- #
# the list of an earlier Tofu
# --------------------------------------------------------------------------- #
OLD_LIST = "servers.json"
ARK_FIELDS = {"clusterId": str, "arkMap": str, "arkFriendly": str, "arkMapMod": str, "arkIndex": int,
              "start_bat_name": str}
CLUSTER_KEYS = {"serverPassword": str, "adminPassword": str, "mods": str, "modItems": list, "serverNames": dict,
                "clusterDir": str}


def _key(directory: str, ark_map=None) -> tuple:
    return os.path.normcase(os.path.normpath(directory or "")), str(ark_map or "").lower()


def _key_of(srv: dict) -> tuple:
    """_key of a server in Tofu's list. An ARK server added on its own names its map only in its start options."""
    ark_map = srv.get("arkMap")
    if not ark_map and str(srv.get("appId") or "") in ("2430930", "376030"):
        m = re.match(r"\s*([A-Za-z][A-Za-z0-9_]*)(?=[?\s]|$)", srv.get("launchArgs") or "")
        ark_map = m.group(1) if m else None
    return _key(srv.get("directory"), ark_map)


def _game_of(entry: dict, presets) -> str:
    app = str(entry.get("appId") or "")
    if entry.get("arkMap") or app == "2430930":
        return "ARK: Survival Ascended"
    for name, p in presets.items():
        if app and str(p.get("appId") or "") == app:
            return name
    typ = str(entry.get("type") or "")
    return {"vintage-story": "Vintage Story", "minecraft": "Minecraft (Java)"}.get(typ, "Server")


def old_list(d: str, presets, skip_file: str = "") -> List[dict]:
    """The servers on the servers.json of an earlier Tofu / BaoBun Control Panel in folder d, as rows to
    offer. Only servers whose folder still exists. [] when the file isn't such a list."""
    path = os.path.join(d, OLD_LIST)
    if skip_file and os.path.normcase(os.path.abspath(path)) == os.path.normcase(os.path.abspath(skip_file)):
        return []                                           # this Tofu's own list
    try:
        if os.path.getsize(path) > 8 * 1024 * 1024:
            return []
        with open(path, encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    clusters = {}
    try:
        with open(os.path.join(d, "ark_clusters.json"), encoding="utf-8-sig") as fh:
            raw = json.load(fh)
        clusters = raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        pass
    where = os.path.basename(os.path.normpath(d)) or d
    rows = []
    for e in data:
        if not isinstance(e, dict) or not isinstance(e.get("name"), str) or not isinstance(e.get("directory"), str):
            continue
        folder = e["directory"]
        if not e["name"].strip() or not os.path.isabs(folder) or not os.path.isdir(folder):
            continue
        exe = e.get("executable") if isinstance(e.get("executable"), str) else ""
        row = {"game": _game_of(e, presets), "name": _tidy_name(e["name"]), "directory": os.path.normpath(folder),
               "executable": exe, "type": e.get("type") if isinstance(e.get("type"), str) else "custom",
               "appId": str(e["appId"]) if e.get("appId") else None,
               "port": e.get("port") if isinstance(e.get("port"), int) and not isinstance(e.get("port"), bool) else None,
               "from": "your earlier Tofu list (%s)" % where, "old_list": path,
               "settings": {k: e[k] for k in SETTING_TYPES if k in e}}
        ark = {k: e[k] for k, typ in ARK_FIELDS.items()
               if isinstance(e.get(k), typ) and not isinstance(e.get(k), bool) and e.get(k) != ""}
        if ark.get("arkMap"):
            row["ark"] = ark
            cs = clusters.get(ark.get("clusterId") or "")
            if isinstance(cs, dict):
                row["cluster_settings"] = {k: cs[k] for k, typ in CLUSTER_KEYS.items() if isinstance(cs.get(k), typ)}
        notes = []
        if exe and not os.path.isfile(exe):
            notes.append("Its program wasn't found where the old list has it (%s) - check it in Edit Server." % exe)
        notes.append("Schedules, backup settings and Discord settings aren't on that list: set them again here.")
        row["notes"] = notes
        rows.append(row)
    return rows


def scan(root: str, depth: int = 3, known_dirs=(), limit_seconds: float = 60.0, known_servers=None,
         own_list: str = "") -> List[dict]:
    """Servers found under root. known_dirs: folders already in Tofu. known_servers (the server list)
    lets several ARK maps of one install be told apart; own_list is this Tofu's own servers.json."""
    presets, by_first = _catalog()
    known = {os.path.normcase(os.path.normpath(k)) for k in known_dirs if k}
    known_keys = {_key_of(s) for s in (known_servers or []) if s.get("directory")}
    known |= {k[0] for k in known_keys}
    found, end = [], time.time() + limit_seconds
    listed: List[dict] = []

    def walk(d, level):
        if time.time() > end:
            return
        try:
            names = os.listdir(d)
        except OSError:
            return
        entries = {n.lower(): n for n in names}
        if OLD_LIST in entries:
            listed.extend(old_list(d, presets, own_list))
        from core import import_windowsgsm
        hit = import_windowsgsm.detect(d, presets, by_first, _match_dir) if (
            "configs" in entries or import_windowsgsm.CFG.lower() in entries) else None
        if hit is None:
            hit = _match_dir(d, entries, presets, by_first)
        if hit:
            hit["already_added"] = os.path.normcase(os.path.normpath(hit["directory"])) in known
            if not hit["already_added"]:
                _add_last_launch(hit)
            found.append(hit)
            return   # don't look inside a server for more servers
        if level >= depth:
            return
        for n in sorted(names):
            p = os.path.join(d, n)
            low = n.lower()
            if n.startswith(".") or not os.path.isdir(p) or os.path.islink(p):
                continue
            # Dedicated servers installed with the Steam app live in <library>\steamapps\common;
            # look there (and in Program Files\Steam) without walking the rest of those folders.
            if low == "steamapps":
                walk(os.path.join(p, "common"), level)
                continue
            if low in ("program files", "program files (x86)"):
                lib = os.path.join(p, "Steam", "steamapps", "common")
                if os.path.isdir(lib):
                    walk(lib, level)
                continue
            if low in SKIP_DIRS:
                continue
            walk(p, level + 1)
    walk(root, 0)
    if listed:
        # an earlier Tofu's list says what each folder really is: it replaces what was guessed there
        seen = set()
        rows = []
        for row in listed:
            k = _key(row["directory"], (row.get("ark") or {}).get("arkMap"))
            if k in seen:
                continue
            seen.add(k)
            row["already_added"] = (k in known_keys) if (known_servers is not None and k[1]) else (k[0] in known)
            rows.append(row)
        covered = {k[0] for k in seen}
        found = rows + [f for f in found if os.path.normcase(os.path.normpath(f["directory"])) not in covered]
    _name_rows(found)
    return found


def _add_last_launch(hit: dict) -> None:
    """Fill in how the server was last started (from its own log or newest save) when
    nothing else said - otherwise an ARK server would start with no map, or a new one."""
    st = hit.setdefault("settings", {})
    if st.get("launchArgs"):
        return
    try:
        from core import last_launch
        args, note = last_launch.recover(hit["directory"], str(hit.get("appId") or ""), hit.get("executable") or "")
    except Exception as e:                      # reading old logs must never break a scan
        print(f"[WARN] last launch for {hit.get('directory')}: {e}")
        return
    if not args:
        if not st:
            hit.pop("settings", None)
        return
    st["launchArgs"] = args
    port = last_launch.port_of(args)
    if port and not st.get("port"):
        st["port"] = port
    hit["notes"] = list(hit.get("notes") or []) + [note]


def _vintage_data(entry: dict, others: List[dict]) -> None:
    """Say which data folder an added Vintage Story server uses. Without --dataPath every one on the PC
    runs the single world in AppData, whatever folder Tofu shows."""
    if entry.get("type") != "vintage-story":
        return
    launch_args = entry.get("launchArgs") or ""
    if "--datapath" in launch_args.lower():
        return

    from server_manager import vs_data_path

    own = os.path.join(entry["directory"], "Data")
    shared = os.path.join(os.environ.get("APPDATA") or "", "VintagestoryData") if os.environ.get("APPDATA") else ""

    def used(p: str) -> bool:
        return os.path.isfile(os.path.join(p, "serverconfig.json")) or os.path.isdir(os.path.join(p, "Saves"))

    def same(a: str, b: str) -> bool:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))

    data = ""
    for name in ("Data", "VintageStoryData", "data"):
        candidate = os.path.join(entry["directory"], name)
        if used(candidate):
            data = candidate
            break

    # a server has run there, so that is the owner's world
    if not data and shared and os.path.isfile(os.path.join(shared, "serverconfig.json")):
        if not any(o.get("type") == "vintage-story" and same(vs_data_path(o), shared) for o in others):
            data = shared

    entry["launchArgs"] = ('%s --dataPath "%s"' % (launch_args, data or own)).strip()


def import_servers(mgr, items: List[dict], user: str = "gui") -> List[dict]:
    """Add scanned servers (skips folders that are already in Tofu)."""
    servers = mgr.load_servers()
    known = {os.path.normcase(os.path.normpath(s.get("directory") or "")) for s in servers}
    known_keys = {_key_of(s) for s in servers}
    names = {s.get("name") for s in servers}
    added, extra, clusters = [], {}, {}
    for i, it in enumerate(items):
        d = it["directory"]
        ark = _safe_ark(it.get("ark"))
        key = _key(d, ark.get("arkMap"))
        # several maps of one ARK install share a folder: each map is its own server
        have = key in known_keys if key[1] else key[0] in known
        if it.get("not_recognized") or have or not os.path.isdir(d):
            continue
        base = (_tidy_name(it.get("name")) or suggest_name(it)).strip() or "Server"
        name, n = base, 2
        while name in names:
            name, n = "%s (%d)" % (base, n), n + 1
        entry = {"id": "srv_%d_%d" % (int(time.time() * 1000), i), "name": name, "type": it.get("type") or "custom",
                 "directory": d, "executable": it.get("executable"), "launchArgs": "",
                 "appId": it.get("appId"), "port": it.get("port"), "autoRestart": True, "manualStart": True,
                 "updateBeforeStart": False, "folder": ""}
        entry.update(_safe_settings(it.get("settings")))
        entry.update(ark)
        _vintage_data(entry, servers)
        if ark.get("clusterId") and isinstance(it.get("cluster_settings"), dict):
            clusters.setdefault(ark["clusterId"], it["cluster_settings"])
        extra[entry["id"]] = (it.get("from"), it.get("schedule"))
        servers.append(entry)
        names.add(name)
        known.add(key[0])
        known_keys.add(key)
        added.append(entry)
    if added:
        mgr.save_servers(servers)
        for cid, cs in clusters.items():      # the cluster's shared mods and passwords, unless this Tofu has them
            try:
                if not mgr.get_cluster_settings(cid):
                    mgr._save_cluster_settings(cid, {k: cs[k] for k, typ in CLUSTER_KEYS.items()
                                                     if isinstance(cs.get(k), typ)})
            except Exception as ex:
                print(f"[WARN] cluster settings of {cid} weren't brought over: {ex}")
        for e in added:
            source, sched = extra.get(e["id"], (None, None))
            mgr._audit("server_add", e["id"], user=user, imported=True, **({"source": source} if source else {}))
            if sched:
                try:
                    from core import schedules
                    schedules.save(mgr.config_path.parent, e["id"], dict(sched, kind="restart"), task_id=None)
                except Exception as ex:
                    print(f"[WARN] imported restart schedule for {e['name']}: {ex}")
    return added


def _safe_ark(ark) -> dict:
    """Only the ARK cluster fields, with the right types (a map needs its map id)."""
    out = {}
    for k, typ in ARK_FIELDS.items():
        v = (ark or {}).get(k)
        if isinstance(v, typ) and not isinstance(v, bool) and v != "":
            out[k] = v[:200] if isinstance(v, str) else v
    if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", str(out.get("arkMap") or "")):
        return {}
    if out.get("clusterId"):
        out["clusterId"] = re.sub(r"\s+", "", out["clusterId"])
    return out


SETTING_TYPES = {"mcVersion": str, "mcLoader": str, "port": int, "queryPort": int, "launchArgs": str, "priority": str,
                 "autoRestart": bool, "manualStart": bool, "updateBeforeStart": bool, "autoUpdateWhenEmpty": bool}


def _safe_settings(settings) -> dict:
    """Only the server fields an import may set, with the right types."""
    from core.hosting import PRIORITIES
    out = {}
    for k, v in (settings or {}).items():
        typ = SETTING_TYPES.get(k)
        if typ is None or not isinstance(v, typ) or (typ is int and isinstance(v, bool)):
            continue
        if k == "priority" and v not in PRIORITIES:
            continue
        if typ is int and not 0 < v <= 65535:
            continue
        if k == "launchArgs":
            v = " ".join(v.split())[:2000]
        out[k] = v
    return out
