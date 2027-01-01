"""Test ConfigEditor file handling."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import safe_write  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

UTF16 = "[S]\r\nName=Zoé\r\n".encode("utf-16")


class ConfigEditorKeepsFilesTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "A"}])).manager
        self.file = Path(self.m.get_server("a")["directory"]) / "test.ini"

    def open_and_save(self, change=lambda t: t):
        got = self.m.load_config("a", "test.ini")
        self.m.save_config(
            "a",
            "test.ini",
            {"format": got["format"], "raw_text": change(got["raw_text"])},
        )

    def test_open_and_save_changes_nothing(self):
        for raw in (
            UTF16,
            "Name=Zoé\r\n".encode("cp1252"),
            b"a=1\nb=2\n",
            b"\xef\xbb\xbf[S]\r\nName=x\r\n",
        ):
            with self.subTest(raw=raw):
                self.file.write_bytes(raw)
                self.open_and_save()
                self.assertEqual(self.file.read_bytes(), raw)

    def test_an_edit_keeps_the_encoding(self):
        self.file.write_bytes(UTF16)
        self.open_and_save(lambda t: t.replace("Zoé", "Zoë"))
        self.assertEqual(
            self.file.read_bytes(), "[S]\r\nName=Zoë\r\n".encode("utf-16")
        )

    def test_a_read_only_file_is_saved_and_stays_read_only(self):
        self.file.write_bytes(b"a=1\r\n")
        os.chmod(self.file, 0o444)
        self.addCleanup(os.chmod, self.file, 0o644)
        self.open_and_save(lambda t: t.replace("1", "2"))
        self.assertEqual(self.file.read_bytes(), b"a=2\r\n")
        self.assertTrue(safe_write.is_read_only(str(self.file)))

    def test_a_save_that_fails_leaves_the_old_file(self):
        self.file.write_bytes(b"a=1\r\n")
        with mock.patch.object(safe_write.os, "replace", side_effect=OSError("disk problem")):
            with self.assertRaises(OSError):
                self.open_and_save(lambda t: "a=2\n")
        self.assertEqual(self.file.read_bytes(), b"a=1\r\n")

    def test_the_old_version_is_kept_beside_it(self):
        self.file.write_bytes(UTF16)
        self.open_and_save(lambda t: "x=1\n")
        copies = list(self.file.parent.glob("test.ini.bak.*"))
        self.assertEqual([c.read_bytes() for c in copies], [UTF16])

    def test_a_form_save_keeps_the_encoding(self):
        self.file.write_bytes(UTF16)
        got = self.m.load_config("a", "test.ini")
        self.m.save_config(
            "a",
            "test.ini",
            {"format": got["format"], "data": got["data"]},
        )
        self.assertIn("Zoé", self.file.read_bytes().decode("utf-16"))


if __name__ == "__main__":
    unittest.main()
