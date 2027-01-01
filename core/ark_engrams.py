"""ARK engrams and crafting costs: read and write the Game.ini lines behind them.

Engrams (all under [/script/shootergame.shootergamemode] in Game.ini):

    OverrideNamedEngramEntries=(EngramClassName="EngramEntry_Campfire_C",EngramHidden=false,
                                EngramPointsCost=3,EngramLevelRequirement=2,RemoveEngramPreReq=false)
    EngramEntryAutoUnlocks=(EngramClassName="EngramEntry_Campfire_C",LevelToAutoUnlock=2)
    bOnlyAllowSpecifiedEngrams=True     every engram not in the list is hidden
    bAutoUnlockAllEngrams=True          everyone knows every engram straight away
    OverridePlayerLevelEngramPoints=8   one line per player level, in order

The editor works on one row per engram:

    {"cls", "hidden", "level", "points", "remove_prereq", "auto", "keep"}

level/points/auto are None when the game's own value is used. Keys Tofu doesn't
edit ride along in "keep" and are written back as they were. Old index-based
OverrideEngramEntries lines from other tools are left alone.

Crafting costs:

    ConfigOverrideItemCraftingCosts=(ItemClassString="PrimalItem_WeaponBow_C",
        BaseCraftingResourceRequirements=((ResourceItemTypeString="PrimalItemResource_Wood_C",
        BaseResourceRequirement=5.0,bCraftingRequireExactResourceType=false),(...)))

    {"cls", "resources": [{"cls", "amount", "exact"}], "keep"}
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

from core import ark_ini
from core.ark_engram_data import ENGRAMS
from core.ark_ini import Quoted, Struct, dump_struct, parse_struct, read_key, write_keys

ENGRAM_KEY = "OverrideNamedEngramEntries"
AUTO_KEY = "EngramEntryAutoUnlocks"
ONLY_KEY = "bOnlyAllowSpecifiedEngrams"
ALL_KEY = "bAutoUnlockAllEngrams"
POINTS_KEY = "OverridePlayerLevelEngramPoints"
OLD_KEY = "OverrideEngramEntries"
CRAFT_KEY = "ConfigOverrideItemCraftingCosts"

_ENGRAM_FIELDS = ("EngramClassName", "EngramHidden", "EngramPointsCost", "EngramLevelRequirement",
                  "RemoveEngramPreReq")
_RES_FIELDS = ("ResourceItemTypeString", "BaseResourceRequirement", "bCraftingRequireExactResourceType")

MAX_LEVEL = 10000
MAX_POINTS = 1000000
MAX_LEVELS = 3000          # lines of OverridePlayerLevelEngramPoints


# --------------------------------------------------------------------------- #
# catalog
# --------------------------------------------------------------------------- #
_ARMOR = re.compile(r"\b(Boots|Gloves|Gauntlets|Helmet|Hat|Cap|Shirt|Chestpiece|Pants|Leggings|Mask|Flippers|"
                    r"Shield|Goggles|Tank)\b|Hazard Suit|SCUBA")
_WEAPON = re.compile(r"\b(Bullet|Arrow|Ammo|Rifle|Pistol|Shotgun|Bow|Crossbow|Grenade|Launcher|Turret|Sword|Pike|"
                     r"Lance|Spear|Club|Whip|Slingshot|Bola|C4|Flamethrower|Minigun|Missile|Dart|Cannon|Rocket|"
                     r"Harpoon|Boomerang|Prod|Explosive|Bolt|Attachment|Mine|Detonator|Shell|Railgun|Claws|"
                     r"Propellant|Gunpowder|Pod|Trap|Ball|Pitch)\b|^M\.[A-Z]\.[A-Z]\.M\.")
_STRUCT = re.compile(r"\b(Wall|Walls|Foundation|Ceiling|Door|Doorframe|Gate|Gateway|Pillar|Ramp|Stairs|Staircase|"
                     r"Roof|Window|Windowframe|Hatchframe|Trapdoor|Railing|Fence|Ladder|Pipe|Cable|Platform|"
                     r"Catwalk|Elevator|Sign|Billboard|Flag|Outlet|Intersection|Reservoir|Bridge|Cage|"
                     r"Teleporter|Generator|Forcefield|Track)\b")


def group_of(name: str, cls: str, level: int) -> str:
    if "Saddle" in name or "Saddle" in cls or "Meatpack" in name:
        return "Saddles"
    if level == 0 or name.startswith("Tek ") or "_Tek" in cls or cls.startswith("EngramEntry_Tek"):
        return "Tek & boss unlocks"
    if _ARMOR.search(name):
        return "Armor"
    if _WEAPON.search(name):
        return "Weapons & ammo"
    if _STRUCT.search(name) and "Portable" not in name:
        return "Structures"
    return "Tools & other"


_BY_CLS = {c.lower(): (n, c, lvl, pts) for n, c, lvl, pts in ENGRAMS}


def catalog() -> List[dict]:
    return [{"name": n, "cls": c, "level": lvl, "points": pts, "group": group_of(n, c, lvl)}
            for n, c, lvl, pts in ENGRAMS]


def known(cls: str) -> Optional[dict]:
    hit = _BY_CLS.get((cls or "").lower())
    if not hit:
        return None
    n, c, lvl, pts = hit
    return {"name": n, "cls": c, "level": lvl, "points": pts, "group": group_of(n, c, lvl)}


def name_of(cls: str) -> str:
    hit = _BY_CLS.get((cls or "").lower())
    if hit:
        return hit[0]
    s = re.sub(r"^EngramEntry_", "", cls or "")
    s = re.sub(r"_C$", "", s)
    s = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", s.replace("_", " "))
    return re.sub(r"\s+", " ", s).strip() or (cls or "")


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _int_or_none(v, what: str, lo: int, hi: int) -> Optional[int]:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        n = float(str(v).strip())
    except ValueError:
        raise ValueError("%s must be a number" % what)
    if n != int(n) or n < lo or n > hi:
        raise ValueError("%s must be a whole number from %d to %d" % (what, lo, hi))
    return int(n)


def _bool_line(v) -> Optional[List[str]]:
    if v is None or v == "":
        return None
    return ["True" if (v is True or str(v).lower() in ("true", "1")) else "False"]


def _flag(path: str, key: str) -> Optional[bool]:
    v = read_key(path, key)
    return ark_ini._truth(v[-1]) if v else None


# --------------------------------------------------------------------------- #
# engrams
# --------------------------------------------------------------------------- #
def read(path: str) -> dict:
    rows: Dict[str, dict] = {}
    order: List[str] = []

    def row(cls: str) -> dict:
        k = cls.lower()
        if k not in rows:
            rows[k] = {"cls": cls, "hidden": False, "level": None, "points": None, "remove_prereq": False,
                       "auto": None, "keep": []}
            order.append(k)
        return rows[k]

    for raw in read_key(path, ENGRAM_KEY):
        st = parse_struct(raw)
        if not isinstance(st, Struct) or not str(st.get("EngramClassName") or ""):
            continue
        r = row(str(st.get("EngramClassName")))
        r["hidden"] = ark_ini._truth(st.get("EngramHidden", False))
        if st.get("EngramLevelRequirement") not in (None, ""):
            r["level"] = int(ark_ini._num(st.get("EngramLevelRequirement"), 0))
        if st.get("EngramPointsCost") not in (None, ""):
            r["points"] = int(ark_ini._num(st.get("EngramPointsCost"), 0))
        r["remove_prereq"] = ark_ini._truth(st.get("RemoveEngramPreReq", False))
        r["keep"] = ark_ini._keep(st, _ENGRAM_FIELDS)
    for raw in read_key(path, AUTO_KEY):
        st = parse_struct(raw)
        if not isinstance(st, Struct) or not str(st.get("EngramClassName") or ""):
            continue
        row(str(st.get("EngramClassName")))["auto"] = int(ark_ini._num(st.get("LevelToAutoUnlock"), 0))
    out = []
    for k in order:
        r = rows[k]
        r["name"] = name_of(r["cls"])
        out.append(r)
    return {"rows": out, "only_listed": _flag(path, ONLY_KEY), "unlock_all": _flag(path, ALL_KEY),
            "points_per_level": [int(ark_ini._num(v, 0)) for v in read_key(path, POINTS_KEY)],
            "old_lines": len(read_key(path, OLD_KEY))}


def lines(model: dict) -> Dict[str, Optional[List[str]]]:
    """Game.ini lines for the engram model; raises ValueError before anything is written.
    A key missing from the model is left as it is in the file."""
    out: Dict[str, Optional[List[str]]] = {}
    only = model.get("only_listed") if "only_listed" in model else model.get("_only")
    if "rows" in model:
        seen, eng, auto = set(), [], []
        for r in model.get("rows") or []:
            if not isinstance(r, dict):
                continue
            cls = ark_ini._cls(r.get("cls"))
            if not cls:
                continue
            name = name_of(cls)
            if cls.lower() in seen:
                raise ValueError("%s is in the list twice" % name)
            seen.add(cls.lower())
            level = _int_or_none(r.get("level"), "Level for %s" % name, 0, MAX_LEVEL)
            points = _int_or_none(r.get("points"), "Engram points for %s" % name, 0, MAX_POINTS)
            free = _int_or_none(r.get("auto"), "Free-at level for %s" % name, 0, MAX_LEVEL)
            hidden = bool(r.get("hidden"))
            prereq = bool(r.get("remove_prereq"))
            keep = ark_ini._kept(r.get("keep"))
            if hidden or prereq or level is not None or points is not None or keep or only:
                st = Struct([("EngramClassName", Quoted(cls)), ("EngramHidden", hidden)])
                if points is not None:
                    st.append(("EngramPointsCost", points))
                if level is not None:
                    st.append(("EngramLevelRequirement", level))
                if prereq:
                    st.append(("RemoveEngramPreReq", True))
                st.extend(keep)
                eng.append(dump_struct(st))
            if free is not None:
                auto.append(dump_struct(Struct([("EngramClassName", Quoted(cls)), ("LevelToAutoUnlock", free)])))
        if only and not eng:
            raise ValueError("'Only the engrams in this list' is on, but the list is empty - "
                             "nobody could craft anything")
        out[ENGRAM_KEY] = eng
        out[AUTO_KEY] = auto
    if "only_listed" in model:
        out[ONLY_KEY] = _bool_line(only) if only else None
    if "unlock_all" in model:
        out[ALL_KEY] = _bool_line(model.get("unlock_all")) if model.get("unlock_all") else None
    if "points_per_level" in model:
        pts = model.get("points_per_level") or []
        if not isinstance(pts, list) or len(pts) > MAX_LEVELS:
            raise ValueError("Engram points per level: at most %d levels" % MAX_LEVELS)
        out[POINTS_KEY] = [str(_int_or_none(p, "Engram points for level %d" % (n + 1), 0, MAX_POINTS) or 0)
                           for n, p in enumerate(pts)]
    return out


def save(path: str, model: dict) -> int:
    if "rows" in model and "only_listed" not in model:
        # the file's own "only these engrams" setting decides whether every row needs a line
        model = dict(model, _only=_flag(path, ONLY_KEY))
    vals = lines(model)
    if vals:
        write_keys(path, vals)
    return len(vals.get(ENGRAM_KEY) or []) + len(vals.get(AUTO_KEY) or [])


def points_plan(per_level, levels, step=0) -> List[int]:
    """A ready list for OverridePlayerLevelEngramPoints: one line per player level, each giving
    ``per_level`` points, plus ``step`` more for every 10 levels. ARK wants one line for every
    level up to the server's highest player level."""
    per_level = _int_or_none(per_level, "Points per level", 0, MAX_POINTS) or 0
    levels = _int_or_none(levels, "Number of levels", 1, MAX_LEVELS) or 1
    step = _int_or_none(step, "Extra points every 10 levels", 0, MAX_POINTS) or 0
    return [per_level + step * ((lvl - 1) // 10) for lvl in range(1, levels + 1)]


# --------------------------------------------------------------------------- #
# crafting costs
# --------------------------------------------------------------------------- #
def _res_list(v) -> List:
    if isinstance(v, Struct):
        return [v]
    return v if isinstance(v, list) else []


def read_crafting(path: str) -> List[dict]:
    out = []
    for raw in read_key(path, CRAFT_KEY):
        st = parse_struct(raw)
        cls = str(st.get("ItemClassString") or "") if isinstance(st, Struct) else ""
        if not cls:
            out.append({"cls": "", "advanced": True, "raw": raw})
            continue
        res, bad = [], False
        for r in _res_list(st.get("BaseCraftingResourceRequirements")):
            if not isinstance(r, Struct) or not str(r.get("ResourceItemTypeString") or ""):
                bad = True
                break
            res.append({"cls": str(r.get("ResourceItemTypeString")),
                        "amount": ark_ini._num(r.get("BaseResourceRequirement"), 1.0),
                        "exact": ark_ini._truth(r.get("bCraftingRequireExactResourceType", False)),
                        "keep": ark_ini._keep(r, _RES_FIELDS)})
        if bad:
            out.append({"cls": cls, "advanced": True, "raw": raw})
            continue
        out.append({"cls": cls, "resources": res,
                    "keep": ark_ini._keep(st, ("ItemClassString", "BaseCraftingResourceRequirements"))})
    return out


def crafting_lines(rows: List[dict], name=lambda c: c) -> List[str]:
    seen, out = set(), []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        if r.get("advanced"):
            if str(r.get("raw") or "").strip():
                out.append(str(r["raw"]).strip())
            continue
        cls = ark_ini._cls(r.get("cls"))
        if not cls:
            continue
        label = name(cls)
        if cls.lower() in seen:
            raise ValueError("%s is in the crafting list twice" % label)
        seen.add(cls.lower())
        res, rseen = [], set()
        for x in r.get("resources") or []:
            if not isinstance(x, dict):
                continue
            rc = ark_ini._cls(x.get("cls"))
            if not rc:
                continue
            if rc.lower() in rseen:
                raise ValueError("%s needs %s twice - put the amounts together" % (label, name(rc)))
            rseen.add(rc.lower())
            try:
                amt = float(x.get("amount"))
            except (TypeError, ValueError):
                raise ValueError("Amount of %s for %s must be a number" % (name(rc), label))
            if amt <= 0 or amt > 1000000:
                raise ValueError("Amount of %s for %s must be more than 0" % (name(rc), label))
            st = Struct([("ResourceItemTypeString", Quoted(rc)), ("BaseResourceRequirement", amt),
                         ("bCraftingRequireExactResourceType", bool(x.get("exact")))])
            st.extend(ark_ini._kept(x.get("keep")))
            res.append(st)
        if not res:
            raise ValueError("Give %s at least one resource, or take it off the list" % label)
        st = Struct([("ItemClassString", Quoted(cls)), ("BaseCraftingResourceRequirements", res)])
        st.extend(ark_ini._kept(r.get("keep")))
        out.append(dump_struct(st))
    return out


def save_crafting(path: str, rows: List[dict], name=lambda c: c) -> int:
    vals = crafting_lines(rows, name)
    write_keys(path, {CRAFT_KEY: vals})
    return len(vals)
