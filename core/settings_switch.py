"""Settings that change on a schedule: double rates every weekend, a PvP night, fewer
players overnight... A scheduled task of kind "settings" holds {setting: value} and
whether to restart so the change takes effect.

The settings are the server's own quick settings: ARK's rules (XP, harvest, taming...),
or the game's page in Edit Server > Game settings. Passwords are never switchable.

weekend_boost() makes the usual pair in one go: a boost on Friday evening and the
current values back on Monday morning.
"""

from __future__ import annotations

from typing import Dict, List, Optional

MAX_VALUES = 30
BOOST_KEYS = ("XPMultiplier", "TamingSpeedMultiplier", "HarvestAmountMultiplier", "MatingIntervalMultiplier",
              "EggHatchSpeedMultiplier", "BabyMatureSpeedMultiplier")


def _is_ark(srv: dict) -> bool:
    try:
        from core import ark_cluster
        return bool(ark_cluster.is_ark(srv))
    except Exception:
        return False


def fields(mgr, server_id: str) -> List[dict]:
    """[{key, label, type, value}] that a timed switch can set on this server."""
    srv = mgr.get_server(server_id)
    if not srv:
        raise ValueError("Server not found")
    if _is_ark(srv):
        from core import ark_cluster
        rows = ark_cluster.read_rules(mgr, server_id)
        return [{"key": r["key"], "label": r["label"], "type": r["kind"], "value": r.get("value")}
                for r in rows]
    from core import quick_settings
    got = quick_settings.get(mgr, server_id)
    out = []
    for f in got.get("fields") or []:
        if f.get("type") == "password" or f.get("error"):
            continue
        out.append({"key": f["key"], "label": f["label"], "type": f["type"], "value": f.get("value"),
                    "choices": f.get("choices")})
    return out


def check(mgr, server_id: str, values: Dict[str, object], limit: int = MAX_VALUES) -> Dict[str, str]:
    """The values, tidied; ValueError names the first one that can't be switched."""
    if not isinstance(values, dict) or not values:
        raise ValueError("Pick at least one setting to change.")
    if len(values) > limit:
        raise ValueError("Up to %d settings in one task." % limit)
    known = {f["key"]: f for f in fields(mgr, server_id)}
    by_label = {f["label"].lower(): f["key"] for f in known.values()}
    out = {}
    for k, v in values.items():
        key = k if k in known else by_label.get(str(k).strip().lower())
        if not key:
            raise ValueError("%s isn't a setting Tofu can change on a timer for this server." % k)
        text = str("" if v is None else v).strip()
        if len(text) > 200 or any(c in text for c in "\r\n"):
            raise ValueError("%s: keep the value to one line." % known[key]["label"])
        typ = known[key]["type"]
        if typ in ("float", "int", "number"):
            try:
                n = float(text)
            except ValueError:
                raise ValueError("%s must be a number." % known[key]["label"]) from None
            if n < 0:
                raise ValueError("%s: use 0 or more." % known[key]["label"])
            text = str(int(n)) if typ == "int" else ("%g" % n)
        elif typ == "bool":
            text = "True" if text.lower() in ("1", "true", "yes", "on") else "False"
        out[key] = text
    return out


def parse_lines(text: str) -> Dict[str, str]:
    """'XPMultiplier = 2' one per line (the desktop editor) -> {key: value}."""
    out = {}
    for line in str(text or "").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ValueError('Write each setting as  name = value  (like XPMultiplier = 2).')
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def apply(mgr, server_id: str, values: Dict[str, object], user: str = "schedule", limit: int = MAX_VALUES) -> dict:
    """Write the values. A running ARK or a game that rewrites its file on stop gets them right
    before its next start (so restart it, or let the task restart it)."""
    srv = mgr.get_server(server_id) or {}
    clean = check(mgr, server_id, values, limit=limit)
    if _is_ark(srv):
        from core import ark_cluster
        r = ark_cluster.save_rules(mgr, server_id, clean, user=user, where="all")
        return {"saved": r.get("saved", len(clean)), "pending": bool(r.get("pending")), "note": r.get("note", "")}
    from core import quick_settings
    r = quick_settings.save(mgr, server_id, clean, user=user) or {}
    return {"saved": len(r.get("saved") or []), "pending": bool(r.get("pending")),
            "note": r.get("message", ""), "failed": r.get("failed") or []}


def weekend_boost(mgr, server_id: str, factor: float = 2.0, keys=BOOST_KEYS, start=("Fri", "18:00"),
                  end=("Mon", "06:00"), warn=(10, 5, 1)) -> List[dict]:
    """The two task settings for a weekend boost: multiply `keys` by `factor` on Friday evening
    and put today's values back on Monday morning (both restart so they take effect).
    ARK's 'mating interval' goes down, not up, to make breeding faster."""
    from core import schedules
    now = {f["key"]: f.get("value") for f in fields(mgr, server_id)}
    keys = [k for k in keys if k in now]
    if not keys:
        raise ValueError("This server has no rate settings to boost.")
    try:
        factor = float(factor)
    except (TypeError, ValueError):
        raise ValueError("The boost must be a number, like 2.") from None
    if not 1 < factor <= 100:
        raise ValueError("The boost must be more than 1, like 2 for double rates.")
    boost, normal = {}, {}
    for k in keys:
        try:
            base = float(now[k]) if now[k] not in (None, "") else 1.0
        except ValueError:
            base = 1.0
        normal[k] = "%g" % base
        boost[k] = "%g" % (base / factor if k == "MatingIntervalMultiplier" else base * factor)
    day = {d: i for i, d in enumerate(schedules.DAYS)}
    return [
        {"kind": "settings", "mode": "daily", "times": [start[1]], "days": [day[start[0]]], "values": boost,
         "restart": True, "warn_minutes": list(warn), "label": "Weekend boost x%g" % factor},
        {"kind": "settings", "mode": "daily", "times": [end[1]], "days": [day[end[0]]], "values": normal,
         "restart": True, "warn_minutes": list(warn), "label": "Back to normal rates"},
    ]
