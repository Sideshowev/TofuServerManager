"""Where creatures live: which maps of an ARK cluster each creature spawns on.

Every map in a cluster loads the same mods (Tofu keeps the -mods list in step), so a
mod creature tamed on one map can be brought to any other. What can differ per map is
whether the creature spawns there in the wild. That gives players a reason to travel:
the creature lives on a few maps, and its tames go everywhere.

ARK has one switch for this: NPCReplacements=(FromClassName="X",ToClassName="") in a
map's Game.ini stops X spawning wild on that map. Game.ini belongs to an install
folder, so two maps can only differ when they run from different install folders
(ARK World > Health gives a map its own). read() shows the grid, save() writes it and
refuses - with the maps named - when two maps that share an install are set apart.

Only "never spawns" rules are written or removed here. A creature replaced by another
one on the Creatures page keeps that rule.
"""

from __future__ import annotations

from typing import Dict, List

from core import ark_ini


def _map_name(s: dict) -> str:
    return str(s.get("name") or s.get("arkFriendly") or s.get("arkMap") or s.get("id"))


def _groups(members: List[dict]) -> List[List[dict]]:
    """Maps grouped by install folder, in cluster order."""
    from core.ark_cluster import _norm, _real
    out: Dict[str, List[dict]] = {}
    for s in members:
        d = s.get("directory") or ""
        # the real place: an install reached through a link or a subst drive is the same Game.ini
        out.setdefault(_real(d) if d else _norm(d), []).append(s)
    return list(out.values())


def read(mgr, server_id: str) -> dict:
    """{"maps": [{"id", "name", "group", "shares_with"}], "creatures": [{"cls", "name", "mod",
    "on": {map id: bool}, "replaced": {map id: name}}], "groups", "can_differ", "note"}"""
    from core import ark_catalog, ark_cluster, ark_modlib
    sc = ark_cluster.scope(mgr, server_id)
    members = sc["members"]
    groups = _groups(members)
    lib = [t for t in ark_modlib.things(mgr, server_id) if t["kind"] == "creature"]
    lib_names = {t["cls"].lower(): t["name"] for t in lib}
    maps, rules_of = [], {}
    for gi, grp in enumerate(groups):
        d = grp[0].get("directory") or ""
        rules = {}
        if d:
            for r in ark_ini.read_spawns(ark_ini.game_ini(d)):
                rules[r["from"].lower()] = r
        for s in grp:
            rules_of[s["id"]] = rules
            maps.append({"id": s["id"], "name": _map_name(s), "group": gi,
                         "shares_with": [_map_name(x) for x in grp if x["id"] != s["id"]]})
    order, seen = [], set()
    for t in lib:
        order.append(t["cls"])
        seen.add(t["cls"].lower())
    for s in members:
        for k, r in rules_of[s["id"]].items():
            if k not in seen:
                seen.add(k)
                order.append(r["from"])

    def name_of(cls):
        return lib_names.get(cls.lower()) or ark_catalog.creature_name(cls)

    creatures = []
    for cls in order:
        on, replaced = {}, {}
        for s in members:
            r = rules_of[s["id"]].get(cls.lower())
            on[s["id"]] = r is None
            if r is not None and r.get("to"):
                replaced[s["id"]] = name_of(r["to"])
        creatures.append({"cls": cls, "name": name_of(cls), "mod": cls.lower() in lib_names,
                          "on": on, "replaced": replaced})
    creatures.sort(key=lambda c: (not c["mod"], c["name"].lower()))
    shared = [g for g in groups if len(g) > 1]
    if len(members) < 2:
        note = "This server isn't in a cluster, so there is only one map to choose."
    elif shared:
        note = ("%s run from one install folder, so creatures spawn the same on them. To set them apart, give a "
                "map its own install folder on the Health page first."
                % "; ".join(" and ".join(_map_name(s) for s in g) for g in shared))
    else:
        note = "Every map has its own install folder, so each one can have its own creatures."
    return {"scope": sc["name"], "cluster": sc["cluster"], "maps": maps, "creatures": creatures,
            "groups": [[s["id"] for s in g] for g in groups], "can_differ": len(groups) > 1, "note": note}


