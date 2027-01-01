"""Put a set of items into many ARK supply drops in one go - made for mod items.

The Loot page edits one drop at a time. This adds one item set (named "Mod items"
unless told otherwise) to every drop picked, with the same amounts, quality and
blueprint chance, and can take it out again. Everything else in each drop's table
is left as it was, and a drop Tofu hasn't touched yet is made in Add mode, so its
normal loot stays.

The lines are written by the same code as the Loot page (core/ark_ini.py), to the
same install folders (core/ark_cluster.save_loot).
"""

from __future__ import annotations

import re
from typing import List, Optional

from core import ark_ini

SET_NAME = "Mod items"
MAX_ITEMS = 60
MAX_CRATES = 80


def _f(v, default, lo, hi) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        x = default
    if x != x:                      # NaN
        x = default
    return min(hi, max(lo, x))


def clean_options(opts: Optional[dict]) -> dict:
    o = dict(opts or {})
    qmin = int(_f(o.get("qty_min"), 1, 1, 100000))
    qmax = int(_f(o.get("qty_max"), qmin, qmin, 100000))
    lmin = _f(o.get("quality_min"), 0, 0, 100)
    lmax = _f(o.get("quality_max"), lmin, lmin, 100)
    pmin = int(_f(o.get("picks_min"), 1, 0, 50))
    pmax = int(_f(o.get("picks_max"), max(1, pmin), max(1, pmin), 50))
    name = re.sub(r'["()=,]', "", str(o.get("set_name") or SET_NAME)).strip()[:60] or SET_NAME
    return {"qty_min": qmin, "qty_max": qmax, "quality_min": lmin, "quality_max": lmax,
            "blueprint": _f(o.get("blueprint"), 0, 0, 1), "picks_min": pmin, "picks_max": pmax,
            "set_weight": _f(o.get("set_weight"), 1, 0.0001, 1000), "set_name": name,
            "keep_existing": bool(o.get("keep_existing", True))}


def _classes(values, what: str, limit: int) -> List[str]:
    out, seen = [], set()
    for v in values or []:
        raw = str((v.get("cls") if isinstance(v, dict) else v) or "").strip()
        if not raw:
            continue
        c = ark_ini._cls(raw)
        if c != raw:
            raise ValueError("%r isn't a class name" % raw[:80])
        if c.lower() not in seen:
            seen.add(c.lower())
            out.append(c)
    if not out:
        raise ValueError("Pick at least one %s" % what)
    if len(out) > limit:
        raise ValueError("Too many %ss at once (%d at most)" % (what, limit))
    return out


def _entry(cls: str, o: dict) -> dict:
    return {"items": [{"cls": cls, "weight": 1.0}], "weight": 1.0, "qty_min": o["qty_min"], "qty_max": o["qty_max"],
            "quality_min": o["quality_min"], "quality_max": o["quality_max"], "blueprint": o["blueprint"]}


def _entry_classes(e: dict) -> List[str]:
    return [str(i.get("cls") or "").lower() for i in (e.get("items") or []) if isinstance(i, dict)]


def merge(loot: List[dict], crates: List[str], items: List[str], opts: Optional[dict] = None) -> dict:
    """Change ``loot`` (the Loot page's model) in place. Returns {"changed": [crate], "skipped": [crate]}."""
    o = clean_options(opts)
    by = {str(r.get("crate") or "").lower(): r for r in loot}
    changed, skipped = [], []
    for crate in crates:
        row = by.get(crate.lower())
        if row is not None and row.get("advanced"):
            skipped.append(crate)           # written by hand in a form Tofu can't edit
            continue
        if row is None:
            row = {"crate": crate, "mode": "add", "sets_min": 1, "sets_max": 1, "no_repeat_sets": True, "sets": []}
            loot.append(row)
            by[crate.lower()] = row
        if not isinstance(row.get("sets"), list):
            row["sets"] = ark_ini._sets_of(row)      # the older one-set shape
            for k in ("items", "picks_min", "picks_max"):
                row.pop(k, None)
        st = next((s for s in row["sets"] if isinstance(s, dict)
                   and str(s.get("name") or "").lower() == o["set_name"].lower()), None)
        if st is None:
            st = {"name": o["set_name"], "no_repeat": True, "entries": []}
            row["sets"].append(st)
        old = [e for e in (st.get("entries") or []) if isinstance(e, dict)] if o["keep_existing"] else []
        have = {c for e in old for c in _entry_classes(e)}
        st["entries"] = old + [_entry(c, o) for c in items if c.lower() not in have]
        st["weight"] = o["set_weight"]
        st["picks_min"] = min(o["picks_min"], len(st["entries"]))
        st["picks_max"] = max(1, min(o["picks_max"], len(st["entries"])))
        changed.append(crate)
    return {"changed": changed, "skipped": skipped, "options": o}


