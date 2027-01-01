"""Round 148: find ARK community maps on CurseForge (its own API) for the cluster setup screen."""

import sys
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env  # noqa: E402
from core import ark_map_finder as F  # noqa: E402

CATEGORIES = {"data": [
    {"id": 5200, "gameId": 83374, "name": "Mods", "slug": "mods", "isClass": True, "classId": None},
    {"id": 5201, "gameId": 83374, "name": "Creatures", "slug": "creatures", "isClass": False, "classId": 5200},
    {"id": 5207, "gameId": 83374, "name": "Maps", "slug": "maps", "isClass": False, "classId": 5200},
]}


def mod(mid, name, author="someone", downloads=1000, summary=""):
    return {"id": mid, "name": name, "slug": name.lower().replace(" ", "-"), "summary": summary,
            "downloadCount": downloads, "authors": [{"id": 1, "name": author, "url": "x"}],
            "links": {"websiteUrl": "https://www.curseforge.com/ark-survival-ascended/mods/" + name.lower()},
            "dateModified": "2026-12-01T00:00:00Z"}


MODS = {
    975626: (mod(975626, "Reverence", "kelthezuad", 163200),
             "<p>A new map.</p><p><strong>Map name:</strong> Reverence_WP<br>Project ID: 975626</p>"),
    982128: (mod(982128, "ALTHEMIA", "j26arkitecto", 126900),
             "<h2>ALTHEMIA</h2><p>map name: Althemia</p><p>Nombre del mapa: Althemia</p>"),
    900001: (mod(900001, "Twin Isles", "x", 500),
             "<p>Start it with TwinIsles_WP?listen?SessionName=Mine. The winter side is TwinIslesWinter_WP.</p>"),
    900002: (mod(900002, "No Words", "x", 5), "<p>Enjoy &amp; have fun!</p><script>var Evil_WP = 1;</script>"),
    900003: (mod(900003, "<b>Sneaky</b> \"Map\"", "<i>a</i>", 1), "<p>Map ID: Sneaky_WP</p>"),
}


class FakeCurseForge:
    """Stands in for core.mods_common.http_json: answers the three API paths Tofu uses."""

    def __init__(self):
        self.calls = []
        self.status = None

    def __call__(self, url, data=None, headers=None, timeout=30, form=False):
        u = urllib.parse.urlparse(url)
        q = {k: v[0] for k, v in urllib.parse.parse_qs(u.query).items()}
        self.calls.append((u.path, q, dict(headers or {})))
        assert u.netloc == "api.curseforge.com", url
        if self.status:
            raise urllib.error.HTTPError(url, self.status, "nope", {}, None)
        if u.path == "/v1/categories":
            return CATEGORIES
        if u.path == "/v1/mods/search":
            rows = sorted((m for m, _d in MODS.values()), key=lambda m: -m["downloadCount"])
            if q.get("searchFilter"):
                rows = [m for m in rows if q["searchFilter"].lower() in m["name"].lower()]
            i, n = int(q["index"]), int(q["pageSize"])
            return {"data": rows[i:i + n], "pagination": {"index": i, "pageSize": n, "resultCount": len(rows[i:i + n]),
                                                          "totalCount": len(rows)}}
        if u.path.endswith("/description"):
            return {"data": MODS[int(u.path.split("/")[3])][1]}
        if u.path.startswith("/v1/mods/"):
            mid = int(u.path.split("/")[3])
            if mid not in MODS:
                raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)
            return {"data": MODS[mid][0]}
        raise AssertionError("unexpected call " + url)


class Base(unittest.TestCase):
    def setUp(self):
        F._CACHE.clear()
        self.e = engine(make_env([]))
        self.m = self.e.manager
        self.m.set_setting("curseforge_api_key", "test-key")
        self.cf = FakeCurseForge()
        p = mock.patch("core.mods_common.http_json", self.cf)
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(F._CACHE.clear)


