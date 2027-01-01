"""XML comments blanked out, offsets kept.

7 Days to Die's stock serverconfig.xml ships settings inside <!-- --> (UserDataFolder,
SaveGameFolder with value="absolute path"). Reading those as real settings pointed Tofu's
backups at "<server>/absolute path", so the world itself was never backed up, and the
Settings tab offered the commented lines as live ones."""

import re

_RX = re.compile(r"<!--.*?(?:-->|\Z)", re.S)


def blank(text: str) -> str:
    """The text with every comment replaced by spaces (newlines kept), so positions found in it
    are positions in the original."""
    return _RX.sub(lambda m: re.sub(r"[^\n]", " ", m.group(0)), text)


def blank_lines(lines):
    """The same for a list of lines (a comment may run over several)."""
    out = blank("\n".join(lines)).split("\n")
    return out if len(out) == len(lines) else list(lines)
