"""ARK: Survival Ascended cluster setup with a preview.

plan() shows what "Create cluster" / "Add maps" will do before anything is written:
each map's name in the server browser, its own world folder, free ports (checked
against every other server Tofu runs and against ports already busy on this PC),
the mods every map gets, and anything that would stop it working (no server files
in the folder yet, a mod CurseForge doesn't have, a map that already exists).

create() makes the maps from that same plan, so what the preview showed is what
gets written. Adding maps to a cluster that already exists keeps its passwords,
mods and names unless new ones are typed in.
"""

from __future__ import annotations

import os
import re
from typing import Dict, List, Optional

GAME_STEP = 2


def _sm():
    import server_manager
    return server_manager


def available_maps() -> List[dict]:
    sm = _sm()
    out = []
    for friendly, map_id in sm.ARK_MAPS:
        mod = sm.ARK_REFORGE_MODS.get(friendly) or sm.ARK_MAP_MODS.get(map_id) or ""
        out.append({"name": friendly, "map_id": map_id, "mod": mod, "official": not mod})
    return out


def clusters(mgr) -> List[dict]:
    """Clusters Tofu already runs: [{"id", "install", "maps": [friendly...], "mods"}]."""
    seen: Dict[str, dict] = {}
    for s in mgr.load_servers():
        cid = s.get("clusterId")
        if not cid or not s.get("arkMap"):
            continue
        c = seen.setdefault(cid, {"id": cid, "install": s.get("directory") or "", "maps": [],
                                  "mods": (mgr.get_cluster_settings(cid).get("mods") or "")})
        c["maps"].append(s.get("arkFriendly") or s.get("name"))
    return list(seen.values())


def curseforge_names(mgr, ids: List[str]) -> Optional[Dict[str, str]]:
    """{id: name} for the CurseForge mods that exist. None when Tofu can't ask
    (no API key or no answer) - then nothing is reported as missing."""
    ids = [i for i in ids if str(i).isdigit()]
    if not ids:
        return {}
    key = mgr.get_setting("curseforge_api_key", "") or ""
    if not key:
        return None
    try:
        from core.mods_common import http_json
        data = http_json("https://api.curseforge.com/v1/mods", {"modIds": [int(x) for x in ids]},
                         headers={"x-api-key": key}, timeout=20)
    except Exception:
        return None
    # CurseForge answers for every game: a mistyped ID that is some Minecraft mod isn't an ARK mod
    return {str(d.get("id")): d.get("name") or str(d.get("id")) for d in (data or {}).get("data") or []
            if str(d.get("gameId") or ASA_GAME_ID) == str(ASA_GAME_ID)}


ASA_GAME_ID = 83374          # ARK: Survival Ascended on CurseForge


def _mods(text) -> List[str]:
    return [m for m in re.split(r"[,\s;]+", str(text or "")) if m]


