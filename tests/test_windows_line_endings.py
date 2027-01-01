"""Windows batch files must have CRLF line endings: cmd.exe can miss labels (goto) in a file with
bare LF, and every .bat in the zip had bare LF (found on Jan 1). Tofu's own start files are written
with exactly CRLF, never CR CR LF."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))


class LineEndingTests(unittest.TestCase):
    def test_git_gives_windows_files_crlf(self):
        attrs = (ROOT / ".gitattributes").read_text()
        for pat in ("*.bat text eol=crlf", "*.cmd text eol=crlf", "*.iss text eol=crlf"):
            self.assertIn(pat, attrs)

    def test_the_bat_files_here_have_crlf(self):
        for p in list(ROOT.glob("*.bat")) + list(ROOT.glob("installer/*.iss")):
            raw = p.read_bytes()
            self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"), "%s has bare LF line endings" % p.name)

    def test_tofus_start_file_is_plain_crlf(self):
        from unittest import mock
        import builtins
        from test_engine import engine, make_env
        m = engine(make_env([{"id": "s", "name": "S"}])).manager
        real_open = builtins.open

        def windows_open(file, mode="r", *a, **k):       # what text mode does on Windows
            if "b" not in mode and k.get("newline") is None:
                k["newline"] = "\r\n" if "w" in mode else None
            return real_open(file, mode, *a, **k)
        with mock.patch("builtins.open", windows_open), mock.patch("io.open", windows_open):
            path = m.generate_start_bat("s")
            path2 = m.generate_start_bat("s")
        self.assertEqual(path, path2)
        raw = Path(path).read_bytes()
        self.assertNotIn(b"\r\r\n", raw)
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))


if __name__ == "__main__":
    unittest.main()
