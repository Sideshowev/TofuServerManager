"""Round 136: a full check of every settings page found Don't Starve Together broken, and
settings + ports for seven standalone servers (Assetto Corsa, MTA, open.mp, RAGE MP, BeamMP,
alt:V, DDNet). Fake install folders in temporary directories only - no real game server runs.
"""
import os
import shutil
import tempfile
import unittest
from unittest import mock

from core import mods_common as M
from core import port_plan as P
from core import quick_settings as Q

AC = ("[SERVER]\nNAME=AC_Server\nCARS=ks_mazda\nPASSWORD=\nMAX_CLIENTS=18\nUDP_PORT=9600\nTCP_PORT=9600\n"
      "HTTP_PORT=8081\nREGISTER_TO_LOBBY=1\n\n[DYNAMIC_TRACK]\nSESSION_START=96\n")
MTA = ('<config>\n    <servername>Default MTA Server</servername>\n    <serverport>22003</serverport>\n'
       '    <maxplayers>32</maxplayers>\n    <httpport>22005</httpport>\n    <password></password>\n</config>\n')
OMP = '{"name": "open.mp server", "max_players": 50, "password": "", "network": {"port": 7777, "bind": ""}}'
RAGE = ('{"maxplayers": 100, "name": "RAGE:MP Unofficial server", "gamemode": "freeroam", '
        '"announce": false, "port": 22005}')
BEAM = ('[General]\nPort = 30814\nAuthKey = ""\nPrivate = true  # hidden from the list\nName = "BeamMP Server"\n'
        'MaxPlayers = 8\n\n[Misc]\nImScaredOfUpdates = false\n')

GAMES = [  # (program, page key, files next to the program, file holding the port)
    ("acServer.exe", "302550", {"cfg/server_cfg.ini": AC}),
    ("server/MTA Server.exe", "mta", {"mods/deathmatch/mtaserver.conf": MTA}),
    ("Server/omp-server.exe", "openmp", {"config.json": OMP}),
    ("ragemp-server.exe", "ragemp", {"conf.json": RAGE}),
    ("BeamMP-Server.exe", "beammp", {"ServerConfig.toml": BEAM}),
    ("altv-server.exe", "altv", {}),
    ("DDNet-Server.exe", "ddnet", {"data/maps/dm1.map": ""}),
]


class StandaloneServerTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _server(self, exe, key, files):
        full = os.path.join(self.d, key, exe)
        os.makedirs(os.path.dirname(full))
        open(full, "w").close()
        for rel, text in files.items():
            path = os.path.join(os.path.dirname(full), rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(text)
        app = key if key.isdigit() else None
        return {"appId": app, "executable": exe, "directory": os.path.join(self.d, key), "launchArgs": ""}, \
            os.path.dirname(full)

    def test_each_page_saves_every_field_next_to_the_program(self):
        for exe, key, files in GAMES:
            srv, own = self._server(exe, key, files)
            self.assertEqual(Q.game_key(srv), key)
            for fkey, _label, typ, where in Q.GAMES[key]["fields"]:
                value = "12" if typ == "int" else (typ[1][0] if isinstance(typ, list) else "Tofu Test")
                Q.write_value(srv, where, value, "choice" if isinstance(typ, list) else typ)
                self.assertEqual(Q.read_value(srv, where), value, (key, fkey))
                self.assertTrue(Q._resolve(srv, where[1]).startswith(own), (key, fkey))

    def test_each_port_is_written_where_the_game_reads_it(self):
        for exe, key, files in GAMES:
            srv, _own = self._server(exe, key, files)
            rows = P.spec(srv)
            self.assertTrue(rows, key)
            for n, r in enumerate(rows):
                Q.prepare(srv)
                P.write_row(srv, r, 41000 + n)
                self.assertEqual(P.read_row(srv, r), 41000 + n, (key, r["label"]))

    def test_assetto_corsa_tcp_follows_udp_and_the_file_keeps_its_order(self):
        srv, own = self._server("acServer.exe", "302550", {"cfg/server_cfg.ini": AC})
        P.write_row(srv, P.spec(srv)[0], 9700)
        Q.write_value(srv, Q.GAMES["302550"]["fields"][0][3], "Tofu Track", "text")
        text = open(os.path.join(own, "cfg", "server_cfg.ini"), encoding="utf-8").read()
        self.assertIn("UDP_PORT=9700\nTCP_PORT=9700\n", text)
        self.assertTrue(text.startswith("[SERVER]\nNAME=Tofu Track\nCARS=ks_mazda\n"), text)

    def test_toml_keeps_comments_numbers_and_other_sections(self):
        srv, own = self._server("BeamMP-Server.exe", "beammp", {"ServerConfig.toml": BEAM})
        Q.write_value(srv, ("toml", "{exedir}/ServerConfig.toml", "General.Private"), "false", "choice")
        Q.write_value(srv, ("toml", "{exedir}/ServerConfig.toml", "General.MaxPlayers"), "16", "int")
        Q.write_value(srv, ("toml", "{exedir}/ServerConfig.toml", "General.Tags"), "Freeroam", "text")
        Q.write_value(srv, ("toml", "{exedir}/ServerConfig.toml", "Misc.SendErrors"), "true", "choice")
        Q.write_value(srv, ("toml", "{exedir}/ServerConfig.toml", "HTTP.HTTPServerPort"), "8080", "int")
        text = open(os.path.join(own, "ServerConfig.toml"), encoding="utf-8").read()
        self.assertIn("Private = false  # hidden from the list", text)
        self.assertIn("MaxPlayers = 16\n", text)
        self.assertLess(text.index('Tags = "Freeroam"'), text.index("[Misc]"))     # inside [General]
        self.assertLess(text.index("[Misc]"), text.index("SendErrors = true"))
        self.assertTrue(text.rstrip().endswith("[HTTP]\nHTTPServerPort = 8080"), text)
        with self.assertRaises(ValueError):
            Q.write_value(srv, ("toml", "{exedir}/ServerConfig.toml", "General.Name"), 'a "b"', "text")

    def test_files_the_game_never_makes_are_started_by_tofu(self):
        for exe, key, name in (("altv-server.exe", "altv", "server.toml"),
                               ("DDNet-Server.exe", "ddnet", "data/autoexec_server.cfg")):
            srv, own = self._server(exe, key, {"data/maps/dm1.map": ""})
            Q.write_value(srv, Q.GAMES[key]["fields"][0][3], "Tofu", "text")
            self.assertTrue(os.path.isfile(os.path.join(own, name)), key)

    def test_files_the_game_makes_still_wait_for_the_first_start(self):
        srv, _own = self._server("BeamMP-Server.exe", "beammp", {})
        with self.assertRaises(FileNotFoundError):
            Q.write_value(srv, Q.GAMES["beammp"]["fields"][0][3], "Tofu", "text")


class FoundByTheFullCheckTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def test_dont_starve_together_page_saves(self):
        docs = os.path.join(self.d, "Docs")
        cluster = os.path.join(docs, "Klei", "DoNotStarveTogether", "Cluster_1")
        os.makedirs(cluster)
        with open(os.path.join(cluster, "cluster.ini"), "w", encoding="utf-8") as fh:
            fh.write("[NETWORK]\ncluster_name = Old\n")
        srv = {"appId": "343050", "directory": self.d, "launchArgs": ""}
        where = Q.GAMES["343050"]["fields"][0][3]
        with mock.patch.object(Q, "documents_dir", return_value=docs):
            Q.write_value(srv, where, "Tofu Camp", "text")
            self.assertEqual(Q.read_value(srv, where), "Tofu Camp")

    def test_seven_days_file_without_its_settings_block_says_so(self):
        with open(os.path.join(self.d, "serverconfig.xml"), "w", encoding="utf-8") as fh:
            fh.write('<?xml version="1.0"?>\n')
        srv = {"appId": "294420", "directory": self.d, "launchArgs": ""}
        with self.assertRaises(ValueError):
            Q.write_value(srv, ("xml_prop", "{sdtdcfg}", "ServerName"), "Tofu", "text")

    def test_medieval_engineers_never_assumes_a_drive(self):
        appdata = os.path.join(self.d, "Roaming")
        env = {"APPDATA": appdata}
        with mock.patch.dict(os.environ, env, clear=False):
            os.environ.pop("PROGRAMDATA", None)
            path = Q._resolve({"appId": "367970", "directory": self.d, "launchArgs": "-console"}, "{mecfg}")
        self.assertEqual(path, os.path.join(appdata, "MedievalEngineersDedicated", "MedievalEngineers-Dedicated.cfg"))
        own = Q._resolve({"appId": "367970", "directory": self.d, "launchArgs": '-console -path "Inst"'}, "{mecfg}")
        self.assertEqual(own, os.path.join(self.d, "Inst", "MedievalEngineers-Dedicated.cfg"))

    def test_one_ini_value_is_changed_where_it_stands(self):
        path = os.path.join(self.d, "Game.ini")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("[S]\nA=1\nB=2\nC=3\n\n[T]\nB=9\n")
        M.ini_set(path, "S", "B", "5")
        self.assertEqual(open(path, encoding="utf-8").read(), "[S]\nA=1\nB=5\nC=3\n\n[T]\nB=9\n")
        M.ini_set(path, "S", "D", "7")                               # a new key still goes in its section
        self.assertIn("C=3\nD=7\n", open(path, encoding="utf-8").read())


def _seed(kind, path):
    """A smallest file of the right shape, for settings files a game makes on its first start."""
    if kind == "sii":
        return 'SiiNunit\n{\nserver_config : _nameless.1 {\n lobby_name: "x"\n}\n\n}\n'
    if kind == "xml_prop":
        return '<?xml version="1.0"?>\n<ServerSettings>\n</ServerSettings>\n'
    if kind.startswith("xml"):
        return '<?xml version="1.0"?>\n<Root>\n</Root>\n'
    if kind == "json":
        return "{}"
    if kind == "yaml":
        return "ServerConfig:\n"
    return ""


def _preset(app):
    from core import game_catalog
    for lst in game_catalog.GAME_PRESETS.values():
        for p in (lst if isinstance(lst, list) else [lst]):
            if str(p.get("appId")) == app:
                return p
    return {}


class EveryPageAndPortTests(unittest.TestCase):
    """Every settings page and every port Tofu knows, on a stand-in server of that game: each
    value saved must read back, and the game's own start line must not undo it."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.docs = os.path.join(self.d, "_docs")
        os.makedirs(self.docs)

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def _srv(self, app):
        from core import game_defaults
        d = tempfile.mkdtemp(dir=self.d)
        p = _preset(app)
        srv = {"id": "x", "appId": app, "name": "Tofu Test", "port": p.get("port") or 27015, "directory": d,
               "launchArgs": "", "executable": p.get("executable") or ""}
        srv["launchArgs"] = game_defaults.required(srv)[0]
        try:
            Q.prepare(srv)
        except Exception:
            pass
        return srv

    def _write(self, srv, where, fn):
        try:
            return fn()
        except FileNotFoundError:
            path = Q._resolve(srv, where[1])
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(_seed(where[0], path))
            return fn()

    def test_every_settings_page(self):
        from core import game_defaults
        problems = []
        with mock.patch.object(M, "documents_dir", return_value=self.docs), \
                mock.patch.object(Q, "documents_dir", return_value=self.docs):
            for app, page in Q.GAMES.items():
                srv = self._srv(app)
                for fkey, _label, typ, where in page["fields"]:
                    if isinstance(typ, list):
                        value, typ = typ[0][0], "choice"
                    else:
                        value = {"int": "12", "password": "12345678", "bool": "true"}.get(typ, "Tofu Test")

                    def save():
                        res = Q.write_value(srv, where, value, typ)
                        if "_also_args" in srv:
                            srv["launchArgs"] = srv.pop("_also_args")
                        if res and res[0] == "args":
                            srv["launchArgs"] = res[1]
                    try:
                        self._write(srv, where, save)
                        got = Q.read_value(srv, where)
                    except Exception as e:
                        srv.pop("_also_args", None)
                        problems.append("%s %s: %r" % (app, fkey, e))
                        continue
                    if str(got) != str(value):
                        problems.append("%s %s: saved %r, reads %r" % (app, fkey, value, got))
                before = srv["launchArgs"]
                if game_defaults.required(srv)[0] != before:
                    after = game_defaults.required(srv)[0]
                    for fkey, _label, typ, where in page["fields"]:
                        if where[0] == "launch" and M.get_arg(after, where[1]) != M.get_arg(before, where[1]):
                            problems.append("%s %s: the start line changes it" % (app, fkey))
        self.assertEqual(problems, [])

    def test_every_port(self):
        problems = []
        with mock.patch.object(M, "documents_dir", return_value=self.docs), \
                mock.patch.object(Q, "documents_dir", return_value=self.docs):
            for app, rows in P.SPECS.items():
                srv = self._srv(app)
                for n, r in enumerate(rows):
                    port = 40000 + n * 7
                    try:
                        self._write(srv, r["where"], lambda: P.write_row(srv, r, port))
                    except P.NotSwitchedOn:
                        continue          # e.g. Arma Reforger's RCON block, only once RCON is set up
                    except Exception as e:
                        problems.append("%s %s: %r" % (app, r["label"], e))
                        continue
                    if P.read_row(srv, r) != port:
                        problems.append("%s %s: saved %s, reads %r" % (app, r["label"], port, P.read_row(srv, r)))
        self.assertEqual(problems, [])


if __name__ == "__main__":
    unittest.main()


class ModsSavedBeforeTheFirstStartTests(unittest.TestCase):
    """Mods added before the game had made its settings file go in before the next start."""

    def test_mordhau_list_goes_in_once_the_file_is_there(self):
        import sys
        sys.path.insert(0, os.path.dirname(__file__))
        from test_mods_every_game import add_server
        from core import game_catalog, mods_ids
        preset = next(p for lst in game_catalog.GAME_PRESETS.values()
                      for p in (lst if isinstance(lst, list) else [lst]) if str(p.get("appId")) == "629800")
        m, mm, d = add_server(preset)
        with mock.patch("core.mods_ids.http_json", side_effect=Exception("offline")):
            for ref in ("1111111", "2222222"):
                try:
                    mm.install("s", ref)
                except Exception:
                    pass
        srv = m.get_server("s")
        self.assertTrue(srv.get("modListPending"), srv)
        self.assertEqual([i["id"] for i in srv["modList"]], ["1111111", "2222222"])
        self.assertIsNone(mods_ids.apply_pending(m, srv))            # still no Game.ini: nothing to do
        ini = os.path.join(d, "Mordhau", "Saved", "Config", "WindowsServer", "Game.ini")
        os.makedirs(os.path.dirname(ini))
        with open(ini, "w", encoding="utf-8") as fh:                  # the game's first start made it
            fh.write("[/Script/Mordhau.MordhauGameSession]\nMaxSlots=16\n")
        note = mods_ids.apply_pending(m, m.get_server("s"))
        self.assertIn("2 mods", note)
        text = open(ini, encoding="utf-8").read()
        self.assertIn("Mods=1111111\nMods=2222222", text)
        self.assertNotIn("modListPending", m.get_server("s"))
        self.assertIsNone(mods_ids.apply_pending(m, m.get_server("s")))   # only once