class MapNameTests(unittest.TestCase):
    def test_reads_the_ways_authors_write_it(self):
        self.assertEqual(F.map_names_in("<p><b>Map name:</b> Reverence_WP</p>"), {"sure": ["Reverence_WP"], "maybe": []})
        self.assertEqual(F.map_names_in("map name: Althemia\nNombre del mapa: Althemia"),
                         {"sure": [], "maybe": ["Althemia"]})
        self.assertEqual(F.map_names_in("Use Amissa_WP?listen?SessionName=x")["sure"], ["Amissa_WP"])
        self.assertEqual(F.map_names_in("Launch: MyMap?listen?Port=7777")["maybe"], ["MyMap"])
        self.assertEqual(F.map_names_in("Map ID = 'Foo_WP' (also FOO_WP and Bar_WP)")["sure"], ["Foo_WP", "Bar_WP"])
        self.assertEqual(F.map_names_in("A lovely island with caves."), {"sure": [], "maybe": []})

    def test_script_and_markup_are_not_read_as_names(self):
        got = F.map_names_in("<script>x='Evil_WP'</script><p>Map name: <i>Good_WP</i></p><!-- Hidden_WP -->")
        self.assertEqual(got["sure"], ["Good_WP"])


class SearchTests(Base):
    def test_lists_the_maps_category_most_popular_first(self):
        r = F.search(self.m)
        self.assertEqual([x["name"] for x in r["maps"]][:2], ["Reverence", "ALTHEMIA"])
        self.assertEqual((r["total"], r["page"], r["more"]), (5, 0, False))
        path, q, headers = self.cf.calls[-1]
        self.assertEqual(path, "/v1/mods/search")
        self.assertEqual((q["gameId"], q["classId"], q["categoryId"], q["sortField"], q["sortOrder"]),
                         ("83374", "5200", "5207", "2", "desc"))
        self.assertEqual(headers["x-api-key"], "test-key")
        self.assertEqual(r["maps"][0]["in_tofu"], "Reverence")        # already one of Tofu's own maps
        self.assertIsNone(r["maps"][1]["in_tofu"])

    def test_search_text_pages_and_the_category_is_asked_once(self):
        r = F.search(self.m, "twin")
        self.assertEqual([x["id"] for x in r["maps"]], ["900001"])
        with mock.patch.object(F, "PAGE", 2):
            first, last = F.search(self.m, "", 0), F.search(self.m, "", 2)
        self.assertTrue(first["more"])
        self.assertEqual((len(last["maps"]), last["more"]), (1, False))
        self.assertEqual(self.cf.calls[-1][1]["index"], "4")
        self.assertEqual(len([c for c in self.cf.calls if c[0] == "/v1/categories"]), 1)
        self.assertEqual(F.search(self.m, page="x")["page"], 0)

    def test_names_from_curseforge_carry_no_markup(self):
        hit = [x for x in F.search(self.m)["maps"] if x["id"] == "900003"][0]
        self.assertNotIn("<", hit["name"] + hit["author"])
        self.assertTrue(hit["url"].startswith("https://www.curseforge.com/"))

    def test_plain_words_when_it_cannot_ask(self):
        self.m.set_setting("curseforge_api_key", "")
        with self.assertRaises(F.FinderError) as cm:
            F.search(self.m)
        self.assertIn("API key", str(cm.exception))
        self.assertEqual(self.cf.calls, [])                  # nothing is sent without a key
        self.m.set_setting("curseforge_api_key", "bad")
        self.cf.status = 403
        with self.assertRaises(F.FinderError) as cm:
            F.search(self.m)
        self.assertIn("refused the API key", str(cm.exception))

    def test_no_maps_category_is_said(self):
        with mock.patch.dict(CATEGORIES, {"data": CATEGORIES["data"][:2]}):
            with self.assertRaises(F.FinderError) as cm:
                F.search(self.m)
        self.assertIn("no Maps category", str(cm.exception))


class DetailsTests(Base):
    def test_a_map_whose_page_gives_its_wp_name(self):
        d = F.details(self.m, "975626")
        self.assertEqual(d["custom"], {"name": "Reverence", "map_id": "Reverence_WP", "mod": "975626"})
        self.assertTrue(d["sure"])
        self.assertIn("already lists", d["note"])

    def test_a_map_whose_page_gives_a_plain_name_is_a_guess(self):
        d = F.details(self.m, 982128)
        self.assertEqual((d["map_id"], d["sure"], d["custom"]["mod"]), ("Althemia", False, "982128"))
        self.assertIn("Althemia_WP", d["note"])

    def test_two_names_or_none(self):
        d = F.details(self.m, "900001")
        self.assertEqual((d["choices"], d["sure"]), (["TwinIsles_WP", "TwinIslesWinter_WP"], False))
        self.assertIn("more than one", d["note"])
        d = F.details(self.m, "900002")
        self.assertEqual((d["map_id"], d["sure"]), ("", False))
        self.assertIn("Type the map ID", d["note"])

    def test_bad_ids(self):
        for bad in ("", "abc", "12 34", "1" * 13, "424242"):
            with self.assertRaises(F.FinderError):
                F.details(self.m, bad)

    def test_what_it_fills_in_makes_a_working_cluster_plan(self):
        from core import ark_setup
        inst = Path(self.m.config_path).parent / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        d = F.details(self.m, 900001)
        plan = ark_setup.plan(self.m, str(inst), "Bao", ["The Island"], [d["custom"]], {"adminPassword": "a"})
        row = [r for r in plan["maps"] if r["name"] == "Twin Isles"][0]
        self.assertEqual((row["map_id"], row["map_mod"]), ("TwinIsles_WP", "900001"))
        self.assertIn("900001", row["mods"])


