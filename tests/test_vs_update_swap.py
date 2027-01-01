"""A Vintage Story update never leaves the install half old and half new (found in a review on
Jan 1: the new zip was unpacked straight over the live files)."""

import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import game_installers as gi  # noqa: E402


class VsSwapTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        for rel, text in (("VintagestoryServer.exe", "old exe"), ("Lib/a.dll", "old a"), ("data/serverconfig.json", "mine")):
            p = os.path.join(self.d, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            Path(p).write_text(text)
        self.zip = os.path.join(tempfile.mkdtemp(), "vs.zip")
        with zipfile.ZipFile(self.zip, "w") as z:
            z.writestr("VintagestoryServer.exe", "new exe")
            z.writestr("Lib/a.dll", "new a")
            z.writestr("Lib/b.dll", "new b")

    def read(self, rel):
        return Path(self.d, rel).read_text()

    def test_a_good_update(self):
        gi._swap_in(self.zip, self.d)
        self.assertEqual((self.read("VintagestoryServer.exe"), self.read("Lib/a.dll"), self.read("Lib/b.dll")),
                         ("new exe", "new a", "new b"))
        self.assertEqual(self.read("data/serverconfig.json"), "mine")
        self.assertFalse(os.path.exists(os.path.join(self.d, "_vs_update_old")))
        self.assertFalse(os.path.exists(os.path.join(self.d, "_vs_update_new")))

    def test_a_locked_file_puts_the_old_version_back(self):
        real = os.replace

        def locked(a, b):
            if str(b).endswith("b.dll") and "_vs_update" not in str(b):
                raise PermissionError(13, "in use")
            return real(a, b)
        with mock.patch("core.game_installers.os.replace", locked):
            with self.assertRaisesRegex(gi.InstallError, "old version was put back"):
                gi._swap_in(self.zip, self.d)
        self.assertEqual((self.read("VintagestoryServer.exe"), self.read("Lib/a.dll")), ("old exe", "old a"))
        self.assertFalse(os.path.exists(os.path.join(self.d, "Lib", "b.dll")))

    def test_a_zip_that_cant_be_unpacked_changes_nothing(self):
        Path(self.zip).write_bytes(b"not a zip")
        with self.assertRaisesRegex(gi.InstallError, "as it was"):
            gi._swap_in(self.zip, self.d)
        self.assertEqual(self.read("VintagestoryServer.exe"), "old exe")


if __name__ == "__main__":
    unittest.main()
