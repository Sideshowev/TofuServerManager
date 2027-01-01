"""A mod download that is cut off is not taken for the whole mod."""

import socket
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.mods_common import ModError, http_bytes  # noqa: E402


class CutOffDownloadTests(unittest.TestCase):
    def fetch(self, head, body):
        s = socket.socket()
        self.addCleanup(s.close)
        s.bind(("127.0.0.1", 0))
        s.listen()

        def serve():
            c, _ = s.accept()
            c.recv(4096)
            c.sendall(b"HTTP/1.1 200 OK\r\n" + head + b"Connection: close\r\n\r\n" + body)
            c.close()

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        return http_bytes("http://127.0.0.1:%d/mod.jar" % s.getsockname()[1], timeout=10)

    def test_half_a_mod_is_refused(self):
        with self.assertRaises(ModError) as caught:
            self.fetch(b"Content-Length: 1000\r\n", b"x" * 300)
        self.assertIn("300 of 1000", str(caught.exception))

    def test_a_whole_mod(self):
        self.assertEqual(self.fetch(b"Content-Length: 300\r\n", b"x" * 300), b"x" * 300)

    def test_a_site_that_does_not_say_how_big_it_is(self):
        self.assertEqual(self.fetch(b"", b"x" * 300), b"x" * 300)

    def test_an_odd_length_is_ignored(self):
        self.assertEqual(
            self.fetch(b"Content-Length: 1000\r\nContent-Encoding: gzip\r\n", b"x" * 300),
            b"x" * 300,
        )


if __name__ == "__main__":
    unittest.main()
