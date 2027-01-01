"""Console extras: command history that survives restarts, and searching,
reading and downloading a server's logs - including earlier runs.

Log sources for a server:
  * ``console``    Tofu's capture of the console (``logs/tofusm-<id>.log``),
                   one "==== Tofu: starting ... ====" line per run;
  * ``console.N``  the older captures kept when that file got big;
  * ``game:<n>``   the game's own log files and their dated copies.
Only files that already exist are listed, and sources are picked by id, so a
caller can never name an arbitrary path.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

HISTORY_KEEP = 60
MAX_SCAN = 300 * 1024 * 1024      # bytes searched per request
MAX_MATCHES = 500
MAX_READ = 4000                   # lines per read
RUN_MARK = "==== Tofu: starting "
_lock = threading.Lock()


class LogError(Exception):
    pass


# --------------------------------------------------------------------------- #
# command history (shared by the desktop app, web panel and Discord)
# --------------------------------------------------------------------------- #
def _hist_path(base) -> Path:
    return Path(base) / "runtime" / "console_history.json"


def _load(base) -> dict:
    try:
        data = json.loads(_hist_path(base).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def remember(base, sid: str, command: str, user: str = "") -> None:
    command = str(command or "").strip()
    if not command or len(command) > 500:
        return
    with _lock:
        data = _load(base)
        items = [i for i in data.get(sid, []) if isinstance(i, dict) and i.get("cmd") != command]
        items.append({"cmd": command, "by": str(user or "")[:60], "at": int(time.time())})
        data[sid] = items[-HISTORY_KEEP:]
        from core import safe_write
        safe_write.write_text(str(_hist_path(base)), json.dumps(data, indent=1))


def history(base, sid: str) -> list:
    """Newest last, so Up in a command box walks back through them."""
    return [i for i in _load(base).get(sid, []) if isinstance(i, dict) and i.get("cmd")]


def forget(base, sid: str) -> None:
    with _lock:
        data = _load(base)
        if data.pop(sid, None) is not None:
            from core import safe_write
            safe_write.write_text(str(_hist_path(base)), json.dumps(data, indent=1))


# --------------------------------------------------------------------------- #
# log sources
# --------------------------------------------------------------------------- #
def _game_logs(mgr, srv: dict) -> list:
    directory = srv.get("directory") or ""
    cands = []
    plugin = None
    try:
        plugin = mgr.plugin_for(srv)
    except Exception:
        pass
    if plugin is not None:
        try:
            cands.extend(plugin.log_candidates(srv))
        except Exception:
            pass
    if srv.get("type") == "vintage-story":
        cands += [os.path.join(directory, "Data", "Logs", "server-main.log"),
                  os.path.join(directory, "Data", "Logs", "server.log")]
    cands += [os.path.join(directory, n) for n in ("server.log", "console-output.log")]
    found, seen = [], set()
    for c in cands:
        if not c or not os.path.isfile(c):
            continue
        key = os.path.normcase(os.path.realpath(c))
        if key in seen or os.path.basename(c).startswith("tofusm-"):
            continue
        seen.add(key)
        found.append(c)
        # dated copies the game kept next to it (ShooterGame_Backup..., latest.log -> 2024-..log)
        folder, name = os.path.split(c)
        stem, ext = os.path.splitext(name)
        try:
            sibs = [os.path.join(folder, n) for n in os.listdir(folder)
                    if n != name and n.lower().endswith((ext.lower() or ".log", ".log"))
                    and (n.lower().startswith(stem.lower()[:6]) or stem.lower() in ("latest", "server"))]
        except OSError:
            sibs = []
        for s in sorted(sibs, key=lambda p: -os.path.getmtime(p))[:6]:
            k = os.path.normcase(os.path.realpath(s))
            if k not in seen and os.path.isfile(s):
                seen.add(k)
                found.append(s)
    return found


def sources(mgr, sid: str) -> list:
    srv = mgr.get_server(sid)
    if not srv:
        raise LogError("Server not found")
    out = []
    cap = os.path.join(srv.get("directory") or "", "logs", "tofusm-%s.log" % sid)
    for i, p in enumerate([cap] + ["%s.%d" % (cap, n) for n in range(1, 6)]):
        if os.path.isfile(p):
            out.append({"id": "console" if i == 0 else "console.%d" % i, "path": p,
                        "label": "Console" if i == 0 else "Console, older part %d" % i})
    for i, p in enumerate(_game_logs(mgr, srv)):
        out.append({"id": "game:%d" % i, "path": p, "label": "Game log: " + os.path.basename(p)})
    for s in out:
        st = os.stat(s["path"])
        s["size"], s["modified"] = st.st_size, int(st.st_mtime)
    return out


def _source(mgr, sid: str, source_id: str) -> dict:
    for s in sources(mgr, sid):
        if s["id"] == source_id:
            return s
    raise LogError("That log isn't there any more.")


def public(src: dict) -> dict:
    return {k: v for k, v in src.items() if k != "path"}


# --------------------------------------------------------------------------- #
# search / read
# --------------------------------------------------------------------------- #
def _lines(path: str):
    with open(path, "rb") as f:
        for n, raw in enumerate(f, 1):
            yield n, raw.decode("utf-8", errors="replace").rstrip("\r\n")


def _run_time(line: str):
    m = re.search(r"at (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ====", line)
    return m.group(1) if m else None


SEARCH_SECONDS = 5.0       # one search never holds the Watchdog longer than this
REGEX_LINE_CHARS = 2000    # a pattern only looks at the start of very long lines


def _risky_pattern(text: str) -> bool:
    """True for patterns that can take hours on one long line, like (a|aa)+ or (a+)*:
    a repeat whose inside can itself repeat or match in more than one way. Python's
    regex engine can't be stopped halfway, so these are refused instead of run."""
    try:
        import re._parser as sp          # Python 3.11+
    except ImportError:                  # pragma: no cover
        import sre_parse as sp
    try:
        tree = sp.parse(text)
    except Exception:
        return False
    repeats = {sp.MAX_REPEAT, sp.MIN_REPEAT}

    def inner_risky(items, outer_open) -> bool:
        # a bounded group like \d{1,3}(\.\d{1,3}){3} (an IP address) is fine
        for op, av in items:
            if op in repeats and (av[1] == sp.MAXREPEAT or (outer_open and av[1] > 1)):
                return True
            if op == sp.BRANCH:
                return True
            if op == sp.SUBPATTERN and inner_risky(av[-1], outer_open):
                return True
        return False

    def walk(items) -> bool:
        for op, av in items:
            if op in repeats:
                if av[1] > 1 and inner_risky(av[2], av[1] == sp.MAXREPEAT):
                    return True
                if walk(av[2]):
                    return True
            elif op == sp.SUBPATTERN:
                if walk(av[-1]):
                    return True
            elif op == sp.BRANCH:
                if any(walk(b) for b in av[1]):
                    return True
        return False
    return walk(tree)


