"""Scheduled tasks: what runs on its own and when (the Watchdog runs them).

Stored in agent_state.json under "schedules" -> server id -> task key -> settings.
The first task of each kind keeps the kind as its key ("backup", "restart", ...), as
older versions wrote it, so those files keep working; more tasks get keys like
"t-3f2a9c". A task's kind is its "kind" field, or its key for the old ones.

Kinds:
  backup   - zip the world (keeps the newest N, see Settings)
  restart  - warn players, then restart (one_by_one: every map of an ARK cluster, one at a time)
  update   - check for a game update; if there is one, warn, stop, update, start
  message  - say a line in game
  command  - send console commands (e.g. saveworld), one per line, in order
  start    - start the server if it isn't running
  stop     - warn players, then stop
  settings - change settings (double rates every weekend...), then restart if asked (core.settings_switch)

When:
  daily    - at the listed HH:MM times, on the listed weekdays (none = every day)
  interval - every N hours from when it was saved or last ran
  event    - when something happens (a player joins, the server starts, a crash...; EVENTS),
             optionally delay_minutes later. Messages and commands can use {player} and {server}.

Everything here is pure (no threads); the Watchdog (tofusm_agent.py), the API and the
desktop app all use it, so they agree on what a valid task is and when it runs next."""

from __future__ import annotations

import json
import re
import secrets as _secrets
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

KINDS: Dict[str, str] = {"restart": "Restart", "backup": "Backup", "update": "Game update",
                         "message": "Announcement", "command": "Console command", "start": "Start",
                         "stop": "Stop", "settings": "Change settings"}
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
WARN_KINDS = ("restart", "update", "stop", "settings")        # these can warn players first
WAIT_KINDS = ("restart", "update", "stop", "command")   # these can wait for an empty server
CATCH_UP = 2 * 3600       # a daily slot missed while the PC slept still runs within 2 hours
EVENTS: Dict[str, str] = {
    "started": "When it starts",
    "stopped": "When it stops",
    "crashed": "After a crash",
    "player_joined": "When a player joins",
    "player_left": "When a player leaves",
    "first_player": "When the first player joins",
    "server_empty": "When the last player leaves",
    "update_failed": "When a game update fails",
}
PLAYER_EVENTS = ("player_joined", "player_left")
# pairs that would fight the owner or loop: a stop or restart on every start, a start on every stop
BAD_PAIRS = {("stop", "started"): "Stopping a server every time it starts would keep it from ever running.",
             ("restart", "started"): "Restarting a server every time it starts would restart it forever.",
             ("update", "started"): "An update stops the server, so it can't run every time it starts.",
             ("start", "stopped"): "Starting a server every time it stops means it could never be stopped. "
                                   "Use Auto-restart for crashes instead."}


class ScheduleError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# reading and writing
# --------------------------------------------------------------------------- #
def state_path(base) -> Path:
    return Path(base) / "agent_state.json"


def runs_path(base) -> Path:
    return Path(base) / "runtime" / "schedule_runs.json"


def _read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _read_state(base) -> Tuple[dict, bool]:
    """agent_state.json and whether the file itself was unreadable (damaged). A damaged
    file falls back on its last good copy (.bak). A file another program holds for a
    moment is read again; if it stays held, ScheduleError is raised rather than
    treating it as empty (which would lose every server's tasks on the next save)."""
    p = state_path(base)
    for attempt in range(5):
        try:
            text = p.read_text(encoding="utf-8")
            break
        except FileNotFoundError:
            text = None
            break
        except OSError:
            if attempt == 4:
                raise ScheduleError("Couldn't read the task list just now (another program has it open). "
                                    "Try again in a moment.")
            time.sleep(0.2)
    if text is None:
        bak = _read(Path(str(p) + ".bak"))
        return (bak, False) if bak else ({}, False)
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data, False
    except ValueError:
        pass
    return _read(Path(str(p) + ".bak")), True


def load_state(base) -> dict:
    """The schedules file (falls back on its last good copy when damaged)."""
    try:
        return _read_state(base)[0]
    except ScheduleError:
        return {}


