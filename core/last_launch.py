"""Recover how an already-installed server was last started, so bringing it into Tofu
doesn't start it with the wrong map, mods or ports.

Unreal Engine servers (ARK, Palworld, Conan, ...) write their whole launch line into
<Game>/Saved/Logs/*.log when they start ("LogInit: Command Line: ..."), whatever
started them: another manager, a batch file or a host panel. When no log has it, an
ARK server's newest save still tells which map it ran, so Tofu at least starts that map
instead of a fresh world on another one.

Only reads files. The launch line can hold passwords, so it's never printed or shown.
"""

from __future__ import annotations

import glob
import os
import re
from typing import Optional, Tuple

LINE = re.compile(r"(?i)(?:LogInit:\s*)?Command ?line:\s*(.*\S)\s*$")
HEAD_BYTES = 256 * 1024          # the launch line is written in the first moments of a log
MAX_LOGS = 6
ARK_APPS = {"2430930": "_WP", "376030": ""}      # ASA maps end in _WP, ASE maps don't
DATED_SAVE = re.compile(r"_\d\d\.\d\d\.\d{4}_\d\d\.\d\d\.\d\d$")   # ARK's own timed backups


def _logs(directory: str) -> list:
    found = []
    for pat in ("*/Saved/Logs/*.log", "*/*/Saved/Logs/*.log"):
        found += glob.glob(os.path.join(glob.escape(directory), *pat.split("/")))
    found = [f for f in found if os.path.isfile(f)]
    found.sort(key=lambda f: os.path.getmtime(f), reverse=True)
    return found[:MAX_LOGS]


def _clean(line: str) -> str:
    line = line.strip()
    m = re.match(r'^("[^"]+\.exe"|\S+\.exe)\s*', line, re.I)       # some builds start with the program
    if m:
        line = line[m.end():]
    return line.strip()


def from_logs(directory: str) -> str:
    """The launch line of the newest run found in the server's Unreal logs, or ""."""
    for path in _logs(directory):
        try:
            with open(path, "rb") as fh:
                head = fh.read(HEAD_BYTES).decode("utf-8", "replace")
        except OSError:
            continue
        for raw in head.splitlines():
            m = LINE.search(raw)
            if m:
                line = _clean(m.group(1))
                if line and line.lower() not in ("-log", "-stdout"):
                    return line
                break           # this run had no options worth keeping; try an older log
    return ""


def ark_map_from_saves(directory: str, app_id: str) -> str:
    """The map of the newest ARK save ("Ragnarok_WP"), or ""."""
    suffix = ARK_APPS.get(str(app_id or ""))
    if suffix is None:
        return ""
    root = os.path.join(directory, "ShooterGame", "Saved")
    saves = glob.glob(os.path.join(glob.escape(root), "SavedArks", "*.ark")) + \
        glob.glob(os.path.join(glob.escape(root), "SavedArks", "*", "*.ark")) + \
        glob.glob(os.path.join(glob.escape(root), "*", "SavedArks", "*.ark")) + \
        glob.glob(os.path.join(glob.escape(root), "*", "SavedArks", "*", "*.ark"))
    best, best_t = "", -1.0
    for f in saves:
        name = os.path.splitext(os.path.basename(f))[0]
        if DATED_SAVE.search(name) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", name):
            continue
        if suffix and not name.endswith(suffix):
            continue
        try:
            t = os.path.getmtime(f)
        except OSError:
            continue
        if t > best_t:
            best, best_t = name, t
    return best


def port_of(args: str) -> Optional[int]:
    m = re.search(r"(?i)(?:[?\s]|^)-?port[=\s](\d{2,5})\b", args or "")
    if m and 0 < int(m.group(1)) <= 65535:
        return int(m.group(1))
    return None


def recover(directory: str, app_id: str) -> Tuple[str, str]:
    """(launch options, a note saying where they came from) - ("", "") when nothing is known."""
    line = from_logs(directory)
    if line:
        return line, "Launch options from its last run (its own log), so it starts the same map, mods and ports."
    mp = ark_map_from_saves(directory, app_id)
    if mp:
        return mp + "?listen", "Starts %s, the map it saved last. Add its mods and other options in Edit Server." % mp
    return "", ""