def search(mgr, sid: str, text: str, regex: bool = False, case: bool = False, source: str = "all",
           limit: int = 200) -> dict:
    text = str(text or "")
    if not text.strip():
        raise LogError("Type something to look for.")
    if len(text) > 200:
        raise LogError("That search is too long.")
    flags = 0 if case else re.IGNORECASE
    try:
        pat = re.compile(text if regex else re.escape(text), flags)
    except re.error as e:
        raise LogError("That pattern doesn't work: %s" % e)
    if regex and _risky_pattern(text):
        raise LogError("That pattern repeats a group that can itself repeat, which can take hours on a long "
                       "line. Try it without the outer + or *, or as plain text.")
    limit = max(1, min(int(limit or 200), MAX_MATCHES))
    deadline = time.monotonic() + SEARCH_SECONDS
    srcs = sources(mgr, sid) if source in ("", "all", None) else [_source(mgr, sid, source)]
    matches, scanned, truncated, per = [], 0, False, {}
    for s in srcs:
        if scanned >= MAX_SCAN:
            truncated = True
            break
        run = None
        count = 0
        for n, line in _lines(s["path"]):
            scanned += len(line) + 1
            if line.startswith(RUN_MARK):
                run = _run_time(line)
            if pat.search(line[:REGEX_LINE_CHARS] if regex else line):
                count += 1
                if len(matches) < limit:
                    matches.append({"source": s["id"], "line": n, "text": line[:600], "run": run})
                else:
                    truncated = True
            if scanned >= MAX_SCAN or time.monotonic() > deadline:
                truncated = True
                break
        per[s["id"]] = count
    return {"matches": matches, "counts": per, "total": sum(per.values()), "truncated": truncated,
            "sources": [public(s) for s in srcs]}


def read(mgr, sid: str, source: str, start: int = 1, count: int = 400) -> dict:
    src = _source(mgr, sid, source)
    start = max(1, int(start or 1))
    count = max(1, min(int(count or 400), MAX_READ))
    out, last = [], 0
    for n, line in _lines(src["path"]):
        last = n
        if n >= start + count:
            # keep counting to report the length, but stop past 5 million lines
            if n > 5_000_000:
                break
            continue
        if n >= start:
            out.append(line)
    return {"source": public(src), "start": start, "lines": out, "total": last}


def runs(mgr, sid: str) -> list:
    """Each server start Tofu captured, newest first: where it begins and how it ended."""
    out = []
    for s in sources(mgr, sid):
        if not s["id"].startswith("console"):
            continue
        cur = None
        for n, line in _lines(s["path"]):
            if line.startswith(RUN_MARK):
                if cur:
                    out.append(cur)
                cur = {"source": s["id"], "line": n, "started": _run_time(line), "lines": 0, "errors": 0}
            elif cur is not None:
                cur["lines"] += 1
                if re.search(r"\b(error|exception|fatal|crash(ed)?)\b", line, re.I):
                    cur["errors"] += 1
        if cur:
            out.append(cur)
    out.sort(key=lambda r: r["started"] or "", reverse=True)
    return out[:50]
