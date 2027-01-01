"""How the server list on the left of the Manage view is laid out (kept apart from the
window so it can be tested without a screen)."""

from __future__ import annotations


def tree_layout(statuses) -> list:
    """[(item id, label, [server ids])] for the list.

    With folders in use, one row per folder ("Ungrouped" last) holding its servers.
    With no folders at all, each server is its own top-level row - no lone "Ungrouped"
    heading over everything.
    """
    groups: dict = {}
    for st in statuses:
        groups.setdefault((st.get("folder") or "").strip(), []).append(st["id"])
    if list(groups) in ([], [""]):
        return [(sid, "", []) for sid in groups.get("", [])]
    out = []
    for folder in sorted(groups, key=lambda f: (f == "", f.lower())):
        fid = "folder::" + (folder if folder else "__ungrouped__")
        out.append((fid, folder or "Ungrouped", groups[folder]))
    return out
