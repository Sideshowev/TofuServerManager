"""7 Days to Die's admin console over telnet.

The 7 Days to Die server doesn't read its console window; its own admin channel is a
telnet console (on by default, port 8081, only reachable from this PC when no
password is set). Tofu uses it to save the world and shut down cleanly, the way
the game's own "saveworld" and "shutdown" commands do.

Session: connect; if the server asks "Please enter password:", send the password and
wait for "Logon successful."; then each command is one line ending in CR LF.
"""

from __future__ import annotations

import socket
import time


class TelnetError(Exception):
    pass


def _read_for(sock, seconds: float, until: bytes = b"") -> bytes:
    """Read until `until` shows up, the line goes quiet, or `seconds` pass."""
    out = b""
    end = time.monotonic() + seconds
    quiet = 0.6
    while time.monotonic() < end:
        sock.settimeout(max(0.05, min(quiet, end - time.monotonic())))
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            if out:
                break                       # the server has stopped sending for now
            continue
        if not chunk:
            break
        out += chunk
        if until and until.lower() in out.lower():
            break
    return out


def command(host: str, port: int, password: str, cmd: str, timeout: float = 10.0) -> str:
    """Run one console command and return what the server printed back (raises on failure)."""
    try:
        sock = socket.create_connection((host, int(port)), timeout=timeout)
    except OSError as e:
        raise TelnetError("couldn't reach the telnet console on port %s (%s)" % (port, e))
    try:
        hello = _read_for(sock, min(3.0, timeout), until=b"password:")
        if b"password:" in hello.lower():
            if not password:
                raise TelnetError("the telnet console asks for a password (TelnetPassword in the server's config)")
            sock.sendall(password.encode("utf-8") + b"\r\n")
            reply = _read_for(sock, timeout, until=b"logon successful")
            if b"logon successful" not in reply.lower():
                raise TelnetError("the telnet password was refused")
        sock.sendall(cmd.encode("utf-8") + b"\r\n")
        text = _read_for(sock, min(3.0, timeout)).decode("utf-8", "replace")
        try:
            sock.sendall(b"exit\r\n")
        except OSError:
            pass        # "shutdown" may already have closed the connection
        return text.replace("\r\n", "\n").strip()
    finally:
        sock.close()
