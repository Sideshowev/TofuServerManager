"""The cluster's own list of mod creatures and mod items for ARK.

ARK's spawn rules and loot tables work on class names. Tofu knows the game's own
creatures and items (core/ark_catalog.py), but a mod's class names are only in the
mod. This module keeps one list per cluster (or per stand-alone ARK server) so the
Creatures, Where creatures live and Loot pages can offer them by name:

* parse()  - reads what mod pages and wikis give: blueprint paths, admin spawn
             commands (summon / SpawnDino / GiveItem) or bare class names
* scan()   - best effort: looks through the mod files the server downloaded for
             creature and item blueprints (names only, nothing is run)
* add() / remove() / listing() - the saved list (ark_mod_things.json next to
             Tofu's settings)

Nothing here touches the game's files; the pages that use the list do that.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Dict, List, Optional

KINDS = ("creature", "item")
MAX_THINGS = 800
MAX_SCAN_FILES = 4000
MAX_SCAN_FOUND = 1500
MODS_REL = os.path.join("ShooterGame", "Binaries", "Win64", "ShooterGame", "Mods")

_CLS = re.compile(r"^[A-Za-z][A-Za-z0-9_\-]{2,150}$")
# A blueprint path. ASA mods are plugins, so theirs start at the mod's own mount point
# (Blueprint'/ThornyMod/Dinos/Thorn_Character_BP.Thorn_Character_BP'), not at /Game/.
_PATH = re.compile(r"Blueprint'(/[A-Za-z0-9_\-]+/[^'\"\s|,;)]+)'|(/Game/[^'\"\s|,;)]+)"
                   r"|(?<![\w:/.])(/[A-Za-z][A-Za-z0-9_\-]*/[^'\"\s|,;)]*?[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+)(?=['\"\s|,;)]|$)")
_TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9_\-]{3,150}")
_COMMANDS = {"cheat", "admincheat", "summon", "summontamed", "spawndino", "gmsummon", "giveitem", "giveitemtoplayer",
             "giveitemset", "forcetame", "blueprint", "blueprintgeneratedclass", "scriptcommand"}
_ITEM = re.compile(r"(?i)^PrimalItem")
_CREATURE = re.compile(r"(?i)_Character(_|$)|Character_BP")
_ASSET = re.compile(rb"([A-Za-z][A-Za-z0-9_\-]{3,150})\.uasset")


def kind_of(cls: str) -> Optional[str]:
    """"creature" / "item" when the class name itself says so (ARK's own naming), else None."""
    if _ITEM.search(cls or ""):
        return "item"
    if _CREATURE.search(cls or ""):
        return "creature"
    return None


def class_from_path(path: str) -> str:
    """/Game/Mods/X/Dino_Character_BP.Dino_Character_BP -> Dino_Character_BP_C"""
    tail = (path or "").rstrip("/").rsplit("/", 1)[-1]
    if "." in tail:
        tail = tail.rsplit(".", 1)[-1]
    tail = tail.strip("'\" ")
    if not tail:
        return ""
    return tail if tail.endswith("_C") else tail + "_C"


def _clean_name(text: str) -> str:
    text = re.sub(r"[\x00-\x1f<>]", " ", str(text or ""))
    return re.sub(r"\s+", " ", text).strip(" :=-\t|")[:60]


def _name_before(line: str, start: int) -> str:
    """A label written in front of the code: "Thorny Dragon: /Game/..." or "Thorny Dragon<TAB>cheat summon ...".
    Only text that ends in a separator (: = | or a tab) counts, so a plain command line gives no name."""
    head = re.sub(r"(?i)(blueprintgeneratedclass|blueprint)?\s*['\"]*$", "", line[:start])
    while True:
        m = re.search(r"([A-Za-z]+)\s*[\"']*\s*$", head)
        if m and m.group(1).lower() in _COMMANDS:
            head = head[:m.start()]
            continue
        break
    if not re.search(r"[:=|\t]\s*$", head):
        return ""
    return _clean_name(head)


def parse(text: str, default_kind: Optional[str] = None) -> dict:
    """Read pasted lines. Returns {"found": [{"cls", "kind", "name"}], "skipped": [{"line", "why"}]}.

    Understands, one per line:
      Blueprint'/Game/Mods/Foo/Dinos/Bar_Character_BP.Bar_Character_BP'
      cheat summon Bar_Character_BP_C
      cheat SpawnDino "Blueprint'/Game/Mods/Foo/Bar_Character_BP.Bar_Character_BP'" 500 0 0 150
      cheat giveitem "Blueprint'/Game/Mods/Foo/PrimalItem_Baz.PrimalItem_Baz'" 1 0 0
      PrimalItem_Baz_C            (or without the _C)
      Thorny Dragon: Bar_Character_BP_C      (a name in front is kept)
    default_kind is used when the class name doesn't say whether it's a creature or an item."""
    from core import ark_catalog
    found, skipped, seen = [], [], set()
    if default_kind not in KINDS:
        default_kind = None
    for raw in str(text or "")[:400000].splitlines():
        line = raw.strip()
        if not line or line.startswith(("#", "//", ";")):
            continue
        low = line.lower()
        cls, name, hint = "", "", None
        m = _PATH.search(line)
        if m:
            cls = class_from_path(next(g for g in m.groups() if g))
            name = _name_before(line, m.start())
        else:
            words = [w.strip("\"'(),;") for w in line.split()]
            lows = [w.lower() for w in words]
            if "gfi" in lows:
                skipped.append({"line": line[:120], "why": "GFI codes are shortened names - paste the item's "
                                                           "blueprint path or class name instead"})
                continue
            pick = None
            for i, w in enumerate(words):
                if w.lower() in _COMMANDS or not _TOKEN.fullmatch(w or ""):
                    continue
                if w.endswith("_C") or kind_of(w) or "_" in w:
                    pick = i
                    break
            if pick is None:
                skipped.append({"line": line[:120], "why": "No class name or blueprint path on this line"})
                continue
            cls = words[pick] if words[pick].endswith("_C") else words[pick] + "_C"
            name = _name_before(line, line.find(words[pick]))
        if "summon" in low or "spawndino" in low or "forcetame" in low:
            hint = "creature"
        elif "giveitem" in low:
            hint = "item"
        if not _CLS.match(cls):
            skipped.append({"line": line[:120], "why": "That doesn't look like a class name"})
            continue
        kind = kind_of(cls) or hint or default_kind
        if not kind:
            skipped.append({"line": line[:120], "why": "Can't tell if %s is a creature or an item - add it from "
                                                       "the Creatures or the Loot page" % cls})
            continue
        if cls.lower() in seen:
            continue
        seen.add(cls.lower())
        found.append({"cls": cls, "kind": kind, "name": name or ark_catalog.pretty(cls)})
    return {"found": found, "skipped": skipped}


# --------------------------------------------------------------------------- #
# the saved list
# --------------------------------------------------------------------------- #
def _path(mgr) -> Path:
    return Path(mgr.config_path).parent / "ark_mod_things.json"


def owner(mgr, server_id: str) -> dict:
    """Whose list this is: the server's cluster, or the server itself."""
    from core import ark_cluster
    srv = mgr.get_server(server_id)
    if not srv:
        raise ValueError("Server not found")
    if not ark_cluster.is_ark(srv):
        raise ValueError("This is for ARK servers")
    cid = srv.get("clusterId")
    if cid:
        return {"key": "cluster:" + str(cid), "name": "Cluster " + str(cid), "cluster": cid}
    return {"key": "server:" + str(srv["id"]), "name": srv.get("name") or srv["id"], "cluster": None}


def _load(mgr) -> Dict[str, list]:
    try:
        data = json.loads(_path(mgr).read_text(encoding="utf-8"))
    except Exception:
        return {}
    return {k: v for k, v in data.items() if isinstance(v, list)} if isinstance(data, dict) else {}


def _valid(t) -> Optional[dict]:
    if not isinstance(t, dict):
        return None
    cls = str(t.get("cls") or "").strip()
    kind = t.get("kind") if t.get("kind") in KINDS else kind_of(cls)
    if not _CLS.match(cls) or not kind:
        return None
    from core import ark_catalog
    out = {"cls": cls, "kind": kind, "name": _clean_name(t.get("name")) or ark_catalog.pretty(cls)}
    mod = re.sub(r"[^0-9]", "", str(t.get("mod") or ""))[:12]
    if mod:
        out["mod"] = mod
    return out


def things(mgr, server_id: str, kind: Optional[str] = None) -> List[dict]:
    rows = [t for t in (_valid(x) for x in _load(mgr).get(owner(mgr, server_id)["key"], [])) if t]
    if kind:
        rows = [t for t in rows if t["kind"] == kind]
    return sorted(rows, key=lambda t: (t["kind"], t["name"].lower()))


def listing(mgr, server_id: str) -> dict:
    own = owner(mgr, server_id)
    rows = things(mgr, server_id)
    return {"owner": own["name"], "cluster": own["cluster"], "things": rows,
            "creatures": sum(1 for t in rows if t["kind"] == "creature"),
            "items": sum(1 for t in rows if t["kind"] == "item")}


def names(mgr, server_id: str) -> Dict[str, str]:
    """{class name in lower case: display name} for the saved list (never raises)."""
    try:
        return {t["cls"].lower(): t["name"] for t in things(mgr, server_id)}
    except Exception:
        return {}


def add(mgr, server_id: str, rows: List[dict], user: str = "system") -> dict:
    """Add (or rename) things. A class already in the game's own catalog is skipped."""
    from core import ark_catalog, file_lock
    from core.paths import atomic_write_json
    own = owner(mgr, server_id)
    builtin = {c[1].lower() for c in ark_catalog.CREATURES} | {i[1].lower() for i in ark_catalog.ITEMS}
    added, renamed, known, bad = [], [], [], 0
    with file_lock.held(_path(mgr)):
        data = _load(mgr)
        cur = [t for t in (_valid(x) for x in data.get(own["key"], [])) if t]
        by = {t["cls"].lower(): t for t in cur}
        for r in list(rows or [])[:MAX_THINGS]:
            t = _valid(r)
            if not t:
                bad += 1
                continue
            k = t["cls"].lower()
            if k in builtin:
                known.append(t["cls"])
                continue
            if k in by:
                old = by[k]
                if (old["name"], old["kind"], old.get("mod")) != (t["name"], t["kind"], t.get("mod", old.get("mod"))):
                    old.update(name=t["name"], kind=t["kind"])
                    if t.get("mod"):
                        old["mod"] = t["mod"]
                    renamed.append(t["cls"])
                continue
            if len(cur) >= MAX_THINGS:
                raise ValueError("The list is full (%d). Remove some you don't use first." % MAX_THINGS)
            cur.append(t)
            by[k] = t
            added.append(t["cls"])
        data[own["key"]] = cur
        atomic_write_json(_path(mgr), data, keep_backup=True)
    if added or renamed:
        mgr._audit("ark_mod_things", server_id, user=user, added=len(added), renamed=len(renamed))
    bits = []
    if added:
        bits.append("Added %d" % len(added))
    if renamed:
        bits.append("updated %d" % len(renamed))
    if known:
        bits.append("%d are the game's own and already in the lists" % len(known))
    if bad:
        bits.append("%d couldn't be read" % bad)
    return {"added": added, "renamed": renamed, "known": known, "bad": bad,
            "note": (", ".join(bits) or "Nothing new") + ".", "things": things(mgr, server_id)}


def remove(mgr, server_id: str, classes: List[str], user: str = "system") -> dict:
    """Take things off the list. Spawn rules and loot tables that use them are left alone."""
    from core import file_lock
    from core.paths import atomic_write_json
    own = owner(mgr, server_id)
    gone = {str(c or "").lower() for c in (classes or [])}
    with file_lock.held(_path(mgr)):
        data = _load(mgr)
        cur = [t for t in (_valid(x) for x in data.get(own["key"], [])) if t]
        keep = [t for t in cur if t["cls"].lower() not in gone]
        data[own["key"]] = keep
        atomic_write_json(_path(mgr), data, keep_backup=True)
    n = len(cur) - len(keep)
    if n:
        mgr._audit("ark_mod_things", server_id, user=user, removed=n)
    return {"removed": n, "note": "Removed %d from the list. Spawn rules and loot that use them are unchanged." % n,
            "things": things(mgr, server_id)}


# --------------------------------------------------------------------------- #
# looking through downloaded mod files (best effort)
# --------------------------------------------------------------------------- #
def _mod_of(rel: str) -> str:
    """The mod's CurseForge ID, guessed from the folder it sits in (83374 is ARK's own game ID there)."""
    for part in rel.replace("\\", "/").split("/"):
        m = re.match(r"^(\d{4,12})(?:[_\-]\d+)?$", part)
        if m and m.group(1) != "83374":
            return m.group(1)
    return ""


def assets_in(path: str) -> List[str]:
    """Blueprint asset names inside one mod file: the file's own name for a loose .uasset, or the
    names listed in a .utoc / .pak index (plain text there unless the mod is encrypted)."""
    low = path.lower()
    if low.endswith(".uasset"):
        return [os.path.splitext(os.path.basename(path))[0]]
    if not low.endswith((".utoc", ".pak")):
        return []
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            if size > 16 * 1024 * 1024:           # a big pak: its file list is at the end
                f.seek(size - 16 * 1024 * 1024)
            blob = f.read(16 * 1024 * 1024)
    except OSError:
        return []
    return sorted({m.group(1).decode("ascii", "ignore") for m in _ASSET.finditer(blob)})


def scan_folder(folder: str) -> List[dict]:
    """Creatures and items found under one Mods folder: [{"cls", "kind", "name", "mod"}]."""
    from core import ark_catalog
    out, seen, files = [], set(), 0
    for root, _dirs, names_ in os.walk(folder):
        for fn in names_:
            if not fn.lower().endswith((".uasset", ".utoc", ".pak")):
                continue
            files += 1
            if files > MAX_SCAN_FILES or len(out) >= MAX_SCAN_FOUND:
                return out
            p = os.path.join(root, fn)
            mod = _mod_of(os.path.relpath(p, folder))
            for asset in assets_in(p):
                cls = asset if asset.endswith("_C") else asset + "_C"
                kind = kind_of(cls)
                if not kind or not _CLS.match(cls) or cls.lower() in seen:
                    continue
                seen.add(cls.lower())
                row = {"cls": cls, "kind": kind, "name": ark_catalog.pretty(cls)}
                if mod:
                    row["mod"] = mod
                out.append(row)
    return out


def scan(mgr, server_id: str) -> dict:
    """Look through the mods this server (or its cluster's installs) has downloaded.
    Returns what isn't on the list or in the game's own catalog yet."""
    from core import ark_catalog, ark_cluster
    sc = ark_cluster.scope(mgr, server_id)
    builtin = {c[1].lower() for c in ark_catalog.CREATURES} | {i[1].lower() for i in ark_catalog.ITEMS}
    have = {t["cls"].lower() for t in things(mgr, server_id)}
    looked, found, seen = [], [], set()
    for d in sc["installs"]:
        folder = os.path.join(d, MODS_REL)
        if not os.path.isdir(folder):
            continue
        looked.append(folder)
        for row in scan_folder(folder):
            k = row["cls"].lower()
            if k in seen or k in builtin:
                continue
            seen.add(k)
            row["listed"] = k in have
            found.append(row)
    found.sort(key=lambda r: (r["kind"], r["name"].lower()))
    if not looked:
        note = ("No downloaded mods found yet. ARK downloads a mod the first time a map starts with it - start "
                "the maps once, or paste the spawn codes from the mod's page.")
    elif not found:
        note = ("Tofu couldn't read any creature or item names from the mod files. Paste the spawn codes from "
                "the mod's page instead.")
    else:
        note = ("Found %d in the downloaded mods. Tick the ones you want on your list - some are parts a mod "
                "uses inside (base classes, variants) and aren't meant to be spawned." % len(found))
    return {"found": found, "looked_in": looked, "note": note}
