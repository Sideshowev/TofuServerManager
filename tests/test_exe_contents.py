"""The installed program (PyInstaller, TofuSM.spec) must hold every core and ui module:
core.save_places was only imported from a plugin, which PyInstaller doesn't read, so backups from
the installed program left 7 Days to Die's, Valheim's and other worlds out (found on Jan 1)."""

import ast
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class ExeContentsTests(unittest.TestCase):
    def test_the_spec_collects_all_of_core_and_ui(self):
        spec = (ROOT / "TofuSM.spec").read_text()
        self.assertIn("collect_submodules('core')", spec)
        self.assertIn("collect_submodules('ui')", spec)
        ast.parse(spec)

    def test_plugins_only_import_what_the_exe_has(self):
        spec = (ROOT / "TofuSM.spec").read_text()
        listed = set(re.findall(r"'([\w.]+)'", spec))
        top = {p.stem for p in ROOT.glob("*.py")}
        std = set(sys.stdlib_module_names) if hasattr(sys, "stdlib_module_names") else set()
        for main in ROOT.glob("plugins/*/main.py"):
            for node in ast.walk(ast.parse(main.read_text(encoding="utf-8"))):
                names = []
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
                    names = [node.module]
                for n in names:
                    head = n.split(".")[0]
                    ok = head in std or head in ("core", "ui") or n in listed or head in top and head in listed
                    self.assertTrue(ok, "%s imports %s, which the installed program may not hold" % (main, n))


if __name__ == "__main__":
    unittest.main()