class ApiTests(Base):
    def test_actions_and_who_may_use_them(self):
        from core import web_auth
        from core.api_layer import READ_ONLY
        r = self.e.api.process("ark.map_search", {"text": "alth"})
        self.assertTrue(r.success, r.error)
        self.assertEqual(r.data["maps"][0]["id"], "982128")
        r = self.e.api.process("ark.map_details", {"mod_id": "982128"})
        self.assertEqual(r.data["custom"]["map_id"], "Althemia")
        self.assertFalse(self.e.api.process("ark.map_details", {"mod_id": "nope"}).success)
        self.m.set_setting("curseforge_api_key", "")
        r = self.e.api.process("ark.map_search", {})
        self.assertFalse(r.success)
        self.assertIn("API key", r.error)
        both = {"ark.map_search", "ark.map_details"}
        self.assertTrue(both <= web_auth.MANAGE)             # the API key is the owner's: admins only
        self.assertFalse(both & (web_auth.VIEW | web_auth.OPERATE))
        self.assertTrue(both <= READ_ONLY)


class DesktopDialogTests(Base):
    def test_search_pick_and_fill(self):
        import importlib
        import types
        from collections import defaultdict
        import test_desktop_fake_ui as U
        fake = U._fake_ctk()

        class Text(U._Var):
            def __init__(self, master=None, value="", **k):
                super().__init__(master, value)
        fake.StringVar = Text
        common = types.ModuleType("ui.app_common")
        common.later = lambda app, fn: fn()
        with mock.patch.dict(sys.modules, {"customtkinter": fake, "ui.app_common": common}):
            sys.modules.pop("ui.ark_mods_ui", None)
            pages = importlib.import_module("ui.ark_mods_ui")
            U._Widget.made = []

            class App(U._Widget):
                def center_window(self, *a, **k):
                    pass

            def bg(fn, done, label=None):
                try:
                    res, err = fn(), None
                except Exception as e:
                    res, err = None, str(e)
                done(res, err)

            def clear(frame):
                for w in frame.winfo_children():
                    w.destroy()
            picked = []
            c = pages.context(ctk=fake, app=App(), win=U._Widget(), t=defaultdict(lambda: "#000"), mgr=self.m,
                              bg=bg, clear=clear, note=lambda parent, text, color=None, wrap=0: fake.CTkLabel(parent, text=text))
            pages.map_finder_dialog(c, picked.append)

            def buttons(text):
                return [w for w in U._Widget.made if type(w).__name__ == "CTkButton" and not w.dead
                        and w.k.get("text") == text]
            self.assertEqual(len(buttons("Use this map")), 5)
            box = [w for w in U._Widget.made if type(w).__name__ == "CTkEntry" and not w.dead][0]
            box.k["textvariable"].set("alth")
            buttons("Find")[0].k["command"]()
            use = buttons("Use this map")
            self.assertEqual(len(use), 1)
            use[0].k["command"]()
            self.assertEqual(picked[0]["custom"], {"name": "ALTHEMIA", "map_id": "Althemia", "mod": "982128"})
            self.assertFalse(picked[0]["sure"])
            # without a key the dialog says what to do instead of failing
            self.m.set_setting("curseforge_api_key", "")
            U._Widget.made = []
            pages.map_finder_dialog(c, picked.append)
            said = [w.k.get("text") for w in U._Widget.made if type(w).__name__ == "CTkLabel" and not w.dead]
            self.assertTrue(any("API key" in str(x) for x in said))
        sys.modules.pop("ui.ark_mods_ui", None)


if __name__ == "__main__":
    unittest.main()
