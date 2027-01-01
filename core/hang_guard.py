"""Frozen servers: the game process is still there but the game stopped answering.

A crash is easy to see (the process ends). A freeze isn't: the program keeps
running, so auto-restart never kicks in, while players can't join. Tofu asks
each running server for its player list every 30 seconds. When a server
answered that question earlier in this run and then hasn't answered for
``freezeRestartMinutes`` minutes (per server, blank = off), Tofu restarts it,
the same careful way as a memory restart: players get a warning first (if the
game still takes it), at most one restart per COOLDOWN, never during the nightly
maintenance window, and a Discord post says what happened.

Only a server that answered in this run counts, so a game whose query port is
blocked or that has no query at all is never restarted by mistake.

With the restart off (or not due yet), a server quiet for ALERT_AFTER seconds
still gets one Discord alert per run ("frozen" in the alert settings), so the
owner hears about it without Tofu touching the server.
"""

from __future__ import annotations

import threading
import time
from typing import Callable, Dict, List, Optional

COOLDOWN = 30 * 60
MIN_MINUTES = 2
MAX_MINUTES = 120
SHOW_AFTER = 90          # seconds without an answer before the status says so
ALERT_AFTER = 10 * 60
WAKE_GAP = 5 * 60        # checks this far apart mean the PC slept (or the clock jumped)


def limit_minutes(srv: dict) -> float:
    try:
        v = float(srv.get("freezeRestartMinutes") or 0)
    except (TypeError, ValueError):
        return 0.0
    return 0.0 if v <= 0 else min(MAX_MINUTES, max(MIN_MINUTES, v))


def silent_for(rec: dict, now: Optional[float] = None) -> Optional[float]:
    """Seconds since the game last answered, if it answered earlier in this run."""
    now = time.time() if now is None else now
    ok = rec.get("query_ok_at")
    started = rec.get("started_at") or 0
    try:
        ok, started = float(ok), float(started)
    except (TypeError, ValueError):
        return None
    if not ok or ok < started:
        return None
    return max(0.0, now - ok)


def _mins(seconds: float) -> str:
    m = int(round(seconds / 60))
    return "%d minute%s" % (m, "" if m == 1 else "s")


class HangGuard:
    def __init__(self, mgr, notify: Optional[Callable[[str, str], None]] = None,
                 log: Callable[[str], None] = print, spawn=None, alerts=None, clock=None):
        self.mgr = mgr
        self.alerts = alerts
        self.alerted: Dict[str, float] = {}       # server -> the run (started_at) already alerted about
        self.notify = notify
        self.log = log
        self.last_action: Dict[str, float] = {}
        self.busy: set = set()
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, daemon=True, name="hang-guard").start())
        self.clock = clock or time.time      # the real time between checks, to notice a sleep
        self._last_step: Optional[float] = None
        self._woke_at = 0.0

    def step(self, statuses: List[dict], now: Optional[float] = None) -> List[str]:
        """Returns the ids of servers it decided to restart."""
        now = time.time() if now is None else now
        acted = []
        real = self.clock()
        if self._last_step is not None and abs(real - self._last_step) > WAKE_GAP:
            # Checks come once a minute, so a long gap means the PC slept (or its clock
            # jumped): every game's last answer is old now, but that says nothing about the
            # games. Count the silence from here instead.
            self._woke_at = now
            self.log("[INFO] the PC was asleep or its clock moved - giving the servers time to answer again")
        self._last_step = real
        if float(getattr(self.mgr, "maintenance_until", 0) or 0) > now:
            return acted
        for st in statuses:
            sid = st.get("id")
            if not sid or not st.get("isRunning") or st.get("state") not in (None, "running") \
                    or str(sid).startswith("@"):
                continue
            srv = self.mgr.get_server(sid) or {}
            limit = limit_minutes(srv)
            if sid in self.busy:
                continue
            rec = self.mgr._read_registry(sid)
            quiet = silent_for(rec, now)
            if quiet is None:
                continue
            if self._woke_at:
                quiet = min(quiet, max(0.0, now - self._woke_at))
            if not limit or quiet < limit * 60:
                if quiet >= ALERT_AFTER:
                    self._alert(sid, st.get("name") or srv.get("name") or sid, quiet, rec.get("started_at"))
                continue
            if sid in self.last_action and now - self.last_action[sid] < COOLDOWN:
                continue
            self.last_action[sid] = now
            self.busy.add(sid)
            acted.append(sid)
            name = st.get("name") or srv.get("name") or sid
            self.spawn(lambda sid=sid, name=name, quiet=quiet: self._restart(sid, name, quiet))
        return acted

    def _alert(self, sid, name, quiet, run):
        if self.alerts is None or self.alerted.get(sid) == run:
            return
        self.alerted[sid] = run
        try:
            self.alerts.notify("frozen", sid, "\U0001F9CA %s stopped responding" % name,
                               "The program is still running but the game hasn't answered for %s, so players may "
                               "not get in. Restart it if it doesn't come back. To have Tofu do that on its own, "
                               "set \"Restart when it freezes\" in the server's settings." % _mins(quiet),
                               level="warn")
        except Exception as e:
            self.log("[WARN] frozen alert: %s" % e)

    def _restart(self, sid, name, quiet):
        try:
            self.log("[FROZEN] %s hasn't answered for %s - restarting it" % (name, _mins(quiet)))
            try:
                self.mgr.warn_players([sid], action="restarting (the server stopped responding)", minutes=[1])
            except Exception as e:
                self.log("[WARN] frozen restart warning: %s" % e)
            if not self.mgr.is_running(sid):
                return
            self.mgr.restart_server(sid, user="freeze-guard")
            try:
                self.mgr._audit("freeze_restart", sid, user="freeze-guard", silent_minutes=round(quiet / 60))
            except Exception:
                pass
            if self.notify:
                self.notify("\U0001F9CA Restarted %s: it stopped responding" % name,
                            "The program was still running but the game hadn't answered for %s, so players "
                            "couldn't get in. Tofu restarted it." % _mins(quiet))
        except Exception as e:
            self.log("[ERROR] frozen restart of %s failed: %s" % (name, e))
        finally:
            self.busy.discard(sid)
