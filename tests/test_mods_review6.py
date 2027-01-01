"""Faults found in the sixth review (Jan 1 night): adding and updating mods."""
import os
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from core import game_catalog as gc  # noqa: E402
from test_mods_every_game import add_server  # noqa: E402


def _preset(app):
    return next(v for v in gc.GAME_PRESETS.values() if str(v.get("appId")) == app)


class ZomboidKeepsModsTests(unittest.TestCase):
    def _pz(self, downloaded):
        m, mm, d = add_server(_preset("380870"))
        srv = m.get_server("s")
        be, _prof = mm.backend(srv)
        ini = Path(be.writer._path(srv))
        ini.parent.mkdir(parents=True, exist_ok=True)
        ini.write_text("PVP=true\nMods=Hydrocraft;tsarslib;Brita\nWorkshopItems=498441420;2392709985;2200148440\n")
        if downloaded:
            for wid, mid in (("498441420", "Hydrocraft"), ("2392709985", "tsarslib"), ("2200148440", "Brita")):
                f = Path(d, "steamapps/workshop/content/108600", wid, "mods", mid, "mod.info")
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text("name=%s\nid=%s\n" % (mid, mid))
        return mm, ini

    def _mods_line(self, ini):
        return next(l for l in ini.read_text().splitlines() if l.startswith("Mods="))

    def test_adding_one_keeps_the_others(self):
        for downloaded in (True, False):
            mm, ini = self._pz(downloaded)
            mm.install("s", "2169435993:modoptions")
            self.assertEqual(self._mods_line(ini), "Mods=Hydrocraft;tsarslib;Brita;modoptions", downloaded)

    def test_removing_one_drops_its_own_mod_id(self):
        mm, ini = self._pz(True)
        mm.install("s", "2169435993:modoptions")
        mm.remove("s", "2392709985")
        self.assertEqual(self._mods_line(ini), "Mods=Hydrocraft;Brita;modoptions")


class ZomboidModIdTests(unittest.TestCase):
    def test_build_42_layout_and_variants(self):
        m, mm, d = add_server(_preset("380870"))
        srv = m.get_server("s")
        be, _prof = mm.backend(srv)
        ini = Path(be.writer._path(srv))
        ini.parent.mkdir(parents=True, exist_ok=True)
        ini.write_text("PVP=true\n")
        mm.install("s", "2200148440")
        mm.install("s", "3000000001")
        base = Path(d, "steamapps/workshop/content/108600")
        for mid in ("Brita", "Brita_NoSound"):
            f = base / "2200148440" / "mods" / mid / "mod.info"
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text("id=%s\n" % mid)
        f = base / "3000000001" / "mods" / "NewThing" / "42" / "mod.info"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("name=New\nid=NewThing\n")
        listed = {x["id"]: x for x in be.list(m.get_server("s"), False)[0]}
        self.assertEqual(listed["2200148440"]["mod_ids"], ["Brita"])
        self.assertIn("Brita_NoSound", listed["2200148440"]["mod_id_note"])
        self.assertEqual(listed["3000000001"]["mod_ids"], ["NewThing"])


class WrapperFolderTests(unittest.TestCase):
    def test_seven_days_modlets_land_in_mods_star(self):
        from test_mods_every_game import zbytes
        m, mm, d = add_server(_preset("294420"))
        be, _prof = mm.backend(m.get_server("s"))
        for files in ({"Mods/BiggerBackpack/ModInfo.xml": "<x/>", "Mods/BiggerBackpack/Config/items.xml": "<c/>"},
                      {"MyModlets-main/ZedSpeed/ModInfo.xml": "<x/>", "MyModlets-main/README.md": "hi",
                       "MyModlets-main/NoFog/ModInfo.xml": "<x/>"},
                      {"Mods/OtherMod/ModInfo.xml": "<x/>"},
                      {"Plain/ModInfo.xml": "<x/>"}):
            be._place(m.get_server("s"), "x.zip", zbytes(files))
        got = sorted(os.path.relpath(os.path.join(r, f), d).replace("\\", "/")
                     for r, _ds, fs in os.walk(os.path.join(d, "Mods")) for f in fs)
        self.assertEqual(got, ["Mods/BiggerBackpack/Config/items.xml", "Mods/BiggerBackpack/ModInfo.xml",
                               "Mods/NoFog/ModInfo.xml", "Mods/OtherMod/ModInfo.xml", "Mods/Plain/ModInfo.xml",
                               "Mods/ZedSpeed/ModInfo.xml"])


