"""Settings templates: save the way one server is set up (rates, difficulty, PvP, max
players...) under a name, then put it on other servers of the same game in one go, or
share it as a small text file.

A template holds only gameplay settings. Server names, descriptions, messages,
passwords, ports and addresses are never saved, so applying a template can't rename a
server, change who can join or break its ports.

Kept in settings_templates.json next to Tofu's settings. The values are written through
the same code as Edit Server > Game settings and ARK's rules (core/settings_switch.py),
so a running server picks them up at its next start.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path
from typing import Dict, List, Optional

MAX_TEMPLATES = 60
MAX_VALUES = 300
KIND = "tofu-settings-template"
# never part of a template: what makes a server itself, or lets people in
_SKIP = re.compile(r"(?i)\bname\b|description|welcome|message|motd|password|\bport\b|\bip\b|address|token|"
                   r"\bkey\b|steam|discord|webhook|url\b|admin list|whitelist|banned")
def _skipped(text: str) -> bool:
    """True for a setting a template must not hold. Splits camelCase first, so
    ServerPort, SessionName and RCONPassword are caught like "Server port"."""
    text = str(text or "")
    words = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text)
    words = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", words).replace("_", " ")
    return bool(_SKIP.search(text) or _SKIP.search(words))


_KEY = re.compile(r"^[\w.:/\[\] -]{1,80}$")
_VALUE_MAX = 200


class TemplateError(ValueError):
    pass


def _path(mgr) -> Path:
    return Path(mgr.config_path).parent / "settings_templates.json"


def _load(mgr) -> List[dict]:
    from core import safe_write
    try:
        data = safe_write.read_json(str(_path(mgr)))
    except OSError:
        raise TemplateError("The saved templates are in use by another program. Try again in a moment.") from None
    return [t for t in data.get("templates", []) if isinstance(t, dict) and t.get("id")]


def _save(mgr, rows: List[dict]) -> None:
    from core.paths import atomic_write_json
    atomic_write_json(_path(mgr), {"templates": rows})


def game_of(srv: dict) -> str:
    """Which game a template is for ("ark" for both ARKs, so a template moves between maps)."""
    from core import settings_switch
    if settings_switch._is_ark(srv):
        return "ark"
    try:
        from core import quick_settings
        k = quick_settings.game_key(srv)
    except Exception:
        k = None
    return str(k or srv.get("appId") or srv.get("type") or "custom")


def _game_name(mgr, srv: dict) -> str:
    if game_of(srv) == "ark":
        return "ARK"
    try:
        from core.status_page import game_label
        return game_label(srv) or "this game"
    except Exception:
        return srv.get("type") or "this game"


def includable(mgr, server_id: str) -> List[dict]:
    """This server's settings a template can hold: [{key, label, type, value}]."""
    from core import settings_switch
    return [f for f in settings_switch.fields(mgr, server_id)
            if not _skipped(f["label"]) and not _skipped(f["key"]) and f.get("type") != "password"]


def _clean_name(name: str) -> str:
    name = " ".join(str(name or "").split())[:60]
    if not name or re.search(r"[<>\x00-\x1f]", name):
        raise TemplateError("Give the template a name (no < or >).")
    return name


def _public(t: dict) -> dict:
    return {"id": t["id"], "name": t["name"], "game": t["game"], "game_name": t.get("game_name") or t["game"],
            "count": len(t.get("values") or {}), "values": dict(t.get("values") or {}),
            "created": t.get("created"), "from": t.get("from") or "", "note": t.get("note") or ""}


def listing(mgr, game: Optional[str] = None) -> List[dict]:
    rows = [_public(t) for t in _load(mgr) if not game or t.get("game") == game]
    return sorted(rows, key=lambda t: (t["game_name"].lower(), t["name"].lower()))


def for_server(mgr, server_id: str) -> List[dict]:
    srv = mgr.get_server(server_id)
    if not srv:
        raise TemplateError("Server not found")
    return listing(mgr, game_of(srv))


def save_from(mgr, server_id: str, name: str, note: str = "", keys: Optional[List[str]] = None) -> dict:
    """Make a template from a server's current settings (only the ones that are set)."""
    srv = mgr.get_server(server_id)
    if not srv:
        raise TemplateError("Server not found")
    name = _clean_name(name)
    rows = [f for f in includable(mgr, server_id) if f.get("value") not in (None, "")]
    if keys:
        want = set(keys)
        rows = [f for f in rows if f["key"] in want]
    if not rows:
        raise TemplateError("This server has no game settings set that a template can hold.")
    values = {f["key"]: str(f["value"])[:_VALUE_MAX] for f in rows[:MAX_VALUES]}
    return _store(mgr, {"name": name, "game": game_of(srv), "game_name": _game_name(mgr, srv), "values": values,
                        "from": srv.get("name") or server_id, "note": " ".join(str(note or "").split())[:200]})


def _store(mgr, t: dict) -> dict:
    rows = _load(mgr)
    same = next((x for x in rows if x["game"] == t["game"] and x["name"].lower() == t["name"].lower()), None)
    if same:                                    # same name for the same game: replace it
        same.update(t, created=time.time())
        _save(mgr, rows)
        return _public(same)
    if len(rows) >= MAX_TEMPLATES:
        raise TemplateError("There are already %d templates - delete one first." % MAX_TEMPLATES)
    t = dict(t, id=uuid.uuid4().hex[:12], created=time.time())
    rows.append(t)
    _save(mgr, rows)
    return _public(t)


