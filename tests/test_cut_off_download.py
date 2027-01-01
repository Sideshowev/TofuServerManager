"""Test cut-off downloads are refused."""

import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import game_installers  # noqa: E402

class CutOffDownloadTests(unittest.TestCase):
    def serve(self, announced, sent):
        listener = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(listener.close)
        data_received = []

        def accept_and_serve():
            conn, _ = listener.accept()
            try:
                conn.recv(4096)
                response = b"HTTP/1.1 200 OK\r\n"
                if announced is not None:
                    response += f"Content-Length: {announced}\r\n".encode()
                response += b"\r\n"
                response += b"x" * sent
                conn.sendall(response)
            finally:
                conn.close()

        thread = threading.Thread(target=accept_and_serve, daemon=True)
        thread.start()
        port = listener.getsockname()[1]
        return f"http://127.0.0.1:{port}/server.jar"

    def setUp(self):
        self.dest = os.path.join(tempfile.mkdtemp(), "server.jar")

    def test_a_download_that_stops_early_is_refused(self):
        with open(self.dest, "wb") as f:
            f.write(b"old")
        with self.assertRaisesRegex(game_installers.InstallError, "stopped early"):
            game_installers.download(self.serve(100000, 40000), self.dest)
        with open(self.dest, "rb") as f:
            self.assertEqual(f.read(), b"old")
        self.assertFalse(os.path.exists(self.dest + ".part"))

    def test_a_whole_download_is_kept(self):
        game_installers.download(self.serve(100000, 100000), self.dest)
        self.assertEqual(os.path.getsize(self.dest), 100000)

    def test_a_server_that_gives_no_size_still_works(self):
        game_installers.download(self.serve(None, 5000), self.dest)
        self.assertEqual(os.path.getsize(self.dest), 5000)


if __name__ == "__main__":
    unittest.main()
