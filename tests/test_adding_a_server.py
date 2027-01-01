"""Adding a server with the Advanced form, its first start, and ARK maps already in Tofu."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import importer, new_server, port_plan  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


class AddingAServerTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def test_a_name_in_use_is_refused(self):
        self.assertIn(
            "already exists",
            new_server.problem("valheim", str(self.root), [{"name": "Valheim"}]),
        )

    def test_a_short_folder_name_is_refused(self):
        self.assertIn(
            "full folder path",
            new_server.problem("New", "servers", []),
        )

    def test_a_good_name_and_folder_are_fine(self):
        self.assertEqual(
            new_server.problem("New", str(self.root), [{"name": "Valheim"}]),
            "",
        )

    def test_an_installed_server_is_added_where_it_is(self):
        exe = self.root / "valheim_server.exe"
        exe.touch()
        self.assertTrue(new_server.holds_server(str(self.root), "", []))
        self.assertTrue(new_server.holds_server(str(self.root), "valheim_server.exe", []))
        self.assertFalse(
            new_server.holds_server(str(self.root), "", [{"directory": str(self.root)}])
        )

    def test_an_empty_folder_is_not_an_install(self):
        self.assertFalse(new_server.holds_server(str(self.root), "", []))
        self.assertFalse(new_server.holds_server(str(self.root / "missing"), "", []))

    def test_a_program_elsewhere_does_not_count(self):
        other = Path(tempfile.mkdtemp()) / "x.exe"
        other.touch()
        self.assertFalse(new_server.holds_server(str(self.root), str(other), []))


class FirstStartPortTests(unittest.TestCase):
    def setUp(self):
        folder_a = Path(tempfile.mkdtemp())
        folder_b = Path(tempfile.mkdtemp())
        env = make_env(
            [
                {
                    "id": "a",
                    "name": "First",
                    "type": "steamcmd",
                    "appId": "2278520",
                    "directory": str(folder_a),
                    "port": 15637,
                },
                {
                    "id": "b",
                    "name": "Second",
                    "type": "steamcmd",
                    "appId": "2278520",
                    "directory": str(folder_b),
                    "port": 15639,
                    "portsPending": {"game": 15639},
                },
            ]
        )
        self.m = engine(env).manager
        (folder_a / "enshrouded_server.json").write_text('{"queryPort": 15637}')
        self.b = folder_b

    def blocked(self, running):
        with mock.patch.object(
            self.m, "is_running", side_effect=lambda sid, *a, **k: sid in running
        ):
            return port_plan.start_check(
                self.m, self.m.get_server("b"), check_os=False
            )["block"]

    def test_the_first_start_is_stopped_while_the_port_is_taken(self):
        got = self.blocked({"a"})
        self.assertEqual(len(got), 1)
        self.assertIn("First", got[0])
        self.assertIn("15637", got[0])
        self.assertIn("15639", got[0])

    def test_the_first_start_is_fine_when_the_other_server_is_off(self):
        self.assertEqual(self.blocked(set()), [])

    def test_a_game_without_a_port_list_is_still_checked(self):
        servers = self.m.load_servers()
        for s in servers:
            s.update(appId="999999", port=15637)
            s.pop("portsPending", None)
        self.m.save_servers(servers)
        self.assertIn("First", self.blocked({"a"})[0])

    def test_it_is_fine_once_the_settings_file_has_the_port(self):
        (self.b / "enshrouded_server.json").write_text('{"queryPort": 15639}')
        self.assertEqual(self.blocked({"a"}), [])


class SameArkMapTests(unittest.TestCase):
    def test_a_map_named_only_in_the_start_options_is_known(self):
        d = Path(tempfile.mkdtemp())
        for entry in (
            {
                "appId": "2430930",
                "directory": d,
                "launchArgs": "TheIsland_WP?listen -log",
            },
            {"appId": "2430930", "directory": d, "arkMap": "TheIsland_WP"},
        ):
            self.assertEqual(
                importer._key_of(entry),
                importer._key(d, "TheIsland_WP"),
            )
        self.assertEqual(
            importer._key_of({"appId": "896660", "directory": d, "launchArgs": "TheIsland_WP"}),
            importer._key(d),
        )


if __name__ == "__main__":
    unittest.main()
