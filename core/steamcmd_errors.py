"""Make sense of a failed SteamCMD run.

SteamCMD fails for two very different kinds of reasons. Some are hiccups: the
connection dropped, Steam timed out, a download stopped part way. Running the same
command again resumes the download and usually works, so Tofu does that on its own
(like the big hosted panels do) instead of leaving the server stopped with an error.
Others will fail every time until someone changes something: a full drive, a wrong
Steam password, a game the account doesn't own. Retrying those only wastes time (and
for a login, can get the account rate-limited), so Tofu stops and says what to change.

classify(output, returncode) -> {"kind": ..., "retry": bool, "hint": str}
"""

import re

# kinds
TRANSIENT = "transient"          # connection / timeout / interrupted download: try again
DISK = "disk"                    # drive full
FILES = "files"                  # files can't be written (in use, read-only, antivirus)
LOGIN = "login"                  # Steam account login problem
RATE = "rate_limit"              # Steam is refusing logins for a while
OWNER = "owner"                  # the account doesn't own the game
MISSING_CONFIG = "missing_config"
UNKNOWN = "unknown"

_STATE = re.compile(r"state is (0x[0-9a-f]+) after update job", re.I)

# "Error! App 'x' state is 0x... after update job" codes that are worth another try.
_RETRY_STATES = {"0x402", "0x602", "0x10502", "0x10e02"}

_TRANSIENT_WORDS = ("no connection", "timed out", "timeout", "connection failed", "failed to connect",
                    "network", "download failed", "service unavailable", "content servers unreachable",
                    "content server", "steam servers are busy", "busy")

# lines Tofu adds to the SteamCMD log when it had to stop a run (server_manager._steamcmd_run_now)
STALLED = "Tofu: SteamCMD showed no progress"
TOO_LONG = "Tofu: SteamCMD was still running after"

# exit codes SteamCMD uses for connection-type trouble
_TRANSIENT_CODES = {3, 7}


def _free_gb(folder):
    try:
        import shutil
        return round(shutil.disk_usage(folder).free / 1024 ** 3, 1)
    except Exception:
        return None


def classify(output: str, returncode=None, folder: str = "") -> dict:
    low = (output or "").lower()
    state = None
    m = _STATE.search(output or "")
    if m:
        state = m.group(1).lower()

    if STALLED.lower() in low:
        return {"kind": TRANSIENT, "retry": True,
                "hint": "SteamCMD stopped making progress, so Tofu stopped it. Press Try again - the download "
                        "carries on where it stopped."}
    if TOO_LONG.lower() in low:
        return {"kind": TRANSIENT, "retry": False,
                "hint": "The download was still going after many hours, so Tofu stopped it. Press Try again - "
                        "it carries on where it stopped. A very slow connection or drive can cause this."}
    if "missing configuration" in low:
        return {"kind": MISSING_CONFIG, "retry": False,
                "hint": "Steam didn't hand over this game's details (\"Missing configuration\") even after "
                        "retrying. This is usually a hiccup on Steam's side - wait a minute and press Try again."}
    if "no subscription" in low:
        return {"kind": OWNER, "retry": False,
                "hint": "This game needs a Steam account that owns it (set it in Settings)."}
    if "rate limit" in low:
        return {"kind": RATE, "retry": False,
                "hint": "Steam is refusing logins from this PC for a while because of too many tries. "
                        "Wait about 30 minutes before trying again."}
    if ("invalid password" in low or "login failure" in low or "two-factor" in low or "steam guard" in low
            or "account logon denied" in low or returncode == 5):
        return {"kind": LOGIN, "retry": False,
                "hint": "Steam login failed (wrong password, or Steam Guard needs a one-time code - run "
                        "steamcmd.exe once by hand and log in)."}
    if state == "0x202" or "not enough disk space" in low or "disk space" in low or "no space left" in low:
        free = _free_gb(folder) if folder else None
        where = (" The drive has %s GB free." % free) if free is not None else ""
        return {"kind": DISK, "retry": False,
                "hint": "There isn't enough free space on the drive for the game files." + where
                        + " Free up space (or move the server to a bigger drive), then try again."}
    if "disk write failure" in low or "access is denied" in low or "permission denied" in low:
        return {"kind": FILES, "retry": False,
                "hint": "Steam couldn't write the game files. Usual causes: the server is still running "
                        "(files in use), the folder is read-only, or antivirus is holding a file. Stop the "
                        "server and try again."}
    if (state in _RETRY_STATES or returncode in _TRANSIENT_CODES
            or any(w in low for w in _TRANSIENT_WORDS)):
        return {"kind": TRANSIENT, "retry": True,
                "hint": "Steam's download kept getting interrupted (connection or Steam's servers). Tofu "
                        "tried again on its own. Check the internet connection and try again in a few "
                        "minutes - the download carries on where it stopped."}
    if state:
        if "logged in ok" not in low and "connecting anonymously" in low:
            return {"kind": FILES, "retry": False,
                    "hint": "Steam couldn't finish writing the game files. Usual causes: the server is still "
                            "running (files in use), the drive is full, or the folder isn't writable. Stop "
                            "the server, check free space, and try again."}
        return {"kind": UNKNOWN, "retry": False,
                "hint": "Steam stopped with state %s. Try again; if it keeps happening, check free space "
                        "and that the server is stopped." % state}
    return {"kind": UNKNOWN, "retry": False, "hint": ""}


def login_steps(steamcmd: str, user: str = "") -> str:
    """Where Tofu's own SteamCMD is and what to type there - "run steamcmd.exe by hand" didn't say
    which of the copies on the PC Tofu uses, and a code typed into another copy doesn't help."""
    if not steamcmd:
        return ""
    who = user.strip() or "<your Steam user name>"
    return (" Tofu uses %s: open it, type  login %s  and your password, enter the Steam Guard code, "
            "then type  quit  and try again here." % (steamcmd, who))


def workshop_ok(output: str, returncode) -> bool:
    """Did a +workshop_download_item run actually download the item?"""
    low = (output or "").lower()
    if "success. downloaded item" in low:
        return True
    if returncode not in (0, None):
        return False
    return "error!" not in low and "failed" not in low
