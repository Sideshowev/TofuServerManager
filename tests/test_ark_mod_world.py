"""Round 147: ARK mod creatures and items - the cluster's own list, where creatures
live (per map), and mod items put into many supply drops at once."""

import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env  # noqa: E402
from core import ark_cluster, ark_drops, ark_homes, ark_ini, ark_modlib  # noqa: E402

REL = Path("ShooterGame") / "Saved" / "Config" / "WindowsServer"
DRAGON = "Thorn_Character_BP_C"
WHALE = "SkyWhale_Character_BP_C"
SADDLE = "PrimalItemArmor_ThornSaddle_C"
GEM = "PrimalItemResource_ModGem_C"


def cluster(maps=("The Island", "Ragnarok", "Scorched Earth"), own=()):
    """A cluster on one install; maps named in ``own`` get an install folder of their own."""
    tmp = make_env([])
    inst = tmp / "ASA"
    (inst / REL).mkdir(parents=True)
    e = engine(tmp)
    m = e.manager
    made = m.setup_ark_cluster(str(inst), "Bao", list(maps), settings={"adminPassword": "a", "mods": "111,222"})
    by_map = {x.get("arkFriendly"): x["id"] for x in made}
    ids = [by_map[name] for name in maps]          # in the order asked for, whatever order Tofu makes them in
    if own:
        servers = m.load_servers()
        for s in servers:
            if s["id"] in ids and (s.get("arkFriendly") in own or s.get("name") in own):
                d = tmp / ("ASA-" + s["id"])
                (d / REL).mkdir(parents=True)
                s["directory"] = str(d)
        m.save_servers(servers)
    return e, m, ids, inst


def game_ini(m, sid) -> Path:
    return Path(ark_ini.game_ini(m.get_server(sid)["directory"]))


def blocked(m, sid):
    return {r["from"] for r in ark_ini.read_spawns(str(game_ini(m, sid))) if not r["to"]}


class PasteTests(unittest.TestCase):
    def test_reads_what_mod_pages_give(self):
        r = ark_modlib.parse(
            "Blueprint'/Game/Mods/Thorn/Dinos/Thorn_Character_BP.Thorn_Character_BP'\n"
            "cheat summon SkyWhale_Character_BP_C\n"
            "Thorn saddle: /Game/Mods/Thorn/Items/PrimalItemArmor_ThornSaddle.PrimalItemArmor_ThornSaddle\n"
            "cheat giveitem \"Blueprint'/Game/Mods/Thorn/Items/Gem/PrimalItemResource_ModGem.PrimalItemResource_ModGem'\" 1 0 0\n"
            "# a comment\n\n")
        got = {x["cls"]: x for x in r["found"]}
        self.assertEqual(set(got), {DRAGON, WHALE, SADDLE, GEM})
        self.assertEqual(got[DRAGON]["kind"], "creature")
        self.assertEqual(got[SADDLE]["kind"], "item")
        self.assertEqual(got[SADDLE]["name"], "Thorn saddle")
        self.assertEqual(r["skipped"], [])

    def test_class_path_forms_all_give_the_same_class(self):
        for text in ("/Game/Mods/X/Foo_Character_BP", "/Game/Mods/X/Foo_Character_BP.Foo_Character_BP",
                     "/Game/Mods/X/Foo_Character_BP.Foo_Character_BP_C", "Foo_Character_BP", "Foo_Character_BP_C",
                     "BlueprintGeneratedClass'/Game/Mods/X/Foo_Character_BP.Foo_Character_BP_C'"):
            self.assertEqual([x["cls"] for x in ark_modlib.parse(text)["found"]], ["Foo_Character_BP_C"], text)

    def test_says_why_a_line_was_skipped(self):
        r = ark_modlib.parse("cheat gfi thornsaddle 1 0 0\nhello there\nOdd_Thing")
        self.assertEqual(r["found"], [])
        why = " ".join(x["why"] for x in r["skipped"])
        self.assertIn("GFI", why)
        self.assertIn("creature or an item", why)
        self.assertEqual(ark_modlib.parse("Odd_Thing", "item")["found"][0]["kind"], "item")
        self.assertEqual(ark_modlib.parse("cheat summon Odd_Thing_C")["found"][0]["kind"], "creature")

    def test_no_markup_or_quotes_reach_a_class_or_name(self):
        r = ark_modlib.parse("<b>Evil\"</b>: /Game/Mods/X/Bad\"Name_Character_BP.x\nA: Thorn_Character_BP_C;rm")
        for x in r["found"]:
            self.assertRegex(x["cls"], r"^[A-Za-z0-9_\-]+$")
            self.assertNotIn("<", x["name"])


