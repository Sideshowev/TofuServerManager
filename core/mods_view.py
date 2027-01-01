"""What the Mods tab shows for a mod list, kept apart from the widgets so it can be tested."""


def summary(data, checked=False):
    """Turn ModManager.list() output into what the Mods tab shows.

    warnings  - real problems, shown in the warning colour
    setup_note - the reason for a setup button (e.g. BepInEx not installed), shown beside the button
    empty     - the empty-list message, "" when there are mods
    status    - the one-line count above the list, "" when there are no mods
    can_update - whether Check for updates / Update all can do anything
    updates   - how many mods have an update waiting
    """
    caps = data.get("caps") or {}
    mods = data.get("mods") or []
    warnings = []
    if data.get("restart_needed"):
        warnings.append("Mods changed while the server is running - restart it to load them.")
    missing = sorted({d for m in mods if m.get("enabled") for d in m.get("missing_deps", [])})
    if missing:
        warnings.append("Missing required mods: " + ", ".join(missing) + ".")
    dup = sorted({m["name"] for m in mods if m.get("duplicate")})
    if dup:
        warnings.append("Two copies enabled (the server may refuse to start): " + ", ".join(dup) + ".")
    setup_note = ""
    if data.get("hint"):
        if data.get("setup"):
            setup_note = data["hint"]
        else:
            warnings.append(data["hint"])
    ups = sum(1 for m in mods if m.get("update_available"))
    if mods:
        on = sum(1 for m in mods if m.get("enabled"))
        status = ("%d mod(s), %d on" % (len(mods), on)
                  + (", %d update(s) available" % ups if ups else (", all up to date" if checked else ""))
                  + (("   ·   " + data["folder"]) if data.get("folder") else ""))
        empty = ""
    else:
        status = ""
        empty = "No mods yet." + (" Paste one above and press Install." if caps.get("add") else "")
    return {"warnings": warnings, "missing": missing, "setup_note": setup_note, "empty": empty,
            "status": status, "can_update": bool(caps.get("update")) and bool(mods), "updates": ups}
