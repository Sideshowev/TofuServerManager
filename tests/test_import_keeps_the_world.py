"""Test that import preserves world data and settings."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import importer, last_launch  # noqa: E402
from server_manager import vs_data_path  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

BAT = '@echo off\nset SteamAppId=892970\necho "Starting server"\nvalheim_server -nographics -batchmode -name "Erik" -port 2466 -world "MyWorld" -password "pw12345" -crossplay\n'


class ImportKeepsTheWorldTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.appdata = self.root / "AppData"
        self.appdata.mkdir()
        self.env_patcher = mock.patch.dict(os.environ, {"APPDATA": str(self.appdata)})
        self.env_patcher.start()
        self.addCleanup(self.env_patcher.stop)
        self.games = self.root / "games"
        self.games.mkdir()
        self.m = engine(make_env([])).manager

    def game(self, folder, files):
        base = self.games / folder
        for rel, text in files.items():
            p = base / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        return base

    def world_in_appdata(self):
        shared = self.appdata / "VintagestoryData"
        shared.mkdir()
        (shared / "serverconfig.json").write_text("{}")
        return shared

    def add(self):
        return importer.import_servers(self.m, importer.scan(str(self.games)))

    def test_valheim_keeps_its_own_start_file(self):
        self.game("valheim", {"valheim_server.exe": "", "start_headless_server.bat": BAT})
        s = self.add()[0]
        self.assertIn('-name "Erik"', s["launchArgs"])
        self.assertIn('-world "MyWorld"', s["launchArgs"])
        self.assertIn('-password "pw12345"', s["launchArgs"])
        self.assertIn("-crossplay", s["launchArgs"])
        self.assertEqual(s["port"], 2466)

    def test_vintage_story_keeps_the_world_in_appdata(self):
        self.world_in_appdata()
        self.game("vs", {"VintagestoryServer.exe": ""})
        s = self.add()[0]
        self.assertEqual(Path(vs_data_path(s)), self.appdata / "VintagestoryData")
        self.assertIn("--dataPath", s["launchArgs"])

    def test_a_second_vintage_story_server_gets_its_own_folder(self):
        self.world_in_appdata()
        self.game("vs1", {"VintagestoryServer.exe": ""})
        self.game("vs2", {"VintagestoryServer.exe": ""})
        servers = self.add()
        paths = {Path(vs_data_path(s)) for s in servers}
        self.assertEqual(len(paths), 2)

    def test_vintage_story_uses_the_data_folder_in_the_install(self):
        self.world_in_appdata()
        d = self.game("vs", {"VintagestoryServer.exe": "", "Data/serverconfig.json": "{}"})
        self.assertEqual(Path(vs_data_path(self.add()[0])), d / "Data")

    def test_a_start_file_says_where_vintage_story_keeps_its_data(self):
        d = self.game("vs", {"VintagestoryServer.exe": "", "run.bat": 'start "" "%~dp0VintagestoryServer.exe" --dataPath "%~dp0MyData"\n'})
        added = self.add()[0]
        self.assertEqual(Path(vs_data_path(added)), d / "MyData")

    def test_a_start_file_with_unknown_parts_is_left_out(self):
        d = self.game("x", {"valheim_server.exe": "", "start.bat": 'valheim_server -name "%NAME%"\n'})
        self.assertEqual(last_launch.from_start_file(str(d), str(d / "valheim_server.exe")), "")

    def test_a_line_that_only_looks_for_the_program_is_left_out(self):
        d = self.game("[EU] server", {"valheim_server.exe": "", "start.bat":
                      "if exist valheim_server.exe goto run\n:run\nvalheim_server -port 2460\n"})
        self.assertEqual(last_launch.from_start_file(str(d), str(d / "valheim_server.exe")), "-port 2460")

    def test_remarks_and_output_files_are_left_out(self):
        d = self.game("y", {"valheim_server.exe": "", "start.bat": 'REM valheim_server -name "Old"\nvalheim_server -name "A > B" -port 2456 > log.txt\n'})
        self.assertEqual(last_launch.from_start_file(str(d), str(d / "valheim_server.exe")), '-name "A > B" -port 2456')


if __name__ == "__main__":
    unittest.main()