class ListTests(unittest.TestCase):
    def test_one_list_for_the_whole_cluster(self):
        _e, m, ids, _ = cluster()
        r = ark_modlib.add(m, ids[0], ark_modlib.parse(DRAGON + "\n" + SADDLE)["found"])
        self.assertEqual(len(r["added"]), 2)
        self.assertEqual({t["cls"] for t in ark_modlib.things(m, ids[2])}, {DRAGON, SADDLE})
        self.assertEqual(ark_modlib.listing(m, ids[1])["creatures"], 1)
        # adding again changes nothing; a new name renames
        self.assertEqual(ark_modlib.add(m, ids[1], [{"cls": DRAGON, "kind": "creature", "name": "Thorn"}])["added"], [])
        r = ark_modlib.add(m, ids[1], [{"cls": DRAGON, "kind": "creature", "name": "Thorny Dragon"}])
        self.assertEqual(r["renamed"], [DRAGON])
        self.assertEqual(ark_modlib.names(m, ids[0])[DRAGON.lower()], "Thorny Dragon")
        self.assertEqual(ark_modlib.remove(m, ids[0], [DRAGON])["removed"], 1)
        self.assertEqual([t["cls"] for t in ark_modlib.things(m, ids[0])], [SADDLE])

    def test_the_games_own_creatures_are_not_added_twice(self):
        _e, m, ids, _ = cluster()
        r = ark_modlib.add(m, ids[0], [{"cls": "Rex_Character_BP_C", "kind": "creature", "name": "Rex"},
                                       {"cls": "bad name", "kind": "creature"}, "nope"])
        self.assertEqual((r["added"], r["known"], r["bad"]), ([], ["Rex_Character_BP_C"], 2))

    def test_a_damaged_list_file_is_not_fatal(self):
        _e, m, ids, _ = cluster()
        ark_modlib._path(m).write_text("{not json")
        self.assertEqual(ark_modlib.things(m, ids[0]), [])
        ark_modlib.add(m, ids[0], [{"cls": DRAGON, "kind": "creature"}])
        self.assertEqual(len(ark_modlib.things(m, ids[0])), 1)

    def test_names_show_on_the_loot_and_creature_pages(self):
        _e, m, ids, _ = cluster()
        ark_modlib.add(m, ids[0], [{"cls": DRAGON, "kind": "creature", "name": "Thorny Dragon"},
                                   {"cls": GEM, "kind": "item", "name": "Thorn gem"}])
        ark_cluster.save_spawns(m, ids[0], [{"from": DRAGON, "to": ""}])
        self.assertEqual(ark_cluster.read_spawns(m, ids[0])["rules"][0]["from_name"], "Thorny Dragon")
        ark_drops.add_items(m, ids[0], ["SupplyCrate_Level03_C"], [GEM])
        loot = ark_cluster.read_loot(m, ids[0])["loot"]
        self.assertEqual(loot[0]["sets"][0]["entries"][0]["items"][0]["name"], "Thorn gem")


class ScanTests(unittest.TestCase):
    def test_finds_creatures_and_items_in_downloaded_mod_files(self):
        _e, m, ids, inst = cluster()
        mods = inst / ark_modlib.MODS_REL / "83374"
        (mods / "927090_5551" / "Dinos").mkdir(parents=True)
        (mods / "927090_5551" / "Dinos" / "Thorn_Character_BP.uasset").write_bytes(b"x")
        (mods / "927090_5551" / "Dinos" / "Thorn_AnimBP.uasset").write_bytes(b"x")
        # a container index: names sit in it as plain text between binary data
        toc = b"\x00\x01-==--==-" + struct.pack("<I", 7) + b"junk\x00" + b"\x1d\x00\x00\x00PrimalItemArmor_ThornSaddle.uasset\x00" \
            + b"\x18\x00\x00\x00SkyWhale_Character_BP.uasset\x00\x05\x00\x00\x00Rex_Character_BP.uasset\x00"
        (mods / "930000").mkdir()
        (mods / "930000" / "mod-Windows.utoc").write_bytes(toc)
        r = ark_modlib.scan(m, ids[0])
        got = {x["cls"]: x for x in r["found"]}
        self.assertEqual(set(got), {DRAGON, WHALE, SADDLE})          # not the anim blueprint, not the game's own Rex
        self.assertEqual(got[DRAGON]["mod"], "927090")
        self.assertEqual(got[SADDLE]["mod"], "930000")
        self.assertFalse(got[DRAGON]["listed"])
        ark_modlib.add(m, ids[0], [got[DRAGON]])
        self.assertTrue({x["cls"]: x for x in ark_modlib.scan(m, ids[0])["found"]}[DRAGON]["listed"])

    def test_says_so_when_no_mods_are_downloaded_yet(self):
        _e, m, ids, _ = cluster()
        r = ark_modlib.scan(m, ids[0])
        self.assertEqual(r["found"], [])
        self.assertIn("paste", r["note"])


