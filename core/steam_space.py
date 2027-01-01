"""Room for a new game install, checked before the download starts.

A big dedicated server (ARK, Conan, DayZ ...) takes many gigabytes. Without a check, a
drive that is too small is only found out when SteamCMD stops part way, often half an
hour in. Steam's own app info lists each download package ("depot") with its size, so
Tofu adds up the packages this PC would download and compares that with the free space
on the drive before it starts.

When the size can't be worked out (Steam didn't answer, the info has no sizes), nothing
is blocked: the download goes ahead as before.
"""
from __future__ import annotations

import os
import re
import shutil
from typing import Dict, Optional

from core.steam_branch import _block

GB = 1024 ** 3
SLACK = 1.05          # a little extra for SteamCMD's own working files


def _kv(block: str) -> Dict[str, str]:
    """The plain "key" "value" pairs at the top level of a block."""
    out, depth, i = {}, 0, 0
    tokens = re.finditer(r'"((?:[^"\\]|\\.)*)"|([{}])', block)
    last_key = None
    for m in tokens:
        if m.group(2) == "{":
            depth += 1
            last_key = None
            continue
        if m.group(2) == "}":
            depth -= 1
            continue
        if depth:
            continue
        if last_key is None:
            last_key = m.group(1)
        else:
            out[last_key.lower()] = m.group(1)
            last_key = None
    return out


def _children(block: str) -> Dict[str, str]:
    """Named sub-blocks: {"name": inner text}."""
    out, pos = {}, 0
    rx = re.compile(r'"((?:[^"\\]|\\.)*)"\s*\{')
    while True:
        m = rx.search(block, pos)
        if not m:
            return out
        inner = _block(block, m.end() - 1)
        if inner is None:
            return out
        out[m.group(1)] = inner
        # skip past the sub-block
        depth, j = 0, m.end() - 1
        for j in range(m.end() - 1, len(block)):
            if block[j] == "{":
                depth += 1
            elif block[j] == "}":
                depth -= 1
                if depth == 0:
                    break
        pos = j + 1


def install_size(app_info: str, branch: str = "", os_name: str = None) -> Optional[int]:
    """Bytes the install takes on disk, from SteamCMD's app_info_print, or None."""
    m = re.search(r'"depots"\s*\{', app_info or "")
    if not m:
        return None
    depots_block = _block(app_info, m.end() - 1)
    if not depots_block:
        return None
    os_name = os_name or ("windows" if os.name == "nt" else "linux")
    branch = (branch or "public").lower()
    picked = []
    for depot_id, body in _children(depots_block).items():
        if not depot_id.isdigit():
            continue
        top = _kv(body)
        if top.get("depotfromapp") or top.get("dlcappid") or top.get("optionaldlc") == "1":
            continue
        kids = _children(body)
        cfg = _kv(kids.get("config", ""))
        oslist = [o.strip().lower() for o in (cfg.get("oslist") or "").split(",") if o.strip()]
        if oslist and os_name not in oslist:
            continue
        lang = (cfg.get("language") or "").lower()
        if lang and lang != "english":
            continue
        size = None
        mans = _children(kids.get("manifests", ""))
        for name in (branch, "public"):
            got = {k.lower(): v for k, v in mans.items()}.get(name)
            if got is not None:
                s = _kv(got).get("size")
                if s and s.isdigit():
                    size = int(s)
                    break
        if size is None and (top.get("maxsize") or "").isdigit():
            size = int(top["maxsize"])
        if size is None:
            continue
        picked.append((cfg.get("osarch") or "", size))
    if not picked:
        return None
    if any(a == "64" for a, _ in picked):
        picked = [(a, s) for a, s in picked if a != "32"]     # SteamCMD takes the 64-bit build
    total = sum(s for _, s in picked)
    return total or None


def free_bytes(folder: str) -> Optional[int]:
    """Free space on the drive a (maybe not yet made) folder will be on."""
    probe = os.path.abspath(folder or ".")
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    try:
        return shutil.disk_usage(probe).free
    except OSError:
        return None


def _gb(n: int) -> str:
    return "%.1f GB" % (n / GB)


def shortfall(need: Optional[int], folder: str) -> Optional[str]:
    """A plain message when the drive can't hold the install, else None."""
    if not need:
        return None
    free = free_bytes(folder)
    if free is None or free >= need * SLACK:
        return None
    drive = os.path.splitdrive(os.path.abspath(folder))[0] or "this drive"
    return ("Not enough room to install: the game needs about %s, but %s has %s free. Free up "
            "%s there or put the server on another drive, then install again. Nothing was "
            "downloaded." % (_gb(need), drive, _gb(free), _gb(int(need * SLACK) - free)))