def save(mgr, server_id: str, homes: Dict[str, List[str]], user: str = "system") -> dict:
    """homes = {creature class: [ids of the maps it spawns on]}. Maps of the cluster that
    aren't listed get a "never spawns" rule for it; listed ones lose that rule. Creatures
    not in ``homes`` are left as they are."""
    from core import ark_cluster
    if not isinstance(homes, dict):
        raise ValueError("Bad creature list")
    sc = ark_cluster.scope(mgr, server_id)
    members = sc["members"]
    ids = {s["id"] for s in members}
    want: Dict[str, set] = {}
    for cls, on in homes.items():
        c = ark_ini._cls(cls)
        if not c or c != str(cls):
            raise ValueError("%r isn't a creature class name" % (cls,))
        if not isinstance(on, (list, tuple, set)):
            raise ValueError("Bad map list for %s" % c)
        on = {str(x) for x in on}
        if on - ids:
            raise ValueError("%s lists a map that isn't in this cluster" % c)
        want[c] = on
    if len(want) > 400:
        raise ValueError("Too many creatures in one save")
    groups = _groups(members)
    # maps that share an install can't differ: say which, before anything is written
    clash = []
    for cls, on in want.items():
        for grp in groups:
            vals = {s["id"] in on for s in grp}
            if len(vals) > 1:
                clash.append("%s: %s" % (cls, " and ".join(_map_name(s) for s in grp)))
    if clash:
        raise ValueError("These maps run from one install folder, so a creature spawns on all of them or none: %s. "
                         "Give one of them its own install folder first (ARK World > Health), then set them apart."
                         % "; ".join(clash[:6]))
    ark_cluster._flush_waiting(mgr, sc)
    changed_maps, kept_replaced = [], []
    for grp in groups:
        d = grp[0].get("directory") or ""
        if not d:
            continue
        path = ark_ini.game_ini(d)
        rules = ark_ini.read_spawns(path)
        by = {r["from"].lower(): r for r in rules}
        dirty = False
        for cls, on in want.items():
            spawns_here = grp[0]["id"] in on
            cur = by.get(cls.lower())
            if spawns_here:
                if cur is not None and not cur.get("to"):
                    rules.remove(cur)
                    del by[cls.lower()]
                    dirty = True
                elif cur is not None and cls not in kept_replaced:
                    kept_replaced.append(cls)
            elif cur is None:
                cur = {"from": cls, "to": ""}
                rules.append(cur)
                by[cls.lower()] = cur
                dirty = True
            elif cur.get("to") and cls not in kept_replaced:
                kept_replaced.append(cls)       # replaced by another creature here: that rule stays
        if dirty:
            ark_ini.save(path, spawns=rules)
            changed_maps.extend(_map_name(s) for s in grp)
    mgr._audit("ark_homes", server_id, user=user, creatures=len(want), maps=len(changed_maps))
    nowhere = [c for c, on in want.items() if not on]
    running = [s.get("name") for s in members if _map_name(s) in changed_maps and mgr.is_running(s["id"])]
    if not changed_maps:
        note = "Nothing to change - the maps were already set this way."
    elif running:
        note = "Saved. Restart %s to use it." % ", ".join(running)
    else:
        note = "Saved - used from the next start."
    if changed_maps:
        note += (" Wild ones already out there stay until they die or you wipe wild creatures. Tamed creatures "
                 "aren't touched and can still be brought over from the other maps.")
    if nowhere:
        note += " %s now spawn%s on no map at all." % (", ".join(nowhere[:5]), "s" if len(nowhere) == 1 else "")
    if kept_replaced:
        note += " %s is replaced by another creature on the Creatures page; that rule was kept." % \
                ", ".join(kept_replaced[:5])
    return {"saved": len(want), "changed_maps": changed_maps, "note": note}