class HomesTests(unittest.TestCase):
    def test_a_creature_lives_on_some_maps_only(self):
        _e, m, ids, _ = cluster(own=("Ragnarok", "Scorched Earth"))
        island, rag, se = ids
        ark_modlib.add(m, island, [{"cls": DRAGON, "kind": "creature", "name": "Thorny Dragon"}])
        r = ark_homes.read(m, island)
        self.assertTrue(r["can_differ"])
        self.assertEqual(r["creatures"][0]["on"], {island: True, rag: True, se: True})
        res = ark_homes.save(m, island, {DRAGON: [rag]})
        self.assertEqual(len(res["changed_maps"]), 2)
        self.assertEqual(blocked(m, island), {DRAGON})
        self.assertEqual(blocked(m, rag), set())
        self.assertEqual(blocked(m, se), {DRAGON})
        self.assertIn('NPCReplacements=(FromClassName="Thorn_Character_BP_C",ToClassName="")',
                      game_ini(m, se).read_text())
        self.assertEqual(ark_homes.read(m, rag)["creatures"][0]["on"], {island: False, rag: True, se: False})
        # moving it: now the Island too
        ark_homes.save(m, rag, {DRAGON: [rag, island]})
        self.assertEqual(blocked(m, island), set())
        self.assertEqual(blocked(m, se), {DRAGON})
        # every map still loads the same mods, so its tames can be brought anywhere
        check = ark_cluster.check(m, island)
        self.assertFalse([i for i in check["issues"] if "different mods" in i["title"]])
        for sid in ids:
            self.assertEqual(ark_cluster.map_mods(m.get_server(sid)), ["111", "222"])

    def test_other_rules_and_the_rest_of_the_file_stay(self):
        _e, m, ids, _ = cluster(own=("Ragnarok", "Scorched Earth"))
        island, rag, se = ids
        p = game_ini(m, se)
        p.write_text("[/script/shootergame.shootergamemode]\nMatingIntervalMultiplier=0.5\n"
                     'NPCReplacements=(FromClassName="Dodo_Character_BP_C",ToClassName="")\n'
                     'NPCReplacements=(FromClassName="Rex_Character_BP_C",ToClassName="Raptor_Character_BP_C")\n'
                     "\n[Other]\nKeep=1\n")
        ark_homes.save(m, island, {DRAGON: [island, rag], WHALE: [island, rag, se]})
        text = p.read_text()
        for line in ("MatingIntervalMultiplier=0.5", "[Other]", "Keep=1", 'FromClassName="Dodo_Character_BP_C"',
                     'FromClassName="Rex_Character_BP_C",ToClassName="Raptor_Character_BP_C"',
                     'FromClassName="Thorn_Character_BP_C",ToClassName=""'):
            self.assertIn(line, text)
        self.assertNotIn("SkyWhale", text)
        # a creature replaced on the Creatures page keeps that rule when ticked to spawn
        res = ark_homes.save(m, island, {"Rex_Character_BP_C": [island, rag, se]})
        self.assertIn("Raptor_Character_BP_C", p.read_text())
        self.assertIn("replaced", res["note"])
        # ...and when the row is saved with that map unticked (the grid shows a replaced map unticked):
        # the replacement stays, it isn't turned into "never spawns" (found in a review on Jan 1)
        res = ark_homes.save(m, island, {"Rex_Character_BP_C": [island, rag]})
        self.assertIn('FromClassName="Rex_Character_BP_C",ToClassName="Raptor_Character_BP_C"', p.read_text())
        self.assertIn("replaced", res["note"])

    def test_maps_that_share_an_install_cannot_be_set_apart(self):
        _e, m, ids, _ = cluster(own=("Scorched Earth",))
        island, rag, se = ids
        r = ark_homes.read(m, island)
        self.assertIn("one install folder", r["note"])
        self.assertEqual(len(r["groups"]), 2)
        with self.assertRaises(ValueError) as cm:
            ark_homes.save(m, island, {DRAGON: [island]})
        self.assertIn("own install folder", str(cm.exception))
        self.assertEqual(blocked(m, island), set())          # nothing was written
        self.assertEqual(blocked(m, se), set())
        # together they can: Island + Ragnarok yes, Scorched Earth no
        ark_homes.save(m, island, {DRAGON: [island, rag]})
        self.assertEqual((blocked(m, island), blocked(m, se)), (set(), {DRAGON}))

    def test_bad_input_changes_nothing(self):
        _e, m, ids, _ = cluster(own=("Ragnarok", "Scorched Earth"))
        for bad in ({DRAGON: ["nope"]}, {"bad name!": [ids[0]]}, {DRAGON: "x"}, [DRAGON]):
            with self.assertRaises(ValueError):
                ark_homes.save(m, ids[0], bad)
        self.assertFalse(game_ini(m, ids[1]).exists() and "NPCReplacements" in game_ini(m, ids[1]).read_text())

    def test_the_cluster_wide_creatures_page_keeps_per_map_choices(self):
        _e, m, ids, _ = cluster(own=("Ragnarok", "Scorched Earth"))
        island, rag, se = ids
        ark_homes.save(m, island, {DRAGON: [rag]})               # lives on Ragnarok only
        r = ark_cluster.read_spawns(m, island)
        self.assertEqual(r["by_map"], [DRAGON])
        # the page saves what it showed (the first install) plus one change: no more Dodos anywhere
        page = [{"from": x["from"], "to": x["to"]} for x in r["rules"]] + [{"from": "Dodo_Character_BP_C", "to": ""}]
        ark_cluster.save_spawns(m, island, page, touched=["Dodo_Character_BP_C"])
        self.assertEqual((blocked(m, island), blocked(m, rag), blocked(m, se)),
                         ({DRAGON, "Dodo_Character_BP_C"}, {"Dodo_Character_BP_C"}, {DRAGON, "Dodo_Character_BP_C"}))
        # an older caller that doesn't say what changed: the difference to what the page showed is used
        page = [x for x in page if x["from"] != "Dodo_Character_BP_C"] + [{"from": "Rex_Character_BP_C", "to": ""}]
        ark_cluster.save_spawns(m, island, page)
        self.assertEqual((blocked(m, island), blocked(m, rag), blocked(m, se)),
                         ({DRAGON, "Rex_Character_BP_C"}, {"Rex_Character_BP_C"}, {DRAGON, "Rex_Character_BP_C"}))
        # changing the dragon on the cluster page is a choice for every map
        ark_cluster.save_spawns(m, island, [{"from": "Rex_Character_BP_C", "to": ""}], touched=[DRAGON])
        self.assertTrue(all(blocked(m, s) == {"Rex_Character_BP_C"} for s in ids))
        self.assertEqual(ark_cluster.read_spawns(m, island)["by_map"], [])

    def test_one_install_saves_as_before(self):
        _e, m, ids, _ = cluster()
        ark_cluster.save_spawns(m, ids[0], [{"from": DRAGON, "to": ""}, {"from": "Dodo_Character_BP_C", "to": ""}])
        ark_cluster.save_spawns(m, ids[0], [{"from": DRAGON, "to": ""}], touched=[])
        self.assertEqual(blocked(m, ids[1]), {DRAGON})            # the page's list is the file's list
        self.assertEqual(ark_cluster.read_spawns(m, ids[0])["by_map"], [])

    def test_nowhere_is_allowed_but_said(self):
        _e, m, ids, _ = cluster(own=("Ragnarok", "Scorched Earth"))
        res = ark_homes.save(m, ids[0], {DRAGON: []})
        self.assertIn("no map", res["note"])
        self.assertTrue(all(blocked(m, s) == {DRAGON} for s in ids))
        self.assertIn("already set", ark_homes.save(m, ids[0], {DRAGON: []})["note"])


