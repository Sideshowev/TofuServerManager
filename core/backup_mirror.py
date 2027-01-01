"""Catch up on backup copies the second backup folder missed.

Every backup is also copied to the second backup folder (Settings > "Also copy
backups to": another drive, a NAS or a shared folder on another PC). When that
folder can't be reached at the moment of a backup (the NAS was asleep, the
other PC was off, the USB drive was unplugged) the copy used to be skipped for
good, so the "off-site" copies quietly fell behind.

Now Tofu remembers what's missing and fills the gap:

* ``missing()`` lists backups on this PC that the second folder lacks (or has
  only half of) - only the ones the copy would keep anyway (the newest
  ``backup_keep`` plus any marked "keep");
* ``catch_up()`` copies them, newest first, safely (``.partial`` then rename)
  and checks the size;
* the Watchdog tries every 15 minutes while copies are missing and every
  6 hours otherwise (``due()``), so a NAS that wakes up gets filled without
  anyone pressing anything;
* after a day of failed copies the alert channel is told once, and told again
  when everything is copied.

Everything that touches the second folder runs with a time limit, because a
network path to an offline PC can hang for minutes.
"""

from __future__ import annotations

import os
import shutil
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

RETRY_SECONDS = 15 * 60
CHECK_SECONDS = 6 * 3600
ALERT_AFTER = 24 * 3600
LOOK_TIMEOUT = 10.0


def target(mgr) -> str:
    return (mgr.get_setting("backup_mirror_dir", "") or "").strip()


def _keep(mgr) -> int:
    try:
        return int(mgr.get_setting("backup_keep", 10) or 10)
    except (TypeError, ValueError):
        return 10


# Copies that ran past their time limit keep going in the background (a slow
# NAS can take longer than the limit). Remember them, so the next catch-up
# doesn't start a second copy of the same backup on top of the first.
_COPYING: Dict[tuple, threading.Thread] = {}
_COPYING_LOCK = threading.Lock()


def still_copying(sid: str, name: str) -> bool:
    with _COPYING_LOCK:
        t = _COPYING.get((sid, name))
        if t is not None and not t.is_alive():
            _COPYING.pop((sid, name), None)
            t = None
        return t is not None


def _limited(fn, timeout: float, track: Optional[tuple] = None):
    """Run fn() with a time limit. Returns (finished, result_or_exception).
    track: a (server id, file name) key - while that run is still going, even
    after the time limit, still_copying() says so."""
    box: list = []

    def run():
        try:
            box.append((True, fn()))
        except Exception as e:      # noqa: BLE001 - handed back to the caller
            box.append((False, e))
        finally:
            if track is not None:
                with _COPYING_LOCK:
                    if _COPYING.get(track) is threading.current_thread():
                        _COPYING.pop(track, None)
    t = threading.Thread(target=run, daemon=True)
    if track is not None:
        with _COPYING_LOCK:
            _COPYING[track] = t
    t.start()
    t.join(timeout)
    if t.is_alive() or not box:
        return False, TimeoutError("the second backup folder didn't answer in time")
    return box[0]


def wanted(mgr, sid: str) -> List[Path]:
    """The backups of one server that the second folder should hold, newest first."""
    from core import backup_notes
    folder = mgr.config_path.parent / "backups" / sid
    if not folder.is_dir():
        return []
    from core import backup_retention
    try:
        kept = backup_notes.kept(folder)
    except OSError:       # only decides what to copy, nothing is removed here
        kept = set()
    regular = [f for f in folder.glob("*.zip") if not f.name.startswith("pre_restore_")]
    regular.sort(key=lambda f: f.stat().st_mtime, reverse=True)
    t = backup_retention.tiers(mgr)
    t["keep"] = _keep(mgr)
    items = [(f.name, f.stat().st_mtime, f.stat().st_size) for f in regular if f.name not in kept]
    stay = backup_retention.choose(items, t["keep"], t["daily"], t["weekly"], t["monthly"], t["max_gb"],
                                   sum(f.stat().st_size for f in regular if f.name in kept))
    whole = backup_notes.last_whole(folder, folder)     # never deleted here, so it belongs there too
    return [f for f in regular if f.name in kept or f.name in stay or f.name in whole]


def missing(mgr, timeout: float = LOOK_TIMEOUT) -> dict:
    """{"ok": bool, "missing": {sid: [names]}, "count", "bytes", "error"?}

    ok False means the second folder couldn't be looked at (offline, no
    permission); then every wanted backup counts as missing."""
    tgt = target(mgr)
    if not tgt:
        return {"ok": True, "missing": {}, "count": 0, "bytes": 0, "off": True}
    plan: Dict[str, List[Path]] = {}
    for srv in mgr.load_servers():
        sid = srv.get("id")
        if sid and not str(sid).startswith("@"):
            files = wanted(mgr, sid)
            if files:
                plan[sid] = files

    def look():
        try:        # a new folder on a drive that's there is fine; an offline PC isn't
            os.makedirs(tgt, exist_ok=True)
        except OSError:
            pass
        if not os.path.isdir(tgt):
            raise FileNotFoundError("Can't reach " + tgt)
        out = {}
        for sid, files in plan.items():
            for f in files:
                there = Path(tgt) / sid / f.name
                try:
                    same = there.stat().st_size == f.stat().st_size
                except OSError:
                    same = False
                if not same:
                    out.setdefault(sid, []).append(f.name)
        return out
    ok, res = _limited(look, timeout)
    if ok:
        gaps = res
        error = None
    else:
        gaps = {sid: [f.name for f in files] for sid, files in plan.items()}
        error = str(res)
    count = sum(len(v) for v in gaps.values())
    size = 0
    for sid, names in gaps.items():
        for n in names:
            try:
                size += (mgr.config_path.parent / "backups" / sid / n).stat().st_size
            except OSError:
                pass
    out = {"ok": ok, "missing": gaps, "count": count, "bytes": size}
    if error:
        out["error"] = error
    return out


