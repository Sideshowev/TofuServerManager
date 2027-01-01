"""Things that happen on a server, and the tasks that run when they do.

PlayerWatch looks at the once-a-minute statuses and works out who joined and who left
(player_joined / player_left with the name, first_player, server_empty). The first look
at a running server only learns who is there, so restarting the Watchdog doesn't welcome
everyone again; a server that stops is forgotten (no one "leaves" a stopped server).

EventTasks runs a server's event tasks (core.schedules, mode "event") when their event
happens, after their delay, with {player} and {server} filled in. Each task runs at most
once a minute per player, so a flood of joins or a task that causes its own event can't
loop.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Callable, Dict, List, Optional, Set, Tuple

COOLDOWN = 60.0


def _names(status: dict) -> Optional[Set[str]]:
    """Who's on, or None when the game only gives a count."""
    raw = status.get("players")
    if not raw:
        return None if int(status.get("playerCount") or 0) else set()
    out = set()
    for p in raw:
        n = p.get("name") if isinstance(p, dict) else p
        n = re.sub(r"[\x00-\x1f]", "", str(n or "")).strip()[:40]
        if n and n != "None":
            out.add(n)
    return out if out else (None if int(status.get("playerCount") or 0) else set())


class PlayerWatch:
    def __init__(self):
        self._seen: Dict[str, Tuple[Optional[Set[str]], int]] = {}

    def step(self, statuses: List[dict]) -> List[Tuple[str, str, dict]]:
        """[(event, server_id, info)] since the last look."""
        out = []
        running = set()
        for st in statuses or []:
            sid = st.get("id")
            if not sid or not st.get("isRunning"):
                continue
            running.add(sid)
            names = _names(st)
            try:
                count = len(names) if names is not None else int(st.get("playerCount") or 0)
            except (TypeError, ValueError):
                continue
            info = {"name": st.get("name") or sid}
            prev = self._seen.get(sid)
            self._seen[sid] = (names, count)
            if prev is None:
                continue                 # first look: only learn who's here
            old_names, old_count = prev
            if names is not None and old_names is not None:
                for n in sorted(names - old_names):
                    out.append(("player_joined", sid, dict(info, player=n)))
                for n in sorted(old_names - names):
                    out.append(("player_left", sid, dict(info, player=n)))
            if old_count == 0 and count > 0:
                first = sorted(names)[0] if names else ""
                out.append(("first_player", sid, dict(info, player=first, players=count)))
            elif old_count > 0 and count == 0:
                out.append(("server_empty", sid, dict(info)))
        for sid in [s for s in self._seen if s not in running]:
            del self._seen[sid]
        return out


class EventTasks:
    def __init__(self, load_state: Callable[[], dict], run: Callable[[str, dict], object],
                 log: Callable[[str], None] = print,
                 wait: Optional[Callable[[float], bool]] = None,
                 spawn: Optional[Callable[[Callable[[], None]], None]] = None,
                 clock: Callable[[], float] = time.time):
        self.load_state = load_state
        self.run = run
        self.log = log
        self.wait = wait or (lambda s: time.sleep(s) or False)
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True, name="event-task").start())
        self.clock = clock
        self._last: Dict[tuple, float] = {}
        self._lock = threading.Lock()

    def on_event(self, event: str, server_id: str, info: dict) -> int:
        """Start every task waiting for this event; returns how many were started."""
        from core import schedules
        if event not in schedules.EVENTS or not server_id:
            return 0
        try:
            todo = schedules.event_tasks(self.load_state() or {}, server_id, event)
        except Exception as e:  # noqa: BLE001
            self.log("[WARN] event tasks: %s" % e)
            return 0
        started = 0
        now = self.clock()
        for key, cfg in todo:
            who = info.get("player") if event in schedules.PLAYER_EVENTS else ""
            mark = (server_id, key, who)
            with self._lock:
                if now - self._last.get(mark, -1e9) < COOLDOWN:
                    continue
                self._last[mark] = now
            values = {"server": info.get("name") or server_id}
            if info.get("player"):
                values["player"] = info["player"]
            job = dict(cfg, vars=values)
            self.spawn(lambda job=job, key=key: self._go(server_id, key, job, event))
            started += 1
        return started

    def _go(self, server_id, key, job, event):
        delay = float(job.get("delay_minutes") or 0) * 60
        if delay and self.wait(delay):
            return
        self.log("[INFO] %s: running task %s (%s)" % (job["vars"].get("server"), job.get("label") or job["kind"],
                                                     event.replace("_", " ")))
        try:
            self.run(server_id, job)
        except Exception as e:  # noqa: BLE001
            self.log("[ERROR] event task %s: %s" % (key, e))
