"""Copy backups to cloud storage with rclone (Google Drive, OneDrive, Dropbox, Backblaze B2,
Amazon S3, Wasabi, an SFTP box... anything rclone can reach).

Tofu doesn't hold any cloud passwords itself. The owner sets up a "remote" once with
rclone's own setup (``rclone config``), and Tofu only gets its name, for example
``gdrive:Tofu backups``. Every backup the second copy would keep (the newest ones plus
the daily/weekly/monthly ones and any marked "keep") is then uploaded to
``<remote>/<server id>/<backup name>``.

* ``missing()`` asks the cloud which backups are there (by name and size);
* ``catch_up()`` uploads what's missing, newest first, and - only when the owner turned
  "also remove old ones there" on - deletes Tofu backups there that the local rules
  no longer keep. Nothing outside Tofu's own server folders is ever deleted;
* the Watchdog runs it every 15 minutes while uploads are missing and every 6 hours
  otherwise (``due()``), and tells the alert channel after a day of failures.

rclone runs as a plain program with a list of arguments (never through a shell) and
with time limits, so a slow upload or a dead network can't hang Tofu.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional

RETRY_SECONDS = 15 * 60
CHECK_SECONDS = 6 * 3600
ALERT_AFTER = 24 * 3600
LIST_TIMEOUT = 120.0
UPLOAD_TIMEOUT = 6 * 3600.0
TEST_TIMEOUT = 45.0

# name:path - the name is what "rclone config" made; the path is optional
_REMOTE = re.compile(r"^[A-Za-z0-9_][\w .@+-]{0,63}:[^\r\n\x00\"'`|;&<>]{0,200}$")


class CloudError(RuntimeError):
    pass


def remote(mgr) -> str:
    return clean_remote(mgr.get_setting("backup_cloud_remote", "") or "") or ""


def clean_remote(text) -> Optional[str]:
    """The remote tidied ("gdrive:Tofu/" -> "gdrive:Tofu"), "" for none, None if it can't be one."""
    t = str(text or "").strip().replace("\\", "/")
    if not t:
        return ""
    if not _REMOTE.match(t) or ".." in t.split(":", 1)[1].split("/") or t.startswith("-"):
        return None
    head, path = t.split(":", 1)
    path = "/".join(p for p in path.split("/") if p)
    return head + ":" + path


def prune_on(mgr) -> bool:
    return mgr.get_setting("backup_cloud_prune", False) is True


def rclone_path(mgr) -> Optional[str]:
    """rclone: the path set in Settings, else next to Tofu (tools/), else on PATH."""
    set_path = str(mgr.get_setting("rclone_path", "") or "").strip()
    if set_path:
        return set_path if os.path.isfile(set_path) else None
    exe = "rclone.exe" if os.name == "nt" else "rclone"
    for folder in (Path(mgr.config_path).parent / "tools", Path(__file__).resolve().parent.parent / "tools"):
        if (folder / exe).is_file():
            return str(folder / exe)
    return shutil.which("rclone")


def _tidy_error(text: str) -> str:
    """The last useful line of rclone's error output, short, without anything after a
    token=/password= style word in case a remote's settings show up in it."""
    lines = [ln.strip() for ln in str(text or "").splitlines() if ln.strip()]
    useful = [ln for ln in lines if " ERROR " in ln or "Failed" in ln or "error" in ln.lower()] or lines
    line = useful[-1] if useful else "rclone stopped with an error"
    line = re.sub(r"^\d{4}/\d\d/\d\d \d\d:\d\d:\d\d\s+(ERROR|NOTICE|INFO)\s*:\s*", "", line)
    line = re.sub(r"(?i)\b(token|password|pass|secret|key|client_secret)\s*[=:]\s*\S+", r"\1=…", line)
    return line[:300]


