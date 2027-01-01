"""Test start.bat functionality."""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt", "start.bat is for Windows")
class StartBatTests(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp()) / "Tofu (test) folder"
        self.dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / "start.bat", self.dir / "start.bat")
        shutil.copy(ROOT / "find_python.bat", self.dir / "find_python.bat")
        (self.dir / "requirements.txt").write_text("x\n")
        (self.dir / "app.py").write_text(
            "import pathlib; pathlib.Path(__file__).with_name('opened.txt').write_text('yes')\n"
        )
        self.mods = self.dir / "mods"
        self.mods.mkdir(parents=True, exist_ok=True)

    def run_bat(self, python):
        env = dict(os.environ)
        env.pop("PYTHON", None)
        env.pop("PYTHONW", None)
        env["PATH"] = os.path.join(os.environ["SystemRoot"], "System32")
        env["PYTHONPATH"] = str(self.mods)
        if python is not None:
            env["PYTHON"] = python
        return subprocess.run(
            ["cmd", "/c", str(self.dir / "start.bat")],
            env=env,
            cwd=str(self.dir),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
        )

    def opened(self):
        for _ in range(100):
            if (self.dir / "opened.txt").exists():
                return True
            time.sleep(0.1)
        return False

    def fake_pip(self, code):
        pip_dir = self.mods / "pip"
        pip_dir.mkdir(parents=True, exist_ok=True)
        (pip_dir / "__init__.py").write_text("")
        (pip_dir / "__main__.py").write_text(code)

    PY = '"%s" -S' % sys.executable

    def test_missing_packages_are_installed_and_the_app_opens(self):
        self.fake_pip(
            "import pathlib; "
            "pathlib.Path(__file__).resolve().parents[1].joinpath('customtkinter.py').touch(); "
            "pathlib.Path(__file__).resolve().parents[1].joinpath('psutil.py').touch()\n"
        )
        r = self.run_bat(self.PY)
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("Installing them now", r.stdout)
        self.assertTrue(self.opened())

    def test_a_failed_install_is_said_and_the_app_is_not_started(self):
        self.fake_pip("raise SystemExit(1)\n")
        r = self.run_bat(self.PY)
        self.assertEqual(r.returncode, 1)
        self.assertIn("couldn't be installed", r.stdout)
        self.assertFalse((self.dir / "opened.txt").exists())

    def test_nothing_is_installed_when_the_packages_are_there(self):
        (self.mods / "customtkinter.py").write_text("")
        (self.mods / "psutil.py").write_text("")
        self.fake_pip("raise SystemExit(1)\n")
        r = self.run_bat(self.PY)
        self.assertEqual(r.returncode, 0)
        self.assertNotIn("Installing", r.stdout)
        self.assertTrue(self.opened())

    def test_no_python_at_all_is_said(self):
        r = self.run_bat(None)
        self.assertEqual(r.returncode, 1)
        self.assertIn("python.org", r.stdout)


if __name__ == "__main__":
    unittest.main()
