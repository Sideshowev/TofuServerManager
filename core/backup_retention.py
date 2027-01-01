"""Which backups to keep: the newest few, plus (when switched on) one a day, one a week and one a
month going back, all under an optional size limit per server.

It works like the "keep daily / weekly / monthly" rules of restic and borg: a day (week, month)
counts only when it has a backup, so days the server was off don't use up a slot. Within a day
the newest backup is the one kept.
"""
from __future__ import annotations

import time
from typing import Iterable, List, Optional, Set, Tuple

GB = 1024 ** 3


def tiers(mgr) -> dict:
    """The keep rules from Settings > Backups."""
    def num(key, kind=int):
        try:
            return max(0, kind(mgr.get_setting(key, 0) or 0))
        except (TypeError, ValueError):
            return 0
    try:
        keep = max(1, int(mgr.get_setting("backup_keep", 10) or 10))
    except (TypeError, ValueError):
        keep = 10
    return {"keep": keep, "daily": num("backup_keep_daily"), "weekly": num("backup_keep_weekly"),
            "monthly": num("backup_keep_monthly"), "max_gb": num("backup_max_gb", float)}


def _periods(stamp: float):
    t = time.localtime(stamp)
    iso = time.strftime("%G-%V", t)
    return ("%04d-%02d-%02d" % (t.tm_year, t.tm_mon, t.tm_mday), iso, "%04d-%02d" % (t.tm_year, t.tm_mon))


def order(items: Iterable[Tuple[str, float, int]], now: Optional[float] = None) -> List[Tuple[str, float, int]]:
    """Newest first. A backup dated in the future (made while the PC clock was ahead) counts as
    older than any properly dated one, so it can't push out the real newest backups."""
    limit = (time.time() if now is None else now) + 300
    return sorted(items, key=lambda i: (i[1] <= limit, i[1]), reverse=True)


def choose(items: Iterable[Tuple[str, float, int]], keep: int, daily: int = 0, weekly: int = 0,
           monthly: int = 0, max_gb: float = 0, protected_bytes: int = 0,
           now: Optional[float] = None) -> Set[str]:
    """Names of the backups to keep.

    items: (name, modified time, size in bytes) of the regular backups (not those marked keep).
    protected_bytes: what the backups marked keep take up; they count toward the size limit but
    are never removed. The newest backup is always kept, even over the size limit."""
    ordered = order(items, now)
    chosen: List[Tuple[str, float, int]] = []
    names: Set[str] = set()

    def take(item):
        if item[0] not in names:
            names.add(item[0])
            chosen.append(item)

    for item in ordered[:max(0, keep)]:
        take(item)
    for slot, count in ((0, daily), (1, weekly), (2, monthly)):
        if count <= 0:
            continue
        seen: list = []
        for item in ordered:
            period = _periods(item[1])[slot]
            if period in seen:
                continue
            seen.append(period)
            take(item)                       # newest of that day / week / month
            if len(seen) >= count:
                break
    if max_gb and max_gb > 0 and chosen:
        limit = int(max_gb * GB)
        chosen = order(chosen, now)
        total = protected_bytes + sum(i[2] for i in chosen)
        while total > limit and len(chosen) > 1:
            gone = chosen.pop()              # the oldest goes first
            total -= gone[2]
            names.discard(gone[0])
    return names


def describe(t: dict) -> str:
    """The rules in plain words, for the Settings window."""
    parts = ["the newest %d" % t.get("keep", 10)]
    for key, word in (("daily", "day"), ("weekly", "week"), ("monthly", "month")):
        n = t.get(key) or 0
        if n:
            parts.append("one a %s for %d %s%s" % (word, n, word, "" if n == 1 else "s"))
    text = "Keeps " + ", ".join(parts[:-1]) + (" and " if len(parts) > 1 else "") + parts[-1]
    if t.get("max_gb"):
        text += ", using at most %g GB per server" % t["max_gb"]
    return text + "."
