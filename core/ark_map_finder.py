"""Find ARK: Survival Ascended community maps on CurseForge.

Tofu knows the official maps and a handful of community ones (server_manager.ARK_MAPS).
CurseForge has hundreds more in its Maps category, and new ones every week, so Tofu
asks CurseForge itself instead of carrying a list that goes out of date:

* search()  - the maps in CurseForge's Maps category, by name or most popular first
* details() - one map: its Project ID (what -mods= needs) and the map name its page
              gives (what the server is started with, usually ending in _WP)

Both use CurseForge's own API with the person's API key (the same key as the Mods tab,
setting "curseforge_api_key"). CurseForge doesn't allow reading its website with a
program, and the API is the way it offers instead.

A map's page is written by its author, so the map name is read as text: names ending
in _WP are near certain, anything else is offered as a guess to check. Nothing is
added to a cluster from here - the setup screen fills its custom map fields and the
person adds it.
"""

from __future__ import annotations

import html
import re
import time
import urllib.parse
from typing import Dict, List, Optional

API = "https://api.curseforge.com/v1"
GAME_ID = 83374                 # ARK: Survival Ascended on CurseForge
PAGE = 20
SORTS = {"popular": 2, "downloads": 6, "updated": 3, "newest": 11}
_CACHE: Dict[str, tuple] = {}
_WP = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9_]{1,60}_WP)(?![A-Za-z0-9_])")
_SAID = re.compile(r"(?i)(?:map\s*name|map\s*id|level\s*name|nombre\s+del\s+mapa|map\s*identifier)\s*[:=\-]\s*"
                   r"[\"'`]?([A-Za-z][A-Za-z0-9_\-]{1,60})")
_LAUNCH = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9_]{1,60})\?(?:listen|SessionName|MaxPlayers|Port)\b", re.I)


class FinderError(ValueError):
    pass


def _key(mgr) -> str:
    key = mgr.get_setting("curseforge_api_key", "") or ""
    if not key:
        raise FinderError("Looking up maps needs a free CurseForge API key. Make one at console.curseforge.com and "
                          "paste it in an ARK server's Mods tab options (CurseForge API key). You can still add a "
                          "map by hand with its map ID and Project ID.")
    return key


def _get(mgr, path: str, params: Optional[dict] = None):
    from core.mods_common import http_json, friendly_http
    url = API + path + (("?" + urllib.parse.urlencode(params)) if params else "")
    try:
        return http_json(url, headers={"x-api-key": _key(mgr)}, timeout=20)
    except FinderError:
        raise
    except Exception as e:
        if getattr(e, "code", None) == 403:
            raise FinderError("CurseForge refused the API key - check it in the Mods tab options.")
        raise FinderError(str(friendly_http(e, "CurseForge")))


def maps_category(mgr) -> dict:
    """{"class_id", "category_id"} of ARK: SA's Maps category (asked once a day)."""
    hit = _CACHE.get("category")
    if hit and time.time() - hit[0] < 86400:
        return hit[1]
    rows = (_get(mgr, "/categories", {"gameId": GAME_ID}) or {}).get("data") or []
    found = None
    for want_class in (False, True):          # a plain category named Maps first, a class of that name second
        for c in rows:
            if not isinstance(c, dict) or bool(c.get("isClass")) != want_class:
                continue
            if str(c.get("slug") or "").lower() == "maps" or str(c.get("name") or "").strip().lower() == "maps":
                found = c
                break
        if found:
            break
    if not found:
        raise FinderError("CurseForge's list of ARK categories has no Maps category right now. Add the map by "
                          "hand with its map ID and Project ID.")
    out = {"class_id": found.get("id") if found.get("isClass") else found.get("classId"),
           "category_id": None if found.get("isClass") else found.get("id")}
    _CACHE["category"] = (time.time(), out)
    return out


def built_in() -> Dict[str, str]:
    """{CurseForge Project ID: Tofu's name} for the mod maps Tofu already lists."""
    import server_manager as sm
    out = {}
    for friendly, map_id in sm.ARK_MAPS:
        mod = sm.ARK_REFORGE_MODS.get(friendly) or sm.ARK_MAP_MODS.get(map_id)
        if mod:
            out[str(mod)] = friendly
    return out


def _hit(d: dict, known: Dict[str, str]) -> dict:
    mid = str(d.get("id") or "")
    url = (d.get("links") or {}).get("websiteUrl") or ""
    if not str(url).startswith("https://www.curseforge.com/"):
        url = "https://www.curseforge.com/projects/%s" % mid
    return {"id": mid, "name": _plain(d.get("name"))[:80] or mid,
            "author": ", ".join(_plain(a.get("name")) for a in (d.get("authors") or [])[:2]
                                if isinstance(a, dict) and a.get("name"))[:60],
            "summary": _plain(d.get("summary"))[:200], "downloads": d.get("downloadCount") or 0,
            "updated": d.get("dateModified"), "url": url, "in_tofu": known.get(mid)}


