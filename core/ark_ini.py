"""Read and write ARK's Game.ini overrides without touching anything else in the file.

ARK keeps creature spawn rules and loot tables in Game.ini under
[/script/shootergame.shootergamemode] as Unreal "struct" lines, e.g.

    NPCReplacements=(FromClassName="Raptor_Character_BP_C",ToClassName="")
    ConfigOverrideSupplyCrateItems=(SupplyCrateClassString="SupplyCrate_Level03_C",...,ItemSets=(...))

parse_struct()/dump_struct() turn those into Python dicts/lists and back. The
friendly models used by the panels:

* spawn rules: [{"from": cls, "to": cls_or_""}]  ("" = never spawns)
* loot: crates with item sets, entries and items (see the loot section below).
  Keys Tofu doesn't edit are kept and written back as they were; a line Tofu
  can't read at all comes back as {"crate", "advanced": True, "raw": text} and
  is written back unchanged unless the panel replaces it.

Everything else in the file - other sections, other keys, comments, order - stays
exactly as it was, and a .bak copy is written before each save.
"""

from __future__ import annotations

import os
import re
import shutil
from typing import Dict, List, Optional, Tuple
from core import safe_write

SECTION = "/script/shootergame.shootergamemode"
REL = os.path.join("ShooterGame", "Saved", "Config", "WindowsServer", "Game.ini")
GUS_REL = os.path.join("ShooterGame", "Saved", "Config", "WindowsServer", "GameUserSettings.ini")
SPAWN_KEY = "NPCReplacements"
LOOT_KEY = "ConfigOverrideSupplyCrateItems"
STACK_KEY = "ConfigOverrideItemMaxQuantity"
NUM_KEYS = ("SupplyCrateLootQualityMultiplier", "FishingLootQualityMultiplier")


def game_ini(directory: str) -> str:
    return os.path.join(directory or "", REL)


def gus_ini(directory: str) -> str:
    return os.path.join(directory or "", GUS_REL)