def catch_up(mgr, notify: Optional[Callable[[str, str], None]] = None,
             log: Callable[[str], None] = print, now: Optional[float] = None,
             timeout: float = LOOK_TIMEOUT) -> dict:
    """Copy every backup the second folder is missing. Returns
    {"copied": n, "failed": n, "left": n, "error"?}."""
    now = time.time() if now is None else now
    tgt = target(mgr)
    if not tgt:
        return {"copied": 0, "failed": 0, "left": 0, "off": True}
    gap = missing(mgr, timeout=timeout)
    copied = failed = busy = 0
    error = gap.get("error")
    if gap["ok"]:
        for sid, names in gap["missing"].items():
            src_dir = mgr.config_path.parent / "backups" / sid
            # newest first: if the folder fills up, the freshest worlds are safe
            names = sorted(names, key=lambda n: (src_dir / n).stat().st_mtime if (src_dir / n).exists() else 0,
                           reverse=True)
            for name in names:
                src = src_dir / name
                if not src.exists():
                    continue
                if still_copying(sid, name):
                    # an earlier copy of this file is still going (slow link):
                    # let it finish rather than start a second one beside it
                    busy += 1
                    continue
                done, res = _limited(lambda s=src, i=sid: mgr.mirror_backup(i, s), max(timeout, 600.0),
                                     track=(sid, name))
                if done and isinstance(res, dict) and res.get("copied"):
                    copied += 1
                else:
                    failed += 1
                    error = (res.get("error") if done and isinstance(res, dict) else str(res)) or error
                    break       # the folder went away again; try later
            if failed:
                break
    left = missing(mgr, timeout=timeout)
    result = {"copied": copied, "failed": failed, "left": left["count"]}
    if busy:
        result["busy"] = busy
    if left.get("error") and not error:
        error = left["error"]
    if error and left["count"]:
        result["error"] = error
    _note(mgr, now, left["count"], result.get("error"), notify)
    if copied or left["count"]:
        log("[INFO] backup copies: %d copied, %d still missing%s" % (
            copied, left["count"], (" (" + result["error"] + ")") if result.get("error") else ""))
    return result


def _note(mgr, now: float, left: int, error: Optional[str], notify) -> None:
    """Keep the waiting count in mirror_status.json and tell the alert channel
    after a day of missing copies (once), and again when they're all copied."""
    st = mgr.mirror_status() or {}
    st["checked"] = now
    st["waiting"] = left
    if left:
        st.setdefault("behind_since", now)
        if error:
            st["error"] = error
            st["ok"] = False
        if (notify and not st.get("alerted") and now - float(st.get("behind_since") or now) >= ALERT_AFTER):
            notify("⚠️ Backups aren't reaching the second backup folder",
                   "%d backup%s haven't been copied to %s since %s. Tofu keeps trying every 15 minutes - "
                   "check that the drive or PC is on and reachable." % (
                       left, "" if left == 1 else "s", target(mgr),
                       time.strftime("%b %d %H:%M", time.localtime(float(st["behind_since"])))))
            st["alerted"] = now
    else:
        if st.get("alerted") and notify:
            notify("✅ Backup copies caught up", "Every backup is in the second backup folder again.")
        for k in ("behind_since", "alerted"):
            st.pop(k, None)
        if st.get("ok") is False and not error:
            st["ok"] = True
            st.pop("error", None)
    _save_status(mgr, st)


def _save_status(mgr, st: dict) -> None:
    try:
        from core.paths import atomic_write_json
    except Exception:       # pragma: no cover - older layouts
        atomic_write_json = None
    p = mgr.config_path.parent / "runtime" / "mirror_status.json"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        if atomic_write_json:
            atomic_write_json(p, st)
        else:
            import json
            p.write_text(json.dumps(st), encoding="utf-8")
    except Exception:
        pass


def due(mgr, now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    if not target(mgr):
        return False
    st = mgr.mirror_status() or {}
    last = float(st.get("checked") or 0)
    behind = st.get("waiting") or st.get("ok") is False
    return now - last >= (RETRY_SECONDS if behind else CHECK_SECONDS)


def text(st: dict) -> str:
    """One line for the settings screens."""
    n = int(st.get("waiting") or 0)
    if n:
        return "%d backup%s waiting to be copied%s" % (
            n, "" if n == 1 else "s", (" - " + str(st["error"])) if st.get("error") else "")
    if st.get("ok") is False:
        return "Last copy failed: " + str(st.get("error") or "")
    if st.get("ok"):
        return "Every backup is copied"
    return ""
