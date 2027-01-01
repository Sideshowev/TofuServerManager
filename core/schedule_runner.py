"""Runs one scheduled task (core/schedules.py) - used by the Watchdog when a task is
due and by the panels' "Run now". Blocking; call it from a worker thread."""

from __future__ import annotations

import threading
import time
from typing import Callable, Optional

_locks: dict = {}
_locks_guard = threading.Lock()


def server_lock(server_id: str) -> threading.Lock:
    """One task at a time per server (a backup and a restart due at the same minute
    run one after the other instead of the second being dropped)."""
    with _locks_guard:
        return _locks.setdefault(server_id, threading.Lock())


def _count(mgr, sid):
    """Players online now: a number, 0 when the server isn't running, None when it can't be told."""
    online = mgr.player_count(sid)
    if online is not None:
        return online
    try:
        if not mgr.is_running(sid):
            return 0
    except Exception:
        pass
    try:
        online = mgr.poll_players(sid)        # the last count was too old: ask the game now
    except Exception:
        online = None
    if isinstance(online, (tuple, list)):
        online = online[0] if online else None
    elif isinstance(online, dict):
        online = online.get("count")
    return online if online is not None else mgr.player_count(sid)


def _ever_counted(mgr, sid) -> bool:
    """Whether this server has ever told Tofu how many players were on."""
    try:
        return bool((mgr._read_registry(sid) or {}).get("players_at"))
    except Exception:
        return False


def _group_count(mgr, sids):
    """Players on all of these servers: None when one that runs can't say."""
    total = 0
    for x in sids:
        n = _count(mgr, x)
        if n is None:
            return None
        total += n
    return total


def _wait_for_empty(mgr, sid, name, cfg, log, wait, group=None) -> bool:
    """group: every server the task touches (an update stops every map of an ARK install, so all of
    them have to be empty, not just the map the task is on)."""
    if not cfg.get("skip_if_players"):
        return True
    sids = list(group or [sid])
    limit = time.time() + float(cfg.get("postpone_minutes", 120) or 0) * 60
    while True:
        online = _group_count(mgr, sids)
        if online is None and not any(_ever_counted(mgr, x) for x in sids):
            log(f"[INFO] {name}: this server doesn't report its players, so the task runs without waiting")
            return True
        if online == 0:
            return True
        if time.time() >= limit:
            if online is None:
                log(f"[INFO] {name}: couldn't tell whether players were online; skipping this scheduled run")
            else:
                log(f"[INFO] {name}: still {online} player(s) online; skipping this scheduled run")
            return False
        if online is None:
            log(f"[INFO] {name}: the player count isn't answering right now; postponing")
        else:
            log(f"[INFO] {name}: {online} player(s) online; postponing")
        if wait(300):
            return False


def _restart_cluster(mgr, sid, name, cfg, log, user) -> Optional[dict]:
    """Restart every map of this server's ARK cluster one at a time. None = not in a cluster with
    other maps, so the caller restarts just this server."""
    from core import ark_cluster
    srv = mgr.get_server(sid) or {}
    cid = srv.get("clusterId")
    if not (cid and ark_cluster.is_ark(srv)) or len(ark_cluster.scope(mgr, sid)["members"]) < 2:
        return None
    job = ark_cluster.POWER.get(cid) or {}
    if job.get("state") == "working" or time.time() - (job.get("finished") or 0) < 30 * 60:
        return {"ran": False, "note": "The cluster was already restarted one map at a time just now."}
    log(f"[INFO] scheduled restart of cluster {cid}, one map at a time (from {name})")
    res = ark_cluster.power(mgr, sid, "restart", user=user, background=False,
                            warn_minutes=cfg.get("warn_minutes") or [])
    return {"ran": bool(res.get("maps")) and len(res.get("failed") or []) < res.get("maps", 0),
            "note": res.get("note", "")}


