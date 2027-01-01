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
NOT_A_START = ("rem ", "::", "echo ", "if ", "for ", "set ", "title ", "cd ", "taskkill", "tasklist", "del ", "copy ")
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


def from_start_file(directory: str, exe: str) -> str:
    """The start options in the owner's own start file (.bat or .cmd beside the server), or ""."""
    if not (exe or "").lower().endswith(".exe"):
        return ""

    # List .bat/.cmd files, newest first; on OSError return ""
    try:
        files = glob.glob(os.path.join(glob.escape(directory), "*.[bB][aA][tT]")) + \
                glob.glob(os.path.join(glob.escape(directory), "*.[cC][mM][dD]"))
    except OSError:
        return ""
    # sort by mtime descending
    try:
        files.sort(key=os.path.getmtime, reverse=True)
    except OSError:
        return ""

    stem = os.path.splitext(os.path.basename(exe))[0]  # file name without extension

    for filepath in files:
        # Skip files larger than 65536 bytes; read with utf-8-sig, errors="replace"
        try:
            if os.path.getsize(filepath) > 65536:
                continue
            with open(filepath, "r", encoding="utf-8-sig", errors="replace") as f:
                text = f.read()
        except OSError:
            continue

        # Join lines that end with a caret (line continuation)
        text = re.sub(r"\^[ \t]*\r?\n", " ", text)
        text = re.sub(r"(?i)%~dp0", lambda _m: directory + os.sep, text)      # "this file's folder"

        for line in text.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            # Skip comment-like lines
            lowered = stripped.lower()
            after_at = lowered.lstrip("@").lstrip()
            if after_at.startswith(NOT_A_START):
                continue

            # Look for program's file name as a whole word, with optional path and quotes
            pattern = r'(?i)(?:^|[\s"\\/@])%s(?:\.exe)?"?(?=\s|$)(.*)$' % re.escape(stem)
            m = re.search(pattern, stripped)
            if not m:
                continue

            # Cut off args at first " >", " 2>", " | " or " & " that is outside double quotes
            raw_args = m.group(1)
            # find where to cut
            cut_index = len(raw_args)
            in_quote = False
            i = 0
            while i < len(raw_args):
                ch = raw_args[i]
                if ch == '"':
                    in_quote = not in_quote
                elif not in_quote:
                    # check for the operators; they must be at start of a token (after whitespace)
                    if raw_args[i:i+2] in (" >", "2>"):
                        cut_index = i
                        break
                    if raw_args[i:i+3] == " | ":
                        cut_index = i
                        break
                    if raw_args[i] == "&":
                        cut_index = i
                        break
                i += 1
            args = raw_args[:cut_index].strip()

            args = re.sub(r'%\*', '', args)

            # If args empty or still contains "%": stop with this file, continue to next file
            if not args or '%' in args:
                continue

            return " ".join(args.split())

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


def recover(directory: str, app_id: str, exe: str = "") -> Tuple[str, str]:
    """(launch options, a note saying where they came from) - ("", "") when nothing is known."""
    line = from_logs(directory)
    if line:
        return line, "Launch options from its last run (its own log), so it starts the same map, mods and ports."
    line = from_start_file(directory, exe)
    if line:
        return line, "Launch options from its own start file, so it keeps its name, world and ports."
    mp = ark_map_from_saves(directory, app_id)
    if mp:
        return mp + "?listen", "Starts %s, the map it saved last. Add its mods and other options in Edit Server." % mp
    return "", ""