def plan(mgr, directory: str, cluster_id: str, maps: List[str], custom_maps: Optional[List[dict]] = None,
         settings: Optional[dict] = None, check_os: bool = True, lookup: bool = True) -> dict:
    from core import port_plan
    sm = _sm()
    settings = dict(settings or {})
    directory = (directory or "").strip()
    cid = re.sub(r"\s+", "", cluster_id or "") or "TofuCluster"
    problems: List[str] = []
    warnings: List[str] = []
    existing = {c["id"]: c for c in clusters(mgr)}
    joining = existing.get(cid)
    if not directory and joining:
        directory = joining["install"]
    if not directory:
        problems.append("Pick the folder the ARK server files are in (or will be downloaded to).")
    elif not os.path.isdir(directory):
        problems.append("That folder doesn't exist yet: %s" % directory)
    exe = os.path.join(directory, "ShooterGame", "Binaries", "Win64", "ArkAscendedServer.exe") if directory else ""
    installed = bool(exe) and os.path.isfile(exe)
    if directory and os.path.isdir(directory) and not installed:
        warnings.append("No ARK server files in that folder yet - use Download / Update first, or the maps "
                        "won't start.")
    if directory and os.path.isdir(directory) and not joining:
        try:
            from core import ark_cluster
            extra = ark_cluster.not_arks(mgr, directory)
        except Exception:
            extra = []
        if extra:
            warnings.append("That folder already holds other games or servers (%s). ARK's files would sit in "
                            "between them. A folder just for ARK is easier to keep apart, for example %s."
                            % (ark_cluster._names(extra, 4), os.path.join(directory, "ARK")))
    if joining and directory and os.path.normcase(os.path.abspath(directory)) != \
            os.path.normcase(os.path.abspath(joining["install"] or directory)):
        warnings.append("Cluster %s already uses %s. New maps in another folder get their own settings; "
                        "Tofu points every map at one shared cluster folder so transfers still work (fix it "
                        "on the Health page)." % (cid, joining["install"]))
    stored = mgr.get_cluster_settings(cid) if joining else {}
    mods = _mods(settings.get("mods")) or _mods(stored.get("mods"))
    names_in = dict(stored.get("serverNames") or {})
    shared_name = str(settings.get("serverName") or "").strip()

    # which maps
    by_name = {m["name"]: m for m in available_maps()}
    rows = []
    servers_here = mgr.load_servers()
    for n, friendly in enumerate(maps or []):
        m = by_name.get(friendly)
        if not m:
            continue
        rows.append({"name": friendly, "map_id": m["map_id"], "map_mod": m["mod"],
                     "index": [x[0] for x in sm.ARK_MAPS].index(friendly)})
    for j, cm in enumerate(custom_maps or []):
        friendly = str(cm.get("name") or "").strip()
        mid = str(cm.get("map_id") or cm.get("id") or "").strip()
        if not friendly or not mid:
            continue
        if not re.match(r"^[\w\-]+$", mid):
            problems.append("Map identifier %r has characters ARK can't use." % mid)
            continue
        rows.append({"name": friendly, "map_id": mid, "map_mod": str(cm.get("mod") or "").strip(),
                     "index": len(sm.ARK_MAPS) + j, "custom": True})
    if not rows:
        problems.append("Pick at least one map.")

    if shared_name:
        for r in rows:
            names_in[r["name"]] = shared_name
    in_cluster = [c for c in (joining or {}).get("maps") or []]
    sessions = sm.ark_session_names(in_cluster + [r["name"] for r in rows if r["name"] not in in_cluster], names_in)

    # ports: free on Tofu's other servers and (optionally) on this PC
    taken = set(port_plan.usage(mgr).keys())
    out_maps = []
    saves = {}
    for s in mgr.load_servers():
        if s.get("arkMap"):                 # any cluster: two clusters in one install would share a save
            from core.ark_cluster import flag
            saves[(os.path.normcase(s.get("directory") or ""), (flag(s.get("launchArgs") or "", "AltSaveDirectoryName")
                                                                 or "").lower())] = s.get("name")
    for r in rows:
        label = sm.ark_server_label(servers_here, cid, r["name"])
        taken_label = label is None
        label = label or ("ARK - " + r["name"])
        row = {"name": r["name"], "server": label, "map_id": r["map_id"], "custom": bool(r.get("custom")),
               "session": sm.ark_session_token(sessions.get(r["name"]) or r["name"]),
               "save_dir": sm.ark_save_dir(r["name"]),
               "mods": ([r["map_mod"]] if r["map_mod"] else []) + mods, "map_mod": r["map_mod"]}
        if taken_label:
            row["skip"] = "Already set up"
            out_maps.append(row)
            continue
        key = (os.path.normcase(directory), row["save_dir"].lower())
        if key in saves:
            row["skip"] = "%s already saves its world in %s" % (saves[key], row["save_dir"])
            out_maps.append(row)
            continue
        saves[key] = label
        game = port_plan._free_block(sm.ARK_BASE_GAME_PORT + r["index"] * GAME_STEP, 1, GAME_STEP, taken, check_os)
        if game is None:
            problems.append("No free game port found for %s." % r["name"])
            continue
        taken.add(game)
        rcon = port_plan._free_block(sm.ARK_BASE_RCON_PORT + r["index"] * 2, 1, 2, taken, check_os)
        if rcon is None:
            problems.append("No free RCON port found for %s." % r["name"])
            continue
        taken.add(rcon)
        query = sm.ARK_BASE_QUERY_PORT + r["index"] * 2       # not used by ASA, kept for old tools
        row.update({"game_port": game, "rcon_port": rcon, "query_port": query,
                    "moved": game != sm.ARK_BASE_GAME_PORT + r["index"] * GAME_STEP})
        out_maps.append(row)

    # mods CurseForge doesn't have stop the map from starting
    mod_names: Dict[str, str] = {}
    if lookup:
        all_ids = sorted({m for r in out_maps for m in r["mods"]})
        found = curseforge_names(mgr, all_ids)
        if found is not None:
            mod_names = found
            missing = [m for m in all_ids if m not in found]
            if missing:
                problems.append("CurseForge has no mod with ID %s - ARK won't start with it. Check the ID (the "
                                "Project ID on the mod's CurseForge page)." % ", ".join(missing))
    new_maps = [r for r in out_maps if not r.get("skip")]
    if rows and not new_maps and not problems:
        problems.append("Every map you picked is already set up.")
    if any(r.get("moved") for r in new_maps):
        warnings.append("Some maps got different ports than usual because other servers already use them - "
                        "forward the ports shown here on your router.")
    pw = str(settings.get("serverPassword") or stored.get("serverPassword") or "")
    apw = str(settings.get("adminPassword") or stored.get("adminPassword") or "")
    if not apw:
        warnings.append("No admin password - you won't be able to use admin commands in game. You can add one "
                        "later in ARK Cluster Settings.")
    for label, v in (("Server password", pw), ("Admin password", apw)):
        if re.search(r'[\s?"]', v):
            problems.append("%s can't contain spaces, ? or quotes - ARK cuts it off there." % label)
    return {"cluster": cid, "joining": bool(joining), "directory": directory, "installed": installed,
            "maps": out_maps, "mods": mods, "mod_names": mod_names, "problems": problems,
            "warnings": warnings, "ok": not problems and bool(new_maps),
            "ports_to_forward": sorted(r["game_port"] for r in new_maps if r.get("game_port"))}


