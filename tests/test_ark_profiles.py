"""ARK: put back one player or one tribe from a backup, not the whole world."""

import os
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env  # noqa: E402
from core import ark_profiles  # noqa: E402


def fstr(text, wide=False):
    if wide:
        raw = text.encode("utf-16-le") + b"\x00\x00"
        return struct.pack("<i", -(len(text) + 1)) + raw
    raw = text.encode("utf-8") + b"\x00"
    return struct.pack("<i", len(raw)) + raw


def prop(name, value, wide=False):
    v = fstr(value, wide)
    return fstr(name) + fstr("StrProperty") + struct.pack("<ii", len(v), 0) + b"\x00" + v


def profile(name, extra=b""):
    return b"\x01\x02junk" + prop("PlayerName", name) + b"\x00" * 20 + extra


class ProfileTests(unittest.TestCase):
    def setUp(self):
        tmp = make_env([])
        inst = tmp / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        self.m = engine(tmp).manager
        made = self.m.setup_ark_cluster(str(inst), "C", ["The Island", "Ragnarok"], settings={"adminPassword": "a"})
        self.sid = made[0]["id"]
        self.sav = inst / "ShooterGame" / "Saved" / "SavedArks" / "TheIsland" / "TheIsland_WP"
        self.sav.mkdir(parents=True)
        (self.sav / "TheIsland_WP.ark").write_text("world then")
        self.p1 = self.sav / "0002aaaa1111.arkprofile"
        self.p2 = self.sav / "0002bbbb2222.arkprofile"
        self.tr = self.sav / "1357911.arktribe"
        self.p1.write_bytes(profile("Kit", b"level 90"))
        self.p2.write_bytes(profile("Sam"))
        self.tr.write_bytes(b"zz" + prop("TribeName", "Tofu Tribe", wide=True))
        self.zip = self.m.backup_server_world(self.sid)["zip_path"]

    def test_the_backup_lists_survivors_and_tribes_with_names(self):
        ark_profiles.remember(self.m, [{"id": self.sid, "players": [{"name": "Kitty (Steam)", "id": "0002AAAA1111"},
                                                                     {"name": "NoId"}]}])
        got = ark_profiles.in_backup(self.m, self.sid, self.zip)
        self.assertEqual([(p["name"], p["id"]) for p in got["players"]],
                         [("Kitty (Steam)", "0002aaaa1111"), ("Sam", "0002bbbb2222")])     # known name wins
        self.assertEqual([(t["name"], t["id"]) for t in got["tribes"]], [("Tofu Tribe", "1357911")])
        self.assertTrue(all(p["now"] for p in got["players"]))

    def test_one_player_comes_back_and_nothing_else_changes(self):
        self.p1.write_bytes(profile("Kit", b"level 1 after a bug"))
        self.p2.write_bytes(profile("Sam", b"played on"))
        (self.sav / "TheIsland_WP.ark").write_text("world now")
        row = next(p for p in ark_profiles.in_backup(self.m, self.sid, self.zip)["players"] if p["name"] == "Kit")
        r = ark_profiles.restore(self.m, self.sid, self.zip, row["file"], user="t")
        self.assertIn(b"level 90", self.p1.read_bytes())
        self.assertIn(b"played on", self.p2.read_bytes())                 # another player: untouched
        self.assertEqual((self.sav / "TheIsland_WP.ark").read_text(), "world now")
        self.assertIn("Put player Kit back", r["note"])
        import zipfile
        with zipfile.ZipFile(r["safety"]) as z:                            # the replaced file, kept
            self.assertIn(b"after a bug", z.read(z.namelist()[0]))
        self.assertTrue(os.path.basename(r["safety"]).startswith("pre_restore_"))

    def test_a_player_whose_file_is_gone_can_be_put_back(self):
        self.p2.unlink()
        row = next(p for p in ark_profiles.in_backup(self.m, self.sid, self.zip)["players"] if p["name"] == "Sam")
        self.assertFalse(row["now"])
        r = ark_profiles.restore(self.m, self.sid, self.zip, row["file"])
        self.assertTrue(self.p2.is_file())
        self.assertIsNone(r["safety"])

    def test_refused_while_running_or_for_other_files(self):
        row = ark_profiles.in_backup(self.m, self.sid, self.zip)["tribes"][0]
        self.m.is_running = lambda sid: True
        with self.assertRaisesRegex(RuntimeError, "Stop ARK - The Island first"):
            ark_profiles.restore(self.m, self.sid, self.zip, row["file"])
        self.m.is_running = lambda sid: False
        with self.assertRaisesRegex(ValueError, "isn't in this backup"):
            ark_profiles.restore(self.m, self.sid, self.zip, "ShooterGame/Saved/SavedArks/TheIsland/TheIsland_WP/"
                                                             "TheIsland_WP.ark")
        with self.assertRaisesRegex(ValueError, "doesn't belong"):
            ark_profiles.in_backup(self.m, self.sid, "/elsewhere/x.zip")

    def test_names_are_remembered_from_the_player_list(self):
        self.assertEqual(ark_profiles.remember(self.m, [{"players": [{"name": "A", "id": "00-02:ff"}]}]), 1)
        self.assertEqual(ark_profiles.remember(self.m, [{"players": [{"name": "A", "id": "0002ff"}]}]), 0)
        self.assertEqual(ark_profiles.known_names(self.m)["0002ff"]["name"], "A")
        self.assertEqual(ark_profiles.remember(self.m, [{"players": ["Bob", {"name": "B"}]}]), 0)

    def test_names_in_odd_files_dont_break_anything(self):
        self.assertIsNone(ark_profiles._name_in(b"PlayerName\x00garbage" * 3, "player"))
        self.assertIsNone(ark_profiles._name_in(b"", "tribe"))
        self.assertEqual(ark_profiles._name_in(profile("Élodie"), "player"), "Élodie")

    def test_api_and_roles(self):
        from core.api_layer import ApiLayer
        from core import web_auth
        api = ApiLayer(self.m)
        got = api.process("ark.backup_people", {"server_id": self.sid, "backup_path": self.zip})
        self.assertTrue(got.success, got.error)
        f = got.data["tribes"][0]["file"]
        r = api.process("ark.restore_person", {"server_id": self.sid, "backup_path": self.zip, "file": f})
        self.assertTrue(r.success, r.error)
        bad = api.process("ark.restore_person", {"server_id": self.sid, "backup_path": self.zip, "file": "x"})
        self.assertFalse(bad.success)
        for a in ("ark.backup_people", "ark.restore_person"):
            self.assertIn(a, web_auth.MANAGE)
            self.assertNotIn(a, web_auth.OPERATE)


if __name__ == "__main__":
    unittest.main()