def load_runs(base) -> dict:
    runs = _read(runs_path(base))
    if not runs:
        runs = dict(load_state(base).get("last_runs") or {})   # older location
    return runs


def kind_of(key: str, cfg: dict) -> str:
    k = str(cfg.get("kind") or key)
    return k if k in KINDS else ""


def tasks(base, server_id: str, runs: Optional[dict] = None, now: Optional[float] = None) -> List[dict]:
    """The server's tasks, each with id, kind, its settings, a plain description and
    when it runs next (None when off)."""
    now = time.time() if now is None else now
    runs = load_runs(base) if runs is None else runs
    raw = (load_state(base).get("schedules") or {}).get(server_id) or {}
    out = []
    for key, cfg in raw.items() if isinstance(raw, dict) else []:
        if not isinstance(cfg, dict):
            continue
        kind = kind_of(key, cfg)
        if not kind:
            continue
        last = float(runs.get(server_id + "|" + key, 0) or 0)
        t = dict(cfg, id=key, kind=kind)
        t["text_when"] = describe(t)
        t["next"] = next_run(t, last, now)
        t["last"] = last or None
        out.append(t)
    order = list(KINDS)
    out.sort(key=lambda t: (order.index(t["kind"]), t["id"] != t["kind"], t["id"]))
    return out


def _write(base, fn) -> dict:
    """Re-read right before writing so a change made elsewhere meanwhile isn't lost."""
    from core import file_lock
    from core.paths import atomic_write_json, set_aside
    p = state_path(base)
    with file_lock.held(p):       # two saves at once: the second must build on the first
        state, damaged = _read_state(base)
        out = fn(state)
        if damaged:
            try:
                set_aside(p)                     # keep what was in the damaged file
            except OSError:
                pass
        atomic_write_json(p, state, keep_backup=True)
    return out


def _new_key(existing) -> str:
    while True:
        k = "t-" + _secrets.token_hex(3)
        if k not in existing:
            return k


def save(base, server_id: str, cfg: dict, task_id: Optional[str] = None) -> dict:
    """Add (task_id None) or change a task. Returns the stored task with its id."""
    kind = str(cfg.get("kind") or task_id or "")
    if task_id and task_id in KINDS:
        kind = task_id                       # an old-style key is always that kind
    clean = validate(kind, cfg)

    def apply(state):
        mine = state.setdefault("schedules", {}).setdefault(server_id, {})
        if task_id:
            if task_id not in mine and task_id not in KINDS:
                raise ScheduleError("That task is gone - it may have been deleted elsewhere.")
            old = mine.get(task_id) or {}
            if old and kind_of(task_id, old) and kind_of(task_id, old) != kind:
                raise ScheduleError("A task can't change its kind - add a new one instead.")
            key = task_id
        else:
            key = kind if kind not in mine else _new_key(mine)
        stored = dict(clean, since=time.time())
        if key != kind:
            stored["kind"] = kind
        mine[key] = stored
        return dict(stored, id=key, kind=kind)
    return _write(base, apply)


def delete(base, server_id: str, task_id: str) -> bool:
    def apply(state):
        mine = (state.get("schedules") or {}).get(server_id) or {}
        return mine.pop(task_id, None) is not None
    return _write(base, apply)


def copy_to(base, server_id: str, task_id: str, targets: List[str]) -> List[str]:
    """Give other servers (e.g. the rest of a cluster) the same task. A target that
    already has a task of that kind at the same time gets it replaced, not doubled."""
    src = next((t for t in tasks(base, server_id) if t["id"] == task_id), None)
    if src is None:
        raise ScheduleError("That task is gone - it may have been deleted elsewhere.")
    cfg = validate(src["kind"], src)
    done = []

    def apply(state):
        for sid in targets:
            if not sid or sid == server_id:
                continue
            mine = state.setdefault("schedules", {}).setdefault(sid, {})
            same = next((k for k, c in mine.items() if isinstance(c, dict) and kind_of(k, c) == src["kind"]
                         and _same_when(c, cfg)), None)
            key = same or (src["kind"] if src["kind"] not in mine else _new_key(mine))
            stored = dict(cfg, since=time.time())
            if key != src["kind"]:
                stored["kind"] = src["kind"]
            mine[key] = stored
            done.append(sid)
    _write(base, apply)
    return done


