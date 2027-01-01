"""Keep the server PC from going to sleep while game servers run.

On Windows' usual power settings a PC that nobody touches goes to sleep after a while,
and game traffic doesn't count as "touching" it: players are dropped in the middle of
the night with no alert. While at least one server runs, the Watchdog tells Windows the
PC is in use once a minute (the screen may still turn off). When no server runs, it
stops, so the PC sleeps as usual. Settings > Keep running turns this off.
"""
from __future__ import annotations

import os
from typing import Callable, Iterable, Optional

ES_SYSTEM_REQUIRED = 0x00000001
SETTING = "keep_pc_awake"


def _windows_call(flags: int) -> bool:
    import ctypes
    return bool(ctypes.windll.kernel32.SetThreadExecutionState(flags))


def wanted(mgr, statuses: Iterable[dict]) -> bool:
    if mgr.get_setting(SETTING, True) is False:
        return False
    return any(st.get("isRunning") and not str(st.get("id") or "").startswith("@") for st in statuses or ())


def step(mgr, statuses: Iterable[dict], call: Optional[Callable[[int], bool]] = None) -> bool:
    """Tell Windows the PC is in use when a server runs. Returns True when it did. Without
    ES_CONTINUOUS each call only restarts the sleep countdown, so nothing has to be undone
    when the servers stop or Tofu closes."""
    if not wanted(mgr, statuses):
        return False
    if call is None:
        if os.name != "nt":
            return False
        call = _windows_call
    try:
        return bool(call(ES_SYSTEM_REQUIRED))
    except Exception:
        return False
