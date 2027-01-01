"""Minimal Steam server query (A2S_INFO) client: online players / max players.

Most Steam dedicated servers answer this UDP query on their "query port"
(Source games, Rust, Valheim, 7 Days to Die, Satisfactory, V Rising, ...).
Protocol: https://developer.valvesoftware.com/wiki/Server_queries
"""

from __future__ import annotations

import socket
import struct
from typing import Optional

A2S_INFO = b"\xFF\xFF\xFF\xFFTSource Engine Query\x00"


def _cstr(data: bytes, pos: int):
    end = data.index(b"\x00", pos)
    return data[pos:end].decode("utf-8", errors="replace"), end + 1


def query_info(host: str, port: int, timeout: float = 1.5) -> Optional[dict]:
    """Return {"name", "map", "players", "max_players", "bots", "password"} or None if no answer.
    "password" is True when players need a password to join (None if the game didn't say)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(A2S_INFO, (host, int(port)))
        data, _ = sock.recvfrom(4096)
        if data[:5] == b"\xFF\xFF\xFF\xFFA":          # challenge (anti-spoofing, 2020+)
            sock.sendto(A2S_INFO + data[5:9], (host, int(port)))
            data, _ = sock.recvfrom(4096)
        if data[:5] != b"\xFF\xFF\xFF\xFFI":
            return None
        pos = 6  # header (4) + type (1) + protocol (1)
        name, pos = _cstr(data, pos)
        map_name, pos = _cstr(data, pos)
        _folder, pos = _cstr(data, pos)
        _game, pos = _cstr(data, pos)
        pos += 2  # app id (short)
        players, max_players, bots = struct.unpack_from("<BBB", data, pos)
        # then: server type (1), environment (1), visibility (1: 0 = open, 1 = needs a password)
        locked = bool(data[pos + 5]) if len(data) > pos + 5 else None
        return {"name": name, "map": map_name, "players": players,
                "max_players": max_players, "bots": bots, "password": locked}
    except (OSError, ValueError, struct.error):
        return None
    finally:
        sock.close()


A2S_PLAYER = b"\xFF\xFF\xFF\xFFU"
SPLIT = b"\xFE\xFF\xFF\xFF"


def _recv_whole(sock, first: bytes = None) -> bytes:
    """One reply, put back together when the server split it over several packets
    (busy servers do for the player list: each part starts FE FF FF FF, then the reply's
    id, the number of parts, this part's number and the part size)."""
    data = first if first is not None else sock.recvfrom(65535)[0]
    if data[:4] != SPLIT:
        return data
    reply_id, total, _num = struct.unpack_from("<lBB", data, 4)
    if reply_id & 0x80000000:
        raise ValueError("compressed replies aren't supported")
    parts = {}
    while True:
        if data[:4] == SPLIT:
            rid, n_parts, num = struct.unpack_from("<lBB", data, 4)
            if rid == reply_id:
                parts[num] = data[12:]           # skip header, id, total, number and size
        if total and len(parts) >= total:
            return b"".join(parts[i] for i in sorted(parts))
        data, _ = sock.recvfrom(65535)          # a missing part ends in the socket's timeout


def query_players(host: str, port: int, timeout: float = 1.5):
    """Names of online players: [{"name", "score", "seconds"}] or None if no answer.
    (Some games report empty names; those are skipped.)"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    try:
        sock.sendto(A2S_PLAYER + b"\xFF\xFF\xFF\xFF", (host, int(port)))
        data = _recv_whole(sock)
        if data[:5] == b"\xFF\xFF\xFF\xFFA":          # challenge
            sock.sendto(A2S_PLAYER + data[5:9], (host, int(port)))
            data = _recv_whole(sock)
        if data[:5] != b"\xFF\xFF\xFF\xFFD":
            return None
        count = data[5]
        pos = 6
        out = []
        for _ in range(count):
            pos += 1                                   # index
            name, pos = _cstr(data, pos)
            score, seconds = struct.unpack_from("<lf", data, pos)
            pos += 8
            if name.strip():
                out.append({"name": name, "score": score, "seconds": int(seconds)})
        return out
    except (OSError, ValueError, struct.error, IndexError):
        return None
    finally:
        sock.close()


def lan_ip() -> Optional[str]:
    """This PC's main network address (no packet is sent to find it)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        ip = s.getsockname()[0]
        return ip if ip and not ip.startswith("127.") else None
    except OSError:
        return None
    finally:
        s.close()


def local_hosts(launch_args: str = "") -> list:
    """Addresses to ask a server on this PC, most likely first. Most games answer on
    127.0.0.1; Source engine servers (srcds) only listen on one address - the one given
    with -ip / +ip, else this PC's network address - so that is tried too."""
    import re
    hosts = []
    m = re.search(r"(?i)(?:^|\s)[-+]ip[\s=]+\"?(\d+\.\d+\.\d+\.\d+)", launch_args or "")
    if m and m.group(1) != "0.0.0.0":
        hosts.append(m.group(1))
    hosts.append("127.0.0.1")
    ip = lan_ip()
    if ip and ip not in hosts:
        hosts.append(ip)
    return hosts

