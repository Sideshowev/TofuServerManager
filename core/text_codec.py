"""Read and write game settings files in the encoding they came in.

Unreal Engine games (ARK, Conan, Palworld...) save an .ini as UTF-16 as soon as it holds one
character outside plain ASCII (an accent or emoji in the session name), and some older games
and hand-edited files are in the Windows "ANSI" code page. Reading those as UTF-8 and saving
UTF-8 back turns the whole file into question marks, and the game can no longer read it.
Every settings writer goes through here so a file keeps its encoding.
"""

from __future__ import annotations

import os
from typing import Optional, Tuple

UTF8, UTF8_BOM, UTF16, UTF16_LE, ANSI = "utf-8", "utf-8-sig", "utf-16", "utf-16-le", "cp1252"


def decode(raw: bytes) -> Tuple[str, str]:
    """(text, encoding). Never fails: unknown bytes come back as Windows-1252."""
    if raw.startswith(b"\xef\xbb\xbf"):
        try:
            return raw[3:].decode("utf-8"), UTF8_BOM
        except UnicodeDecodeError:
            return raw[3:].decode("utf-8", "replace"), UTF8_BOM
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return raw.decode("utf-16"), UTF16
        except UnicodeDecodeError:
            pass
    if b"\x00" in raw[:4096] and len(raw) % 2 == 0:
        sample = raw[:400]
        if sample[1::2].count(0) > len(sample) // 4 and sample[0::2].count(0) < len(sample) // 20 + 1:
            try:
                return raw.decode("utf-16-le"), UTF16_LE       # UTF-16 without the marker
            except UnicodeDecodeError:
                pass
    try:
        return raw.decode("utf-8"), UTF8
    except UnicodeDecodeError:
        return raw.decode("cp1252", "replace"), ANSI


def encode(text: str, encoding: Optional[str]) -> bytes:
    enc = encoding or UTF8
    if enc == UTF8_BOM:
        return b"\xef\xbb\xbf" + text.encode("utf-8")
    if enc == ANSI:
        try:
            return text.encode("cp1252")
        except UnicodeEncodeError:
            # something typed that the old code page can't hold: UTF-8 with a marker, which
            # Windows programs and Unreal both read, rather than question marks
            return b"\xef\xbb\xbf" + text.encode("utf-8")
    return text.encode(enc)


def read(path: str) -> Tuple[str, Optional[str]]:
    """(text, encoding); ("", None) when the file isn't there."""
    if not os.path.isfile(path):
        return "", None
    from core import safe_write

    def _read_bytes():
        with open(path, "rb") as f:
            return f.read()
    return decode(safe_write.patient(path, _read_bytes))


def encoding_of(path: str) -> Optional[str]:
    return read(path)[1]