class DropTests(unittest.TestCase):
    CRATES = ["SupplyCrate_Level03_C", "SupplyCrate_Level15_C"]

    def test_mod_items_go_into_many_drops_and_normal_loot_stays(self):
        _e, m, ids, _ = cluster()
        res = ark_drops.add_items(m, ids[0], self.CRATES, [SADDLE, GEM],
                                  {"qty_min": 1, "qty_max": 3, "quality_min": 1, "quality_max": 4, "blueprint": 0.25})
        self.assertEqual(res["changed"], self.CRATES)
        self.assertTrue(res["example"]["add_mode"])
        self.assertEqual({x["cls"] for x in res["example"]["odds"]}, {SADDLE, GEM})
        text = game_ini(m, ids[0]).read_text()
        self.assertEqual(text.count("ConfigOverrideSupplyCrateItems="), 2)
        for part in ('SupplyCrateClassString="SupplyCrate_Level03_C"', "bAppendItemSets=true", 'SetName="Mod items"',
                     'ItemClassStrings=("PrimalItemArmor_ThornSaddle_C")', "MaxQuantity=3.0", "MaxQuality=4.0",
                     "ChanceToBeBlueprintOverride=0.25"):
            self.assertIn(part, text)
        # ARK's own reader takes the line back unchanged
        loot = ark_ini.read_loot(str(game_ini(m, ids[0])))
        self.assertEqual([len(r["sets"][0]["entries"]) for r in loot], [2, 2])
        self.assertFalse(any(r.get("advanced") for r in loot))

    def test_a_drop_set_up_by_hand_keeps_its_own_sets(self):
        _e, m, ids, _ = cluster()
        mine = {"crate": self.CRATES[0], "mode": "replace", "sets_min": 2, "sets_max": 3, "no_repeat_sets": True,
                "sets": [{"name": "Mine", "weight": 1, "picks_min": 1, "picks_max": 1, "no_repeat": True, "entries": [
                    {"items": [{"cls": "PrimalItemResource_Wood_C", "weight": 1}], "weight": 1, "qty_min": 5,
                     "qty_max": 9, "quality_min": 0, "quality_max": 0, "blueprint": 0}]}]}
        ark_cluster.save_loot(m, ids[0], [mine])
        ark_drops.add_items(m, ids[0], self.CRATES, [GEM])
        loot = {r["crate"]: r for r in ark_cluster.read_loot(m, ids[0])["loot"]}
        first = loot[self.CRATES[0]]
        self.assertEqual((first["mode"], first["sets_min"], first["sets_max"]), ("replace", 2, 3))
        self.assertEqual([s["name"] for s in first["sets"]], ["Mine", "Mod items"])
        self.assertEqual(loot[self.CRATES[1]]["mode"], "add")
        # adding more later joins the same set, without doubling what is there
        ark_drops.add_items(m, ids[0], [self.CRATES[0]], [GEM, SADDLE])
        first = {r["crate"]: r for r in ark_cluster.read_loot(m, ids[0])["loot"]}[self.CRATES[0]]
        self.assertEqual([e["items"][0]["cls"] for e in first["sets"][1]["entries"]], [GEM, SADDLE])
        # taking it out again leaves the hand-made set, and drops the crate Tofu made
        res = ark_drops.remove_set(m, ids[0])
        self.assertEqual(sorted(res["changed"]), sorted(self.CRATES))
        loot = ark_cluster.read_loot(m, ids[0])["loot"]
        self.assertEqual([(r["crate"], [s["name"] for s in r["sets"]]) for r in loot], [(self.CRATES[0], ["Mine"])])
        self.assertIn("No drop", ark_drops.remove_set(m, ids[0])["note"])

    def test_a_table_tofu_cannot_read_is_left_alone(self):
        _e, m, ids, _ = cluster()
        raw = '(SupplyCrateClassString="SupplyCrate_Level03_C",ItemSets=(5,6))'
        p = game_ini(m, ids[0])
        p.write_text("[/script/shootergame.shootergamemode]\nConfigOverrideSupplyCrateItems=%s\n" % raw)
        res = ark_drops.add_items(m, ids[0], self.CRATES, [GEM])
        self.assertEqual((res["changed"], res["skipped"]), ([self.CRATES[1]], [self.CRATES[0]]))
        self.assertIn(raw, p.read_text())
        with self.assertRaises(ValueError):
            ark_drops.add_items(m, ids[0], [self.CRATES[0]], [GEM])

    def test_needs_a_drop_and_an_item(self):
        _e, m, ids, _ = cluster()
        for crates, items in (([], [GEM]), (self.CRATES, []), (self.CRATES, ["bad name!"])):
            with self.assertRaises(ValueError):
                ark_drops.add_items(m, ids[0], crates, items)
        self.assertFalse(game_ini(m, ids[0]).exists())

    def test_odd_numbers_are_put_right(self):
        o = ark_drops.clean_options({"qty_min": "x", "qty_max": -4, "quality_min": 9, "quality_max": 2,
                                     "blueprint": 7, "picks_min": 3, "picks_max": 1, "set_name": 'A"(b)=c'})
        self.assertEqual((o["qty_min"], o["qty_max"], o["quality_min"], o["quality_max"], o["blueprint"]),
                         (1, 1, 9.0, 9.0, 1.0))
        self.assertEqual((o["picks_min"], o["picks_max"], o["set_name"]), (3, 3, "Abc"))