def delete(mgr, template_id: str) -> Optional[str]:
    rows = _load(mgr)
    t = next((x for x in rows if x["id"] == template_id), None)
    if not t:
        return None
    _save(mgr, [x for x in rows if x is not t])
    return t["name"]


def get(mgr, template_id: str) -> dict:
    t = next((x for x in _load(mgr) if x["id"] == str(template_id or "")), None)
    if not t:
        raise TemplateError("That template is gone.")
    return t


def preview(mgr, template_id: str, server_id: str) -> dict:
    """What applying would change on this server: [{key, label, now, new}] and what it would skip."""
    t = get(mgr, template_id)
    srv = mgr.get_server(server_id)
    if not srv:
        raise TemplateError("Server not found")
    if game_of(srv) != t["game"]:
        raise TemplateError("\"%s\" is a %s template - %s runs another game." % (t["name"], t.get("game_name") or
                                                                                t["game"], srv.get("name")))
    known = {f["key"]: f for f in includable(mgr, server_id)}
    changes, skipped = [], []
    for k, v in (t.get("values") or {}).items():
        f = known.get(k)
        if not f:
            skipped.append(k)
            continue
        if str(f.get("value") if f.get("value") is not None else "") != str(v):
            changes.append({"key": k, "label": f["label"], "now": f.get("value"), "new": v})
    return {"changes": changes, "skipped": skipped, "server": srv.get("name") or server_id}


def apply(mgr, template_id: str, server_ids: List[str], user: str = "system") -> Dict[str, dict]:
    """Put the template on each server. Per server: {"text", "changed", "pending"} or {"error"}."""
    from core import settings_switch
    t = get(mgr, template_id)
    out = {}
    for sid in list(dict.fromkeys(server_ids or []))[:50]:
        try:
            p = preview(mgr, template_id, sid)
            values = {c["key"]: c["new"] for c in p["changes"]}
            if not values:
                out[sid] = {"text": "%s already matches \"%s\"." % (p["server"], t["name"]), "changed": 0}
                continue
            r = settings_switch.apply(mgr, sid, values, user=user, limit=MAX_VALUES)
            text = "%s: %d setting%s from \"%s\"" % (p["server"], len(values), "" if len(values) == 1 else "s",
                                                     t["name"])
            if r.get("failed"):
                text += " (%d couldn't be written)" % len(r["failed"])
            if r.get("pending") or mgr.is_running(sid):
                text += " - takes effect at the next restart"
            if p["skipped"]:
                text += "; %d not used by this server" % len(p["skipped"])
            out[sid] = {"text": text, "changed": len(values), "pending": bool(r.get("pending"))}
            try:
                mgr._audit("settings_template", sid, user=user, template=t["name"], changed=len(values))
            except Exception:
                pass
        except (ValueError, RuntimeError) as e:
            out[sid] = {"error": str(e)}
    return out


# --------------------------------------------------------------------------- #
# sharing
# --------------------------------------------------------------------------- #
def export_text(mgr, template_id: str) -> str:
    t = get(mgr, template_id)
    return json.dumps({"kind": KIND, "version": 1, "name": t["name"], "game": t["game"],
                       "game_name": t.get("game_name") or t["game"], "note": t.get("note") or "",
                       "values": t.get("values") or {}}, indent=2, sort_keys=False)


def import_text(mgr, text: str) -> dict:
    """Add a template someone shared. Only plain setting values are taken; anything that
    looks like a name, password, port or address is dropped."""
    if len(str(text or "")) > 200_000:
        raise TemplateError("That file is too big to be a Tofu settings template.")
    try:
        data = json.loads(text)
    except Exception:
        raise TemplateError("That isn't a Tofu settings template (it should be a .json file Tofu made).") from None
    if not isinstance(data, dict) or data.get("kind") != KIND or not isinstance(data.get("values"), dict):
        raise TemplateError("That isn't a Tofu settings template (it should be a .json file Tofu made).")
    game = str(data.get("game") or "")
    if not re.fullmatch(r"[\w.-]{1,40}", game):
        raise TemplateError("The template doesn't say which game it's for.")
    values = {}
    for k, v in list(data["values"].items())[:MAX_VALUES]:
        k, v = str(k), "" if v is None else str(v)
        if not _KEY.match(k) or _skipped(k) or len(v) > _VALUE_MAX or re.search(r"[\r\n\x00]", v):
            continue
        values[k] = v
    if not values:
        raise TemplateError("The template has no settings Tofu can use.")
    return _store(mgr, {"name": _clean_name(re.sub(r"[<>]", "", str(data.get("name") or "")) or "Shared template"), "game": game,
                        "game_name": re.sub(r"[<>\x00-\x1f]", "", str(data.get("game_name") or game))[:60],
                        "values": values, "from": "imported",
                        "note": re.sub(r"[<>\x00-\x1f]", "", str(data.get("note") or ""))[:200]})
