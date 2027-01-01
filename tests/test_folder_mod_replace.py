"""A mod from a link or a file is replaced whole or not at all (found in a review on Jan 1: loose .pak
files were swapped one by one, so a file the server held left a mix of old and new)."""

import io
import os
import sys
import tempfile
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import mods_sites  # noqa: E402
from core.mods_common import ModError  # noqa: E402


class FolderModReplaceTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.on = os.path.join(self.d, "mods")
        os.makedirs(self.on)
        for f in ("a.pak", "b.pak"):
            Path(self.on, f).write_text("old " + f)
        trash = os.path.join(self.d, "trash")
        mm = types.SimpleNamespace(mgr=None, trash=lambda sid: trash, _changed=lambda sid: None)
        self.b = mods_sites.FolderBackend(mm, {})
        self.b._dirs = lambda srv: (self.on, os.path.join(self.d, "off"))
        self.b._after_change = lambda srv: None
        self.srv = {"id": "s", "directory": self.d}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr("a.pak", "new a.pak")
            z.writestr("b.pak", "new b.pak")
        self.zip = buf.getvalue()

    def text(self, f):
        return Path(self.on, f).read_text()

    def test_a_held_file_changes_nothing(self):
        real = os.replace

        def held(a, b):
            if str(a).endswith(os.path.join("mods", "b.pak")):
                raise PermissionError(13, "in use")
            return real(a, b)
        with mock.patch("core.mods_sites.os.replace", held):
            with self.assertRaisesRegex(ModError, "Nothing was changed"):
                self.b._place(self.srv, "pack.zip", self.zip)
        self.assertEqual((self.text("a.pak"), self.text("b.pak")), ("old a.pak", "old b.pak"))

    def test_a_good_replace(self):
        self.b._place(self.srv, "pack.zip", self.zip)
        self.assertEqual((self.text("a.pak"), self.text("b.pak")), ("new a.pak", "new b.pak"))
        self.assertEqual(sorted(os.listdir(self.on)), ["a.pak", "b.pak"])

    def test_a_single_file_is_written_whole_first(self):
        with mock.patch("builtins.open", side_effect=OSError(28, "No space left")):
            with self.assertRaises(OSError):
                self.b._place(self.srv, "a.pak", b"new single")
        self.assertEqual(self.text("a.pak"), "old a.pak")
        self.assertFalse(os.path.exists(os.path.join(self.on, "a.pak.partial")))


if __name__ == "__main__":
    unittest.main()
