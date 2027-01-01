"""Drives desktop windows with a stand-in for customtkinter, so their logic (what the
buttons do, what gets saved) is checked on any PC - also one without a display, where
test_desktop_smoke is skipped. Widgets here draw nothing; they only remember their
options so a test can press buttons and pick menu entries."""

from __future__ import annotations

import importlib
import sys
import time
import types
import unittest
from collections import defaultdict
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))


class _Var:
    def __init__(self, master=None, value=None, **k):
        self.v, self.cb = value, []

    def get(self):
        return self.v

    def set(self, v):
        self.v = v
        for c in self.cb:
            c()

    def trace_add(self, mode, cb):
        self.cb.append(cb)


class _Widget:
    made: list = []

    def __init__(self, master=None, *a, **k):
        self.k, self.kids, self.master, self.val, self.dead = k, [], master, "", False
        if isinstance(master, _Widget):
            master.kids.append(self)
        _Widget.made.append(self)

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: None

    def set(self, v):
        self.val = v

    def get(self, *a):
        return self.val

    def winfo_children(self):
        return list(self.kids)

    def winfo_exists(self):
        return True

    def destroy(self):
        if isinstance(self.master, _Widget) and self in self.master.kids:
            self.master.kids.remove(self)
        self.dead = True
        for k in list(self.kids):
            k.destroy()

    def configure(self, **k):
        self.k.update(k)

    def bind(self, ev, fn):
        self.k["bind_" + ev] = fn


class _Dialog:
    answer = ""

    def __init__(self, **k):
        pass

    def get_input(self):
        return _Dialog.answer


def _fake_ctk():
    ctk = types.ModuleType("customtkinter")
    for n in ("CTkToplevel", "CTkFrame", "CTkLabel", "CTkButton", "CTkOptionMenu", "CTkSegmentedButton",
              "CTkScrollableFrame", "CTkEntry", "CTkComboBox", "CTkCheckBox", "CTkTextbox", "CTkSwitch",
              "CTkSlider", "CTkProgressBar", "CTkRadioButton"):
        setattr(ctk, n, type(n, (_Widget,), {}))
    ctk.StringVar = ctk.BooleanVar = ctk.IntVar = ctk.DoubleVar = _Var
    ctk.CTkInputDialog = _Dialog
    return ctk


class _Thread:
    def __init__(self, target=None, daemon=None, **k):
        self.target = target

    def start(self):
        self.target()