def add_items(mgr, server_id: str, crates, items, opts: Optional[dict] = None, user: str = "system",
              where: str = "all") -> dict:
    """Add the items as one set to every drop in ``crates`` and save."""
    from core import ark_catalog, ark_cluster, ark_modlib
    crates = _classes(crates, "drop", MAX_CRATES)
    items = _classes(items, "item", MAX_ITEMS)
    got = ark_cluster.read_loot(mgr, server_id, where)
    loot = got["loot"]
    res = merge(loot, crates, items, opts)
    if not res["changed"]:
        raise ValueError("None of these drops can be changed here: their tables were written by hand in a form "
                         "Tofu can't edit. Open them on the Loot page.")
    saved = ark_cluster.save_loot(mgr, server_id, loot, user=user, where=where)
    mod_names = ark_modlib.names(mgr, server_id)
    first = next(r for r in loot if str(r.get("crate") or "").lower() == res["changed"][0].lower())
    odds = [x for x in ark_ini.loot_odds(first) if x["cls"].lower() in {i.lower() for i in items}]
    for x in odds:
        x["name"] = mod_names.get(x["cls"].lower()) or ark_catalog.item_name(x["cls"])
    note = "Added %d item%s to %d drop%s. %s" % (len(items), "" if len(items) == 1 else "s", len(res["changed"]),
                                                 "" if len(res["changed"]) == 1 else "s", saved["note"])
    if res["skipped"]:
        note += " Left alone (hand-written tables): %s." % ", ".join(
            ark_catalog.crate_name(c) for c in res["skipped"][:6])
    return {"changed": res["changed"], "skipped": res["skipped"], "note": note,
            "example": {"crate": res["changed"][0], "crate_name": ark_catalog.crate_name(res["changed"][0]),
                        "add_mode": first.get("mode") == "add", "odds": odds}}


def remove_set(mgr, server_id: str, crates=None, set_name: str = SET_NAME, user: str = "system",
               where: str = "all") -> dict:
    """Take the set back out (of the drops given, or of every drop). A drop left with
    nothing of its own goes back to the game's normal loot."""
    from core import ark_cluster
    only = {c.lower() for c in _classes(crates, "drop", MAX_CRATES)} if crates else None
    name = clean_options({"set_name": set_name})["set_name"].lower()
    got = ark_cluster.read_loot(mgr, server_id, where)
    loot, out, touched = got["loot"], [], []
    for row in loot:
        crate = str(row.get("crate") or "")
        if row.get("advanced") or not isinstance(row.get("sets"), list) or (only is not None and crate.lower() not in only):
            out.append(row)
            continue
        keep = [s for s in row["sets"] if not (isinstance(s, dict) and str(s.get("name") or "").lower() == name)]
        if len(keep) == len(row["sets"]):
            out.append(row)
            continue
        touched.append(crate)
        if keep:
            row["sets"] = keep
            out.append(row)
    if not touched:
        return {"changed": [], "note": "No drop has a set called \"%s\"." % set_name}
    saved = ark_cluster.save_loot(mgr, server_id, out, user=user, where=where)
    return {"changed": touched, "note": "Took \"%s\" out of %d drop%s. %s" % (
        set_name, len(touched), "" if len(touched) == 1 else "s", saved["note"])}

