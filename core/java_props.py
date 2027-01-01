"""Minecraft (Java) reads server.properties with Java's Properties rules: a backslash starts an
escape (\\n is a line break, \\u00A7 is §, a lone backslash is dropped), and \\: \\= \\# \\! stand for
the plain characters. Tofu wrote values as typed and showed them raw, so a motd with a backslash
or a colour code came out wrong in the game, and a \\u not followed by four hex digits stopped it.

escape() turns a value into what Java reads back as that value; unescape() does the reverse."""

import re

_UNESC = re.compile(r"\\(u[0-9a-fA-F]{4}|.)", re.S)
_SIMPLE = {"n": "\n", "r": "\r", "t": "\t", "f": "\f"}


def unescape(raw: str) -> str:
    def one(m):
        e = m.group(1)
        if len(e) == 5 and e[0] == "u":
            return chr(int(e[1:], 16))
        return _SIMPLE.get(e, e)
    return _UNESC.sub(one, raw or "")


def escape(value: str) -> str:
    out = []
    for i, ch in enumerate(str(value)):
        if ch == "\\":
            out.append("\\\\")
        elif ch in "\n\r\t\f":
            out.append("\\" + {"\n": "n", "\r": "r", "\t": "t", "\f": "f"}[ch])
        elif ch in "=:#!":
            out.append("\\" + ch)
        elif ch == " " and i == 0:
            out.append("\\ ")
        elif ord(ch) < 0x20 or ord(ch) > 0x7e:
            out.append("\\u%04X" % ord(ch) if ord(ch) <= 0xFFFF else
                       "".join("\\u%04X" % c for c in _surrogates(ord(ch))))
        else:
            out.append(ch)
    return "".join(out)


def _surrogates(cp: int):
    cp -= 0x10000
    return 0xD800 + (cp >> 10), 0xDC00 + (cp & 0x3FF)


def applies(srv: dict, path: str) -> bool:
    """A Java Minecraft server's server.properties (Bedrock's own reader doesn't use these rules)."""
    import os
    if os.path.basename(str(path or "")).lower() != "server.properties":
        return False
    try:
        from core.quick_settings import game_key
        return game_key(srv or {}) == "minecraft"
    except Exception:
        return False