class ArkWorldFakeUiTests(unittest.TestCase):
    def setUp(self):
        import test_engine as T
        import core.ark_engrams  # noqa: F401  (imported before sys.modules is patched)
        import core.ark_levels  # noqa: F401
        common = types.ModuleType("ui.app_common")
        common.later = lambda app, fn: fn()
        self.mods = mock.patch.dict(sys.modules, {"customtkinter": _fake_ctk(), "ui.app_common": common})
        self.mods.start()
        sys.modules.pop("ui.ark_window", None)
        import ui
        self.win = importlib.import_module("ui.ark_window")
        self.win.threading = types.SimpleNamespace(Thread=_Thread)
        _Widget.made = []
        _Dialog.answer = ""
        self.tmp = T.make_env([])
        self.inst = self.tmp / "ASA"
        (self.inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        self.mgr = T.engine(self.tmp).manager
        self.sid = self.mgr.setup_ark_cluster(str(self.inst), "Bao", ["The Island"],
                                              settings={"adminPassword": "a"})[0]["id"]
        from core import ark_ini
        (self.inst / ark_ini.REL).write_text("[/script/shootergame.shootergamemode]\n"
                                             + T.Round9ArkTests.HAND + "\n")
        self.msgs = []
        msgs, mgr = self.msgs, self.mgr

        class App(_Widget):
            manager = mgr

            def center_window(self, *a, **k):
                pass

            def _show_status(self, s):
                msgs.append(("status", s))

            def show_error(self, t, s, parent=None):
                msgs.append(("error", s))

            def show_info(self, t, s, parent=None):
                msgs.append(("info", s))

            def ask_yes_no(self, *a, **k):
                return True
        self.win.open_ark_window(App(), defaultdict(lambda: "#000"), self.sid)
        self.seg = self._all("CTkSegmentedButton")[0]

    def tearDown(self):
        self.mods.stop()
        sys.modules.pop("ui.ark_window", None)

    def _all(self, kind):
        return [w for w in _Widget.made if type(w).__name__ == kind and not w.dead]

    def _btn(self, text):
        return [w for w in self._all("CTkButton") if w.k.get("text") == text]

    def _errors(self):
        return [m for m in self.msgs if m[0] == "error"]

    def test_loot_editor_shows_sets_and_saves_changes(self):
        from core import ark_cluster, ark_catalog, ark_ini
        self.seg.k["command"]("Loot")
        self.assertEqual(len(self._btn("Remove set")), 2)               # both hand-written sets
        self.assertEqual(len([w for w in self._all("CTkLabel") if w.k.get("text") == "or"]), 1)
        self._btn("Odds")[0].k["command"]()
        self.assertIn("Stone", self.msgs[-1][1])
        self._btn("Copy line")[0].k["command"]()
        self.assertIn("Copied", self.msgs[-1][1])
        self._btn("+ Item set")[0].k["command"]()
        self.assertEqual(len(self._btn("Remove set")), 3)
        for w in self._all("CTkComboBox"):
            if w.val == "":
                w.k["command"]("Metal Ingot")
        copy_menu = [w for w in self._all("CTkOptionMenu")
                     if isinstance(w.k.get("variable"), _Var) and w.k["variable"].get() == "Copy to..."][0]
        copy_menu.k["command"](ark_catalog.CRATES[1][0])
        self.assertEqual(len(self._btn("Odds")), 2)
        [w for w in self._btn("Save")][0].k["command"]()
        self.assertEqual(self._errors(), [])
        back = ark_cluster.read_loot(self.mgr, self.sid)["loot"]
        self.assertEqual(len(back), 2)
        self.assertEqual([len(c["sets"]) for c in back], [3, 3])
        self.assertEqual(back[0]["sets"][2]["entries"][0]["items"][0]["cls"], "PrimalItemResource_MetalIngot_C")
        self.assertIn("ItemStatClampsMultiplier=1.5", (self.inst / ark_ini.REL).read_text())

    def test_loot_editor_paste_and_empty_crate_check(self):
        import test_engine as T
        self.seg.k["command"]("Loot")
        self._btn("Paste lines...")[0].k["command"]()
        box = self._all("CTkTextbox")[-1]
        box.get = lambda *a: T.Round9ArkTests.HAND.replace("Level15", "Level30")
        self._btn("Add these")[0].k["command"]()
        self.assertEqual(len(self._btn("Odds")), 2)
        menu = [w for w in self._all("CTkOptionMenu")
                if isinstance(w.k.get("variable"), _Var) and w.k["variable"].get().startswith("Change what")][0]
        from core import ark_catalog
        menu.k["command"](ark_catalog.CRATES[0][0])                       # a new crate with no item yet
        self._btn("Save")[0].k["command"]()
        self.assertEqual(len(self._errors()), 1)
        self.assertIn("Add an item", self._errors()[0][1])

    def test_stacks_view_sets_a_group_and_multiplier(self):
        from core import ark_cluster
        self.seg.k["command"]("Stacks")
        _Dialog.answer = "1000"
        group = [w for w in self._all("CTkOptionMenu") if "Resources" in (w.k.get("values") or [])][0]
        group.k["command"]("Resources")
        mult = [w for w in self._all("CTkEntry") if w.k.get("placeholder_text") == "1"][0]
        mult.k["textvariable"].set("2")
        self._btn("Save")[0].k["command"]()
        self.assertEqual(self._errors(), [])
        got = ark_cluster.read_stacks(self.mgr, self.sid)
        self.assertTrue(got["rows"])
        self.assertTrue(all(r["max"] == 1000 for r in got["rows"]))
        self.assertEqual(float(got["multiplier"]), 2.0)

    def test_engrams_view_bulk_points_and_save(self):
        from core import ark_cluster
        self.seg.k["command"]("Engrams")
        search = [w for w in self._all("CTkEntry") if w.k.get("placeholder_text") == "Search engrams"][0]
        search.k["textvariable"].set("Rex Saddle")
        bulk = [w for w in self._all("CTkOptionMenu") if "Free at level 1" in (w.k.get("values") or [])][0]
        bulk.k["command"]("Free at level 1")
        search.k["textvariable"].set("Stone Pick")
        level = [w for w in self._all("CTkEntry") if w.k.get("placeholder_text") == "1" and w.k.get("width") == 60]
        self.assertEqual(len(level), 1)
        level[0].k["textvariable"].set("3")
        for ph, v in (("20", "10"), ("105", "5")):
            [w for w in self._all("CTkEntry") if w.k.get("placeholder_text") == ph][0].k["textvariable"].set(v)
        self._btn("Use these")[0].k["command"]()
        everyone = [w for w in self._all("CTkCheckBox") if str(w.k.get("text", "")).startswith("Everyone")][0]
        everyone.k["variable"].set(True)
        everyone.k["command"]()
        self._btn("Save")[0].k["command"]()
        self.assertEqual(self._errors(), [])
        got = ark_cluster.read_engrams(self.mgr, self.sid)
        rows = {x["cls"]: x for x in got["rows"]}
        self.assertEqual(rows["EngramEntry_Saddle_Rex_C"]["auto"], 1)
        self.assertEqual(rows["EngramEntry_StonePick_C"]["level"], 3)
        self.assertEqual(got["points_per_level"], [10] * 5)
        self.assertTrue(got["unlock_all"])
        self.assertFalse(got["only_listed"])

    def test_health_shows_live_maps_and_restarts_one_by_one(self):
        from core import ark_cluster
        ark_cluster.POWER.clear()
        more = self.mgr.setup_ark_cluster(str(self.inst), "Bao", ["Ragnarok"], settings={"adminPassword": "a"})
        ids = [self.sid, more[0]["id"]]
        done = []
        self.mgr.is_running = lambda sid: True
        self.mgr.poll_players = lambda sid: 0
        self.mgr.warn_players = lambda *a, **k: None
        self.mgr.restart_server = lambda sid, user="system": done.append(sid) or {"status": "started"}

        class Inline:
            def __init__(self, target, **k):
                self.start = target
        with mock.patch.object(ark_cluster, "threading", types.SimpleNamespace(Thread=Inline)):
            self.seg.k["command"]("Health")
            texts = [w.k.get("text") or "" for w in self._all("CTkLabel")]
            self.assertTrue(any(x.startswith("running · ") and "port " in x for x in texts), texts)
            self.assertTrue(any("of 2 maps running" in x for x in texts))
            self.assertEqual(self._btn("Start all")[0].k["state"], "disabled")
            self._btn("Restart one by one")[0].k["command"]()
        self.assertEqual(self._errors(), [])
        self.assertEqual(sorted(done), sorted(ids))
        self.assertEqual(ark_cluster.POWER["Bao"]["state"], "done")
        texts = [w.k.get("text") or "" for w in self._all("CTkLabel")]
        self.assertTrue(any("Restarted 2 of 2 maps" in x for x in texts), texts)

    def test_levels_view_makes_a_curve(self):
        from core import ark_cluster
        self.seg.k["command"]("Levels")
        [w for w in self._all("CTkEntry") if w.k.get("placeholder_text") == "105"][0].k["textvariable"].set("120")
        self._btn("Make levels")[0].k["command"]()                      # players
        self._btn("Make levels")[1].k["command"]()                      # creatures, from the hints
        self._btn("Save")[0].k["command"]()
        self.assertEqual(self._errors(), [])
        got = ark_cluster.read_levels(self.mgr, self.sid)
        self.assertEqual((len(got["player"]), got["player"][-1], got["max_xp_player"]), (119, 6000000, 6000000))
        self.assertEqual((len(got["dino"]), got["max_xp_dino"]), (87, 500000))
        [w for w in self._all("CTkEntry") if w.k.get("placeholder_text") == "105"][0].k["textvariable"].set("1")
        self._btn("Make levels")[0].k["command"]()
        self.assertEqual(len(self._errors()), 1)

    def test_crafting_view_adds_an_item(self):
        from core import ark_cluster
        self.seg.k["command"]("Crafting")
        self._btn("+ Item")[0].k["command"]()
        empty = [w for w in self._all("CTkComboBox") if w.val == ""]
        self.assertEqual(len(empty), 2)
        empty[0].k["command"]("Metal Ingot")
        empty[1].k["command"]("Metal (ore)")
        [w for w in self._all("CTkEntry") if w.k.get("textvariable") and w.k["textvariable"].get() == "1"][0] \
            .k["textvariable"].set("2.5")
        self._btn("Save")[0].k["command"]()
        self.assertEqual(self._errors(), [])
        rows = ark_cluster.read_crafting(self.mgr, self.sid)["rows"]
        self.assertEqual([(r["cls"], r["resources"][0]["cls"], r["resources"][0]["amount"]) for r in rows],
                         [("PrimalItemResource_MetalIngot_C", "PrimalItemResource_Metal_C", 2.5)])


    def test_plugins_view_turns_on_asaapi_and_a_plugin(self):
        from core import ark_api
        srv = self.mgr.get_server(self.sid)
        win64 = Path(ark_api.win64(srv))
        win64.mkdir(parents=True, exist_ok=True)
        for n in ("ArkAscendedServer.exe", "AsaApiLoader.exe"):
            (win64 / n).write_bytes(b"MZ")
        plug = win64 / "ArkApi" / "Plugins" / "ArkShop"
        plug.mkdir(parents=True)
        (plug / "ArkShop.dll").write_bytes(b"x")
        (plug / "config.json").write_text('{"Price": 5}')
        self.seg.k["command"]("Plugins")
        self.assertEqual(self._errors(), [])
        self._btn("Turn plugins on")[0].k["command"]()
        self.assertTrue(ark_api.uses_loader(self.mgr.get_server(self.sid)))
        self.assertEqual(len(self._btn("Turn plugins off")), 1)
        sw = self._all("CTkSwitch")[0]
        sw.k["variable"].set(False)
        sw.k["command"]()
        self.assertTrue((win64 / "ArkApi" / "DisabledPlugins" / "ArkShop" / "ArkShop.dll").is_file())
        self.assertIn("ArkShop turned off", self.msgs[-1][1])
        self.assertEqual(len(self._btn("Remove")), 1)               # only a plugin that is off
        self.assertEqual(len(self._btn("Settings")), 1)
        self._btn("Remove")[0].k["command"]()
        self.assertFalse((win64 / "ArkApi" / "DisabledPlugins" / "ArkShop").exists())
        self.assertEqual(self._errors(), [])


class SchedulesWindowFakeUiTests(unittest.TestCase):
    def setUp(self):
        import test_engine as T
        common = types.ModuleType("ui.app_common")
        common.later = lambda app, fn: fn()
        self.mods = mock.patch.dict(sys.modules, {"customtkinter": _fake_ctk(), "ui.app_common": common})
        self.mods.start()
        sys.modules.pop("ui.schedules_window", None)
        self.win = importlib.import_module("ui.schedules_window")
        self.win.threading = types.SimpleNamespace(Thread=_Thread)
        _Widget.made = []
        self.tmp = T.make_env([{"id": "a", "name": "A", "clusterId": "C"}, {"id": "b", "name": "B", "clusterId": "C"},
                               {"id": "c", "name": "C"}])
        self.eng = T.engine(self.tmp)
        self.msgs = []
        msgs, eng = self.msgs, self.eng

        class App(_Widget):
            manager = eng.manager
            engine = eng

            def center_window(self, *a, **k):
                pass

            def _show_status(self, s):
                msgs.append(("status", s))

            def show_error(self, t, s, parent=None):
                msgs.append(("error", s))

            def ask_yes_no(self, *a, **k):
                return True
        self.app = App()

    def tearDown(self):
        self.mods.stop()
        sys.modules.pop("ui.schedules_window", None)

    def _all(self, kind):
        return [w for w in _Widget.made if type(w).__name__ == kind and not w.dead]

    def _btn(self, text):
        return [w for w in self._all("CTkButton") if w.k.get("text") == text]

    def test_add_edit_and_delete_tasks(self):
        from core import schedules
        self.win.open_schedules_window(self.app, defaultdict(lambda: "#000"), "a")
        self._btn("Add a daily backup at 03:30 and restart at 04:00")[0].k["command"]()
        self.assertEqual([t["kind"] for t in schedules.tasks(self.tmp, "a")], ["restart", "backup"])
        # add a console command on Saturdays, also for the rest of the cluster (ticked by default)
        add = [w for w in self._all("CTkOptionMenu") if w.k.get("values") and "Console command" in w.k["values"]][0]
        add.k["command"]("Console command")
        self._all("CTkTextbox")[-1].get = lambda *a: "saveworld\n"
        box = [w for w in self._all("CTkCheckBox") if w.k.get("text") == "Sat"][0]
        box.k["variable"].set(True)
        also_b = [w for w in self._all("CTkCheckBox") if w.k.get("text") == "B"][0]
        also_c = [w for w in self._all("CTkCheckBox") if w.k.get("text") == "C"][0]
        self.assertTrue(also_b.k["variable"].get())
        self.assertFalse(also_c.k["variable"].get())
        self._btn("Save")[0].k["command"]()
        self.assertEqual([m for m in self.msgs if m[0] == "error"], [])
        self.assertIn("1 other server", self.msgs[-1][1])
        cmd = [t for t in schedules.tasks(self.tmp, "b") if t["kind"] == "command"][0]
        self.assertEqual((cmd["commands"], cmd["days"], cmd["text_when"]), (["saveworld"], [5], "Sat at 04:00"))
        # a bad time is refused with the reason
        rows = self._btn("Edit")
        rows[0].k["command"]()
        times = [w for w in self._all("CTkEntry") if isinstance(w.k.get("textvariable"), _Var)
                 and w.k["textvariable"].get() == "04:00"][0]
        times.k["textvariable"].set("26:00")
        self._btn("Save")[0].k["command"]()
        self.assertIn("04:30", [m for m in self.msgs if m[0] == "error"][-1][1])
        self._btn("✕")[-1].k["command"]()
        self.assertEqual(len(schedules.tasks(self.tmp, "a")), 2)

    def test_restart_one_map_at_a_time_unticks_the_cluster(self):
        from core import schedules
        self.win.open_schedules_window(self.app, defaultdict(lambda: "#000"), "a")
        add = [w for w in self._all("CTkOptionMenu") if w.k.get("values") and "Restart" in w.k["values"]][0]
        add.k["command"]("Restart")
        roll = [w for w in self._all("CTkCheckBox") if w.k.get("text", "").startswith("Restart every map")][0]
        also_b = [w for w in self._all("CTkCheckBox") if w.k.get("text") == "B"][0]
        self.assertTrue(also_b.k["variable"].get())
        roll.k["variable"].set(True)
        roll.k["command"]()
        self.assertFalse(also_b.k["variable"].get())
        self._btn("Save")[0].k["command"]()
        self.assertEqual([m for m in self.msgs if m[0] == "error"], [])
        got = [t for t in schedules.tasks(self.tmp, "a") if t["kind"] == "restart"]
        self.assertEqual([t.get("one_by_one") for t in got], [True])
        self.assertEqual(schedules.tasks(self.tmp, "b"), [])
        self.assertIn("one map at a time", schedules.what(got[0]))


class SchedulesEventFakeUiTests(SchedulesWindowFakeUiTests):
    def test_a_welcome_message_when_a_player_joins(self):
        from core import schedules
        self.win.open_schedules_window(self.app, defaultdict(lambda: "#000"), "c")
        add = [w for w in self._all("CTkOptionMenu") if w.k.get("values") and "Announcement" in w.k["values"]][0]
        add.k["command"]("Announcement")
        mode = [w for w in self._all("CTkOptionMenu") if "When something happens" in (w.k.get("values") or [])][0]
        mode.k["variable"].set("When something happens")
        mode.k["command"]("When something happens")
        ev = [w for w in self._all("CTkOptionMenu") if "When a player joins" in (w.k.get("values") or [])][0]
        ev.k["variable"].set("When a player joins")
        msg = [w for w in self._all("CTkEntry") if "Discord" in str(w.k.get("placeholder_text"))][0]
        msg.k["textvariable"].set("Welcome {player}!")
        self._btn("Save")[0].k["command"]()
        self.assertEqual([m for m in self.msgs if m[0] == "error"], [])
        t = [t for t in schedules.tasks(self.tmp, "c") if t["kind"] == "message"][0]
        self.assertEqual((t["mode"], t["event"], t["text"], t["text_when"]),
                         ("event", "player_joined", "Welcome {player}!", "When a player joins"))

    def test_change_settings_refuses_a_setting_the_server_does_not_have(self):
        from core import schedules
        self.win.open_schedules_window(self.app, defaultdict(lambda: "#000"), "c")
        add = [w for w in self._all("CTkOptionMenu") if w.k.get("values") and "Change settings" in w.k["values"]][0]
        add.k["command"]("Change settings")
        self._all("CTkTextbox")[-1].get = lambda *a: "NoSuchSetting = 2\n"
        self._btn("Save")[0].k["command"]()
        self.assertIn("isn't a setting", [m for m in self.msgs if m[0] == "error"][-1][1])
        self.assertEqual(schedules.tasks(self.tmp, "c"), [])
        self.assertEqual(len(self._btn("Weekend boost...")), 1)

    def test_start_is_not_offered_when_the_server_stops(self):
        self.win.open_schedules_window(self.app, defaultdict(lambda: "#000"), "c")
        add = [w for w in self._all("CTkOptionMenu") if w.k.get("values") and "Start" in w.k["values"]][0]
        add.k["command"]("Start")
        mode = [w for w in self._all("CTkOptionMenu") if "When something happens" in (w.k.get("values") or [])][0]
        mode.k["variable"].set("When something happens")
        mode.k["command"]("When something happens")
        ev = [w for w in self._all("CTkOptionMenu") if "After a crash" in (w.k.get("values") or [])][0]
        self.assertNotIn("When it stops", ev.k["values"])


class _List(_Widget):
    def __init__(self, master=None, **k):
        super().__init__(master, **k)
        self.items, self.sel = [], ()

    def insert(self, where, text):
        self.items.append(text)

    def delete(self, *a):
        self.items = []

    def curselection(self):
        return self.sel


class _Text(_Widget):
    def __init__(self, master=None, **k):
        super().__init__(master, **k)
        self.lines = []

    def insert(self, where, text, tags=()):
        self.lines.append((text.rstrip("\n"), tuple(tags)))

    def delete(self, *a):
        self.lines = []


def _fake_tk():
    tk = types.ModuleType("tkinter")
    tk.Listbox, tk.Text, tk.END = _List, _Text, "end"
    fd = types.ModuleType("tkinter.filedialog")
    fd.answer = ""
    fd.asksaveasfilename = lambda **k: fd.answer
    tk.filedialog = fd
    return tk, fd


class LogSearchFakeUiTests(unittest.TestCase):
    def setUp(self):
        import test_engine as T
        common = types.ModuleType("ui.app_common")
        common.later = lambda app, fn: fn()
        tk, self.fd = _fake_tk()
        self.mods = mock.patch.dict(sys.modules, {"customtkinter": _fake_ctk(), "ui.app_common": common,
                                                  "tkinter": tk, "tkinter.filedialog": self.fd})
        self.mods.start()
        sys.modules.pop("ui.log_search_window", None)
        import ui
        self.win = importlib.import_module("ui.log_search_window")
        self.win.threading = types.SimpleNamespace(Thread=_Thread)
        _Widget.made = []
        self.tmp = T.make_env([{"id": "a", "name": "A"}])
        logs = self.tmp / "a" / "logs"
        logs.mkdir()
        (logs / "tofusm-a.log").write_text("\n==== Tofu: starting A at 2026-12-11 03:00:00 ====\nPlayer Ann joined\n"
                                           "Exception in tick\n")
        eng = T.engine(self.tmp)

        class App(_Widget):
            manager = eng.manager
            engine = eng

            def center_window(self, *a, **k):
                pass
        self.app = App()

    def tearDown(self):
        self.mods.stop()
        sys.modules.pop("ui.log_search_window", None)

    def _one(self, kind):
        return [w for w in _Widget.made if type(w).__name__ == kind and not w.dead][0]

    def test_runs_search_open_and_save(self):
        self.win.open_log_search(self.app, defaultdict(lambda: "#000"), "a")
        hits, view = self._one("_List"), self._one("_Text")
        self.assertEqual(len(hits.items), 1)
        self.assertIn("2026-12-11 03:00:00", hits.items[0])
        self.assertIn("1 error line", hits.items[0])
        self.assertNotIn("error lines", hits.items[0])
        hits.sel = (0,)
        hits.k["bind_<<ListboxSelect>>"]()
        self.assertIn("Exception in tick", [t for t, _ in view.lines])
        entry = [w for w in _Widget.made if type(w).__name__ == "CTkEntry"][0]
        entry.k["textvariable"].set("ann")
        entry.k["bind_<Return>"](None)
        self.assertEqual(len(hits.items), 1)
        self.assertIn("Player Ann joined", hits.items[0])
        hits.sel = (0,)
        hits.k["bind_<<ListboxSelect>>"]()
        here = [t for t, tags in view.lines if "here" in tags]
        self.assertEqual(here, ["Player Ann joined"])
        dest = self.tmp / "saved.log"
        self.fd.answer = str(dest)
        [w for w in _Widget.made if type(w).__name__ == "CTkButton" and w.k.get("text") == "Save this log..."][0].k[
            "command"]()
        self.assertIn("Exception in tick", dest.read_text())


class CopyServerFakeUiTests(unittest.TestCase):
    def setUp(self):
        import test_engine as T
        common = types.ModuleType("ui.app_common")
        common.later = lambda app, fn: fn()
        import core.server_copy  # noqa: F401  (loaded before sys.modules is patched, so it isn't loaded twice)
        tk, self.fd = _fake_tk()
        self.fd.askdirectory = lambda **k: self.fd.answer
        self.mods = mock.patch.dict(sys.modules, {"customtkinter": _fake_ctk(), "ui.app_common": common,
                                                  "tkinter": tk, "tkinter.filedialog": self.fd})
        self.mods.start()
        sys.modules.pop("ui.copy_server_window", None)
        import ui
        self.win = importlib.import_module("ui.copy_server_window")
        self.win.threading = types.SimpleNamespace(Thread=_Thread)
        _Widget.made = []
        self.tmp = T.make_env([{"id": "a", "name": "Alpha", "_dir": "srv/Alpha", "savePaths": ["World"]}])
        (self.tmp / "srv" / "Alpha" / "World").mkdir()
        (self.tmp / "srv" / "Alpha" / "World" / "w.dat").write_text("world")
        eng = T.engine(self.tmp)
        shown = self.shown = []

        class App(_Widget):
            manager = eng.manager
            engine = eng

            def center_window(self, *a, **k):
                pass

            def refresh_servers(self):
                pass

            def show_manage(self, sid):
                shown.append(sid)
        self.app = App()

    def tearDown(self):
        self.mods.stop()
        sys.modules.pop("ui.copy_server_window", None)

    def _btn(self, text):
        return [w for w in _Widget.made if type(w).__name__ == "CTkButton" and w.k.get("text") == text and not w.dead][0]

    def test_copy_with_a_picked_folder_and_fresh_world(self):
        from collections import defaultdict
        w = self.win.open_copy_server(self.app, defaultdict(lambda: "#000"), "a")
        info = [x for x in _Widget.made if type(x).__name__ == "CTkLabel" and "to copy" in str(x.k.get("text"))]
        self.assertTrue(info)
        picked = self.tmp / "picked"
        picked.mkdir()
        (picked / "other.txt").write_text("x")                  # not empty: the copy goes in a subfolder
        self.fd.answer = str(picked)
        self._btn("Choose...").k["command"]()
        boxes = [x for x in _Widget.made if type(x).__name__ == "CTkCheckBox"]
        boxes[0].k["variable"].set(False)                       # fresh world
        self._btn("Copy").k["command"]()
        new = [s for s in self.app.manager.load_servers() if s["id"] != "a"]
        self.assertEqual(len(new), 1)
        self.assertEqual(new[0]["name"], "Alpha (copy)")
        self.assertEqual(new[0]["directory"], str(picked / "Alpha (copy)"))
        self.assertTrue((picked / "Alpha (copy)" / "World").is_dir())
        self.assertFalse((picked / "Alpha (copy)" / "World" / "w.dat").exists())
        self.assertEqual(self.shown, [new[0]["id"]])
        self.assertTrue(w.copy_state["done"])
        self._btn("Close")                                      # the button now closes the window


class RestoreDialogFakeUiTests(unittest.TestCase):
    """The desktop "Restore a backup" window keeps, notes and deletes backups too."""

    def setUp(self):
        import test_engine as T
        self.mods = mock.patch.dict(sys.modules, {"customtkinter": _fake_ctk()})
        self.mods.start()
        sys.modules.pop("ui.restore_dialog", None)
        self.dlg = importlib.import_module("ui.restore_dialog")
        _Widget.made = []
        self.tmp = T.make_env([{"id": "a", "name": "A", "savePaths": ["w"]}])
        (self.tmp / "a" / "w").mkdir()
        (self.tmp / "a" / "w" / "x.dat").write_text("x" * 50)
        self.mgr = T.engine(self.tmp).manager
        self.names = []
        for _ in range(2):
            self.names.append(Path(self.mgr.backup_server_world("a")["zip_path"]).name)
            time.sleep(1.05)

    def tearDown(self):
        self.mods.stop()
        sys.modules.pop("ui.restore_dialog", None)

    def _all(self, kind):
        return [w for w in _Widget.made if type(w).__name__ == kind and not w.dead]

    def test_keep_note_and_delete(self):
        from core import backup_notes
        m = self.mgr
        manage = {"keep": lambda n, k: backup_notes.set_note(m, "a", n, keep=k),
                  "note": lambda n, v: backup_notes.set_note(m, "a", n, note=v),
                  "delete": lambda n: backup_notes.delete(m, "a", n),
                  "reload": lambda: m.list_server_backups("a")}

        class App(_Widget):
            def center_window(self, *a, **k):
                pass
        self.assertIsNone(self.dlg.pick_backup(App(), defaultdict(lambda: "#000"), m.list_server_backups("a"),
                                               None, "", manage))
        boxes = self._all("CTkCheckBox")
        self.assertEqual(len(boxes), 2)
        boxes[1].k["variable"].set(True)        # the older one
        boxes[1].k["command"]()
        self.assertEqual(backup_notes.kept(backup_notes.folder(m, "a")), {self.names[0]})
        self.assertEqual(len([b for b in self._all("CTkButton") if b.k.get("text") == "Delete"]), 1)
        _Dialog.answer = "before the wipe"
        [b for b in self._all("CTkButton") if b.k.get("text") == "Note"][1].k["command"]()
        self.assertTrue(any("before the wipe" in (w.k.get("text") or "") for w in self._all("CTkLabel")))
        with mock.patch.object(self.dlg, "_ask", return_value=True):
            [b for b in self._all("CTkButton") if b.k.get("text") == "Delete"][0].k["command"]()
        self.assertEqual([b["name"] for b in m.list_server_backups("a")], [self.names[0]])
        _Dialog.answer = ""


class BackupCopyFakeUiTests(unittest.TestCase):
    """Desktop Settings shows backups waiting for the second folder and copies them."""

    def setUp(self):
        import test_engine as T
        tk = types.ModuleType("tkinter")
        tk.messagebox = types.ModuleType("tkinter.messagebox")
        tk.filedialog = types.ModuleType("tkinter.filedialog")
        tk.filedialog.askdirectory = lambda **k: ""
        common = types.ModuleType("ui.app_common")
        common.THEME = defaultdict(lambda: "#000")
        common.ACCENTS = {}
        common.BASE_DIR = ROOT
        self.mods = mock.patch.dict(sys.modules, {
            "customtkinter": _fake_ctk(), "ui.app_common": common, "tkinter": tk,
            "tkinter.messagebox": tk.messagebox, "tkinter.filedialog": tk.filedialog})
        self.mods.start()
        sys.modules.pop("ui.app_settings", None)
        self.win = importlib.import_module("ui.app_settings")
        self.win.threading = types.SimpleNamespace(Thread=_Thread)
        _Widget.made = []
        self.tmp = T.make_env([{"id": "a", "name": "A", "savePaths": ["w"]}])
        (self.tmp / "a" / "w").mkdir()
        (self.tmp / "a" / "w" / "x.dat").write_text("x" * 50)
        self.mgr = T.engine(self.tmp).manager
        self.unwritable = T._unwritable

    def tearDown(self):
        self.mods.stop()
        sys.modules.pop("ui.app_settings", None)

    def _all(self, kind):
        return [w for w in _Widget.made if type(w).__name__ == kind and not w.dead]

    def test_copy_now_fills_in_missed_backups(self):
        import tempfile
        from core import backup_mirror
        m = self.mgr
        m.set_setting("backup_mirror_dir", self.unwritable())
        name = Path(m.backup_server_world("a")["zip_path"]).name
        backup_mirror.catch_up(m, log=lambda *a: None)
        nas = Path(tempfile.mkdtemp()) / "nas"
        m.set_setting("backup_mirror_dir", str(nas))
        mgr = m

        class App(self.win.SettingsDialogsMixin, _Widget):
            manager = mgr

            def center_window(self, *a, **k):
                pass

            def after(self, ms, fn=None):
                if fn:
                    fn()

            def is_run_at_startup(self):
                return False
        App().show_settings_dialog()
        self.assertTrue(any("1 backup waiting to be copied" in str(w.k.get("text") or "")
                            for w in self._all("CTkLabel")))
        [b for b in self._all("CTkButton") if b.k.get("text") == "Copy now"][0].k["command"]()
        self.assertTrue((nas / "a" / name).is_file())
        self.assertTrue(any(str(w.k.get("text") or "").startswith("Copied 1 - every backup")
                            for w in self._all("CTkLabel")))
        box = [c for c in self._all("CTkCheckBox")
               if str(c.k.get("text") or "").startswith("Back up the world before every game update")][0]
        self.assertTrue(box.k["variable"].get())
        box.k["variable"].set(False)
        [b for b in self._all("CTkButton") if b.k.get("text") == "Save"][0].k["command"]()
        self.assertIs(m.get_setting("backup_before_update"), False)

    def _settings_app(self):
        mgr = self.mgr
        shown = []

        class App(self.win.SettingsDialogsMixin, _Widget):
            manager = mgr
            ui_scale = 1.5

            def center_window(self, *a, **k):
                pass

            def after(self, ms, fn=None):
                if fn:
                    fn()

            def is_run_at_startup(self):
                return False

            def _show_status(self, msg):
                shown.append(msg)
        return App(), shown

    def _entry_after(self, label):
        made = [w for w in _Widget.made if not w.dead]
        i = next(i for i, w in enumerate(made) if type(w).__name__ == "CTkLabel" and w.k.get("text") == label)
        return next(w for w in made[i:] if type(w).__name__ == "CTkEntry")

    def test_settings_pages_and_a_bad_number_keeps_the_window_open(self):
        m = self.mgr
        m.set_setting("loop_max_restarts", 5)
        app, shown = self._settings_app()
        app.show_settings_dialog()
        seg = self._all("CTkSegmentedButton")[0]
        self.assertEqual(seg.k["values"], ["General", "Backups", "Keep running", "Discord & other PCs", "Look"])
        scale = [r for r in self._all("CTkRadioButton") if r.k.get("value") == "1.5 (150%)"][0]
        self.assertEqual(scale.k["variable"].get(), "1.5 (150%)")         # the saved size is ticked
        pw = self._entry_after("Steam password")
        self.assertEqual(pw.k.get("show"), "\u2022")                       # the Steam password is hidden
        box = self._entry_after("Max restarts on crash")
        box.k["textvariable"].set("lots")
        [b for b in self._all("CTkButton") if b.k.get("text") == "Save"][0].k["command"]()
        self.assertEqual(m.get_setting("loop_max_restarts"), 5)            # nothing saved
        self.assertEqual(shown, [])
        self.assertTrue(any("Max restarts on crash needs a number" in str(w.k.get("text") or "")
                            for w in self._all("CTkLabel")))
        self.assertEqual(seg.k["variable"].get(), "Keep running")          # shows the page with the box
        box.k["textvariable"].set("9")
        [b for b in self._all("CTkButton") if b.k.get("text") == "Save"][0].k["command"]()
        self.assertEqual(m.get_setting("loop_max_restarts"), 9)
        self.assertEqual(shown, ["Settings saved"])


class AccessKeysFakeUiTests(unittest.TestCase):
    """The desktop Web Panel window makes, shows once and deletes access keys."""

    def setUp(self):
        import test_engine as T
        tk = types.ModuleType("tkinter")
        tk.messagebox = types.ModuleType("tkinter.messagebox")
        tk.messagebox.askyesno = lambda *a, **k: True
        tk.messagebox.showerror = lambda *a, **k: self.errors.append(a)
        self.errors = []
        self.mods = mock.patch.dict(sys.modules, {"customtkinter": _fake_ctk(), "tkinter": tk,
                                                   "tkinter.messagebox": tk.messagebox})
        self.mods.start()
        sys.modules.pop("ui.web_settings", None)
        self.win = importlib.import_module("ui.web_settings")
        _Widget.made = []
        self.tmp = T.make_env([{"id": "a", "name": "Island"}, {"id": "b", "name": "Center"}])
        self.mgr = T.engine(self.tmp).manager

    def tearDown(self):
        self.mods.stop()
        sys.modules.pop("ui.web_settings", None)

    def _all(self, kind):
        return [w for w in _Widget.made if type(w).__name__ == kind and not w.dead]

    def test_make_and_delete_a_key(self):
        from core import api_keys
        mgr, clip = self.mgr, []

        class App(_Widget):
            manager = mgr

            def center_window(self, *a, **k):
                pass

            def clipboard_append(self, v):
                clip.append(v)
        self.win.open_web_panel_dialog(App(), defaultdict(lambda: "#000"), self.tmp)
        self.assertTrue(any(w.k.get("text") == "No keys yet." for w in self._all("CTkLabel")))
        make = [b for b in self._all("CTkButton") if b.k.get("text") == "Make key"][0]
        make.k["command"]()
        self.assertTrue(self.errors)                                # needs a name
        name_var = [e for e in self._all("CTkEntry") if e.k.get("placeholder_text") == "Name, e.g. Status bot"][0]
        name_var.k["textvariable"].set("Status bot")
        box = [c for c in self._all("CTkCheckBox") if c.k.get("text") == "Center"][0]
        box.k["variable"].set(True)
        make.k["command"]()
        self.assertEqual(len(clip), 1)
        self.assertTrue(clip[0].startswith("tofu_"))
        self.assertIsNotNone(api_keys.check(mgr, clip[0], "127.0.0.1"))
        self.assertEqual(api_keys.listing(mgr)[0]["servers"], ["b"])
        self.assertTrue(any("Status bot  -  Center" in str(w.k.get("text")) for w in self._all("CTkLabel")))
        [b for b in self._all("CTkButton") if b.k.get("text") == "Delete"][0].k["command"]()
        self.assertEqual(api_keys.listing(mgr), [])
        self.assertIsNone(api_keys.check(mgr, clip[0], "127.0.0.1"))
        api_keys._fails.clear()

    def test_make_a_panel_account_and_turn_on_its_authenticator(self):
        from core import web_users
        mgr = self.mgr

        class App(_Widget):
            manager = mgr

            def center_window(self, *a, **k):
                pass
        with mock.patch.object(web_users, "ITERATIONS", 1000):
            self.win.open_web_panel_dialog(App(), defaultdict(lambda: "#000"), self.tmp)
            self.assertTrue(any(w.k.get("text") == "No panel accounts yet." for w in self._all("CTkLabel")))
            entry = lambda ph: [e for e in self._all("CTkEntry") if e.k.get("placeholder_text") == ph][0]
            entry("Name").k["textvariable"].set("Kit")
            entry("password (10+ characters)").k["textvariable"].set("short")
            make = lambda: [b for b in self._all("CTkButton") if b.k.get("text") == "Make account"][0].k["command"]()
            make()
            self.assertTrue(self.errors)                            # too short
            self.assertEqual(web_users.listing(mgr), [])
            entry("Name").k["textvariable"].set("Kit")
            entry("password (10+ characters)").k["textvariable"].set("correct horse battery")
            [s for s in self._all("CTkSegmentedButton")][0].k["variable"].set("admin")
            make()
            self.assertEqual([(u["name"], u["role"]) for u in web_users.listing(mgr)], [("Kit", "admin")])
            self.assertTrue(any("Kit  -  admin  -  password only" in str(w.k.get("text")) for w in self._all("CTkLabel")))
            [b for b in self._all("CTkButton") if b.k.get("text") == "Add app"][0].k["command"]()
            key = [e for e in self._all("CTkEntry") if e.k.get("state") == "readonly"][-1].k["textvariable"].get()
            secret = key.replace(" ", "")
            entry("6-digit code").k["textvariable"].set(web_users.totp(secret))
            [b for b in self._all("CTkButton") if b.k.get("text") == "Turn on"][0].k["command"]()
            self.assertTrue(web_users.listing(mgr)[0]["two_step"])
            [b for b in self._all("CTkButton") if b.k.get("text") == "Make operator"][0].k["command"]()
            self.assertEqual(web_users.listing(mgr)[0]["role"], "operator")
            [b for b in self._all("CTkButton") if b.k.get("text") == "Delete"][0].k["command"]()
            self.assertEqual(web_users.listing(mgr), [])


class TemplatesWindowFakeUiTests(unittest.TestCase):
    """Settings templates window: save one server's settings, put them on another, share the file."""

    def setUp(self):
        import json as _json
        import tempfile
        import test_engine as T
        tk = types.ModuleType("tkinter")
        tk.messagebox = types.ModuleType("tkinter.messagebox")
        tk.messagebox.askyesno = lambda *a, **k: True
        tk.filedialog = types.ModuleType("tkinter.filedialog")
        self.out = Path(tempfile.mkdtemp()) / "Big.json"
        tk.filedialog.asksaveasfilename = lambda **k: str(self.out)
        tk.filedialog.askopenfilename = lambda **k: str(self.out)
        self.mods = mock.patch.dict(sys.modules, {
            "customtkinter": _fake_ctk(), "tkinter": tk,
            "tkinter.messagebox": tk.messagebox, "tkinter.filedialog": tk.filedialog})
        self.mods.start()
        sys.modules.pop("ui.templates_window", None)
        self.win = importlib.import_module("ui.templates_window")
        self.win.threading = types.SimpleNamespace(Thread=_Thread)
        _Widget.made = []
        self.tmp = T.make_env([{"id": "v1", "name": "Main VS", "type": "vintage-story"},
                               {"id": "v2", "name": "Test VS", "type": "vintage-story"}])
        self.mgr = T.engine(self.tmp).manager
        self.files = {}
        for sid, n in (("v1", 32), ("v2", 8)):
            d = Path(self.mgr.get_server(sid)["directory"]) / "Data"
            d.mkdir(parents=True)
            (d / "serverconfig.json").write_text(_json.dumps({"ServerName": sid, "MaxClients": n, "Password": "pw"}))
            self.files[sid] = d / "serverconfig.json"

    def tearDown(self):
        self.mods.stop()
        sys.modules.pop("ui.templates_window", None)

    def _all(self, kind):
        return [w for w in _Widget.made if type(w).__name__ == kind and not w.dead]

    def _press(self, text):
        [b for b in self._all("CTkButton") if b.k.get("text") == text][0].k["command"]()

    def test_save_use_on_another_server_and_share(self):
        import json as _json
        from core import settings_templates
        mgr, done = self.mgr, []

        class App(_Widget):
            manager = mgr

            def center_window(self, *a, **k):
                pass

            def after(self, ms, fn=None):
                if fn:
                    fn()
        self.win.open_templates_window(App(), defaultdict(lambda: "#000"), "v1", on_done=lambda: done.append(1))
        self.assertTrue(any("No templates" in str(w.k.get("text")) for w in self._all("CTkLabel")))
        self._press("Save this server's settings")
        self.assertTrue(any("name" in str(w.k.get("text")) for w in self._all("CTkLabel")))   # no name yet
        [e for e in self._all("CTkEntry")][0].k["textvariable"].set("Big")
        self._press("Save this server's settings")
        self.assertEqual([t["name"] for t in settings_templates.listing(mgr)], ["Big"])
        self._press("Use...")
        self.assertTrue(any("Main VS already matches" in str(w.k.get("text")) for w in self._all("CTkLabel")))
        for c in self._all("CTkCheckBox"):
            c.k["variable"].set(c.k["text"] == "Test VS")
        self._press("Use it")
        self.assertEqual(_json.loads(self.files["v2"].read_text())["MaxClients"], 32)
        self.assertEqual(_json.loads(self.files["v2"].read_text())["ServerName"], "v2")
        self.assertEqual(done, [1])
        self._press("Share")
        self.assertEqual(_json.loads(self.out.read_text())["name"], "Big")
        self._press("Delete")
        self.assertEqual(settings_templates.listing(mgr), [])
        self._press("Add a shared template...")
        self.assertEqual([t["name"] for t in settings_templates.listing(mgr)], ["Big"])


class ArkPeopleFakeUiTests(unittest.TestCase):
    """Restore a backup > One player...: put one ARK survivor back from a backup."""

    def setUp(self):
        import test_engine as T
        tk = types.ModuleType("tkinter")
        tk.messagebox = types.ModuleType("tkinter.messagebox")
        tk.messagebox.askyesno = lambda *a, **k: True
        tk.messagebox.showerror = lambda *a, **k: None
        self.mods = mock.patch.dict(sys.modules, {"customtkinter": _fake_ctk(), "tkinter": tk,
                                                  "tkinter.messagebox": tk.messagebox})
        self.mods.start()
        for n in ("ui.restore_dialog", "ui.ark_people_window"):
            sys.modules.pop(n, None)
        self.dlg = importlib.import_module("ui.restore_dialog")
        self.ppl = importlib.import_module("ui.ark_people_window")
        _Widget.made = []
        tmp = T.make_env([])
        inst = tmp / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        self.mgr = T.engine(tmp).manager
        self.sid = self.mgr.setup_ark_cluster(str(inst), "C", ["The Island"], settings={"adminPassword": "a"})[0]["id"]
        sav = inst / "ShooterGame" / "Saved" / "SavedArks" / "TheIsland" / "TheIsland_WP"
        sav.mkdir(parents=True)
        self.prof = sav / "0002aaaa.arkprofile"
        self.prof.write_bytes(b"level 90")
        self.zip = self.mgr.backup_server_world(self.sid)["zip_path"]

    def tearDown(self):
        self.mods.stop()
        for n in ("ui.restore_dialog", "ui.ark_people_window"):
            sys.modules.pop(n, None)

    def _all(self, kind):
        return [w for w in _Widget.made if type(w).__name__ == kind and not w.dead]

    def test_one_player_from_the_restore_window(self):
        from core import ark_profiles
        ark_profiles.remember(self.mgr, [{"players": [{"name": "Kit", "id": "0002aaaa"}]}])
        self.prof.write_bytes(b"level 1")
        mgr, sid, opened = self.mgr, self.sid, []

        class App(_Widget):
            def center_window(self, *a, **k):
                pass

        def people(path):
            opened.append(self.ppl.open_people_window(App(), defaultdict(lambda: "#000"), mgr, sid, path))
        self.dlg.pick_backup(App(), defaultdict(lambda: "#000"), mgr.list_server_backups(sid), None, "", None, people)
        [b for b in self._all("CTkButton") if b.k.get("text") == "One player..."][0].k["command"]()
        self.assertTrue(opened and opened[0] is not None)
        self.assertTrue(any("Kit" in str(w.k.get("text")) for w in self._all("CTkLabel")))
        [b for b in self._all("CTkButton") if b.k.get("text") == "Put back"][0].k["command"]()
        self.assertEqual(self.prof.read_bytes(), b"level 90")
        self.assertTrue(any("Put player Kit back" in str(w.k.get("text")) for w in self._all("CTkLabel")))


if __name__ == "__main__":
    unittest.main()
