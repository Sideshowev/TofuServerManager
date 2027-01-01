"""Saving the Edit Server window without undoing changes made elsewhere meanwhile.

The window is filled from the server as it was when it opened. While it's open, the
Watchdog, the web panel, quick settings or a schedule can change the same server (its
launch options, port, mods...). Saving used to write the whole opened copy back, which
quietly put those changes back the way they were. Now only what was changed in the window
goes on top of the server as it is now.
"""

from __future__ import annotations

from typing import Iterable


def _loose(v):
    if v is None or v == "" or v == [] or v == {}:
        return None
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return str(int(v)) if float(v) == int(v) else str(v)
    if isinstance(v, str):
        s = v.strip()
        return s if s else None
    return v


def merge(opened: dict, fresh: dict, entry: dict, drop_if_none: Iterable[str] = ()) -> dict:
    """opened: the server as the window first showed it; fresh: the server as saved now (or
    None if it's gone); entry: what the window holds. Returns the server to save."""
    out = dict(fresh if fresh is not None else opened)
    for k, v in entry.items():
        if k in opened and _loose(opened.get(k)) == _loose(v) and fresh is not None:
            continue                     # not changed in the window: keep what's saved now
        out[k] = v
    for k in drop_if_none:
        if out.get(k) is None:
            out.pop(k, None)
    return out
