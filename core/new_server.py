"""Checks shared by every way of adding a server (the app's wizard and the web panel),
so two servers never end up in the same folder and a port the planner can't use is
caught before anything is made."""

from __future__ import annotations

import os
import re
from typing import Iterable, Optional

# Windows refuses these as folder names, with or without an extension.
_RESERVED = {"con", "prn", "aux", "nul"} | {"com%d" % i for i in range(1, 10)} | {"lpt%d" % i for i in range(1, 10)}


def folder_name(name: str) -> str:
    """A folder name Windows accepts, made from the server's name."""
    safe = "".join(c if c.isalnum() or c in " -_." else "_" for c in (name or ""))
    safe = safe.strip().rstrip(". ").strip()          # Windows drops trailing dots and spaces
    if not safe or set(safe) <= {".", "_", " "}:
        safe = "server"
    if safe.split(".")[0].strip().lower() in _RESERVED:
        safe = safe + " server"
    return safe


def name_taken(servers: Iterable[dict], name: str) -> bool:
    want = (name or "").strip().casefold()
    return any(str(s.get("name") or "").strip().casefold() == want for s in servers)


def _same_dir(a: str, b: str) -> bool:
    norm = lambda p: os.path.normpath(str(p or "")).replace("\\", "/").rstrip("/").casefold()
    return bool(a) and bool(b) and norm(a) == norm(b)


def server_dir(root: str, name: str, servers: Iterable[dict]) -> str:
    """<root>/<name>, or <root>/<name> (2) and so on when another server already uses
    that folder (Windows folders ignore case, so "Valheim" and "valheim" are one folder)."""
    servers = list(servers)
    used = [s.get("directory") for s in servers if s.get("directory")]
    base = folder_name(name)
    n = 1
    while True:
        cand = os.path.join(root, base if n == 1 else "%s (%d)" % (base, n))
        if not any(_same_dir(cand, u) for u in used):
            return cand
        n += 1


def problem(name: str, directory: str, servers: Iterable[dict]) -> str:
    """Why a new server can't be added like this, in plain words ("" when it can)."""
    if name_taken(servers, name):
        return "A server named '%s' already exists. Choose another name." % name.strip()
    if not os.path.isabs(directory):
        return "Choose the full folder path, such as the one the Browse button fills in."
    return ""


def holds_server(directory: str, executable: str, servers: Iterable[dict]) -> bool:
    """True when directory already holds an installed server that isn't in Tofu yet:
    it is then added where it is, instead of in a new empty folder below it."""
    if not os.path.isdir(directory):
        return False
    for srv in servers:
        if _same_dir(srv.get("directory", ""), directory):
            return False

    if executable:
        if os.path.isabs(executable):
            path = executable
        else:
            path = os.path.join(directory, executable)
        if os.path.isfile(path):
            norm_path = os.path.normcase(os.path.abspath(path))
            norm_dir = os.path.normcase(os.path.abspath(directory)).rstrip(os.sep) + os.sep
            if norm_path.startswith(norm_dir):
                return True

    from core import importer
    try:
        presets, by_first = importer._catalog()
        entries = {n.lower(): n for n in os.listdir(directory)}
        return importer._match_dir(directory, entries, presets, by_first) is not None
    except OSError:
        return False


def check_port(value) -> Optional[int]:
    """None for blank; otherwise a port the port planner accepts, or ValueError."""
    from core.port_plan import LOW, HIGH
    if value is None or str(value).strip() == "":
        return None
    try:
        port = int(str(value).strip())
    except ValueError:
        port = None
    if port is None or not LOW <= port <= HIGH:
        raise ValueError("The port must be a number from %d to %d." % (LOW, HIGH))
    return port


def new_id(servers: Iterable[dict]) -> str:
    """srv_<milliseconds>, moved on if another server already has that id."""
    import time
    used = {s.get("id") for s in servers}
    n = int(time.time() * 1000)
    while "srv_%d" % n in used:
        n += 1
    return "srv_%d" % n
