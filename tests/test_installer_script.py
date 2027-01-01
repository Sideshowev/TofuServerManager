"""The installer never leaves Tofu without its program file (found in a review on Jan 1: it deleted
the old copies and moved TofuSM.exe aside before copying the new one, with no way back if the copy
failed). Inno Setup isn't on the test machine, so the script's own text is checked."""

import re
import unittest
from pathlib import Path

ISS = (Path(__file__).resolve().parent.parent / "installer" / "TofuSM.iss").read_text(encoding="utf-8")


def _body(name: str) -> str:
    m = re.search(r"(?:function|procedure) %s\b.*?\nend;" % name, ISS, re.S)
    assert m, name
    return m.group(0)


class InstallerScriptTests(unittest.TestCase):
    def test_nothing_is_deleted_before_the_new_program_is_in(self):
        prep = _body("PrepareToInstall")
        self.assertNotIn("DeleteOldCopies", prep)
        self.assertNotIn("DeleteFile(Exe)", prep)
        self.assertIn("RenameFile(Exe, MovedAside)", prep)
        self.assertIn("DeleteOldCopies", _body("CurStepChanged"))
        self.assertIn("ssPostInstall", _body("CurStepChanged"))

    def test_a_failed_install_puts_the_old_program_back(self):
        de = _body("DeinitializeSetup")
        self.assertIn("RenameFile(MovedAside, Exe)", de)
        self.assertIn("not FileExists(Exe)", de)


if __name__ == "__main__":
    unittest.main()