class ThunderstoreOffUpdateTests(unittest.TestCase):
    def test_a_turned_off_mod_is_updated_in_place(self):
        import json
        from unittest import mock
        from core import mods_sites
        from test_mods_every_game import zbytes
        m, mm, d = add_server(_preset("896660"))
        os.makedirs(os.path.join(d, "BepInEx", "core"))
        ver = {"v": "1.0.0"}

        def hj(url, *a, **k):
            return {"name": "Jotunn", "latest": {"version_number": ver["v"], "download_url": "https://x/" + ver["v"],
                                                 "dependencies": []}}

        def hb(url, *a, **k):
            v = url.rsplit("/", 1)[1]
            return zbytes({"manifest.json": json.dumps({"name": "Jotunn", "version_number": v}),
                           "plugins/Jotunn.dll": v})
        with mock.patch.object(mods_sites, "http_json", hj), mock.patch.object(mods_sites, "http_bytes", hb):
            mm.install("s", "ValheimModding-Jotunn", backup=False)
            mm.set_enabled("s", "ValheimModding-Jotunn", False)
            ver["v"] = "2.0.0"
            mm.update("s", backup=False)
            self.assertEqual(os.listdir(os.path.join(d, "BepInEx", "plugins-disabled")), ["ValheimModding-Jotunn"])
            mm.set_enabled("s", "ValheimModding-Jotunn", True)
        listed = [(x["key"], x["version"], x["enabled"]) for x in mm.list("s")["mods"]]
        self.assertEqual(listed, [("ValheimModding-Jotunn", "2.0.0", True)])


class WorkshopCopyTests(unittest.TestCase):
    def _conan(self):
        m, mm, d = add_server(_preset("443030"))

        def dl(sid, ids, appid):
            for i in ids:
                f = os.path.join(d, "steamapps/workshop/content", appid, i, "Pippi.pak")
                os.makedirs(os.path.dirname(f), exist_ok=True)
                open(f, "wb").write(b"x" * 1000)
            return {"downloaded": len(ids), "results": []}
        m.download_workshop_mods = dl
        mm.install("s", "880454836", backup=False)
        return m, mm, d

    def test_a_turned_off_conan_mod_stays_out(self):
        m, mm, d = self._conan()
        for _n in range(2):
            mm.set_enabled("s", "880454836", False)
            mm.set_enabled("s", "880454836", True)
        mm.set_enabled("s", "880454836", False)
        self.assertNotIn("Pippi.pak", os.listdir(os.path.join(d, "ConanSandbox", "Mods")))
        tr = mm.trash("s")
        self.assertEqual([x for x in (os.listdir(tr) if os.path.isdir(tr) else []) if x.endswith(".pak")], [])

    def test_a_locked_pak_is_said_plainly(self):
        from unittest import mock
        from core.mods_common import ModError
        m, mm, d = self._conan()
        os.remove(os.path.join(d, "ConanSandbox", "Mods", "Pippi.pak"))
        be, _p = mm.backend(m.get_server("s"))
        with mock.patch("shutil.copy2", side_effect=PermissionError(13, "in use")):
            with self.assertRaises(ModError) as e:
                be.save(m.get_server("s"), be.items(m.get_server("s")))
        self.assertIn("stop the server", str(e.exception))

    def test_a_missing_workshop_folder_can_be_downloaded_again(self):
        import shutil
        m, mm, d = self._conan()
        shutil.rmtree(os.path.join(d, "steamapps/workshop/content/440900/880454836"), ignore_errors=True)
        for root in ("steamapps/workshop/content",):
            for dirpath, dirnames, _f in os.walk(os.path.join(d, root)):
                if "880454836" in dirnames:
                    shutil.rmtree(os.path.join(dirpath, "880454836"))
        with mock_details():
            row = next(x for x in mm.list("s")["mods"] if x["id"] == "880454836")
        self.assertTrue(row["missing"])
        self.assertTrue(row["update_available"])

    def test_a_changed_key_is_copied(self):
        from core import mods_workshop
        src, keys = Path(tempfile_dir()), Path(tempfile_dir())
        (src / "keys").mkdir()
        (src / "keys" / "cup.bikey").write_bytes(b"old")
        be = mods_workshop.WorkshopBackend.__new__(mods_workshop.WorkshopBackend)
        be._copy_keys(str(src), str(keys))
        (src / "keys" / "cup.bikey").write_bytes(b"new key")
        be._copy_keys(str(src), str(keys))
        self.assertEqual((keys / "cup.bikey").read_bytes(), b"new key")


class SmallModFixesTests(unittest.TestCase):
    def test_fabric_version_from_its_launcher_name(self):
        import tempfile
        from core.mods_sites import ModrinthBackend
        d = tempfile.mkdtemp()
        open(os.path.join(d, "fabric-server-mc.1.21.1-loader.0.16.9-launcher.1.0.1.jar"), "w").close()
        import types
        mm = types.SimpleNamespace(mgr=None)
        self.assertEqual(ModrinthBackend(mm, {}).detect({"directory": d}), ("fabric", "1.21.1"))

    def test_a_failed_update_leaves_no_partial_mod(self):
        from unittest import mock
        from core import mods_sites
        from core.mods_common import ModError
        m, mm, d = add_server(_preset("2394010"))
        be, _p = mm.backend(m.get_server("s"))
        be._place(m.get_server("s"), "BetterPals.pak", b"old")

        def locked(src, dst):
            raise ModError("BetterPals.pak is in use.")
        with mock.patch.object(mods_sites, "move_to", locked):
            with self.assertRaises(ModError):
                be._place(m.get_server("s"), "BetterPals.pak", b"new")
        self.assertEqual([x["key"] for x in mm.list("s")["mods"]], ["BetterPals.pak"])


