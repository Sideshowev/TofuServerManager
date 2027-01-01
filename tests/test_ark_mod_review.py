"""ARK mod faults found in a review on Jan 1."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import server_manager as SM  # noqa: E402
from core import ark_cluster, ark_homes, ark_modlib, ark_setup  # noqa: E402
from links import link_dir  # noqa: E402
from test_ark_mod_world import DRAGON, REL, blocked, cluster  # noqa: E402


class ArkModReviewTests(unittest.TestCase):
    def test_spawn_codes_of_plugin_mods(self):
        r = ark_modlib.parse(
            "cheat SpawnDino \"Blueprint'/ThornyMod/Dinos/Thorn_Character_BP.Thorn_Character_BP'\" 500 0 0 150\n"
            "Blueprint'/SkyWhales/Creatures/SkyWhale_Character_BP.SkyWhale_Character_BP'\n"
            "cheat giveitem \"Blueprint'/ThornyMod/Items/PrimalItemArmor_ThornSaddle.PrimalItemArmor_ThornSaddle'\" 1 0 0\n"
            "Gem: /ThornyMod/Items/PrimalItemResource_ModGem.PrimalItemResource_ModGem\n")
        self.assertEqual({x["cls"] for x in r["found"]},
                         {DRAGON, "SkyWhale_Character_BP_C", "PrimalItemArmor_ThornSaddle_C", "PrimalItemResource_ModGem_C"},
                         r)
        self.assertEqual([x["name"] for x in r["found"] if x["cls"] == "PrimalItemResource_ModGem_C"], ["Gem"])

    def test_a_link_to_the_same_install_is_the_same_install(self):
        _e, m, ids, inst = cluster(maps=("The Island", "Ragnarok"))
        island, rag = ids
        link = Path(str(inst) + "-link")
        link_dir(inst, link)
        servers = m.load_servers()
        for s in servers:
            if s["id"] == rag:
                s["directory"] = str(link)
        m.save_servers(servers)
        self.assertFalse(ark_cluster.own_install([m.get_server(i) for i in ids], m.get_server(rag)))
        with self.assertRaisesRegex(ValueError, "run from one install folder"):
            ark_homes.save(m, island, {DRAGON: [island]})
        self.assertEqual(blocked(m, island), set())

    def test_a_mod_maps_own_mod_in_the_cluster_list_is_loaded_once_and_not_flagged(self):
        args = SM.build_ark_launch_args("Thorny_WP", "Thorny", "Bao", 12, "", "a", "893657,111", "893657")
        self.assertIn("-mods=893657,111", args)
        _e, m, ids, inst = cluster(maps=("The Island",))
        m.setup_ark_cluster(str(inst), "Bao", [], custom_maps=[{"name": "Thorny", "map_id": "Thorny_WP",
                                                                "mod": "893657"}])
        m.apply_cluster_settings("Bao", dict(m.get_cluster_settings("Bao"), mods="893657,111,222"))
        thorny = next(s for s in m.load_servers() if s.get("arkFriendly") == "Thorny")
        self.assertEqual(ark_cluster.flag(thorny["launchArgs"], "mods"), "893657,111,222")
        res = ark_cluster.check(m, thorny["id"])
        self.assertFalse([i for i in res["issues"] if "different mods" in i["title"]], res["issues"])
        self.assertEqual(ark_cluster.preflight(m, thorny), [])

    def test_a_mod_map_whose_mod_the_others_lack_gets_a_tip(self):
        _e, m, ids, inst = cluster(maps=("The Island",))
        m.setup_ark_cluster(str(inst), "Bao", [], custom_maps=[{"name": "Thorny", "map_id": "Thorny_WP",
                                                                "mod": "893657"}])
        res = ark_cluster.check(m, ids[0])
        self.assertTrue(any("own mod (893657)" in i["title"] for i in res["issues"]), res["issues"])

    def test_curseforge_answers_for_other_games_dont_count(self):
        m = mock.Mock()
        m.get_setting.return_value = "key"
        answer = {"data": [{"id": 111, "name": "Real ARK mod", "gameId": 83374},
                           {"id": 222, "name": "A Minecraft mod", "gameId": 432}]}
        with mock.patch("core.mods_common.http_json", return_value=answer):
            self.assertEqual(ark_setup.curseforge_names(m, ["111", "222"]), {"111": "Real ARK mod"})

    def test_the_old_gameplay_dialog_keeps_arks_utf16_file(self):
        _e, m, ids, inst = cluster(maps=("The Island",))
        gus = inst / REL / "GameUserSettings.ini"
        gus.write_bytes("[ServerSettings]\r\nSessionName=Café\r\nXPMultiplier=2.0\r\n".encode("utf-16"))
        rows = {r["key"]: r["value"] for r in m.get_ark_gameplay_settings("Bao")}
        self.assertEqual(float(rows["XPMultiplier"]), 2.0)
        self.assertEqual(m.set_ark_gameplay_settings("Bao", {"XPMultiplier": "3"}), 1)
        raw = gus.read_bytes()
        self.assertTrue(raw.startswith(b"\xff\xfe"), raw[:10])
        text = raw.decode("utf-16")
        self.assertIn("SessionName=Café", text)
        self.assertIn("XPMultiplier=3", text)


class ClusterDirTests(unittest.TestCase):
    def test_a_map_added_later_gets_the_shared_folder_at_its_start(self):
        _e, m, ids, inst = cluster(maps=("The Island", "Ragnarok"), own=("Ragnarok",))
        ark_cluster.fix(m, ids[0], action="cluster_dir")
        shared = m.get_cluster_settings("Bao")["clusterDir"]
        m.setup_ark_cluster(str(inst), "Bao", ["Scorched Earth"])
        se = next(s for s in m.load_servers() if s.get("arkFriendly") == "Scorched Earth")
        self.assertNotEqual(ark_cluster.flag(se["launchArgs"], "ClusterDirOverride"), shared)
        done = ark_cluster.preflight(m, se)
        self.assertIn("shared cluster folder put on it", done)
        self.assertEqual(ark_cluster.flag(m.get_server(se["id"])["launchArgs"], "ClusterDirOverride"), shared)
        self.assertEqual(ark_cluster.preflight(m, m.get_server(se["id"])), [])


class SecondInstallTests(unittest.TestCase):
    def test_maps_in_a_second_folder_share_the_uploads_folder_from_the_start(self):
        from core import ark_setup
        from test_engine import engine, make_env
        tmp = make_env([])
        m = engine(tmp).manager
        a, b = tmp / "ASA", tmp / "ASA2"
        a.mkdir()
        b.mkdir()
        ark_setup.create(m, str(a), "Tofu", ["The Island"], settings={"adminPassword": "pw"},
                         check_os=False, lookup=False)
        self.assertIsNone(ark_cluster.flag(m.load_servers()[0]["launchArgs"], "ClusterDirOverride"))
        r = ark_setup.create(m, str(b), "Tofu", ["Scorched Earth"], settings={}, check_os=False, lookup=False)
        self.assertIn("keeps uploads in", r["note"])
        want = os.path.join(str(a), "ShooterGame", "Saved", "clusters")
        for s in m.load_servers():
            self.assertEqual(os.path.normcase(ark_cluster.flag(s["launchArgs"], "ClusterDirOverride")),
                             os.path.normcase(want), s["name"])
        self.assertNotIn("Maps use different install folders without a shared cluster folder",
                         [i["title"] for i in ark_cluster.check(m, m.load_servers()[0]["id"])["issues"]])


class OnlyShownMapsTests(unittest.TestCase):
    def test_power_can_be_held_to_some_maps(self):
        _e, m, ids, inst = cluster()
        ark_cluster.POWER.clear()       # another test's cluster start may still be going in the background
        started = []
        m.start_server = lambda sid, user="system", **k: started.append(sid) or {"status": "started"}
        m.is_running = lambda sid: False
        res = ark_cluster.power(m, ids[0], "start", background=False, wait_ready=0, poll=0, only=[ids[0], ids[2]])
        self.assertEqual(sorted(started), sorted([ids[0], ids[2]]), res)


if __name__ == "__main__":
    unittest.main()
