"""Test module for rcon split packet handling."""

import socket
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import rcon  # noqa: E402

TEXT = "1. Zoé 日本"


def serve(listener):
    conn, _ = listener.accept()
    with conn:
        pid, _t, _b = rcon._read_packet(conn)
        conn.sendall(rcon._packet(pid, 2, ""))
        cmd, _t, _b = rcon._read_packet(conn)
        marker, _t, _b = rcon._read_packet(conn)
        data = TEXT.encode("utf-8")
        cut = data.index("é".encode("utf-8")) + 1
        conn.sendall(rcon._packet(cmd, 0, data[:cut]))
        conn.sendall(rcon._packet(cmd, 0, data[cut:]))
        conn.sendall(rcon._packet(marker, 0, ""))


class SplitLettersTests(unittest.TestCase):
    def test_a_letter_split_over_two_packets_is_kept(self):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        t = threading.Thread(target=serve, args=(listener,), daemon=True)
        t.start()
        result = rcon.rcon_command("127.0.0.1", listener.getsockname()[1], "pw", "ListPlayers", timeout=5)
        self.assertEqual(result, TEXT)


if __name__ == "__main__":
    unittest.main()