class ArkEvolvedModsTests(unittest.TestCase):
    def test_steamcmd_is_put_where_ark_downloads_mods_from(self):
        from unittest import mock
        from core import mods_ids
        m, mm, d = add_server(_preset("376030"))
        fake = os.path.join(tempfile_dir(), "steamcmd.exe")
        open(fake, "wb").write(b"MZ steamcmd")
        with mock.patch.object(type(m), "_steamcmd_path", lambda self, download=True: fake if not download else 1/0):
            mm.install("s", "731604991", backup=False)
        dest = os.path.join(d, mods_ids.ASE_STEAMCMD)
        self.assertTrue(os.path.isfile(dest))
        self.assertIn("-automanagedmods", m.get_server("s")["launchArgs"])


class ThunderstoreExtrasTests(unittest.TestCase):
    def test_patchers_and_config_go_where_bepinex_reads_them(self):
        import json
        from unittest import mock
        from core import mods_sites
        from test_mods_every_game import zbytes
        m, mm, d = add_server(_preset("896660"))
        os.makedirs(os.path.join(d, "BepInEx", "core"))
        os.makedirs(os.path.join(d, "BepInEx", "config"))
        Path(d, "BepInEx", "config", "mine.cfg").write_text("owner's")

        def hj(url, *a, **k):
            return {"name": "Fix", "latest": {"version_number": "1.0.0", "download_url": "https://x/1",
                                              "dependencies": []}}

        def hb(url, *a, **k):
            return zbytes({"manifest.json": json.dumps({"name": "Fix", "version_number": "1.0.0"}),
                           "plugins/Fix.dll": "p", "patchers/FixPre.dll": "pre",
                           "config/mine.cfg": "package's", "config/fix.cfg": "default"})
        with mock.patch.object(mods_sites, "http_json", hj), mock.patch.object(mods_sites, "http_bytes", hb):
            mm.install("s", "Someone-Fix", backup=False)
        self.assertTrue(Path(d, "BepInEx", "patchers", "Someone-Fix", "FixPre.dll").is_file())
        self.assertEqual(Path(d, "BepInEx", "config", "mine.cfg").read_text(), "owner's")
        self.assertEqual(Path(d, "BepInEx", "config", "fix.cfg").read_text(), "default")
        mm.set_enabled("s", "Someone-Fix", False)
        self.assertFalse(Path(d, "BepInEx", "patchers", "Someone-Fix").exists())
        mm.set_enabled("s", "Someone-Fix", True)
        self.assertTrue(Path(d, "BepInEx", "patchers", "Someone-Fix", "FixPre.dll").is_file())
        mm.remove("s", "Someone-Fix", backup=False) if "backup" in mm.remove.__code__.co_varnames else mm.remove("s", "Someone-Fix")
        self.assertFalse(Path(d, "BepInEx", "patchers", "Someone-Fix").exists())


class ZomboidPasteTests(unittest.TestCase):
    def test_mod_ids_with_spaces_stay_whole(self):
        from core.mods import ModManager
        split = ModManager.split_refs
        self.assertEqual(split("123456:Better Sorting 234567:tsarslib", "workshop", "pz_ini"),
                         ["123456:Better Sorting", "234567:tsarslib"])
        self.assertEqual(split("123456:Better Sorting\n234567", "workshop", "pz_ini"),
                         ["123456:Better Sorting", "234567"])
        self.assertEqual(split("123456 234567", "workshop", "pz_ini"), ["123456", "234567"])

    def test_pasting_two_installs_two(self):
        m, mm, d = add_server(_preset("380870"))
        be, _p = mm.backend(m.get_server("s"))
        ini = Path(be.writer._path(m.get_server("s")))
        ini.parent.mkdir(parents=True, exist_ok=True)
        ini.write_text("PVP=true\n")
        mm.install("s", "1234567:Better Sorting 2345678:tsarslib", backup=False)
        text = ini.read_text()
        self.assertIn("Mods=Better Sorting;tsarslib", text)
        self.assertIn("WorkshopItems=1234567;2345678", text)


def tempfile_dir():
    import tempfile
    return tempfile.mkdtemp()


def mock_details():
    from unittest import mock
    from core import mods
    return mock.patch.object(mods.ModManager, "steam_details", lambda self, ids: {})


if __name__ == "__main__":
    unittest.main()