def _same_when(a: dict, b: dict) -> bool:
    return (a.get("mode") == b.get("mode") and a.get("event") == b.get("event")
            and list(a.get("times") or []) == list(b.get("times") or [])
            and list(a.get("days") or []) == list(b.get("days") or [])
            and float(a.get("hours") or 24) == float(b.get("hours") or 24))


# --------------------------------------------------------------------------- #
# what a valid task is
# --------------------------------------------------------------------------- #
def _times(v) -> List[str]:
    items = v if isinstance(v, list) else str(v or "").replace(";", ",").split(",")
    out = []
    for t in items:
        t = str(t).strip()
        if not t:
            continue
        try:
            h, m = (int(x) for x in t.split(":"))
            assert 0 <= h < 24 and 0 <= m < 60
        except Exception:
            raise ScheduleError("Use times like 04:30 (got '%s')." % t)
        hm = "%02d:%02d" % (h, m)
        if hm not in out:
            out.append(hm)
    return sorted(out)


def _days(v) -> List[int]:
    out = set()
    for d in v if isinstance(v, list) else str(v or "").replace(";", ",").split(","):
        if isinstance(d, str):
            d = d.strip()
            if not d:
                continue
            if d[:3].title() in DAYS:
                d = DAYS.index(d[:3].title())
        try:
            n = int(d)
            assert 0 <= n <= 6
        except Exception:
            raise ScheduleError("Unknown weekday '%s'." % d)
        out.add(n)
    return [] if len(out) == 7 else sorted(out)


def _warn(v) -> List[int]:
    items = v if isinstance(v, list) else str(v or "").replace(" ", "").split(",")
    out = []
    for x in items:
        if x in ("", None):
            continue
        try:
            n = int(x)
        except (TypeError, ValueError):
            raise ScheduleError("Warnings are minutes, like 10, 5, 1.")
        if n < 0 or n > 120:
            raise ScheduleError("Warn players at most 120 minutes ahead.")
        if n and n not in out:
            out.append(n)
    return sorted(out, reverse=True)