# --------------------------------------------------------------------------- #
# Unreal struct text <-> python
# --------------------------------------------------------------------------- #
class _Parser:
    def __init__(self, text: str):
        self.s = text
        self.i = 0

    def ws(self):
        while self.i < len(self.s) and self.s[self.i] in " \t\r\n":
            self.i += 1

    def peek(self):
        self.ws()
        return self.s[self.i] if self.i < len(self.s) else ""

    def value(self):
        c = self.peek()
        if c == "(":
            return self.group()
        if c == '"':
            return self.string()
        return self.bare()

    def string(self):
        self.i += 1
        out = []
        while self.i < len(self.s) and self.s[self.i] != '"':
            out.append(self.s[self.i])
            self.i += 1
        self.i += 1
        return Quoted("".join(out))

    def bare(self):
        start = self.i
        depth = 0
        while self.i < len(self.s):
            ch = self.s[self.i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                if depth == 0:
                    break
                depth -= 1
            elif ch == "," and depth == 0:
                break
            self.i += 1
        return self.s[start:self.i].strip()

    def group(self):
        """(A=1,B=2) -> dict, (x,y) / ((..),(..)) -> list, () -> []."""
        self.i += 1
        items, named = [], None
        while True:
            c = self.peek()
            if c == ")":
                self.i += 1
                break
            if c == "":
                break
            m = re.match(r"([A-Za-z_][\w]*(?:\[\d+\])?)\s*=", self.s[self.i:])
            if m:
                key = m.group(1)
                self.i += m.end()
                val = self.value()
                named = named if named is not None else []
                named.append((key, val))
            else:
                items.append(self.value())
            if self.peek() == ",":
                self.i += 1
        if named is not None and not items:
            return Struct(named)
        return items


class Quoted(str):
    """A value that was written in double quotes."""


class Struct(list):
    """Ordered (key, value) pairs - keeps order and repeated keys."""

    def get(self, key, default=None):
        for k, v in self:
            if k.lower() == key.lower():
                return v
        return default

    def set(self, key, value):
        for n, (k, _v) in enumerate(self):
            if k.lower() == key.lower():
                self[n] = (k, value)
                return
        self.append((key, value))


def parse_struct(text: str):
    p = _Parser((text or "").strip())
    if p.peek() != "(":
        return p.value()
    return p.group()


def dump_struct(v) -> str:
    if isinstance(v, Struct):
        return "(" + ",".join("%s=%s" % (k, dump_struct(x)) for k, x in v) + ")"
    if isinstance(v, dict):
        return "(" + ",".join("%s=%s" % (k, dump_struct(x)) for k, x in v.items()) + ")"
    if isinstance(v, list):
        return "(" + ",".join(dump_struct(x) for x in v) + ")"
    if isinstance(v, _Raw):
        return str(v)
    if isinstance(v, Quoted):
        return '"%s"' % v.replace('"', "")
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return ("%.4f" % v).rstrip("0").rstrip(".") if v != int(v) else "%.1f" % v
    return str(v)


# --------------------------------------------------------------------------- #
# file access (section-aware, keeps everything else)
# --------------------------------------------------------------------------- #
def _read(path: str) -> List[str]:
    from core import text_codec
    return text_codec.read(path)[0].splitlines()      # UTF-16 (ARK writes that too) or UTF-8


def _section_bounds(lines: List[str], section: str) -> Optional[Tuple[int, int]]:
    start = None
    for n, line in enumerate(lines):
        s = line.strip()
        if s.startswith("[") and s.endswith("]"):
            if start is not None:
                return start, n
            if s[1:-1].strip().lower() == section.lower():
                start = n
    return (start, len(lines)) if start is not None else None


def _fold_duplicates(lines: List[str], section: str) -> List[str]:
    """ARK reads every copy of a section, so a file that has [ShooterGameMode] twice (a hand
    edit or another tool) keeps the old lines of the second copy in force. Move them into
    the first copy, so a change replaces them all."""
    heads = [n for n, line in enumerate(lines)
             if line.strip().startswith("[") and line.strip().endswith("]")]
    same = [n for n in heads if lines[n].strip()[1:-1].strip().lower() == section.lower()]
    if len(same) < 2:
        return lines
    def body(h):
        nxt = next((n for n in heads if n > h), len(lines))
        return h, nxt
    first_start, first_end = body(same[0])
    extra, drop = [], set()
    for h in same[1:]:
        a, b = body(h)
        extra += [ln for ln in lines[a + 1:b] if ln.strip()]
        drop.update(range(a, b))
    out = []
    for n, line in enumerate(lines):
        if n == first_end:
            out.extend(extra)
        if n in drop:
            continue
        out.append(line)
    if first_end >= len(lines):
        out.extend(extra)
    return out


def _bare(k: str):
    """(prefix, key) for an Unreal ini key: "+NPCReplacements" adds to a list, ".Key" adds even a
    repeat, "-Key" takes a value out. Tofu reads "+" and "." lines like plain ones."""
    k = k.strip()
    if k[:1] in "+.-" and len(k) > 1:
        return k[0], k[1:].strip()
    return "", k


def read_key(path: str, key: str, section: str = SECTION) -> List[str]:
    lines = _fold_duplicates(_read(path), section)
    b = _section_bounds(lines, section)
    if not b:
        return []
    out = []
    for line in lines[b[0] + 1:b[1]]:
        k, sep, v = line.partition("=")
        pre, bare = _bare(k)
        if sep and pre != "-" and bare.lower() == _bare(key)[1].lower():
            out.append(v.strip())
    return out


def write_keys(path: str, values: Dict[str, Optional[List[str]]], section: str = SECTION):
    """Replace every line of each key with the given values (None/[] removes the key).
    New lines go where the key used to be, else at the end of the section."""
    lines = _fold_duplicates(_read(path), section)
    b = _section_bounds(lines, section)
    if not b:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("[%s]" % section)
        b = (len(lines) - 1, len(lines))
    start, end = b
    body = lines[start + 1:end]
    wanted = {_bare(k)[1].lower(): (k, v or []) for k, v in values.items()}
    out, placed = [], set()
    for line in body:
        k, sep, _v = line.partition("=")
        lk = _bare(k)[1].lower()           # "+Key=", ".Key=" and "-Key=" lines are replaced too
        if sep and lk in wanted:
            if lk not in placed:
                placed.add(lk)
                name, vals = wanted[lk]
                out.extend("%s=%s" % (name, v) for v in vals)
            continue
        out.append(line)
    # trailing blank lines stay at the end of the section
    tail = []
    while out and not out[-1].strip():
        tail.insert(0, out.pop())
    for lk, (name, vals) in wanted.items():
        if lk not in placed:
            out.extend("%s=%s" % (name, v) for v in vals)
    new = lines[:start + 1] + out + tail + lines[end:]
    from core import text_codec
    enc = text_codec.encoding_of(path)          # the file keeps its encoding (ARK may use UTF-16)
    if os.path.isfile(path):
        safe_write.backup(path)
    else:
        os.makedirs(os.path.dirname(path), exist_ok=True)
    nl = "\r\n" if os.name == "nt" else "\n"
    safe_write.write_bytes(path, text_codec.encode(nl.join(new) + nl, enc))


# --------------------------------------------------------------------------- #
# creature spawns
# --------------------------------------------------------------------------- #
def read_spawns(path: str) -> List[dict]:
    out = []
    for raw in read_key(path, SPAWN_KEY):
        st = parse_struct(raw)
        if isinstance(st, Struct) and st.get("FromClassName"):
            out.append({"from": str(st.get("FromClassName")), "to": str(st.get("ToClassName") or "")})
    return out


def spawn_lines(rules: List[dict]) -> List[str]:
    seen, out = set(), []
    for r in rules:
        f = _cls(r.get("from"))
        if not f or f.lower() in seen:
            continue
        seen.add(f.lower())
        out.append(dump_struct(Struct([("FromClassName", Quoted(f)), ("ToClassName", Quoted(_cls(r.get("to"), True)))])))
    return out


def _cls(v, allow_empty=False) -> str:
    s = re.sub(r"[^\w\-./]", "", str(v or ""))[:200]
    if not s and not allow_empty:
        return ""
    return s


# --------------------------------------------------------------------------- #
# loot tables
# --------------------------------------------------------------------------- #
# The friendly model (everything ARK's ConfigOverrideSupplyCrateItems can say):
#
#   {"crate", "mode": "add"|"replace", "sets_min", "sets_max", "no_repeat_sets",
#    "sets": [{"name", "weight", "picks_min", "picks_max", "no_repeat",
#              "entries": [{"items": [{"cls", "weight"}], "weight",
#                           "qty_min", "qty_max", "quality_min", "quality_max",
#                           "blueprint"}]}]}
#
# Keys Tofu doesn't edit (NumItemsPower, ItemStatClampsMultiplier, ItemSetOverride...)
# ride along in "keep" at each level and are written back exactly as they were, so a
# table made in another tool survives a save in Tofu. The older one-set shape
# ({"picks_min", "picks_max", "items": [{"cls", ...}]}) is still accepted on save.
_CRATE_KEYS = ("SupplyCrateClassString", "MinItemSets", "MaxItemSets", "bSetsRandomWithoutReplacement",
               "bAppendItemSets", "ItemSets")
_SET_KEYS = ("SetName", "MinNumItems", "MaxNumItems", "SetWeight", "bItemsRandomWithoutReplacement",
             "ItemEntries")
_ENTRY_KEYS = ("EntryWeight", "ItemClassStrings", "ItemsWeights", "MinQuantity", "MaxQuantity", "MinQuality",
               "MaxQuality", "bForceBlueprint", "ChanceToBeBlueprintOverride")
# ways a struct can still describe the items without ItemClassStrings
_ITEM_FALLBACKS = ("itemsclasses", "itemsetoverride")


def _num(v, default=0.0) -> float:
    try:
        return float(str(v).strip().strip('"'))
    except (TypeError, ValueError):
        return default


def _truth(v) -> bool:
    return str(v).strip().strip('"').lower() in ("true", "1")


def _keep(st: "Struct", known) -> List[list]:
    low = {k.lower() for k in known}
    return [[k, dump_struct(v)] for k, v in st if k.lower() not in low]


def _kept(pairs) -> List[tuple]:
    out = []
    for p in pairs or []:
        try:
            k, raw = p[0], p[1]
        except (TypeError, IndexError, KeyError):
            continue
        if re.match(r"^[A-Za-z_]\w*(\[\d+\])?$", str(k)):
            out.append((str(k), _Raw(str(raw))))
    return out


class _Raw(str):
    """Text written back exactly as it was read."""


def _has_fallback(keep) -> bool:
    return any(str(k).lower() in _ITEM_FALLBACKS for k, _v in (keep or []))


def _entry_from(e: "Struct") -> Optional[dict]:
    classes = e.get("ItemClassStrings")
    classes = classes if isinstance(classes, list) else ([] if classes in (None, "") else [classes])
    if any(isinstance(c, (list, Struct)) for c in classes):
        return None
    weights = e.get("ItemsWeights")
    weights = weights if isinstance(weights, list) else []
    items = [{"cls": str(c), "weight": _num(weights[n], 1.0) if n < len(weights) else 1.0}
             for n, c in enumerate(classes) if str(c)]
    bp = e.get("ChanceToBeBlueprintOverride")
    return {"items": items, "weight": _num(e.get("EntryWeight"), 1.0),
            "qty_min": _num(e.get("MinQuantity"), 1), "qty_max": _num(e.get("MaxQuantity"), 1),
            "quality_min": _num(e.get("MinQuality"), 0), "quality_max": _num(e.get("MaxQuality"), 0),
            "blueprint": 1.0 if _truth(e.get("bForceBlueprint")) else _num(bp, 0.0),
            "keep": _keep(e, _ENTRY_KEYS)}


def _set_from(s: "Struct") -> Optional[dict]:
    entries = []
    raw_entries = s.get("ItemEntries")
    for e in raw_entries if isinstance(raw_entries, list) else []:
        if not isinstance(e, Struct):
            return None
        got = _entry_from(e)
        if got is None:
            return None
        entries.append(got)
    lo = int(_num(s.get("MinNumItems"), 1))
    return {"name": str(s.get("SetName") or ""), "weight": _num(s.get("SetWeight"), 1.0),
            "picks_min": lo, "picks_max": int(_num(s.get("MaxNumItems"), lo)),
            "no_repeat": _truth(s.get("bItemsRandomWithoutReplacement", True)),
            "entries": entries, "keep": _keep(s, _SET_KEYS)}


def loot_from_struct(raw: str) -> dict:
    st = parse_struct(raw)
    crate = str(st.get("SupplyCrateClassString") or "") if isinstance(st, Struct) else ""
    adv = {"crate": crate, "advanced": True, "raw": raw}
    if not isinstance(st, Struct) or not crate:
        return adv
    raw_sets = st.get("ItemSets")
    raw_sets = raw_sets if isinstance(raw_sets, list) else []
    sets = []
    for s in raw_sets:
        if not isinstance(s, Struct):
            return adv
        got = _set_from(s)
        if got is None:
            return adv
        sets.append(got)
    lo = int(_num(st.get("MinItemSets"), 1))
    return {"crate": crate, "mode": "add" if _truth(st.get("bAppendItemSets")) else "replace",
            "sets_min": lo, "sets_max": int(_num(st.get("MaxItemSets"), lo)),
            "no_repeat_sets": _truth(st.get("bSetsRandomWithoutReplacement", True)),
            "sets": sets, "keep": _keep(st, _CRATE_KEYS)}


def _sets_of(r: dict) -> List[dict]:
    """New shape as is; the older one-set shape turned into it."""
    if isinstance(r.get("sets"), list):
        return r["sets"]
    entries = []
    for i in r.get("items") or []:
        e = dict(i)
        e["items"] = [{"cls": i.get("cls"), "weight": 1.0}]
        entries.append(e)
    return [{"name": "Tofu", "weight": 1.0, "picks_min": r.get("picks_min", 1), "picks_max": r.get("picks_max", 1),
             "no_repeat": True, "entries": entries}]


def _entry_struct(e: dict, where: str) -> Optional["Struct"]:
    keep = _kept(e.get("keep"))
    items = [(_cls(i.get("cls")), max(0.0, _num(i.get("weight"), 1.0))) for i in (e.get("items") or [])
             if isinstance(i, dict)]
    items = [(c, w) for c, w in items if c]
    if not items and not _has_fallback(keep):
        return None                       # an empty row in the editor
    qmin = max(1.0, _num(e.get("qty_min"), 1))
    qmax = max(qmin, _num(e.get("qty_max"), qmin))
    lmin = max(0.0, _num(e.get("quality_min"), 0))
    lmax = max(lmin, _num(e.get("quality_max"), lmin))
    bp = min(1.0, max(0.0, _num(e.get("blueprint"), 0)))
    out = Struct([("EntryWeight", max(0.0001, _num(e.get("weight"), 1.0)))])
    if items:
        out.append(("ItemClassStrings", [Quoted(c) for c, _w in items]))
        out.append(("ItemsWeights", [(1.0 if w is None or w == "" else float(w)) for _c, w in items]))
    out.extend([("MinQuantity", qmin), ("MaxQuantity", qmax), ("MinQuality", lmin), ("MaxQuality", lmax),
                ("bForceBlueprint", bp >= 1.0), ("ChanceToBeBlueprintOverride", bp)])
    out.extend(keep)
    return out


def loot_to_struct(r: dict) -> str:
    if r.get("advanced"):
        return str(r.get("raw") or "")
    crate = _cls(r.get("crate"))
    if not crate:
        raise ValueError("Pick a crate")
    name = r.get("crate_name") or crate
    sets = []
    for n, s in enumerate(_sets_of(r), start=1):
        if not isinstance(s, dict):
            continue
        where = "%s, item set %d" % (name, n)
        entries = [x for x in (_entry_struct(e, where) for e in s.get("entries") or s.get("items") or []
                               if isinstance(e, dict)) if x is not None]
        keep = _kept(s.get("keep"))
        if not entries and not _has_fallback(keep):
            continue
        lo = max(0, int(_num(s.get("picks_min"), 1)))
        hi = max(lo, 1, int(_num(s.get("picks_max"), lo)))
        st = Struct([("SetName", Quoted(re.sub(r'["()]', "", str(s.get("name") or "Tofu"))[:60] or "Tofu")),
                     ("MinNumItems", float(lo)), ("MaxNumItems", float(hi)),
                     ("SetWeight", max(0.0001, _num(s.get("weight"), 1.0))),
                     ("bItemsRandomWithoutReplacement", bool(s.get("no_repeat", True)))])
        if not any(k.lower() == "numitemspower" for k, _v in keep):
            st.append(("NumItemsPower", 1.0))
        if entries:
            st.append(("ItemEntries", entries))
        st.extend(keep)
        sets.append(st)
    if not sets:
        raise ValueError("Add at least one item to %s" % name)
    lo = max(0, int(_num(r.get("sets_min"), 1)))
    hi = max(lo, 1, int(_num(r.get("sets_max"), lo)))
    keep = _kept(r.get("keep"))
    st = Struct([("SupplyCrateClassString", Quoted(crate)), ("MinItemSets", float(lo)), ("MaxItemSets", float(hi))])
    if not any(k.lower() == "numitemsetspower" for k, _v in keep):
        st.append(("NumItemSetsPower", 1.0))
    st.append(("bSetsRandomWithoutReplacement", bool(r.get("no_repeat_sets", True))))
    if r.get("mode") == "add":
        st.append(("bAppendItemSets", True))
    st.append(("ItemSets", sets))
    st.extend(keep)
    return dump_struct(st)


def loot_lines_from_text(text: str) -> List[dict]:
    """Crates from pasted Game.ini text (lines from another tool or a guide).
    Accepts whole lines (ConfigOverrideSupplyCrateItems=(...)) or just the (...) part."""
    out = []
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s.startswith((";", "#", "[")):
            continue
        m = re.match(r"^\+?ConfigOverrideSupplyCrateItems\s*=\s*(.*)$", s, re.I)
        if m:
            s = m.group(1).strip()
        elif "=" in s.split("(", 1)[0]:
            continue                         # some other setting
        if not s.startswith("("):
            continue
        r = loot_from_struct(s)
        if r.get("crate"):
            out.append(r)
    if not out:
        raise ValueError("No loot lines found - paste lines that start with ConfigOverrideSupplyCrateItems=")
    return out


def loot_odds(r: dict, runs: int = 3000, seed: int = 7) -> List[dict]:
    """About how often each item comes out of one opening of the crate (the sets Tofu
    writes - in Add mode the crate's normal loot comes on top). Simulated the way ARK
    picks: a number of sets, sets by weight, items per set, entries by weight, then one
    class of the entry by its weight."""
    import random
    rnd = random.Random(seed)
    sets = []
    for s in _sets_of(r):
        entries = []
        for e in s.get("entries") or []:
            items = [(i.get("cls"), max(0.0, _num(i.get("weight"), 1.0))) for i in e.get("items") or [] if i.get("cls")]
            if items:
                entries.append((max(0.0001, _num(e.get("weight"), 1.0)), items,
                                max(1.0, _num(e.get("qty_min"), 1)),
                                max(_num(e.get("qty_min"), 1), _num(e.get("qty_max"), 1))))
        if entries:
            lo = max(0, int(_num(s.get("picks_min"), 1)))
            sets.append((max(0.0001, _num(s.get("weight"), 1.0)), lo, max(lo, int(_num(s.get("picks_max"), lo))),
                         bool(s.get("no_repeat", True)), entries))
    if not sets:
        return []
    lo = max(0, int(_num(r.get("sets_min"), 1)))
    hi = max(lo, int(_num(r.get("sets_max"), lo)))
    no_rep_sets = bool(r.get("no_repeat_sets", True))

    def pick(pool):
        total = sum(p[0] for p in pool)
        x = rnd.random() * total
        for n, p in enumerate(pool):
            x -= p[0]
            if x <= 0:
                return n
        return len(pool) - 1

    seen: Dict[str, int] = {}
    amount: Dict[str, float] = {}
    for _ in range(max(1, int(runs))):
        got: Dict[str, float] = {}
        pool = list(sets)
        for _s in range(rnd.randint(lo, hi)):
            if not pool:
                break
            n = pick(pool)
            _w, plo, phi, no_rep, entries = pool[n]
            if no_rep_sets:
                pool.pop(n)
            epool = list(entries)
            for _i in range(rnd.randint(plo, phi)):
                if not epool:
                    break
                k = pick(epool)
                _ew, items, qlo, qhi = epool[k]
                if no_rep:
                    epool.pop(k)
                total = sum(w for _c, w in items) or 1.0
                x = rnd.random() * total
                cls = items[-1][0]
                for c, w in items:
                    x -= w
                    if x <= 0:
                        cls = c
                        break
                got[cls] = got.get(cls, 0.0) + round(rnd.uniform(qlo, qhi))
        for c, q in got.items():
            seen[c] = seen.get(c, 0) + 1
            amount[c] = amount.get(c, 0.0) + q
    runs = max(1, int(runs))
    out = [{"cls": c, "chance": round(100.0 * n / runs, 1), "avg_amount": round(amount[c] / n, 1)}
           for c, n in seen.items()]
    out.sort(key=lambda x: -x["chance"])
    return out


# --------------------------------------------------------------------------- #
# stack sizes
# --------------------------------------------------------------------------- #
def read_stacks(path: str) -> List[dict]:
    """[{"cls", "max", "ignore_multiplier"}] from ConfigOverrideItemMaxQuantity lines."""
    out = []
    for raw in read_key(path, STACK_KEY):
        st = parse_struct(raw)
        if not isinstance(st, Struct) or not st.get("ItemClassString"):
            continue
        q = st.get("Quantity")
        q = q if isinstance(q, Struct) else Struct()
        out.append({"cls": str(st.get("ItemClassString")), "max": int(_num(q.get("MaxItemQuantity"), 1)),
                    "ignore_multiplier": _truth(q.get("bIgnoreMultiplier", False))})
    return out


def stack_lines(rows: List[dict]) -> List[str]:
    seen, out = set(), []
    for r in rows or []:
        c = _cls(r.get("cls"))
        if not c or c.lower() in seen:
            continue
        n = int(_num(r.get("max"), 0))
        if n < 1 or n > 2147483647:
            raise ValueError("Stack size for %s must be 1 or more" % c)
        seen.add(c.lower())
        out.append(dump_struct(Struct([("ItemClassString", Quoted(c)), ("Quantity", Struct([
            ("MaxItemQuantity", n), ("bIgnoreMultiplier", bool(r.get("ignore_multiplier", True)))]))])))
    return out


def read_loot(path: str) -> List[dict]:
    return [loot_from_struct(raw) for raw in read_key(path, LOOT_KEY)]


def read_numbers(path: str) -> Dict[str, Optional[float]]:
    out = {}
    for k in NUM_KEYS:
        v = read_key(path, k)
        out[k] = _num(v[-1], 1.0) if v else None
    return out


def save(path: str, spawns: Optional[List[dict]] = None, loot: Optional[List[dict]] = None,
         numbers: Optional[Dict[str, Optional[float]]] = None, stacks: Optional[List[dict]] = None):
    vals: Dict[str, Optional[List[str]]] = {}
    if stacks is not None:
        vals[STACK_KEY] = stack_lines(stacks)
    if spawns is not None:
        vals[SPAWN_KEY] = spawn_lines(spawns)
    if loot is not None:
        seen, lines = set(), []
        for r in loot:
            line = loot_to_struct(r)
            c = (r.get("crate") or "").lower()
            if c in seen and not r.get("advanced"):
                raise ValueError("%s is listed twice - put all its items in one entry" % r.get("crate"))
            seen.add(c)
            lines.append(line)
        vals[LOOT_KEY] = lines
    for k, v in (numbers or {}).items():
        if k in NUM_KEYS:
            vals[k] = None if v in (None, "") else [dump_struct(float(v))]
    if vals:
        write_keys(path, vals)
