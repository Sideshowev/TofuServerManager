"""Test importer picks the right program for various server types."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import importer  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

MC = {"server.properties": "server-port=25565\n", "eula.txt": "eula=true\n"}


class ImportPicksTheRightProgramTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.m = engine(make_env([])).manager

    def add(self, files):
        for rel, text in files.items():
            p = self.root / "game" / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        return importer.import_servers(self.m, importer.scan(str(self.root)))[0]

    def program(self, s):
        return os.path.basename(s["executable"])

    def test_new_forge_runs_its_own_start_file(self):
        files = dict(MC)
        files["forge-1.20.1-47.2.0-installer.jar"] = ""
        files["run.bat"] = "java @user_jvm_args.txt @libraries/net/minecraftforge/forge/1.20.1-47.2.0/win_args.txt %*\n"
        s = self.add(files)
        self.assertEqual(self.program(s), "run.bat")
        self.assertEqual(s.get("mcVersion"), "1.20.1")
        self.assertEqual(s.get("mcLoader"), "forge")

    def test_old_forge_runs_the_forge_jar(self):
        files = dict(MC)
        files["forge-1.12.2-14.23.5.2859-installer.jar"] = ""
        files["forge-1.12.2-14.23.5.2859.jar"] = ""
        files["minecraft_server.1.12.2.jar"] = ""
        files["server.jar"] = ""
        s = self.add(files)
        self.assertEqual(self.program(s), "forge-1.12.2-14.23.5.2859.jar")
        self.assertEqual(s.get("mcVersion"), "1.12.2")

    def test_neoforge(self):
        files = dict(MC)
        files["run.bat"] = "java @user_jvm_args.txt @libraries/net/neoforged/neoforge/21.1.77/win_args.txt %*\n"
        files["neoforge-21.1.77-installer.jar"] = ""
        s = self.add(files)
        self.assertEqual(self.program(s), "run.bat")
        self.assertEqual(s.get("mcLoader"), "neoforge")

    def test_fabric_runs_the_fabric_jar(self):
        files = dict(MC)
        files["fabric-server-launch.jar"] = ""
        files["server.jar"] = ""
        s = self.add(files)
        self.assertEqual(self.program(s), "fabric-server-launch.jar")
        self.assertEqual(s.get("mcLoader"), "fabric")

    def test_fabric_in_one_file(self):
        files = dict(MC)
        files["fabric-server-mc.1.20.1-loader.0.15.0-launcher.1.0.0.jar"] = ""
        files["server.jar"] = ""
        s = self.add(files)
        self.assertEqual(self.program(s), "fabric-server-mc.1.20.1-loader.0.15.0-launcher.1.0.0.jar")
        self.assertEqual(s.get("mcVersion"), "1.20.1")

    def test_the_plain_game_still_runs_server_jar(self):
        files = dict(MC)
        files["server.jar"] = ""
        s = self.add(files)
        self.assertEqual(self.program(s), "server.jar")
        self.assertNotIn("mcLoader", s)

    def test_source_games_are_told_apart(self):
        for folder, app in (("tf", "232250"), ("cstrike", "232330"), ("garrysmod", "4020")):
            with self.subTest(folder=folder):
                root = Path(tempfile.mkdtemp())
                game_root = root / "game"
                game_root.mkdir(parents=True, exist_ok=True)
                (game_root / "srcds.exe").touch()
                for name in (folder, "hl2"):
                    (game_root / name).mkdir()
                    (game_root / name / "gameinfo.txt").touch()
                row = importer.scan(str(root))[0]
                self.assertEqual(row["appId"], app)
                self.assertNotIn("(or similar)", row["game"])


if __name__ == "__main__":
    unittest.main()