def validate(kind: str, cfg: dict) -> dict:
    if kind not in KINDS:
        raise ScheduleError("Pick what the task does: " + ", ".join(KINDS.values()) + ".")
    mode = cfg.get("mode") if cfg.get("mode") in ("interval", "event") else "daily"
    clean = {"enabled": bool(cfg.get("enabled", True)), "mode": mode}
    try:
        clean["hours"] = round(max(0.25, float(cfg.get("hours", 24) or 24)), 2)
    except (TypeError, ValueError):
        raise ScheduleError("Hours must be a number.")
    clean["times"] = _times(cfg.get("times"))
    clean["days"] = _days(cfg.get("days"))
    if mode == "daily" and not clean["times"] and clean["enabled"]:
        raise ScheduleError("Add at least one time of day, like 04:00.")
    if mode in ("interval", "event"):
        clean["times"], clean["days"] = [], []
    if mode == "event":
        event = str(cfg.get("event") or "")
        if event not in EVENTS:
            raise ScheduleError("Pick when it runs: " + ", ".join(v.lower() for v in EVENTS.values()) + ".")
        if (kind, event) in BAD_PAIRS:
            raise ScheduleError(BAD_PAIRS[(kind, event)])
        clean["event"] = event
        try:
            clean["delay_minutes"] = max(0, min(1440, int(float(cfg.get("delay_minutes", 0) or 0))))
        except (TypeError, ValueError):
            raise ScheduleError("The wait before it runs must be minutes.")
    if kind in WARN_KINDS:
        clean["warn_minutes"] = _warn(cfg.get("warn_minutes"))
    if kind in WAIT_KINDS:
        clean["skip_if_players"] = bool(cfg.get("skip_if_players"))
        try:
            clean["postpone_minutes"] = max(0, min(720, int(cfg.get("postpone_minutes", 120) or 0)))
        except (TypeError, ValueError):
            raise ScheduleError("Waiting time must be minutes.")
    if kind == "restart" and cfg.get("one_by_one") is True:
        clean["one_by_one"] = True      # an ARK cluster: one map at a time (see ark_cluster.power)
    if kind == "message":
        text = str(cfg.get("text") or "").strip()
        if clean["enabled"] and not text:
            raise ScheduleError("Write the message to announce.")
        if len(text) > 200 or any(c in text for c in "\r\n"):
            raise ScheduleError("Keep the message to one line (200 characters).")
        clean["text"] = text
    if kind == "command":
        lines = cfg.get("commands")
        if not isinstance(lines, list):
            lines = str(lines or cfg.get("text") or "").splitlines()
        lines = [str(x).strip() for x in lines if str(x).strip()]
        if clean["enabled"] and not lines:
            raise ScheduleError("Write the console command to send, like saveworld.")
        if len(lines) > 10 or any(len(x) > 300 for x in lines):
            raise ScheduleError("Up to 10 commands, one per line.")
        clean["commands"] = lines
        try:
            clean["gap_seconds"] = max(0, min(600, int(cfg.get("gap_seconds", 2) or 0)))
        except (TypeError, ValueError):
            raise ScheduleError("The pause between commands must be seconds.")
    if kind == "settings":
        vals = cfg.get("values")
        if not isinstance(vals, dict):
            raise ScheduleError("Pick the settings to change.")
        vals = {str(k).strip(): str("" if v is None else v).strip() for k, v in vals.items() if str(k).strip()}
        if clean["enabled"] and not vals:
            raise ScheduleError("Pick at least one setting to change.")
        if len(vals) > 30 or any(len(k) > 80 or len(v) > 200 or "\n" in v or "\r" in v for k, v in vals.items()):
            raise ScheduleError("Up to 30 settings, each on one line.")
        clean["values"] = vals
        clean["restart"] = bool(cfg.get("restart", True))
    name = str(cfg.get("label") or "").strip()[:60]
    if name:
        clean["label"] = name
    return clean


# --------------------------------------------------------------------------- #
# when
# --------------------------------------------------------------------------- #
def _slots(cfg: dict, day_start: float) -> List[float]:
    """The task's start times on the day that begins at day_start (local midnight)."""
    lt = time.localtime(day_start + 3 * 3600)   # mid-morning: safe from DST midnight jumps
    if cfg.get("days") and lt.tm_wday not in cfg["days"]:
        return []
    out = []
    for hm in cfg.get("times") or []:
        try:
            h, m = (int(x) for x in str(hm).split(":", 1))
        except ValueError:
            continue
        out.append(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, h, m, 0, 0, 0, -1)))
    return sorted(out)


def _midnight(t: float) -> float:
    lt = time.localtime(t)
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


CLOCK_SLACK = 3600.0     # a last run this far in the future means the clock was ahead


def due(cfg: dict, last: float, now: float) -> bool:
    """Daily: once per slot, at or after it (within CATCH_UP if the PC was asleep).
    Interval: every N hours since the last run (the first sighting only starts the clock).
    Event: never on the clock (they run when their event happens)."""
    if cfg.get("mode") == "event":
        return False
    if cfg.get("mode") == "daily":
        today = _midnight(now)
        try:
            since = float(cfg.get("since") or 0)
        except (TypeError, ValueError):
            since = 0.0
        if since > now + CLOCK_SLACK:
            since = 0.0         # set while the PC clock was ahead: no use as a starting point
        for day in (today - 86400, today):
            for slot in _slots(cfg, day):
                # catch up a missed time (PC asleep), but not one that passed before the
                # task was added or changed
                if slot <= now <= slot + CATCH_UP and last < slot and slot >= since:
                    return True
        return False
    try:
        hours = float(cfg.get("hours", 24) or 24)
    except (TypeError, ValueError):
        hours = 24.0
    if last <= 0:
        return False
    return (now - last) >= hours * 3600