def search(mgr, text: str = "", page: int = 0, sort: str = "popular") -> dict:
    """One page of CurseForge's ARK maps: {"maps": [...], "page", "more", "total"}."""
    cat = maps_category(mgr)
    try:
        page = max(0, min(400, int(page or 0)))
    except (TypeError, ValueError):
        page = 0
    params = {"gameId": GAME_ID, "index": page * PAGE, "pageSize": PAGE, "sortOrder": "desc",
              "sortField": SORTS.get(sort, 2)}
    if cat.get("class_id"):
        params["classId"] = cat["class_id"]
    if cat.get("category_id"):
        params["categoryId"] = cat["category_id"]
    text = str(text or "").strip()[:80]
    if text:
        params["searchFilter"] = text
    got = _get(mgr, "/mods/search", params) or {}
    known = built_in()
    rows = [_hit(d, known) for d in got.get("data") or [] if isinstance(d, dict) and str(d.get("id") or "").isdigit()]
    total = (got.get("pagination") or {}).get("totalCount")
    more = (page + 1) * PAGE < total if isinstance(total, int) else len(rows) >= PAGE
    return {"maps": rows, "page": page, "more": bool(more), "total": total if isinstance(total, int) else None}


def _plain(text) -> str:
    """Page text without markup, on one line."""
    s = re.sub(r"(?is)<(script|style)\b.*?</\1>", " ", str(text or ""))
    s = re.sub(r"(?i)<\s*(br|/p|/div|/li|/h[1-6]|/tr)\s*/?>", "\n", s)
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return re.sub(r"[ \t\r\f\v\u00a0]+", " ", s).replace("\n ", "\n").strip()


def map_names_in(text: str) -> dict:
    """Map names a mod page gives: {"sure": [names ending in _WP], "maybe": [other names it states]}."""
    plain = _plain(text)
    sure, maybe = [], []

    def add(lst, v):
        if v and v.lower() not in {x.lower() for x in sure + maybe}:
            lst.append(v)
    for m in _WP.finditer(plain):
        add(sure, m.group(1))
    for rx in (_SAID, _LAUNCH):
        for m in rx.finditer(plain):
            v = m.group(1).strip("-")
            if v.lower().endswith("_wp"):
                add(sure, v)
            elif re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,60}", v) and v.lower() not in ("the", "is", "name", "id"):
                add(maybe, v)
    return {"sure": sure[:6], "maybe": maybe[:4]}


def details(mgr, mod_id) -> dict:
    """What the setup screen needs to add this map: name, Project ID and the map name its page gives."""
    mid = str(mod_id or "").strip()
    if not mid.isdigit() or len(mid) > 12:
        raise FinderError("That isn't a CurseForge Project ID")
    d = (_get(mgr, "/mods/%s" % mid) or {}).get("data") or {}
    if str(d.get("id") or "") != mid:
        raise FinderError("CurseForge has no project %s" % mid)
    try:
        desc = (_get(mgr, "/mods/%s/description" % mid) or {}).get("data") or ""
    except FinderError:
        desc = ""
    hit = _hit(d, built_in())
    names = map_names_in("%s\n%s" % (d.get("summary") or "", desc))
    if len(names["sure"]) == 1:
        map_id, sure = names["sure"][0], True
        note = "Its CurseForge page gives the map name %s. Check it against the page before you add it." % map_id
    elif names["sure"]:
        map_id, sure = names["sure"][0], False
        note = ("Its CurseForge page names more than one map: %s. Pick the one this map starts with."
                % ", ".join(names["sure"]))
    elif names["maybe"]:
        guess = names["maybe"][0]
        map_id, sure = guess, False
        note = ("Its CurseForge page says the map name is \"%s\". Most ARK: Survival Ascended maps start as "
                "%s_WP, so check the page or ask the author which one the server needs." % (guess, guess))
    else:
        map_id, sure = "", False
        note = ("Its CurseForge page doesn't give a map name Tofu can read. Type the map ID from the page "
                "(it usually ends in _WP).")
    if hit["in_tofu"]:
        note = "Tofu already lists this map as \"%s\" - tick it in the list instead. %s" % (hit["in_tofu"], note)
    return dict(hit, map_id=map_id, sure=sure, choices=names["sure"] + names["maybe"], note=note,
                custom={"name": hit["name"], "map_id": map_id, "mod": mid})