class ApiTests(unittest.TestCase):
    def test_actions_and_who_may_use_them(self):
        from core import web_auth
        from core.api_layer import READ_ONLY
        e, m, ids, _ = cluster(own=("Ragnarok", "Scorched Earth"))
        sid = ids[0]
        r = e.api.process("ark.things_parse", {"server_id": sid, "text": "cheat summon " + DRAGON})
        self.assertTrue(r.success, r.error)
        r = e.api.process("ark.things_add", {"server_id": sid, "things": r.data["found"]})
        self.assertEqual(r.data["added"], [DRAGON])
        self.assertEqual(e.api.process("ark.things", {"server_id": sid}).data["creatures"], 1)
        self.assertTrue(e.api.process("ark.things_scan", {"server_id": sid}).success)
        r = e.api.process("ark.homes_save", {"server_id": sid, "homes": {DRAGON: [ids[1]]}})
        self.assertTrue(r.success, r.error)
        on = e.api.process("ark.homes", {"server_id": sid}).data["creatures"][0]["on"]
        self.assertEqual(on, {ids[0]: False, ids[1]: True, ids[2]: False})
        r = e.api.process("ark.drops_add", {"server_id": sid, "crates": ["SupplyCrate_Level03_C"], "items": [GEM],
                                            "options": {"qty_max": 2}})
        self.assertTrue(r.success, r.error)
        self.assertTrue(e.api.process("ark.drops_remove", {"server_id": sid}).success)
        self.assertEqual(e.api.process("ark.things_remove", {"server_id": sid, "classes": [DRAGON]}).data["removed"], 1)
        for bad in (("ark.homes_save", {"server_id": sid, "homes": []}),
                    ("ark.things_add", {"server_id": sid, "things": "x"}),
                    ("ark.drops_add", {"server_id": sid, "crates": [], "items": [GEM]}),
                    ("ark.drops_add", {"server_id": sid, "crates": ["A_C"], "items": [GEM], "where": "nowhere"}),
                    ("ark.things", {"server_id": "nope"})):
            self.assertFalse(e.api.process(*bad).success, bad)
        view = {"ark.things", "ark.things_parse", "ark.homes"}
        change = {"ark.things_scan", "ark.things_add", "ark.things_remove", "ark.homes_save", "ark.drops_add",
                  "ark.drops_remove"}
        self.assertTrue(view <= web_auth.VIEW)
        self.assertTrue(change <= web_auth.MANAGE)
        self.assertFalse(change & (web_auth.VIEW | web_auth.OPERATE))
        self.assertTrue(view <= READ_ONLY)
        self.assertFalse({"ark.things_add", "ark.things_remove", "ark.homes_save", "ark.drops_add",
                          "ark.drops_remove"} & READ_ONLY)

    def test_not_for_other_games(self):
        tmp = make_env([{"id": "vs1", "name": "VS", "type": "vintage-story"}])
        e = engine(tmp)
        for a in ("ark.things", "ark.homes", "ark.things_scan"):
            self.assertFalse(e.api.process(a, {"server_id": "vs1"}).success, a)


