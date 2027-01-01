"""ARK player and creature levels: the XP needed for each level and the level cap.

Game.ini, [/script/shootergame.shootergamemode]:

    LevelExperienceRampOverrides=(ExperiencePointsForLevel[0]=5,ExperiencePointsForLevel[1]=20,...)
    LevelExperienceRampOverrides=(...)          second line = tamed creatures
    OverrideMaxExperiencePointsPlayer=6000000
    OverrideMaxExperiencePointsDino=500000

ExperiencePointsForLevel[n] is the total XP needed to reach level n + 2, so a list of
104 numbers gives players 105 levels (ascension levels on official maps come on top).
ARK reads the first line for players and the second for creatures, so creature levels
need a player line too. The max-XP lines must be at least the last number of the list,
or players stop short of the top level.

Model used by the editors:

    {"player": [xp, ...] or [], "dino": [xp, ...] or [], "max_xp_player": n or None,
     "max_xp_dino": n or None, "advanced": True if a line can't be read (it is then kept)}
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

from core import ark_ini
from core.ark_ini import read_key, write_keys

RAMP_KEY = "LevelExperienceRampOverrides"
MAX_P = "OverrideMaxExperiencePointsPlayer"
MAX_D = "OverrideMaxExperiencePointsDino"
MAX_LEVELS = 3000
MAX_XP = 2147483647
CURVES = {"gentle": 1.6, "normal": 2.2, "steep": 3.0}


def _ramp(raw: str) -> Optional[List[int]]:
    st = ark_ini.parse_struct(raw)
    if not isinstance(st, ark_ini.Struct):
        return [] if not str(raw).strip("() ") else None
    vals: Dict[int, float] = {}
    for k, v in st:
        m = re.match(r"^ExperiencePointsForLevel\[(\d+)\]$", k, re.I)
        if not m:
            return None
        vals[int(m.group(1))] = ark_ini._num(v, 0)
    if sorted(vals) != list(range(len(vals))):
        return None
    return [int(round(vals[i])) for i in range(len(vals))]


def read(path: str) -> dict:
    lines = read_key(path, RAMP_KEY)
    ramps = [_ramp(x) for x in lines[:2]]
    advanced = len(lines) > 2 or any(r is None for r in ramps)
    mp, md = read_key(path, MAX_P), read_key(path, MAX_D)
    return {"player": (ramps[0] or []) if ramps and not advanced else [],
            "dino": (ramps[1] or []) if len(ramps) > 1 and not advanced else [],
            "max_xp_player": int(ark_ini._num(mp[-1], 0)) if mp else None,
            "max_xp_dino": int(ark_ini._num(md[-1], 0)) if md else None,
            "advanced": advanced, "raw": lines if advanced else []}


def _check(xp, who: str) -> List[int]:
    if not isinstance(xp, list):
        raise ValueError("Bad XP list for %s" % who)
    if len(xp) > MAX_LEVELS:
        raise ValueError("%s: at most %d levels" % (who, MAX_LEVELS + 1))
    out, prev = [], -1
    for n, v in enumerate(xp):
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise ValueError("%s, level %d: XP must be a number" % (who, n + 2))
        if f != int(f) or f < 0 or f > MAX_XP:
            raise ValueError("%s, level %d: XP must be a whole number up to %d" % (who, n + 2, MAX_XP))
        if f <= prev:
            raise ValueError("%s, level %d: each level must need more XP than the one before" % (who, n + 2))
        prev = f
        out.append(int(f))
    return out


def _line(xp: List[int]) -> str:
    return "(" + ",".join("ExperiencePointsForLevel[%d]=%d" % (n, v) for n, v in enumerate(xp)) + ")"


def lines(model: dict) -> Dict[str, Optional[List[str]]]:
    """Game.ini lines; raises ValueError before anything is written. Both XP lists are
    always written together (ARK tells them apart by order)."""
    player = _check(model.get("player") or [], "Players")
    dino = _check(model.get("dino") or [], "Creatures")
    if dino and not player:
        raise ValueError("ARK reads creature levels from the second line, so set player levels too")
    out: Dict[str, Optional[List[str]]] = {RAMP_KEY: ([_line(player)] if player else [])
                                           + ([_line(dino)] if dino else [])}
    for key, who, xp in ((MAX_P, "max_xp_player", player), (MAX_D, "max_xp_dino", dino)):
        v = model.get(who)
        if v in (None, ""):
            out[key] = None
            continue
        try:
            n = float(v)
        except (TypeError, ValueError):
            raise ValueError("Most XP must be a number")
        if n != int(n) or n < 0 or n > MAX_XP:
            raise ValueError("Most XP must be a whole number up to %d" % MAX_XP)
        if xp and n < xp[-1]:
            raise ValueError("Most XP for %s (%d) is less than the top level needs (%d) - the last levels "
                             "couldn't be reached" % ("players" if key == MAX_P else "creatures", n, xp[-1]))
        out[key] = [str(int(n))]
    return out


def save(path: str, model: dict) -> int:
    vals = lines(model)
    write_keys(path, vals)
    return len(model.get("player") or []) + 1 if model.get("player") else 0


def curve(levels, top_xp, shape: str = "normal") -> List[int]:
    """XP list for ``levels`` levels where the top level needs ``top_xp`` in total."""
    try:
        levels, top_xp = int(levels), int(top_xp)
    except (TypeError, ValueError):
        raise ValueError("Give the number of levels and the XP for the top level")
    if levels < 2 or levels > MAX_LEVELS + 1:
        raise ValueError("Levels must be from 2 to %d" % (MAX_LEVELS + 1))
    if top_xp < levels or top_xp > MAX_XP:
        raise ValueError("XP for the top level must be from %d to %d" % (levels, MAX_XP))
    p = CURVES.get(shape, CURVES["normal"])
    out, prev = [], 0
    for lvl in range(2, levels + 1):
        v = int(round(top_xp * ((lvl - 1) / (levels - 1)) ** p))
        v = max(prev + 1, v)
        out.append(v)
        prev = v
    out[-1] = max(out[-1], top_xp)
    return out