def create(mgr, directory: str, cluster_id: str, maps: List[str], custom_maps: Optional[List[dict]] = None,
           settings: Optional[dict] = None, user: str = "system", check_os: bool = True,
           lookup: bool = True) -> dict:
    p = plan(mgr, directory, cluster_id, maps, custom_maps, settings, check_os=check_os, lookup=lookup)
    if not p["ok"]:
        raise ValueError(" ".join(p["problems"]) or "Nothing to create")
    settings = dict(settings or {})
    shared_name = str(settings.pop("serverName", "") or "").strip()
    names = dict(settings.get("serverNames") or {})
    if shared_name:
        for r in p["maps"]:
            names[r["name"]] = shared_name
    settings["serverNames"] = names
    new = [r for r in p["maps"] if not r.get("skip")]
    ports = {r["name"]: {"game": r["game_port"], "rcon": r["rcon_port"], "query": r["query_port"]} for r in new}
    official = [r["name"] for r in new if not r["custom"]]
    custom = [{"name": r["name"], "map_id": r["map_id"], "mod": r["map_mod"]} for r in new if r["custom"]]
    made = mgr.setup_ark_cluster(p["directory"], p["cluster"], official, settings, custom, ports=ports)
    try:
        mgr._audit("ark_cluster_setup", made[0]["id"] if made else "", user=user, cluster=p["cluster"],
                   maps=[m.get("arkFriendly") for m in made])
    except Exception:
        pass
    note = "Created %d map%s in cluster %s." % (len(made), "" if len(made) == 1 else "s", p["cluster"])
    shared_note = ""
    try:
        # maps in more than one install folder keep uploads apart unless they share one cluster
        # folder; set it now, before anyone uploads, pointing at the first install's own folder so the
        # uploads already made there stay where they are
        from core import ark_cluster
        if made and not mgr.get_cluster_settings(p["cluster"]).get("clusterDir"):
            sc = ark_cluster.scope(mgr, made[0]["id"])
            if len(sc.get("installs") or []) > 1:
                ark_cluster.fix(mgr, made[0]["id"], "cluster_dir", user=user)
                shared_note = (" Every map keeps uploads in %s, so creatures and items move between "
                               "the install folders." % mgr.get_cluster_settings(p["cluster"]).get("clusterDir"))
    except Exception as e:
        print("[WARN] shared cluster folder: %s" % e)
    note += shared_note
    if not p["installed"]:
        note += " Download the ARK server files into the folder before starting them."
    if p["ports_to_forward"]:
        note += " Forward UDP %s on your router so friends can join." % ", ".join(map(str, p["ports_to_forward"]))
    return {"created": [{"id": m["id"], "name": m["name"]} for m in made], "note": note, "plan": p}