def _task_name(cfg: dict) -> str:
    """What the owner called this task, or else what it does."""
    from core.schedules import KINDS
    return cfg.get("label") or KINDS.get(cfg.get("kind")) or "Scheduled task"


def run_task(mgr, api, sid: str, cfg: dict, log: Callable[[str], None] = print, alerts=None,
             wait: Optional[Callable[[float], bool]] = None, user: str = "schedule",
             lock_timeout: float = 3 * 3600) -> dict:
    """Do the task. `wait(seconds)` sleeps and returns True if the caller is shutting
    down. Returns {"ran": bool, "note": str}."""
    wait = wait or (lambda s: time.sleep(s) or False)
    kind = cfg.get("kind")
    srv = mgr.get_server(sid) or {}
    name = srv.get("name", sid)
    lock = server_lock(sid)
    if not lock.acquire(timeout=lock_timeout):
        log(f"[INFO] scheduled {kind} for {name} skipped (another task kept running)")
        return {"ran": False, "note": "Another task for this server was still running."}
    try:
        if cfg.get("vars"):      # an event task: {player} and {server} filled in
            from core import schedules as _sch
            cfg = dict(cfg)
            if cfg.get("text"):
                cfg["text"] = _sch.fill(str(cfg["text"]), cfg["vars"])
            if cfg.get("commands"):
                cfg["commands"] = [_sch.fill(str(c), cfg["vars"]) for c in cfg["commands"]]
        if kind == "message":
            text = (cfg.get("text") or "").strip()
            if not (text and mgr.is_running(sid)):
                return {"ran": False, "note": "The server isn't running."}
            ok = mgr.broadcast(sid, text)
            if ok:
                log(f"[INFO] {name}: announced \"{text[:60]}\"")
            return {"ran": bool(ok), "note": "Announced." if ok else "This game can't take in-game messages "
                                                                      "from Tofu (no RCON or console)."}
        if kind == "backup":
            r = mgr.backup_server_world(sid, reason="scheduled" if user == "schedule" else "manual")
            log(f"[INFO] scheduled backup {name}: {r['files']} files -> {r['zip_path']}"
                + (f" ({r['pruned']} old removed)" if r.get("pruned") else ""))
            if r.get("warning"):
                log(f"[WARN] {name}: {r['warning']}")
                if alerts:
                    alerts.backup_failed(sid, r["warning"])
            if r.get("mirror_error"):
                log(f"[WARN] {name}: copy to the second backup folder failed: {r['mirror_error']}")
                if alerts:
                    alerts.backup_failed(sid, "The backup was made, but copying it to the second backup "
                                              "folder failed: " + r["mirror_error"])
            return {"ran": True, "note": "Backed up %d files." % r.get("files", 0)}
        if kind == "start":
            if mgr.is_running(sid):
                return {"ran": False, "note": "It was already running."}
            mgr.start_server(sid, user=user)
            log(f"[INFO] scheduled start: {name}")
            return {"ran": True, "note": "Started."}
        if kind in ("restart", "stop", "command"):
            if not mgr.is_running(sid):
                return {"ran": False, "note": "The server isn't running."}
            if not _wait_for_empty(mgr, sid, name, cfg, log, wait):
                return {"ran": False, "note": "Players stayed online, so it was skipped this time."}
            if kind == "command":
                sent = 0
                for i, c in enumerate(cfg.get("commands") or []):
                    if i and cfg.get("gap_seconds"):
                        if wait(float(cfg["gap_seconds"])):
                            break
                    mgr.send_console_command(sid, c, user=user)
                    sent += 1
                log(f"[INFO] {name}: sent {sent} scheduled command(s)")
                return {"ran": sent > 0, "note": "Sent %d command(s)." % sent}
            if kind == "restart" and cfg.get("one_by_one"):
                rolled = _restart_cluster(mgr, sid, name, cfg, log, user)
                if rolled is not None:
                    return rolled
            action = "restarting" if kind == "restart" else "shutting down"
            log(f"[INFO] scheduled {kind}: {name}")
            mgr.warn_players([sid], action, cfg.get("warn_minutes") or [])
            if kind == "restart":
                mgr.restart_server(sid, user=user)
                return {"ran": True, "note": "Restarted."}
            mgr.stop_server(sid, user=user)
            return {"ran": True, "note": "Stopped."}
        if kind == "settings":
            from core import settings_switch
            r = settings_switch.apply(mgr, sid, cfg.get("values") or {}, user=user)
            log(f"[INFO] {name}: changed {r['saved']} setting(s) on schedule")
            missed = ""
            if r.get("failed"):
                text = "; ".join("%s: %s" % (f.get("label"), f.get("error")) for f in r["failed"])
                missed = " Not changed: %s." % text
                log(f"[WARN] {name}: some settings weren't changed: " + text)
                if alerts is not None:
                    alerts.on_event("task_failed", sid, {"name": name, "task": _task_name(cfg),
                                                         "error": "Some settings weren't changed: " + text})
            targets = [sid]
            if srv.get("clusterId") and settings_switch._is_ark(srv):   # ARK rules go to every map
                targets += [s["id"] for s in mgr.load_servers()
                            if s.get("clusterId") == srv["clusterId"] and s.get("id") != sid]
            targets = [x for x in targets if mgr.is_running(x)]
            if cfg.get("restart") and targets:
                mgr.warn_players(targets, "restarting", cfg.get("warn_minutes") or [])
                failed = []
                for x in targets:
                    try:
                        mgr.restart_server(x, user=user)
                    except Exception as e:
                        n = (mgr.get_server(x) or {}).get("name") or x
                        log(f"[ERROR] {n}: couldn't restart for its new settings: {e}")
                        failed.append("%s (%s)" % (n, e))
                if failed:
                    return {"ran": len(failed) < len(targets),
                            "note": "Changed %d setting(s), but couldn't restart %s." % (r["saved"], ", ".join(failed))
                                    + missed}
                return {"ran": True, "note": "Changed %d setting(s) and restarted." % r["saved"] + missed}
            return {"ran": True, "note": "Changed %d setting(s); they're used from the next start." % r["saved"] + missed}
        if kind == "update":
            try:
                group = mgr.update_group(sid)
            except Exception:
                group = [sid]
            if not _wait_for_empty(mgr, sid, name, cfg, log, wait, group=group):
                return {"ran": False, "note": "Players stayed online, so it was skipped this time."}
            params = {"server_id": sid, "warn_minutes": cfg.get("warn_minutes") or []}
            if cfg.get("skip_if_players"):
                params["skip_if_players"] = True       # someone joined a map in the meantime: not now
            resp = api.process("server.update", params, user_id=user)
            if not resp.success:
                log(f"[ERROR] scheduled update {name}: {resp.error}")
                if alerts:
                    alerts.on_event("update_failed", sid, {"name": name, "error": resp.error})
                return {"ran": False, "note": "Update failed: %s" % resp.error}
            status = (resp.data or {}).get("status")
            log(f"[INFO] scheduled update {name}: {status}")
            return {"ran": True, "note": str(status or "Checked for an update.")}
        return {"ran": False, "note": "Unknown task."}
    except Exception as e:
        log(f"[ERROR] scheduled {kind} {sid}: {e}")
        if alerts and kind == "backup":
            alerts.backup_failed(sid, str(e))
        elif alerts and kind == "update":
            alerts.on_event("update_failed", sid, {"name": name, "error": str(e)})
        elif alerts and kind == "start":
            alerts.on_event("start_failed", sid, {"name": name, "error": str(e), "when": "schedule"})
        elif alerts and kind in ("settings", "command"):
            alerts.on_event("task_failed", sid, {"name": name, "task": _task_name(cfg), "error": str(e)})
        return {"ran": False, "note": "Failed: %s" % e}
    finally:
        lock.release()