def _run(mgr, args: List[str], timeout: float) -> str:
    """Run rclone with these arguments; its output, or CloudError with a short reason."""
    exe = rclone_path(mgr)
    if not exe:
        raise CloudError("rclone isn't installed. Get it from rclone.org, set up your cloud with "
                         "\"rclone config\", then try again.")
    kw = {}
    if os.name == "nt":
        kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        p = subprocess.run([exe] + list(args), capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", **kw)
    except subprocess.TimeoutExpired:
        raise CloudError("the cloud didn't answer in time") from None
    except OSError as e:
        raise CloudError("couldn't run rclone: %s" % (e.strerror or e)) from None
    if p.returncode != 0:
        raise CloudError(_tidy_error(p.stderr or p.stdout))
    return p.stdout or ""


def _join(rem: str, *parts: str) -> str:
    head, path = rem.split(":", 1)
    return head + ":" + "/".join(p.strip("/") for p in (path,) + parts if p and p.strip("/"))


def remotes(mgr) -> List[str]:
    """The remotes rclone knows about (names only)."""
    out = _run(mgr, ["listremotes"], TEST_TIMEOUT)
    return [ln.strip() for ln in out.splitlines() if ln.strip().endswith(":")]


def test(mgr, rem: str) -> dict:
    """Can Tofu reach this remote? {"ok", "error"?, "remote"}"""
    clean = clean_remote(rem)
    if not clean:
        return {"ok": False, "error": "Write it like gdrive:Tofu backups (a remote from \"rclone config\", "
                                      "a colon, then a folder)."}
    name = clean.split(":", 1)[0] + ":"
    try:
        known = remotes(mgr)
        if name not in known:
            return {"ok": False, "remote": clean,
                    "error": "rclone has no remote called %s%s" % (
                        name, " (it knows %s)" % ", ".join(known[:8]) if known else
                        " - set one up with \"rclone config\" first")}
        _run(mgr, ["mkdir", clean], TEST_TIMEOUT)
        _run(mgr, ["lsf", "--max-depth", "1", clean], TEST_TIMEOUT)
    except CloudError as e:
        return {"ok": False, "remote": clean, "error": str(e)}
    return {"ok": True, "remote": clean}


def listing(mgr, rem: str, timeout: float = LIST_TIMEOUT) -> Dict[str, int]:
    """{"<server id>/<file>": size} for every file under the remote."""
    out = _run(mgr, ["lsf", "-R", "--files-only", "--format", "sp", "--separator", "|", rem], timeout)
    files = {}
    for ln in out.splitlines():
        size, _, path = ln.partition("|")
        if path and size.strip().lstrip("-").isdigit():
            files[path.strip().replace("\\", "/")] = int(size)
    return files


def _plan(mgr) -> Dict[str, List[Path]]:
    from core import backup_mirror
    plan = {}
    for srv in mgr.load_servers():
        sid = srv.get("id")
        if sid and not str(sid).startswith("@"):
            files = backup_mirror.wanted(mgr, sid)
            if files:
                plan[sid] = files
    return plan


def missing(mgr, timeout: float = LIST_TIMEOUT) -> dict:
    """{"ok", "missing": {sid: [names]}, "extra": {sid: [names]}, "count", "bytes", "error"?}

    extra: Tofu backups in the cloud that the local rules no longer keep (only for this
    PC's servers and only .zip files). ok False: the cloud couldn't be listed."""
    rem = remote(mgr)
    if not rem:
        return {"ok": True, "missing": {}, "extra": {}, "count": 0, "bytes": 0, "off": True}
    plan = _plan(mgr)
    try:
        there = listing(mgr, rem, timeout)
        ok, error = True, None
    except CloudError as e:
        there, ok, error = {}, False, str(e)
    gaps: Dict[str, List[str]] = {}
    size = 0
    for sid, files in plan.items():
        for f in files:
            try:
                local = f.stat().st_size
            except OSError:
                continue
            if there.get("%s/%s" % (sid, f.name)) != local:
                gaps.setdefault(sid, []).append(f.name)
                size += local
    extra: Dict[str, List[str]] = {}
    if ok:
        ours = {s.get("id") for s in mgr.load_servers() if s.get("id")}
        for path in there:
            sid, _, name = path.partition("/")
            if sid in ours and name.endswith(".zip") and "/" not in name and \
                    name not in {f.name for f in plan.get(sid, [])}:
                extra.setdefault(sid, []).append(name)
    out = {"ok": ok, "missing": gaps, "extra": extra, "count": sum(len(v) for v in gaps.values()), "bytes": size}
    if error:
        out["error"] = error
    return out


def catch_up(mgr, notify: Optional[Callable[[str, str], None]] = None,
             log: Callable[[str], None] = print, now: Optional[float] = None) -> dict:
    """Upload what the cloud is missing (and remove old ones there when that's on).
    {"copied", "failed", "left", "removed", "error"?}"""
    now = time.time() if now is None else now
    rem = remote(mgr)
    if not rem:
        return {"copied": 0, "failed": 0, "left": 0, "removed": 0, "off": True}
    gap = missing(mgr)
    copied = failed = removed = 0
    error = gap.get("error")
    if gap["ok"]:
        for sid, names in gap["missing"].items():
            src_dir = Path(mgr.config_path).parent / "backups" / sid
            names = sorted(names, key=lambda n: (src_dir / n).stat().st_mtime if (src_dir / n).exists() else 0,
                           reverse=True)
            for name in names:
                src = src_dir / name
                if not src.exists():
                    continue
                try:
                    _run(mgr, ["copyto", str(src), _join(rem, sid, name)], UPLOAD_TIMEOUT)
                    copied += 1
                except CloudError as e:
                    failed += 1
                    error = str(e)
                    break
            if failed:
                break
        if not failed and prune_on(mgr):
            plan = _plan(mgr)
            for sid, names in gap["extra"].items():
                # only where this PC still has the backups the rules keep, and all of them are in the
                # cloud: an empty or lost backups folder here must never empty the cloud as well
                if not plan.get(sid) or gap["missing"].get(sid):
                    continue
                for name in names:
                    try:
                        _run(mgr, ["deletefile", _join(rem, sid, name)], TEST_TIMEOUT)
                        removed += 1
                    except CloudError as e:
                        error = str(e)
                        break
    left = missing(mgr) if (copied or failed or removed) else gap
    if left.get("error") and not error:
        error = left["error"]
    result = {"copied": copied, "failed": failed, "left": left["count"], "removed": removed}
    if error and (left["count"] or not left.get("ok", True)):
        result["error"] = error
    _note(mgr, now, left["count"], result.get("error"), notify, rem)
    if copied or removed or left["count"]:
        log("[INFO] cloud backups: %d uploaded, %d removed, %d still missing%s" % (
            copied, removed, left["count"], (" (" + result["error"] + ")") if result.get("error") else ""))
    return result


def _status_path(mgr) -> Path:
    return Path(mgr.config_path).parent / "runtime" / "cloud_status.json"


def status(mgr) -> dict:
    try:
        return json.loads(_status_path(mgr).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _note(mgr, now: float, left: int, error: Optional[str], notify, rem: str) -> None:
    st = status(mgr)
    st["checked"] = now
    st["waiting"] = left
    if error:
        st["error"], st["ok"] = error, False
    else:
        st.pop("error", None)
        st["ok"] = True
        if not left:
            st["last"] = now
    if left or error:
        st.setdefault("behind_since", now)
        if notify and not st.get("alerted") and now - float(st["behind_since"]) >= ALERT_AFTER:
            notify("⚠️ Backups aren't reaching the cloud",
                   "%d backup%s haven't been uploaded to %s since %s%s. Tofu keeps trying every 15 minutes." % (
                       left, "" if left == 1 else "s", rem,
                       time.strftime("%b %d %H:%M", time.localtime(float(st["behind_since"]))),
                       (" (" + error + ")") if error else ""))
            st["alerted"] = now
    else:
        if st.get("alerted") and notify:
            notify("✅ Cloud backups caught up", "Every backup is in the cloud again.")
        st.pop("behind_since", None)
        st.pop("alerted", None)
    try:
        from core.paths import atomic_write_json
        _status_path(mgr).parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(_status_path(mgr), st)
    except Exception:
        pass


def due(mgr, now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    if not remote(mgr):
        return False
    st = status(mgr)
    behind = st.get("waiting") or st.get("ok") is False
    return now - float(st.get("checked") or 0) >= (RETRY_SECONDS if behind else CHECK_SECONDS)


def text(st: dict) -> str:
    """One line for the settings screens."""
    n = int(st.get("waiting") or 0)
    if n:
        return "%d backup%s waiting to be uploaded%s" % (
            n, "" if n == 1 else "s", (" - " + str(st["error"])) if st.get("error") else "")
    if st.get("ok") is False:
        return "Last upload failed: " + str(st.get("error") or "")
    if st.get("ok"):
        return "Every backup is in the cloud"
    return ""
