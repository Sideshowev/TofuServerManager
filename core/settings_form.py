"""Reading Tofu's own Settings window (desktop) into settings - kept apart from the window
so it can be tested without a screen.

read(values) -> (settings, problems). A box that doesn't hold a usable number is a
problem: the window says which box and on which page, and stays open, instead of
quietly keeping the old value (which used to look like the change was saved).
"""

from __future__ import annotations

PAGES = ("General", "Backups", "Keep running", "Discord & other PCs", "Look")

SCALES = ("1.0 (100%)", "1.25 (125%)", "1.5 (150%)", "2.0 (200%)")


def scale_choice(value) -> str:
    """The UI scale radio button that matches a saved scale (1.0 when it matches none)."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        v = 1.0
    for s in SCALES:
        if abs(float(s.split(" ")[0]) - v) < 0.001:
            return s
    return SCALES[0]


def _num(text, kind, low, high, label, page, problems, clamp=False):
    raw = str(text if text is not None else "").strip()
    try:
        v = kind(float(raw)) if kind is int and "." not in raw else kind(raw)
    except (TypeError, ValueError):
        problems.append((page, "%s needs a number." % label))
        return None
    if clamp:
        return min(high, max(low, v))
    if v < low or v > high:
        problems.append((page, "%s must be between %s and %s." % (label, low, high)))
        return None
    return v


def read(values: dict):
    """values: what the window's boxes hold. Returns (settings to save, [(page, problem)])."""
    problems: list = []
    out = {
        "default_install_dir": str(values.get("install_dir") or "").strip(),
        "steamcmd_path": str(values.get("steamcmd") or "").strip(),
        "steam_username": str(values.get("steam_user") or "").strip(),
        "steam_password": str(values.get("steam_password") or "").strip(),
        "backup_before_update": bool(values.get("pre_update")),
        "backup_mirror_dir": str(values.get("mirror") or "").strip(),
        "use_background_agent": bool(values.get("agent")),
        "save_on_windows_shutdown": bool(values.get("shutdown_save", True)),
        "keep_pc_awake": bool(values.get("keep_awake", True)),
        "theme_accent": values.get("accent") or "gold",
        "appearance_mode": values.get("mode") or "dark",
    }
    v = _num(values.get("max_restarts"), int, 0, 100, "Max restarts on crash", "Keep running", problems)
    if v is not None:
        out["loop_max_restarts"] = v
    v = _num(values.get("stability"), float, 0.5, 1440, "Stability window", "Keep running", problems)
    if v is not None:
        out["loop_stability_minutes"] = v
    v = _num(values.get("keep"), int, 1, 10000, "Backups to keep", "Backups", problems, clamp=True)
    if v is not None:
        out["backup_keep"] = v
    for key, setting, label, high in (("keep_daily", "backup_keep_daily", "Days of daily backups", 3650),
                                      ("keep_weekly", "backup_keep_weekly", "Weeks of weekly backups", 520),
                                      ("keep_monthly", "backup_keep_monthly", "Months of monthly backups", 240)):
        if values.get(key) not in (None, ""):
            v = _num(values.get(key), int, 0, high, label, "Backups", problems, clamp=True)
            if v is not None:
                out[setting] = v
    if values.get("max_gb") not in (None, ""):
        v = _num(values.get("max_gb"), float, 0.0, 100000.0, "Space per server", "Backups", problems, clamp=True)
        if v is not None:
            out["backup_max_gb"] = v
    if "cloud" in values:
        from core import backup_cloud
        rem = backup_cloud.clean_remote(values.get("cloud"))
        if rem is None:
            problems.append(("Backups", "Cloud copy: write it like gdrive:Tofu backups (an rclone remote, a "
                                        "colon, then a folder)."))
        else:
            out["backup_cloud_remote"] = rem
        out["backup_cloud_prune"] = bool(values.get("cloud_prune"))
    v = _num(values.get("reserve"), float, 0.0, 500.0, "Free space to leave", "Backups", problems, clamp=True)
    if v is not None:
        out["backup_min_free_gb"] = v
    try:
        out["ui_scale"] = float(str(values.get("scale") or SCALES[0]).split(" ")[0])
    except ValueError:
        out["ui_scale"] = 1.0
    return out, problems
