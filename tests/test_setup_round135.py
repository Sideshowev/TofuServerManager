"""Round 135: Avorion (double-dash options), the truck games (server_config.sii) and
Assetto Corsa Competizione (UTF-16 json in server/cfg).

Fake install folders in temporary directories only - nothing here starts a real game server.
"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from core import game_defaults as G
from core import mods_common as M
from core import port_plan as P
from core import quick_settings as Q

SII = ('SiiNunit\n{\nserver_config : _nameless.1d1.3cb0 {\n lobby_name: "Old name"\n'
       ' max_players: 8\n connection_dedicated_port: 27015\n query_dedicated_port: 27016\n}\n\n}\n')


class DoubleDashOptionTests(unittest.TestCase):
    def test_double_dash_option_is_read_and_replaced_not_added_twice(self):
        args = "--galaxy-name Home --port 27000"
        self.assertEqual(M.get_arg(args, "--port"), "27000")
        out = M.set_arg(args, "--port", "28000", sep=" ")
        self.assertEqual(out.count("--port"), 1)
        self.assertIn("--port 28000", out)
        self.assertIn("--galaxy-name Home", out)

    def test_single_dash_options_still_work(self):
        self.assertEqual(M.get_arg("-port 5 -log", "port"), "5")
        self.assertEqual(M.get_arg("+maxplayers 9", "maxplayers"), "9")


class AvorionTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_settings_page_round_trip(self):
        srv = {"appId": "565060", "directory": self.d, "launchArgs": "--galaxy-name Home"}
        for key, _label, typ, where in Q.GAMES["565060"]["fields"]:
            value = "12" if typ == "int" else "Tofu Test"
            res = Q.write_value(srv, where, value, typ)
            if res and res[0] == "args":
                srv["launchArgs"] = res[1]
            self.assertEqual(str(Q.read_value(srv, where)), value, key)
        args = srv["launchArgs"]
        self.assertIn('--server-name "Tofu Test"', args)
        self.assertEqual(args.count("--galaxy-name"), 1)
        self.assertNotIn(" -galaxy-name", " " + args.replace("--galaxy-name", ""))

    def test_port_is_the_double_dash_option(self):
        srv = {"appId": "565060", "directory": self.d, "launchArgs": "--port 27000"}
        row = P.spec(srv)[0]
        self.assertEqual(P.read_row(srv, row), 27000)
        P.write_port(srv, row["where"], 27100)
        self.assertIn("--port 27100", srv["launchArgs"])
        self.assertEqual(srv["launchArgs"].count("--port"), 1)


class TruckGameTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.home = os.path.join(self.d, "my home")
        os.makedirs(self.home)
        self.sii = os.path.join(self.home, "server_config.sii")
        with open(self.sii, "w", encoding="utf-8") as fh:
            fh.write(SII)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _srv(self, app):
        return {"appId": app, "directory": self.d, "launchArgs": '-server -homedir "%s"' % self.home}

    def test_both_games_save_every_field_inside_the_server_config_block(self):
        for app in ("2239530", "1948160"):
            with open(self.sii, "w", encoding="utf-8") as fh:
                fh.write(SII)
            srv = self._srv(app)
            for key, _label, typ, where in Q.GAMES[app]["fields"]:
                value = "12" if typ == "int" else "Tofu Test"
                Q.write_value(srv, where, value, typ)
                self.assertEqual(str(Q.read_value(srv, where)), value, (app, key))
            text = open(self.sii, encoding="utf-8").read()
            block_end = text.index("}\n\n}")
            for key in ("password", "description", "welcome_message"):
                self.assertLess(text.index(" %s:" % key), block_end, key)   # inside the block
            self.assertIn(' lobby_name: "Tofu Test"', text)
            self.assertIn(" max_players: 12", text)                        # numbers stay unquoted
            self.assertIn(' password: "Tofu Test"', text)                   # text is quoted
            self.assertTrue(text.rstrip().endswith("}\n\n}") or text.rstrip().endswith("}"))

    def test_quotes_in_a_value_are_refused(self):
        srv = self._srv("1948160")
        with self.assertRaises(ValueError):
            Q.write_value(srv, ("sii", Q.TRUCK_SII, "lobby_name"), 'a "b"', "text")

    def test_home_folder_defaults_to_documents(self):
        docs = os.path.join(self.d, "Docs")
        game_home = os.path.join(docs, "Euro Truck Simulator 2")
        os.makedirs(game_home)
        with open(os.path.join(game_home, "server_config.sii"), "w", encoding="utf-8") as fh:
            fh.write(SII)
        srv = {"appId": "1948160", "directory": self.d, "launchArgs": "-server"}
        with mock.patch.object(M, "documents_dir", return_value=docs):
            self.assertEqual(Q.read_value(srv, ("sii", Q.TRUCK_SII, "lobby_name")), "Old name")

    def test_ports_are_read_and_written_in_the_sii(self):
        srv = self._srv("2239530")
        rows = P.spec(srv)
        self.assertEqual([P.read_row(srv, r) for r in rows], [27015, 27016])
        P.write_port(srv, rows[0]["where"], 28015)
        text = open(self.sii, encoding="utf-8").read()
        self.assertIn(" connection_dedicated_port: 28015", text)
        self.assertEqual(text.count("connection_dedicated_port"), 1)


class AccTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.cfg = os.path.join(self.d, "server", "cfg")
        os.makedirs(self.cfg)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_utf16_settings_file_stays_utf16(self):
        path = os.path.join(self.cfg, "settings.json")
        with open(path, "wb") as fh:
            fh.write('{\n    "serverName": "Old",\n    "maxCarSlots": 30\n}'.encode("utf-16-le"))
        srv = {"appId": "1430110", "directory": self.d}
        where = ("json", "server/cfg/settings.json", "serverName")
        self.assertEqual(Q.read_value(srv, where), "Old")
        Q.write_value(srv, where, "Tofu Ré", "text")
        raw = open(path, "rb").read()
        self.assertEqual(raw[1:2], b"\x00")                  # still UTF-16, as the game wants
        self.assertEqual(Q.read_value(srv, where), "Tofu Ré")
        self.assertEqual(Q.read_value(srv, ("json", "server/cfg/settings.json", "maxCarSlots")), "30")

    def test_ports_live_in_configuration_json(self):
        with open(os.path.join(self.cfg, "configuration.json"), "w", encoding="utf-8") as fh:
            fh.write('{"udpPort": 9231, "tcpPort": 9232, "registerToLobby": 1}')
        srv = {"appId": "1430110", "directory": self.d}
        self.assertEqual([P.read_row(srv, r) for r in P.spec(srv)], [9231, 9232])

    def test_starts_in_its_own_folder(self):
        exe_dir = os.path.join(self.d, "server")
        exe = os.path.join(exe_dir, "accServer.exe")
        self.assertEqual(G.working_dir({"appId": "1430110"}, exe, self.d), exe_dir)


if __name__ == "__main__":
    unittest.main()