def next_run(cfg: dict, last: float, now: float) -> Optional[float]:
    if not cfg or not cfg.get("enabled") or cfg.get("mode") == "event":
        return None
    if cfg.get("mode") == "daily":
        day = _midnight(now)
        for _ in range(8):
            for slot in _slots(cfg, day):
                if slot > now:
                    return slot
            day = _midnight(day + 36 * 3600)
        return None
    try:
        hours = float(cfg.get("hours", 24) or 24)
    except (TypeError, ValueError):
        hours = 24.0
    return (last or now) + hours * 3600


def describe(cfg: dict) -> str:
    """'Every day at 04:00', 'Mon, Thu at 04:00 and 16:00', 'Every 6 hours', 'When a player joins'."""
    if cfg.get("mode") == "event":
        text = EVENTS.get(cfg.get("event"), "When something happens")
        try:
            delay = int(cfg.get("delay_minutes") or 0)
        except (TypeError, ValueError):
            delay = 0
        return text + (", %d min later" % delay if delay else "")
    if cfg.get("mode") == "daily":
        times = [str(t) for t in cfg.get("times") or []]
        days = sorted(set(cfg.get("days") or []))
        if len(days) == 7:
            days = []
        if days == [0, 1, 2, 3, 4]:
            when = "Weekdays"
        elif days == [5, 6]:
            when = "Weekends"
        elif days:
            when = ", ".join(DAYS[d] for d in days)
        else:
            when = "Every day"
        if not times:
            return when
        at = times[0] if len(times) == 1 else ", ".join(times[:-1]) + " and " + times[-1]
        return "%s at %s" % (when, at)
    try:
        h = float(cfg.get("hours", 24) or 24)
    except (TypeError, ValueError):
        h = 24.0
    if h >= 24 and h % 24 == 0:
        d = int(h // 24)
        return "Every day" if d == 1 else "Every %d days" % d
    return "Every hour" if h == 1 else "Every %g hours" % h


def what(t: dict) -> str:
    """One line on what the task does."""
    k = t.get("kind")
    if k == "message":
        return 'Say "%s"' % (t.get("text") or "")
    if k == "command":
        cmds = t.get("commands") or []
        return "Send " + (", ".join(cmds[:3]) + (" ..." if len(cmds) > 3 else "") if cmds else "nothing yet")
    base = KINDS.get(k, k)
    if k == "settings":
        vals = t.get("values") or {}
        items = ["%s %s" % (key, v) for key, v in list(vals.items())[:3]]
        base = "Set " + ", ".join(items) + (" ..." if len(vals) > 3 else "")
        if t.get("restart"):
            base += ", then restart"
            if t.get("warn_minutes"):
                base += " (warns %s min before)" % ", ".join(str(x) for x in t["warn_minutes"])
        else:
            base += " (used at the next restart)"
        return base
    if k == "restart" and t.get("one_by_one"):
        base = "Restart the cluster one map at a time"
    if k in WARN_KINDS and t.get("warn_minutes"):
        base += " (warns %s min before)" % ", ".join(str(x) for x in t["warn_minutes"])
    return base


def due_tasks(state: dict, runs: dict, now: float, known_ids=None) -> Tuple[List[Tuple[str, str, dict]], bool]:
    """[(server_id, task_key, cfg)] to run now, and whether runs changed (interval
    tasks seen for the first time start their clock here). Marks them in runs."""
    out, changed = [], False
    for sid, mine in (state.get("schedules") or {}).items():
        if not isinstance(mine, dict) or (known_ids is not None and sid not in known_ids):
            continue
        for key, cfg in mine.items():
            if not isinstance(cfg, dict) or not cfg.get("enabled") or not kind_of(key, cfg):
                continue
            if cfg.get("mode") == "event":
                continue
            rk = sid + "|" + key
            last = float(runs.get(rk, 0) or 0)
            if last > now + CLOCK_SLACK:
                # it last ran while the PC clock was ahead (dead clock battery, a time sync
                # gone wrong): without this the task would wait until that future date
                print("[schedules] %s last ran at a time still to come - the PC clock was ahead; "
                      "starting this task's clock again" % rk)
                last = 0.0
                runs[rk] = 0
                changed = True
            if last <= 0 and cfg.get("mode", "interval") != "daily":
                runs[rk] = now
                changed = True
                continue
            if due(cfg, last, now):
                runs[rk] = now
                changed = True
                out.append((sid, key, dict(cfg, kind=kind_of(key, cfg))))
    order = list(KINDS)
    # at the same tick: back up before restarting/updating, announce last
    # settings change before a restart at the same time, so the restart uses them
    out.sort(key=lambda x: {"backup": 0, "settings": 0.5, "command": 1}.get(x[2]["kind"],
                                                                           2 + order.index(x[2]["kind"])))
    return out, changed


def event_tasks(state: dict, server_id: str, event: str) -> List[Tuple[str, dict]]:
    """[(task_key, cfg)] of the server's switched-on tasks that run when `event` happens."""
    mine = (state.get("schedules") or {}).get(server_id)
    out = []
    for key, cfg in (mine.items() if isinstance(mine, dict) else []):
        if (isinstance(cfg, dict) and cfg.get("enabled") and cfg.get("mode") == "event"
                and cfg.get("event") == event and kind_of(key, cfg)):
            out.append((key, dict(cfg, kind=kind_of(key, cfg))))
    out.sort(key=lambda x: {"backup": 0, "command": 1}.get(x[1]["kind"], 2))
    return out


_UNSAFE = re.compile(r"[^\w .\-\[\]()#@!]", re.UNICODE)


def safe_value(v) -> str:
    """A player or server name made safe to put in a console command or a chat line: no line
    breaks, quotes that end a command, semicolons or other command separators."""
    return _UNSAFE.sub("", str(v or ""))[:40].strip()


def fill(text: str, values: Optional[dict]) -> str:
    """Put {player} and {server} into a message or command. Unknown {words} stay as they are."""
    if not values:
        return text
    out = text
    for k in ("player", "server"):
        if k in values:
            out = out.replace("{%s}" % k, safe_value(values[k]))
    return out


def backup_wait(mine) -> Optional[float]:
    """The longest time in seconds between two backups by this server's own schedules, or None
    when no clock makes them."""
    if not isinstance(mine, dict):
        return None
    waits = []
    for key, cfg in mine.items():
        if not isinstance(cfg, dict):
            continue
        if not cfg.get("enabled"):
            continue
        if kind_of(key, cfg) != "backup":
            continue
        if cfg.get("mode") == "event":
            continue
        try:
            mode = cfg.get("mode")
            if mode == "daily":
                days = sorted({int(d) for d in cfg.get("days") or []})
                if not days:
                    waits.append(86400.0)
                else:
                    max_gap = 0
                    for i, day in enumerate(days):
                        next_day = days[(i + 1) % len(days)]
                        gap = (next_day - day) % 7
                        if gap == 0:
                            gap = 7
                        max_gap = max(max_gap, gap)
                    waits.append(max_gap * 86400.0)
            else:
                hours = float(cfg.get("hours", 24) or 24)
                waits.append(hours * 3600.0)
        except (TypeError, ValueError):
            continue
    return min(waits) if waits else None


def first_of_kind(mine, kind: str, enabled_only: bool = True) -> Optional[dict]:
    """The server's first task of a kind (its old-style key first) - for the checks that
    ask "are backups planned?"."""
    if not isinstance(mine, dict):
        return None
    keys = sorted(mine, key=lambda k: (k != kind, k))
    for k in keys:
        c = mine[k]
        if isinstance(c, dict) and kind_of(k, c) == kind and (c.get("enabled") or not enabled_only):
            return c
    return None

