"""Why the Discord bot is off, kept in runtime/discord_bot.json so Checkup can show it.
Only the reason in plain words goes in there, never the token."""

import json
import time
from pathlib import Path

from core.paths import atomic_write_json


def _path(mgr) -> Path:
    """Return the path to the runtime Discord state file."""
    return mgr.config_path.parent / "runtime" / "discord_bot.json"


def set_problem(mgr, text: str) -> None:
    """Write the Discord bot problem to the runtime state file."""
    try:
        _path(mgr).parent.mkdir(parents=True, exist_ok=True)
        atomic_write_json(_path(mgr), {"problem": text, "at": time.time()})
    except OSError:
        pass


def clear(mgr) -> None:
    """Remove the Discord bot runtime state file."""
    try:
        _path(mgr).unlink()
    except OSError:
        pass


def problem(mgr) -> str:
    """Return the saved Discord bot problem text, or an empty string."""
    try:
        data = json.loads(_path(mgr).read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return str(data.get("problem") or "")
    except (OSError, ValueError):
        pass
    return ""