class DesktopPagesTests(unittest.TestCase):
    """The desktop pages, driven through the stand-in toolkit of test_desktop_fake_ui."""

    def setUp(self):
        import importlib
        import types
        from collections import defaultdict
        from unittest import mock
        import test_desktop_fake_ui as F
        import core.ark_engrams  # noqa: F401  (imported before sys.modules is patched)
        import core.ark_levels  # noqa: F401
        self.F = F
        common = types.ModuleType("ui.app_common")
        common.later = lambda app, fn: fn()
        fake = F._fake_ctk()

        class Text(F._Var):                    # like the real StringVar: empty text until set
            def __init__(self, master=None, value="", **k):
                super().__init__(master, value)
        fake.StringVar = Text
        self.mods = mock.patch.dict(sys.modules, {"customtkinter": fake, "ui.app_common": common})
        self.mods.start()
        sys.modules.pop("ui.ark_window", None)
        self.win = importlib.import_module("ui.ark_window")
        self.win.threading = types.SimpleNamespace(Thread=F._Thread)
        F._Widget.made = []
        F._Dialog.answer = ""
        _e, self.m, self.ids, self.inst = cluster(own=("Ragnarok", "Scorched Earth"))
        ark_modlib.add(self.m, self.ids[0], [{"cls": DRAGON, "kind": "creature", "name": "Thorny Dragon"},
                                             {"cls": GEM, "kind": "item", "name": "Thorn gem"}])
        self.msgs = []
        msgs, mgr = self.msgs, self.m

        class App(F._Widget):
            manager = mgr

            def center_window(self, *a, **k):
                pass

            def _show_status(self, text):
                msgs.append(("status", text))

            def show_error(self, title, text, parent=None):
                msgs.append(("error", text))

            def show_info(self, title, text, parent=None):
                msgs.append(("info", text))

            def ask_yes_no(self, *a, **k):
                return True
        self.win.open_ark_window(App(), defaultdict(lambda: "#000"), self.ids[0])
        self.seg = self._all("CTkSegmentedButton")[0]

    def tearDown(self):
        self.mods.stop()
        sys.modules.pop("ui.ark_window", None)

    def _all(self, kind):
        return [w for w in self.F._Widget.made if type(w).__name__ == kind and not w.dead]

    def _btn(self, text):
        return [w for w in self._all("CTkButton") if w.k.get("text") == text]

    def _errors(self):
        return [x for x in self.msgs if x[0] == "error"]

    def test_by_map_page_ticks_and_saves(self):
        island, rag, se = self.ids
        self.seg.k["command"]("Creatures")
        self._btn("By map...")[0].k["command"]()
        boxes = self._all("CTkCheckBox")
        self.assertEqual(len(boxes), 3)                          # one creature, three maps
        self.assertTrue(all(b.k["variable"].get() for b in boxes))
        self.assertEqual(self._btn("Save")[0].k.get("state"), "disabled")
        self._btn("None")[0].k["command"]()                      # nowhere...
        by_map = dict(zip([m["id"] for m in ark_homes.read(self.m, island)["maps"]], boxes))
        by_map[rag].k["variable"].set(True)                      # ...then Ragnarok only
        by_map[rag].k["command"]()
        self.assertEqual(self._btn("Save")[0].k.get("state"), "normal")
        self._btn("Save")[0].k["command"]()
        self.assertEqual(self._errors(), [])
        self.assertEqual((blocked(self.m, island), blocked(self.m, rag), blocked(self.m, se)),
                         ({DRAGON}, set(), {DRAGON}))
        # the page comes back showing what was saved
        boxes = dict(zip([m["id"] for m in ark_homes.read(self.m, island)["maps"]], self._all("CTkCheckBox")))
        self.assertEqual({k: b.k["variable"].get() for k, b in boxes.items()},
                         {island: False, rag: True, se: False})
        self._btn("\u2190 Creatures")[0].k["command"]()
        self.assertTrue(self._btn("Wipe wild creatures..."))      # back on the Creatures page

    def test_creatures_page_marks_and_keeps_what_is_set_by_map(self):
        island, rag, se = self.ids
        ark_homes.save(self.m, island, {DRAGON: [rag]})
        self.seg.k["command"]("Creatures")
        menus = [w for w in self._all("CTkOptionMenu") if w.val == "Set by map"]
        self.assertEqual(len(menus), 1)
        find = [w for w in self._all("CTkEntry") if w.k.get("placeholder_text") == "Find a creature..."][0]
        find.k["textvariable"].set("dodo")
        dodo = [w for w in self._all("CTkOptionMenu") if "Never spawns" in (w.k.get("values") or [])][0]
        dodo.k["command"]("Never spawns")
        self._btn("Save")[0].k["command"]()
        self.assertEqual(self._errors(), [])
        self.assertEqual((blocked(self.m, island), blocked(self.m, rag), blocked(self.m, se)),
                         ({DRAGON, "Dodo_Character_BP_C"}, {"Dodo_Character_BP_C"}, {DRAGON, "Dodo_Character_BP_C"}))

    def test_maps_on_one_install_move_together_on_the_page(self):
        servers = self.m.load_servers()
        island_dir = self.m.get_server(self.ids[0])["directory"]
        for sv in servers:
            if sv["id"] == self.ids[1]:
                sv["directory"] = island_dir                     # Ragnarok back onto the Island's install
        self.m.save_servers(servers)
        self.seg.k["command"]("Creatures")
        self._btn("By map...")[0].k["command"]()
        order = [m["id"] for m in ark_homes.read(self.m, self.ids[0])["maps"]]
        boxes = dict(zip(order, self._all("CTkCheckBox")))
        boxes[self.ids[0]].k["variable"].set(False)
        boxes[self.ids[0]].k["command"]()
        self.assertFalse(boxes[self.ids[1]].k["variable"].get())  # its install mate follows
        self.assertTrue(boxes[self.ids[2]].k["variable"].get())
        self._btn("Save")[0].k["command"]()
        self.assertEqual(self._errors(), [])
        self.assertEqual((blocked(self.m, self.ids[0]), blocked(self.m, self.ids[2])), ({DRAGON}, set()))

    def test_mod_list_paste_look_and_remove(self):
        self.seg.k["command"]("Creatures")
        self._btn("Mod list...")[0].k["command"]()
        box = self._all("CTkTextbox")[-1]
        box.val = "Sky Whale: " + WHALE + "\ncheat gfi whale 1 0 0\n"
        self._btn("Add what I pasted")[0].k["command"]()
        self.assertIn(WHALE, {t["cls"] for t in ark_modlib.things(self.m, self.ids[0])})
        self.assertIn("GFI", self.msgs[-1][1])                   # the skipped line is explained
        mods = self.inst / ark_modlib.MODS_REL / "83374" / "900100"
        mods.mkdir(parents=True)
        (mods / "PrimalItemArmor_ThornSaddle.uasset").write_bytes(b"x")
        self._btn("Look in downloaded mods")[0].k["command"]()
        found = [w for w in self._all("CTkCheckBox") if SADDLE in str(w.k.get("text"))]
        self.assertEqual(len(found), 1)
        found[0].k["variable"].set(True)
        self._btn("Add the ticked ones")[0].k["command"]()
        self.assertIn(SADDLE, {t["cls"] for t in ark_modlib.things(self.m, self.ids[0])})
        n = len(ark_modlib.things(self.m, self.ids[0]))
        self._btn("Remove")[0].k["command"]()
        self.assertEqual(len(ark_modlib.things(self.m, self.ids[0])), n - 1)
        self.assertEqual(self._errors(), [])

    def test_mod_items_into_drops_from_the_loot_page(self):
        from core import ark_catalog
        self.seg.k["command"]("Loot")
        self._btn("Mod items into drops...")[0].k["command"]()
        self._btn("Add to these drops")[0].k["command"]()        # nothing ticked yet: says so, saves nothing
        self.assertFalse(game_ini(self.m, self.ids[0]).exists())
        gem = [w for w in self._all("CTkCheckBox") if w.k.get("text") == "Thorn gem"][0]
        gem.k["variable"].set(True)
        self._btn("All of these")[0].k["command"]()
        self._btn("Add to these drops")[0].k["command"]()
        self.assertEqual(self._errors(), [])
        self.assertIn("Thorn gem", self.msgs[-1][1])
        text = game_ini(self.m, self.ids[0]).read_text()
        first_group = [c for c in ark_catalog.CRATES if c[3] == "crate" and c[2] == ark_catalog.CRATES[0][2]]
        self.assertEqual(text.count("ConfigOverrideSupplyCrateItems="), len(first_group))
        self.assertIn(GEM, text)
        # back on the Loot page the mod item shows by its name
        self.assertTrue([w for w in self._all("CTkComboBox") if w.val == "Thorn gem"])


if __name__ == "__main__":
    unittest.main()
