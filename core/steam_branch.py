"""Steam branches ("betas"): run a game's test, experimental or older version.

Most games publish more than the default "public" build: 7 Days to Die's
latest_experimental and older alphas, Valheim's public-test, Rust's staging... A server
picks one with steamBranch (and steamBranchPassword when the branch is locked). Tofu
then installs, checks and updates that branch. Switching back to "public" goes back.

The branch name ends up in a SteamCMD command, so only plain names are accepted.
"""

from __future__ import annotations

import re
from typing import Dict, List, Optional

NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")
PASSWORD = re.compile(r"^[^\s\"\x00-\x1f]{1,128}$")


def clean(name) -> str:
    """The branch to store: "" for the default build, else a checked name."""
    name = str(name or "").strip()
    if name.lower() in ("", "public", "default", "none"):
        return ""
    if not NAME.match(name):
        raise ValueError("A Steam branch name uses only letters, numbers, dots, dashes and underscores "
                         "(like latest_experimental or public-test).")
    return name


def clean_password(pw) -> str:
    pw = str(pw or "").strip()
    if pw and not PASSWORD.match(pw):
        raise ValueError("The branch password can't have spaces or quotes in it.")
    return pw


def _block(text: str, start: int) -> Optional[str]:
    """The text between the "{" at or after start and its matching "}"."""
    i = text.find("{", start)
    if i < 0:
        return None
    depth, q = 0, False
    for j in range(i, len(text)):
        c = text[j]
        if c == '"' and text[j - 1] != "\\":
            q = not q
        elif not q and c == "{":
            depth += 1
        elif not q and c == "}":
            depth -= 1
            if depth == 0:
                return text[i + 1:j]
    return None


def parse_branches(app_info: str) -> List[Dict]:
    """Branches from SteamCMD's app_info_print: [{name, buildid, description, locked, updated}],
    public first, then newest first."""
    m = re.search(r'"branches"\s*\{', app_info or "")
    if not m:
        return []
    body = _block(app_info, m.start())
    if body is None:
        return []
    out, pos = [], 0
    for nm in re.finditer(r'"([^"]+)"\s*\{', body):
        if nm.start() < pos:
            continue                      # inside a branch we already read
        inner = _block(body, nm.start()) or ""
        pos = body.find("{", nm.start()) + len(inner) + 2      # skip past this branch's own block

        def val(key):
            v = re.search(r'"%s"\s+"([^"]*)"' % key, inner)
            return v.group(1) if v else ""
        name = nm.group(1)
        if not NAME.match(name):
            continue
        updated = val("timeupdated")
        out.append({"name": name, "buildid": val("buildid"), "description": val("description"),
                    "locked": val("pwdrequired") == "1",
                    "updated": int(updated) if updated.isdigit() else 0})
    out.sort(key=lambda b: (b["name"] != "public", -b["updated"]))
    return out


def build_of(branches: List[Dict], name: str) -> Optional[str]:
    name = name or "public"
    for b in branches:
        if b["name"] == name:
            return b["buildid"] or None
    return None


def label(b: Dict) -> str:
    """One line for a branch in a list."""
    text = "Default (public)" if b["name"] == "public" else b["name"]
    if b.get("description") and b["name"] != "public":
        text += " - " + b["description"][:60]
    if b.get("locked"):
        text += "  (needs a password)"
    return text
