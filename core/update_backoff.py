"""Automatic game updates that keep failing wait longer between tries.

"Update when nobody is online" tried every half hour while the update flag stood. An update that
fails for good (disk full, the Steam login, a game the account doesn't own) then stopped the servers,
made a before-update backup, failed and restarted them every 30 minutes - and the backups it made
pushed all older ones out within hours. After a failure it now waits 3 hours, then 6, 12 and 24;
a good update (or one run by hand) starts the count again."""

import time
from typing import Iterable

WAITS = (3 * 3600, 6 * 3600, 12 * 3600, 24 * 3600)


def waiting(rec: dict, now: float = None) -> bool:
    """True while an earlier automatic update of this server failed too recently to try again."""
    now = time.time() if now is None else now
    n = int(rec.get("auto_update_failures") or 0)
    at = float(rec.get("auto_update_failed_at") or 0)
    if n <= 0 or not at:
        return False
    return now - at < WAITS[min(n, len(WAITS)) - 1]


def failed(mgr, group: Iterable[str], now: float = None) -> None:
    now = time.time() if now is None else now
    for sid in group:
        n = int((mgr._read_registry(sid) or {}).get("auto_update_failures") or 0)
        mgr._write_registry(sid, auto_update_failures=n + 1, auto_update_failed_at=now)


def worked(mgr, group: Iterable[str]) -> None:
    for sid in group:
        if (mgr._read_registry(sid) or {}).get("auto_update_failures"):
            mgr._write_registry(sid, auto_update_failures=0, auto_update_failed_at=None)
