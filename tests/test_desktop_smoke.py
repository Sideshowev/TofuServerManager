"""Desktop smoke test: really opens Tofu's windows with customtkinter and closes
them again. It catches the mistakes the engine tests can't see (a wrong option
name, mixing pack and grid, a typo in a button's callback setup) - it needs a
desktop, so it runs on Windows (selftest.bat / run_tests.bat) and is skipped on a
PC without a display. Everything uses fake servers in a temporary folder."""

from __future__ import annotations

import os
import sys
import time
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

# One window for the whole run, made right away: Tk can fail to start a second time
# later in the same run (test_engine points the user folders at a sandbox, and
# Python 3.14's Tcl then can't find its library - "invalid command name
# tcl_findLibrary").
try:
    import customtkinter as ctk

    class FakeApp(ctk.CTk):
        """Just enough of TofuApp for the windows to open."""
        manager = None
        engine = None
        selected_server_id = "vs"

        def center_window(self, dlg, width, height, fit=True):
            dlg.geometry("%dx%d" % (width, height))

        def _show_status(self, msg):
            pass

        def _toast(self, title, msg):
            pass

        def show_error(self, title, msg, parent=None):
            raise AssertionError("error shown: %s - %s" % (title, msg))

        def ask_yes_no(self, title, msg, parent=None):
            return False

        def show_info(self, title, msg, parent=None):
            pass

        def _startup_command(self):
            return [sys.executable, "app.py", "--agent"]

        def __getattr__(self, name):
            # anything else the windows call on the app (refresh_servers, show_manage...) does nothing;
            # tkinter's own private lookups must still fail normally
            if name.startswith("_") or name in ("tk", "children", "master"):
                raise AttributeError(name)
            return lambda *a, **k: None

    APP = FakeApp()
    APP.withdraw()
    HAVE_TK = True
except Exception:          # no tkinter / no display (e.g. a Linux server)
    APP = None
    HAVE_TK = False


@unittest.skipUnless(HAVE_TK, "needs a desktop with tkinter")
class DesktopSmokeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import test_engine as T
        cls.T = T
        cls.tmp = T.make_env([{"id": "vs", "name": "VS", "type": "vintage-story"},
                              {"id": "hy", "name": "Hy", "type": "hytale", "executable": "Server/HytaleServer.jar"}])
        inst = cls.tmp / "ASA"
        (inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer").mkdir(parents=True)
        cls.engine = T.engine(cls.tmp)
        cls.mgr = cls.engine.manager
        cls.ark = cls.mgr.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok"], settings={"mods": "1"})
        from ui.app_common import THEME
        cls.theme = dict(THEME)
        FakeApp.manager = cls.mgr
        FakeApp.engine = cls.engine
        cls.app = APP
        from ui import ui_thread            # as TofuApp does at start
        ui_thread.install(cls.app)


    def _open(self, fn, *args, **kw):
        before = set(self.app.winfo_children())
        fn(*args, **kw)
        for _ in range(20):
            self.app.update()
        new = [w for w in self.app.winfo_children() if w not in before]
        for w in new:
            try:
                w.destroy()
            except Exception:
                pass
        self.app.update()
        return new

    def _gaps(self, win):
        """Empty frames that still take up room (customtkinter gives an empty frame 200px)."""
        found = []
        win.deiconify()             # dialogs open hidden until the real app places them
        for _ in range(10):
            self.app.update()

        def walk(x):
            for c in x.winfo_children():
                if type(c).__name__ == "CTkFrame" and c.winfo_ismapped() and c.winfo_height() >= 60:
                    if not [k for k in c.winfo_children() if k.winfo_ismapped()
                            and type(k).__name__ not in ("Canvas", "CTkCanvas")]:
                        found.append((str(c), c.winfo_height()))
                walk(c)
        walk(win)
        return found

    def test_add_server_wizard_asks_for_in_game_settings(self):
        from ui.wizard import AddServerWizard
        from core.game_catalog import GAME_PRESETS
        self.mgr.set_setting("default_install_dir", str(self.tmp / "gs"))
        w = AddServerWizard(self.app, self.theme, GAME_PRESETS, lambda sid: None, lambda: None)

        def pump():
            for _ in range(10):
                self.app.update()
        try:
            pump()
            w.show_details("Valheim")
            pump()
            self.assertEqual([f["kind"] for f in w._ask], ["name", "password"])
            self.assertIn("3  In the game", w.steps_lbl.cget("text"))
            self.assertIn("4  Review & install", w.steps_lbl.cget("text"))
            w.name_var.set("Vikings")
            good = w.base_var.get()
            w.base_var.set("GameServers")                       # relative: refused, says why
            w._details_next()
            pump()
            self.assertIn("full folder path", w.err_lbl.cget("text"))
            w.base_var.set(good)
            w._details_next()
            pump()
            keys = {f["kind"]: f["key"] for f in w._ask}
            self.assertEqual(w._ask_vars[keys["name"]].get(), "Vikings")          # starts as the server's name
            self.assertGreaterEqual(len(w._ask_vars[keys["password"]].get()), 5)  # a password is suggested
            w._ask_vars[keys["password"]].set("abc")
            w._game_settings_next()
            pump()
            self.assertIn("5 characters", w.ask_err.cget("text"))                 # stays here, says why
            w._ask_vars[keys["password"]].set("cedar-otter42")
            w._game_settings_next()
            pump()
            self.assertIn("Ready to create", w.header.cget("text"))
            self.assertEqual(w._first_text(), 'name "Vikings", password set')     # the password isn't shown
            entry = w._save_entry()
            self.assertIn("-password cedar-otter42", self.mgr.get_server(entry["id"])["launchArgs"])
            w.show_details("ARK: Survival Ascended")                               # nothing proven: 3 steps
            pump()
            self.assertEqual(w._ask, [])
            self.assertNotIn("In the game", w.steps_lbl.cget("text"))
            self.assertIn("3  Review & install", w.steps_lbl.cget("text"))
        finally:
            w.destroy()
            pump()

    def test_settings_style_windows(self):
        from ui.nightly_dialog import open_nightly_dialog
        from ui.watchdog_dialog import open_watchdog_dialog
        from ui.status_page_dialog import open_status_page_dialog
        from ui.alerts_settings import open_alerts_dialog
        self.assertTrue(self._open(open_nightly_dialog, self.app, self.theme))
        self.assertTrue(self._open(open_watchdog_dialog, self.app, self.theme))
        self.assertTrue(self._open(open_status_page_dialog, self.app, self.theme))
        self._open(open_alerts_dialog, self.app, self.theme)

    def test_alerts_window_saves_phone_and_other_addresses(self):
        from unittest import mock
        from ui.alerts_settings import open_alerts_dialog
        before = set(self.app.winfo_children())
        try:
            open_alerts_dialog(self.app, self.theme)
            for _ in range(10):
                self.app.update()
            dlg = [w for w in self.app.winfo_children() if w not in before][0]
            ws = []

            def walk(w):
                for c in w.winfo_children():
                    ws.append(c)
                    walk(c)
            walk(dlg)
            box = [w for w in ws if isinstance(w, ctk.CTkTextbox)][0]
            save = [b for b in ws if isinstance(b, ctk.CTkButton) and b.cget("text") == "Save"][0]
            box.insert("1.0", "http://example.com/hook")
            with mock.patch("tkinter.messagebox.showerror") as err:
                save.invoke()
            self.assertTrue(err.called)
            self.assertIn("https", err.call_args[0][1])
            self.assertTrue(dlg.winfo_exists())                       # nothing saved, window stays open
            box.delete("1.0", "end")
            box.insert("1.0", "https://ntfy.sh/tofu-test-topic")
            save.invoke()
            self.assertEqual(self.mgr.get_setting("alert_push_urls"), "https://ntfy.sh/tofu-test-topic")
        finally:
            for w in self.app.winfo_children():
                if w not in before:
                    w.destroy()
            self.mgr.set_setting("alert_push_urls", "")

    def test_alerts_window_saves_email_and_keeps_the_password_hidden(self):
        from unittest import mock
        from ui.alerts_settings import open_alerts_dialog
        before = set(self.app.winfo_children())
        keys = ("alert_email_to", "alert_smtp_host", "alert_smtp_port", "alert_smtp_user",
                "alert_smtp_password", "alert_smtp_from", "alert_smtp_security")
        try:
            open_alerts_dialog(self.app, self.theme)
            for _ in range(10):
                self.app.update()
            dlg = [w for w in self.app.winfo_children() if w not in before][0]
            ws = []

            def walk(w):
                for c in w.winfo_children():
                    ws.append(c)
                    walk(c)
            walk(dlg)
            entries = {e.cget("placeholder_text"): e for e in ws if isinstance(e, ctk.CTkEntry)}
            save = [b for b in ws if isinstance(b, ctk.CTkButton) and b.cget("text") == "Save"][0]
            entries["you@example.com"].insert(0, "me@example.com")
            entries["smtp.gmail.com"].insert(0, "smtp gmail")
            entries["often your email address"].insert(0, "me@example.com")
            with mock.patch("tkinter.messagebox.showerror") as err:
                save.invoke()
            self.assertIn("mail server", err.call_args[0][1])
            self.assertTrue(dlg.winfo_exists())
            entries["smtp.gmail.com"].delete(0, "end")
            entries["smtp.gmail.com"].insert(0, "smtp.gmail.com")
            pw = [e for e in ws if isinstance(e, ctk.CTkEntry) and e.cget("show") == "*"
                  and e.cget("placeholder_text") == ""]
            pw[-1].insert(0, "app-pass-123")
            with mock.patch("tkinter.messagebox.showerror") as err:
                save.invoke()
            self.assertFalse(err.called)
            self.assertEqual(self.mgr.get_setting("alert_email_to"), "me@example.com")
            self.assertEqual(self.mgr.get_setting("alert_smtp_host"), "smtp.gmail.com")
            self.assertEqual(self.mgr.get_setting("alert_smtp_password"), "app-pass-123")
            self.assertEqual(self.mgr.get_setting("alert_smtp_security"), "starttls")
        finally:
            for w in self.app.winfo_children():
                if w not in before:
                    w.destroy()
            for k in keys:
                self.mgr.set_setting(k, "")

    def test_background_results_reach_any_window_on_the_ui_thread(self):
        import threading
        from ui import ui_thread
        top = ctk.CTkToplevel(self.app)
        gone = ctk.CTkToplevel(self.app)
        ran = []

        def work():
            top.after(0, lambda: ran.append(("top", threading.current_thread() is threading.main_thread())))
            gone.after(0, lambda: ran.append(("gone", True)))
            top.after(30, lambda: ran.append(("later", threading.current_thread() is threading.main_thread())))
            ui_thread.call(lambda: ran.append(("call", threading.current_thread() is threading.main_thread())))
        try:
            gone.destroy()
            t = threading.Thread(target=work)
            t.start()
            t.join()
            self.assertEqual(ran, [])                      # nothing touched Tk from the worker
            end = time.time() + 3
            while time.time() < end and len(ran) < 3:
                self.app.update()
                time.sleep(0.02)
            self.assertEqual(sorted(ran), [("call", True), ("later", True), ("top", True)])
        finally:
            top.destroy()

    def test_checkup_ports_ark(self):
        from ui.checkup_dialog import open_checkup_dialog
        from ui.ports_dialog import open_ports_dialog
        from ui.ark_window import open_ark_window
        self._open(open_checkup_dialog, self.app, self.theme)
        self._open(open_ports_dialog, self.app, self.theme)
        self._open(open_ark_window, self.app, self.theme, self.ark[0]["id"])

    def test_ark_world_loot_and_stacks_views(self):
        import time
        from core import ark_ini
        from ui.ark_window import open_ark_window
        inst = self.tmp / "ASA"
        (inst / ark_ini.REL).write_text(
            "[/script/shootergame.shootergamemode]\n" + self.T.Round9ArkTests.HAND + "\n")
        before = set(self.app.winfo_children())
        open_ark_window(self.app, self.theme, self.ark[0]["id"])
        new = [w for w in self.app.winfo_children() if w not in before]
        try:
            def find(w, kind):
                if isinstance(w, kind):
                    return w
                for c in w.winfo_children():
                    got = find(c, kind)
                    if got is not None:
                        return got
            seg = find(new[0], ctk.CTkSegmentedButton)
            for view in ("Loot", "Stacks", "Rules", "Health"):
                seg._command(view)
                for _ in range(30):
                    self.app.update()
                    time.sleep(0.01)
        finally:
            for w in new:
                w.destroy()
            self.app.update()

    def test_scheduled_tasks_window(self):
        from ui.schedules_window import open_schedules_window
        self.engine.api.process("schedules.set", {"server_id": "vs", "kind": "command", "new": True,
                                                  "config": {"mode": "daily", "times": ["03:00"], "days": [5],
                                                             "commands": ["/autosavenow"]}})
        self.assertTrue(self._open(open_schedules_window, self.app, self.theme, "vs", add_kind="restart"))

    def test_scheduled_tasks_list_fills_the_window_until_a_task_is_opened(self):
        from ui.schedules_window import open_schedules_window
        for kind in (None, "restart"):
            before = set(self.app.winfo_children())
            open_schedules_window(self.app, self.theme, "vs", add_kind=kind)
            for _ in range(20):
                self.app.update()
            win = [w for w in self.app.winfo_children() if w not in before][0]
            try:
                self.assertEqual(self._gaps(win), [])
            finally:
                win.destroy()
                self.app.update()

    def test_install_and_hytale(self):
        from ui.install_dialog import open_install_dialog
        self._open(open_install_dialog, self.app, self.theme, "hy")
        self._open(open_install_dialog, self.app, self.theme, "vs")

    def test_mod_browser_and_mods_panel(self):
        from ui.mod_browser import ModBrowser
        from ui.mods_tab import ModsPanel

        class Mods:
            def search(self, sid, text, sort=None):
                return [{"id": "carryon", "name": "Carry On", "downloads": 5, "summary": "x"}]

            def details(self, sid, mid):
                return {"blocks": [{"t": "h", "text": "Hi"}, {"t": "p", "text": "Text"}], "versions": [],
                        "links": [("Wiki", "https://example.com")]}

        b = ModBrowser(self.app, self.theme, Mods(), "vs")
        for _ in range(30):
            self.app.update()
        b.open_mod({"id": "carryon", "name": "Carry On"})
        for _ in range(30):
            self.app.update()
        b.destroy()
        frame = ctk.CTkFrame(self.app)
        p = ModsPanel(frame, self.theme, self.app)
        p.sid = "vs"
        p._render("vs", p.mods.list("vs"), None, False)
        self.app.update()
        # an empty list says so inside the list, and Update all has nothing to do
        p._render("vs", {"caps": {"add": True, "update": True}, "mods": [], "hint": "Loader missing.",
                         "setup": [{"action": "x", "label": "Install loader"}]}, None, False)
        self.app.update()
        texts = [w.cget("text") for w in p.list.winfo_children() if hasattr(w, "cget")]
        self.assertIn("No mods yet. Paste one above and press Install.", texts)
        self.assertIn("Loader missing.", texts)
        self.assertIn("Install loader", texts)
        self.assertEqual(p.banner.cget("text"), "")
        self.assertFalse(p.banner.winfo_manager())            # an empty line takes no room
        self.assertFalse(p.status.winfo_manager())
        self.assertEqual(p.btn_update_all.cget("state"), "disabled")
        self.assertEqual(p.btn_check.cget("state"), "disabled")
        frame.destroy()

    def test_bring_here_and_restore_windows(self):
        import json, shutil, tempfile
        from ui.bring_here_dialog import BringHereWindow
        from ui.restore_dialog import pick_backup
        mirror = Path(tempfile.mkdtemp()) / "copies"
        (mirror / "old1").mkdir(parents=True)
        z = self.mgr.backup_server_world("vs")["zip_path"]
        shutil.copy(z, mirror / "old1" / Path(z).name)
        (mirror / "old1" / "server.json").write_text(json.dumps({"id": "old1", "name": "Old world",
                                                                 "type": "vintage-story"}))
        self.mgr.set_setting("backup_mirror_dir", str(mirror))
        try:
            w = BringHereWindow(self.app, self.theme)
            import time as _t
            end = _t.time() + 5
            while "old1" not in w.checks and _t.time() < end:     # its scan starts 50 ms after it opens
                self.app.update()
                _t.sleep(0.01)
            self.assertIn("old1", w.checks)
            w.destroy()
        finally:
            self.mgr.set_setting("backup_mirror_dir", "")
        self.app.after(300, lambda: [c.destroy() for c in self.app.winfo_children()
                                     if isinstance(c, ctk.CTkToplevel)])
        self.assertIsNone(pick_backup(self.app, self.theme, self.mgr.list_server_backups("vs"), None))

    def test_bring_here_looks_in_the_folder_off_the_window_thread(self):
        import threading
        from unittest import mock
        from core import bring_here
        from ui.bring_here_dialog import BringHereWindow
        seen = []
        gate = threading.Event()

        def slow(mgr, folder=None, timeout=15.0):
            seen.append(threading.current_thread() is threading.main_thread())
            gate.wait(5)
            return {"servers": []}
        self.mgr.set_setting("backup_mirror_dir", "/nowhere/asleep")
        try:
            with mock.patch.object(bring_here, "scan", side_effect=slow):
                w = BringHereWindow(self.app, self.theme)
                import time as _t
                end = _t.time() + 5
                while not seen and _t.time() < end:
                    self.app.update()
                    _t.sleep(0.01)
                self.assertEqual(seen, [False], "the folder was read on the window thread")
                self.assertIn("Looking in", w.status.cget("text"))
                gate.set()
                end = _t.time() + 5
                while "No server backups" not in w.status.cget("text") and _t.time() < end:
                    self.app.update()
                    _t.sleep(0.01)
                self.assertIn("No server backups", w.status.cget("text"))
                w.destroy()
        finally:
            gate.set()
            self.mgr.set_setting("backup_mirror_dir", "")

    def test_first_run_backup_folder_test_runs_off_the_window_thread(self):
        import threading
        from unittest import mock
        from ui.first_run import FirstRunWindow
        done = self.mgr.get_setting("setup_done")
        seen = []
        gate = threading.Event()

        def slow(target=None, timeout=None):
            seen.append(threading.current_thread() is threading.main_thread())
            gate.wait(5)
            return {"ok": False, "error": "asleep"}
        w = FirstRunWindow(self.app, self.theme)
        try:
            w.page = w.PAGES.index("backups")
            w.show()
            w.mirror_var.set("/nowhere/asleep")
            labels = lambda: [c for r in w.body.winfo_children() for c in r.winfo_children()
                              if isinstance(c, ctk.CTkLabel)]
            btn = [c for r in w.body.winfo_children() for c in r.winfo_children()
                   if isinstance(c, ctk.CTkButton) and c.cget("text") == "Test"][0]
            with mock.patch.object(self.mgr, "test_mirror", side_effect=slow):
                btn.invoke()
                import time as _t
                end = _t.time() + 5
                while not seen and _t.time() < end:
                    self.app.update()
                    _t.sleep(0.01)
                self.assertEqual(seen, [False], "the folder was tested on the window thread")
                self.assertTrue(any("Checking" in l.cget("text") for l in labels()))
                gate.set()
                end = _t.time() + 5
                while not any("Can't write" in l.cget("text") for l in labels()) and _t.time() < end:
                    self.app.update()
                    _t.sleep(0.01)
                self.assertTrue(any("Can't write there: asleep" in l.cget("text") for l in labels()))
        finally:
            gate.set()
            w.destroy()
            self.mgr.set_setting("setup_done", done)

    def test_first_run_and_discord_bot(self):
        from ui.first_run import FirstRunWindow
        from ui.discord_bot_dialog import open_discord_bot_dialog
        done = self.mgr.get_setting("setup_done")
        w = FirstRunWindow(self.app, self.theme)
        try:
            for name in w.PAGES[:-1]:
                for _ in range(10):
                    self.app.update()
                w.page += 1
                w.show()
            for _ in range(10):
                self.app.update()
        finally:
            w.destroy()
            self.mgr.set_setting("setup_done", done)
        self._open(open_discord_bot_dialog, self.app, self.theme)

    def test_first_run_checks_start_with_windows(self):
        from ui.first_run import FirstRunWindow
        from core import boot_task
        from unittest import mock
        done = self.mgr.get_setting("setup_done")
        w = FirstRunWindow(self.app, self.theme)
        try:
            for ok, want in ((False, "wasn't set up"), (True, "Tofu starts with Windows")):
                w.summary = ["Tofu starts with Windows"]
                w._boot_line, w._boot_pending = "Tofu starts with Windows", True
                with mock.patch.object(boot_task, "wait_installed", return_value=ok):
                    w.page = w.PAGES.index("finish")
                    w.show()
                    texts = []
                    for _ in range(100):
                        self.app.update()
                        texts = [c.cget("text") for c in w.body.winfo_children() if isinstance(c, ctk.CTkLabel)]
                        if any(want in x for x in texts):
                            break
                        time.sleep(0.02)
                self.assertTrue(any(want in x for x in texts), texts)
                self.assertFalse(w._boot_pending)
        finally:
            w.destroy()
            self.mgr.set_setting("setup_done", done)

    def test_slow_watchdog_start_doesnt_run_servers_here_too(self):
        import app as app_mod
        from unittest import mock
        calls = []
        fake = types.SimpleNamespace(
            manager=types.SimpleNamespace(get_setting=lambda k, d=None: d, agent_available=lambda: False,
                                          _agent_checked=0, config_path=self.mgr.config_path,
                                          adopt_running_servers=lambda: calls.append("adopt") or []),
            activity_tracker=None, _local_mode=None,
            _show_status=lambda m: calls.append(m), _spawn_agent=lambda: calls.append("spawn"),
            _auto_start_eligible_servers=lambda skip=(): calls.append("autostart"),
            _start_discord_here=lambda: calls.append("discord"),
            _watchdog_starting=lambda: True, _take_local_mode=lambda: True)
        with mock.patch.object(app_mod.time, "time", side_effect=[0, 100, 100]), \
                mock.patch.object(app_mod.time, "sleep", lambda s: None):
            app_mod.TofuApp._startup_engine(fake)
        self.assertNotIn("autostart", calls)
        self.assertNotIn("discord", calls)
        self.assertFalse(fake._local_mode)
        self.assertIn("still starting", calls[-1])
        calls.clear()
        fake._watchdog_starting = lambda: False            # no Watchdog at all: this window runs them
        with mock.patch.object(app_mod.time, "time", side_effect=[0, 100, 100]), \
                mock.patch.object(app_mod.time, "sleep", lambda s: None):
            app_mod.TofuApp._startup_engine(fake)
        self.assertIn("autostart", calls)
        self.assertTrue(fake._local_mode)
        calls.clear()
        fake._take_local_mode = lambda: False              # another window already runs them
        with mock.patch.object(app_mod.time, "time", side_effect=[0, 100, 100]), \
                mock.patch.object(app_mod.time, "sleep", lambda s: None):
            app_mod.TofuApp._startup_engine(fake)
        self.assertNotIn("autostart", calls)
        self.assertNotIn("discord", calls)
        self.assertFalse(fake._local_mode)
        self.assertIn("Another Tofu window", calls[-1])

    def test_players_window(self):
        from ui.players_dialog import PlayersWindow
        w = PlayersWindow(self.app, self.theme, self.ark[0]["id"])
        for _ in range(40):
            self.app.update()
        self.assertEqual(self._gaps(w), [])         # nobody online: no blank row under the list
        w.tab = "admin"
        if w.info and w.info.get("supported"):
            w._render()
        self.app.update()
        w.destroy()

    def test_players_window_kicks_an_online_ark_player_by_id(self):
        from ui.players_dialog import PlayersWindow
        from unittest import mock
        from core import player_kick
        sid = self.ark[0]["id"]
        eos = "0002a1b2c3d4e5f60718293a4b5c6d7e"
        statuses = [{"id": sid, "players": [{"name": "Bob", "id": eos}, {"name": "NoId"}]}]
        calls = []
        with mock.patch.object(self.app.manager, "get_all_statuses", lambda *a, **k: statuses), \
                mock.patch.object(player_kick, "kick", lambda mgr, s, **kw: calls.append((s, kw)) or {"text": "ok"}), \
                mock.patch("tkinter.messagebox.askyesno", lambda *a, **k: True):
            w = PlayersWindow(self.app, self.theme, sid)
            import time as _time
            for _ in range(250):                       # the list loads on a thread: wait for it
                self.app.update()
                if getattr(w, "info", None):
                    break
                _time.sleep(0.02)
            self.app.update()
            kicks = [b for b in self._all_widgets(w) if isinstance(b, ctk.CTkButton) and b.cget("text") == "Kick"]
            self.assertEqual(len(kicks), 1)            # the player without an ID can't be kicked yet
            kicks[0].invoke()
            for _ in range(40):
                self.app.update()
                if calls:
                    break
            self.assertEqual(calls[0][0], sid)
            self.assertEqual((calls[0][1]["name"], calls[0][1]["pid"]), ("Bob", eos))
            w.destroy()

    def _all_widgets(self, w):
        out = [w]
        for c in w.winfo_children():
            out += self._all_widgets(c)
        return out

    def test_update_dialog(self):
        from ui.update_dialog import open_update_dialog
        info = {"current": "1.0.0", "latest": "1.1.0", "newer": True, "notes": "New things",
                "page": "https://github.com/x/y/releases/tag/v1.1.0"}
        self._open(open_update_dialog, self.app, self.theme, info)

    def test_linked_pcs_windows(self):
        from ui.linked_pcs_dialog import open_linked_pcs_dialog
        from ui.remote_server_window import RemoteServerWindow
        from ui.home import HomeView
        self._open(open_linked_pcs_dialog, self.app, self.theme)
        w = RemoteServerWindow(self.app, self.theme, "@gamebox/vh")      # not linked: shows errors, no crash
        for _ in range(10):
            self.app.update()
        w._close()
        frame = ctk.CTkFrame(self.app)
        h = HomeView(frame, self.theme, lambda *a: None, lambda *a: None, lambda: None, {}, lambda s: None)
        h.refresh([{"id": "@gamebox/vh", "name": "Valheim", "game": "Valheim", "remote": True, "pcName": "GAMEBOX",
                    "state": "unreachable", "isRunning": False}])
        self.app.update()
        frame.destroy()

    def test_overview_says_it_is_checking_until_the_first_status(self):
        from ui.server_overview import ServerOverview, LOADING
        from ui.home import backup_text
        frame = ctk.CTkFrame(self.app)
        ov = ServerOverview(frame, self.theme, lambda a: None, lambda k: None, [("Mods", lambda: None)])
        ov.pack(fill="both", expand=True)
        self.app.update()
        self.assertEqual(ov.state_lbl.cget("text"), LOADING)           # never a bare dot
        self.assertEqual(ov.play_lbl.cget("text"), LOADING)
        self.assertTrue(ov.wait_lbl.winfo_ismapped())
        ov.show_status({"state": "stopped"})
        ov.show_items([{"key": "installed", "state": "done", "title": "Game installed", "detail": "Ready"}])
        self.app.update()
        self.assertIsNone(ov.wait_lbl)
        self.assertEqual(ov.state_lbl.cget("text"), "Off")
        self.assertEqual(ov.play_lbl.cget("text"), "The server is off.")
        frame.destroy()
        self.assertEqual(backup_text(None), "no backup yet")
        self.assertTrue(backup_text(1).startswith("last backup "))

    def test_settings_tab_big_file(self):
        """A file with hundreds of settings opens without freezing (fields are built in batches)."""
        import time as _t
        from ui.settings_tab import SettingsPanel
        frame = ctk.CTkFrame(self.app)
        tab = SettingsPanel(frame, self.theme, self.app)
        fields = [{"id": "f%d" % i, "key": "Setting%d" % i, "label": "Setting %d" % i, "type": "text",
                   "value": str(i)} for i in range(600)]
        tab.form = {"file": "x", "path": "x.ini", "groups": [{"name": "All", "fields": fields}]}
        tab.open_groups = {"All"}
        start = _t.time()
        tab._render()
        self.assertLess(_t.time() - start, 2.0)          # the window isn't blocked while it fills in
        for _ in range(60):
            self.app.update()
        self.assertTrue(tab.scroll.winfo_children())
        frame.destroy()

    def test_essentials_password_can_be_removed(self):
        """A set password has a Remove tick; ticking it sends a clear, a blank box keeps it."""
        from ui.quick_settings_tab import QuickSettingsPanel
        frame = ctk.CTkFrame(self.app)
        tab = QuickSettingsPanel(frame, self.theme, self.app)
        tab.sid = "vs"
        tab._render("vs", {"supported": True, "note": "", "fields": [
            {"key": "pw", "label": "Server password", "type": "password", "value": "", "has_value": True},
            {"key": "name", "label": "Server name", "type": "text", "value": "VS"}]}, None)
        self.app.update()
        self.assertEqual(set(tab.clears), {"pw"})
        self.assertEqual(tab._dirty(), {})
        tab.clears["pw"].set(True)
        tab._changed()
        self.assertEqual(tab._dirty(), {"pw": "", "pw__clear": "1"})
        self.assertEqual(tab.status.cget("text"), "1 unsaved change")
        frame.destroy()

    def test_all_settings_hides_its_bar_when_there_is_nothing_to_show(self):
        from ui.settings_tab import SettingsPanel
        frame = ctk.CTkFrame(self.app)
        tab = SettingsPanel(frame, self.theme, self.app)
        tab.sid = "vs"
        tab._got_files("vs", [], None)
        self.assertFalse(tab.all_bar.winfo_manager())
        self.assertFalse(tab.scroll._parent_frame.winfo_manager())          # no big empty box either
        self.assertIn("didn't find any settings files", tab.all_note.cget("text"))
        tab._got_files("vs", [{"id": "a", "path": "a.bin", "label": "a", "exists": True}], None)
        self.assertTrue(tab.all_bar.winfo_manager())          # Edit as text still reachable
        self.assertIn("Edit as text", tab.all_note.cget("text"))
        tab._got_files("vs", [{"id": "a", "path": "a.ini", "label": "a", "exists": True, "format": "ini"}], None)
        self.assertTrue(tab.scroll._parent_frame.winfo_manager())   # the form area comes back
        # a file the game hasn't written yet opens on the settings Tofu knows for it
        tab._got_form("vs", {"path": "a.ini", "groups": [], "suggestions": [
            {"id": "s1", "key": "Rate", "label": "Rate", "type": "text", "value": ""}]}, None)
        self.assertEqual(tab.open_groups, {"More settings this game understands"})
        frame.destroy()

    def test_console_says_why_it_is_empty(self):
        from ui.console import LiveConsole, CMD_OFF_HINT, CMD_HINT
        c = LiveConsole(self.app, self.theme, lambda sid: None, lambda sid, cmd: None, self.app.after)
        c.pack()
        try:
            self.app.update()
            self.assertIn("Nothing here yet", c.empty_lbl.cget("text"))
            self.assertTrue(c.empty_lbl.place_info())
            c.server_id = "vs"
            c._receive("vs", ["hello", "world"], False)
            self.assertFalse(c.empty_lbl.place_info())         # gone once there's output
            c.filter_var.set("zzz")
            self.app.update()
            self.assertEqual(c.empty_lbl.cget("text"), "No lines match the filter.")
            c.filter_var.set("")
            self.app.update()
            self.assertFalse(c.empty_lbl.place_info())
            c.set_console_enabled(False)
            self.assertEqual(c.cmd_entry.cget("placeholder_text"), CMD_OFF_HINT)
            c.set_console_enabled(False, running=True, why="Turn on RCON to send commands.")
            self.assertEqual(c.cmd_entry.cget("placeholder_text"), "Turn on RCON to send commands.")
            c.set_console_enabled(True, running=True)
            self.assertEqual(c.cmd_entry.cget("placeholder_text"), CMD_HINT)
        finally:
            c.destroy()

    def test_history_chart_with_no_data_draws_no_value_lines(self):
        import time as _t
        from ui.history import Chart
        ch = Chart(self.app, self.theme, "CPU", lambda v: "%d%%" % v)
        ch.pack()
        try:
            self.app.update()
            now = _t.time()
            ch.set_data([], now - 3600, now, 60, note="No data yet")
            texts = [ch.itemcget(i, "text") for i in ch.find_all() if ch.type(i) == "text"]
            self.assertEqual(len([i for i in ch.find_all() if ch.type(i) == "line"]), 1)   # baseline only
            self.assertNotIn("0%", texts)
            self.assertIn("No data yet", texts)
            ch.set_data([(now - 120, 10.0), (now - 60, 20.0)], now - 3600, now, 60)
            self.assertGreaterEqual(len([i for i in ch.find_all() if ch.type(i) == "line"]), 4)
        finally:
            ch.destroy()

    def test_logs_tab_size_buttons_and_empty_log(self):
        import time as _t
        import app as app_mod
        frame = ctk.CTkFrame(self.app)
        try:
            app_mod.TofuApp._build_logs_tab(self.app, frame)
            self.app.selected_server_id = "vs"
            self.assertEqual(self.app.log_lines_var.get(), "100")
            self.app.log_lines_var.set("500")

            class Now:                       # the test app has no thread-safe after(): read in place
                def __init__(self, target, daemon=None):
                    self.target = target

                def start(self):
                    self.target()
            from unittest import mock
            with mock.patch.object(app_mod.threading, "Thread", Now):
                app_mod.TofuApp.load_logs(self.app)
            end = _t.time() + 5
            while not self.app.log_text.get("1.0", "end").strip() and _t.time() < end:
                self.app.update()
                _t.sleep(0.01)
            self.assertIn("Nothing logged for this server yet", self.app.log_text.get("1.0", "end"))
        finally:
            frame.destroy()
            self.app.selected_server_id = None

    def test_hints_show_in_empty_boxes_tied_to_a_variable(self):
        var = ctk.StringVar(value="")
        e = ctk.CTkEntry(self.app, textvariable=var, placeholder_text="e.g. 30")
        e.pack()
        try:
            for _ in range(5):
                self.app.update()
            hint = e._tofu_hint
            self.assertEqual(hint.label.cget("text"), "e.g. 30")
            self.assertTrue(hint.label.place_info())          # placed over the empty box
            self.assertEqual(var.get(), "")                  # the hint never goes into the box's value
            var.set("12")
            self.app.update()
            self.assertFalse(hint.label.place_info())
            var.set("")
            self.app.update()
            self.assertTrue(hint.label.place_info())
            e.configure(placeholder_text="none")
            self.assertEqual(hint.label.cget("text"), "none")
        finally:
            e.destroy()

    def test_edit_server_form_keeps_save_on_screen(self):
        import app as app_mod
        srv = {"id": "vs", "name": "VS", "type": "vintage-story", "directory": str(self.tmp / "vs"),
               "launchArgs": "", "memLimitMB": 8000}
        before = set(self.app.winfo_children())
        app_mod.ServerFormMixin._open_server_form(self.app, "Edit Server", srv, "Save")
        for _ in range(20):
            self.app.update()
        dlg = [w for w in self.app.winfo_children() if w not in before][0]
        try:
            buttons = []

            def walk(w):
                for c in w.winfo_children():
                    if isinstance(c, ctk.CTkButton):
                        buttons.append(c)
                    walk(c)
            walk(dlg)
            save = [b for b in buttons if b.cget("text") == "Save"][0]
            row = save.master
            slaves = dlg.pack_slaves()
            self.assertEqual(row.pack_info()["side"], "bottom")    # packed first, at the bottom: the form
            self.assertLess(slaves.index(row), len(slaves) - 1)     # above can't push it off the window
            more = [b for b in buttons if "options" in str(b.cget("text"))][0]
            self.assertIn("Fewer options", more.cget("text"))     # a RAM limit is set, so they show
        finally:
            dlg.destroy()

    def test_restore_runs_off_the_window_thread(self):
        import threading as _th
        from unittest import mock
        gate, started = _th.Event(), _th.Event()

        def slow_restore(sid, path):
            started.set()
            gate.wait(10)
            return {"restored": 3}
        import types as _types
        import app as app_mod
        T = app_mod.TofuApp
        for n in ("_run_bg", "_server_name", "_restore_pick"):
            setattr(self.app, n, _types.MethodType(getattr(T, n), self.app))
        self.addCleanup(lambda: [self.app.__dict__.pop(n, None)
                                 for n in ("_run_bg", "_server_name", "_restoring", "_restore_pick")])
        self.app.selected_server_id = "vs"
        restore = _types.MethodType(T.restore_backup, self.app)
        close = _types.MethodType(T.on_close, self.app)
        looked = []

        def slow_mirror(sid, timeout=8.0):
            looked.append(_th.current_thread() is _th.main_thread())
            time.sleep(0.5)                             # a NAS waking up
            return []
        with mock.patch.object(self.mgr, "list_server_backups", return_value=[{"path": str(self.tmp / "b.zip")}]), \
                mock.patch.object(self.mgr, "_mirror_backups", side_effect=slow_mirror), \
                mock.patch("ui.restore_dialog.pick_backup", return_value=str(self.tmp / "b.zip")), \
                mock.patch("core.backup_check.summary", return_value={}), \
                mock.patch.object(self.mgr, "restore_server_world", side_effect=slow_restore), \
                mock.patch("tkinter.messagebox.askyesno", return_value=True) as ask, \
                mock.patch("tkinter.messagebox.showinfo") as info, \
                mock.patch("tkinter.messagebox.showerror") as err, \
                mock.patch("tkinter.messagebox.showwarning") as warn:
            t0 = time.time()
            restore()
            self.assertLess(time.time() - t0, 0.4)                 # the backup folders are read elsewhere
            end = time.time() + 5
            while not started.is_set() and time.time() < end:
                self.app.update()
                time.sleep(0.02)
            self.assertEqual(looked, [False], "the second backup folder was read on the window thread")
            self.assertTrue(started.wait(5), (err.call_args, warn.call_args, ask.call_args))
            self.assertTrue(self.app._restoring)
            ask.reset_mock()
            ask.return_value = False
            close()                                      # warns, and stays open on "no"
            self.assertTrue(ask.called)
            self.assertTrue(self.app.winfo_exists())
            gate.set()
            for _ in range(50):
                self.app.update()
                time.sleep(0.02)
                if info.called:
                    break
            self.assertTrue(info.called)
            self.assertFalse(self.app._restoring)

    def test_stop_then_close_keeps_the_window_answering(self):
        import threading as _th
        import types as _types
        from unittest import mock
        import app as app_mod
        T = app_mod.TofuApp
        for n in ("_finish_close", "_server_name"):
            setattr(self.app, n, _types.MethodType(getattr(T, n), self.app))
        self.addCleanup(lambda: [self.app.__dict__.pop(n, None) for n in ("_finish_close", "_server_name",
                                                                         "_closing")])
        close = _types.MethodType(T.on_close, self.app)
        gate = _th.Event()
        where = []

        def slow_shutdown():
            where.append(_th.current_thread() is _th.main_thread())
            gate.wait(5)
            return []
        procs = {"vs": _types.SimpleNamespace(is_alive=True)}
        with mock.patch.object(self.mgr, "processes", procs), \
                mock.patch.object(self.mgr, "shutdown", side_effect=slow_shutdown), \
                mock.patch("tkinter.messagebox.askyesnocancel", return_value=True), \
                mock.patch.object(self.app, "destroy") as destroy:
            t0 = time.time()
            close()
            self.assertLess(time.time() - t0, 1)
            for _ in range(20):
                self.app.update()
                time.sleep(0.01)
            self.assertEqual(where, [False], "servers were stopped on the window thread")
            self.assertFalse(destroy.called)
            close()                                      # pressing X again doesn't stop twice
            self.assertEqual(len(where), 1)
            gate.set()
            end = time.time() + 5
            while not destroy.called and time.time() < end:
                self.app.update()
                time.sleep(0.02)
            self.assertTrue(destroy.called)

    def test_server_list_refresh_does_not_wait_for_a_sleeping_drive(self):
        import threading as _th
        import types as _types
        from unittest import mock
        import app as app_mod
        T = app_mod.TofuApp
        for n in ("refresh_servers", "_take_refresh"):
            setattr(self.app, n, _types.MethodType(getattr(T, n), self.app))
        shown, calls = [], []
        self.app.server_tree = object()
        self.app._apply_statuses = lambda st, summary=None: shown.append(st)
        self.addCleanup(lambda: [self.app.__dict__.pop(n, None) for n in (
            "refresh_servers", "_take_refresh", "server_tree", "_apply_statuses", "_refresh_slow",
            "_refresh_again")])
        gate = _th.Event()

        def slow():
            calls.append(1)
            if len(calls) == 1:
                gate.wait(5)                       # a server folder on a NAS that is asleep
            return [{"id": "vs", "n": len(calls)}]
        with mock.patch.object(self.mgr, "get_all_statuses", side_effect=slow):
            t0 = time.time()
            self.app.refresh_servers()
            self.app.refresh_servers()             # more clicks meanwhile: no pile of slow reads
            self.app.refresh_servers()
            self.assertLess(time.time() - t0, 1.5)
            self.assertEqual(len(calls), 1)
            self.assertEqual(shown, [])
            gate.set()
            end = time.time() + 5
            while len(shown) < 2 and time.time() < end:
                self.app.update()
                time.sleep(0.02)
        self.assertEqual([s[0]["n"] for s in shown], [1, 2])      # the late answer, then one fresh read
        with mock.patch.object(self.mgr, "get_all_statuses", return_value=[{"id": "vs", "n": 9}]):
            self.app.refresh_servers()
        self.assertEqual(shown[-1][0]["n"], 9)                    # a quick answer shows at once

    def test_add_server_form_adds_an_installed_server_where_it_is(self):
        import app as app_mod
        from unittest import mock
        root = self.tmp / "installed valheim"
        root.mkdir()
        (root / "valheim_server.exe").touch()
        (root / "start.bat").write_text('valheim_server -name "Mine" -world "MyWorld" -port 2490\n')
        ids_before = {s["id"] for s in self.mgr.load_servers()}
        before = set(self.app.winfo_children())
        try:
            with mock.patch("tkinter.messagebox.showwarning"), mock.patch("tkinter.messagebox.showerror"), \
                    mock.patch("tkinter.messagebox.showinfo"):
                app_mod.ServerFormMixin._open_server_form(
                    self.app, "Add New Server", {"name": "Installed one", "type": "steamcmd", "appId": "896660",
                                                 "directory": str(root),
                                                 "executable": str(root / "valheim_server.exe")}, "Add Server")
                for _ in range(10):
                    self.app.update()
                dlg = [w for w in self.app.winfo_children() if w not in before][0]
                ws = [dlg]
                for w in ws:
                    ws.extend(w.winfo_children())
                [b for b in ws if isinstance(b, ctk.CTkButton) and b.cget("text") == "Add Server"][0].invoke()
                for _ in range(5):
                    self.app.update()
            new = [s for s in self.mgr.load_servers() if s["id"] not in ids_before]
            self.assertEqual(len(new), 1)
            self.assertEqual(os.path.normcase(new[0]["directory"]), os.path.normcase(str(root)))
            self.assertIn('-world "MyWorld"', new[0]["launchArgs"])
            self.assertEqual(new[0]["port"], 2490)
        finally:
            for w in self.app.winfo_children():
                if w not in before:
                    w.destroy()
            self.mgr.save_servers([s for s in self.mgr.load_servers() if s["id"] in ids_before])

    def test_add_server_form_gives_a_new_folder_and_vs_data_of_its_own(self):
        import app as app_mod
        from unittest import mock
        root = self.tmp / "addroot"
        (root / "VS dup").mkdir(parents=True, exist_ok=True)
        old = {"id": "vsold", "name": "VS dup", "type": "vintage-story", "directory": str(root / "VS dup"),
               "launchArgs": ""}
        self.mgr.save_servers(self.mgr.load_servers() + [old])
        ids_before = {s["id"] for s in self.mgr.load_servers()}
        before = set(self.app.winfo_children())
        try:
            with mock.patch("tkinter.messagebox.showwarning"), mock.patch("tkinter.messagebox.showerror"):
                app_mod.ServerFormMixin._open_server_form(
                    self.app, "Add New Server", {"name": "VS dup.", "type": "vintage-story",
                                                 "directory": str(root)}, "Add Server")
                for _ in range(10):
                    self.app.update()
                dlg = [w for w in self.app.winfo_children() if w not in before][0]
                ws = []

                def walk(w):
                    for c in w.winfo_children():
                        ws.append(c)
                        walk(c)
                walk(dlg)
                [b for b in ws if isinstance(b, ctk.CTkButton) and b.cget("text") == "Add Server"][0].invoke()
                for _ in range(5):
                    self.app.update()
            new = [s for s in self.mgr.load_servers() if s["id"] not in ids_before]
            self.assertEqual(len(new), 1)
            self.assertNotEqual(os.path.normcase(new[0]["directory"]), os.path.normcase(old["directory"]))
            self.assertIn("--dataPath", new[0]["launchArgs"])
        finally:
            for w in self.app.winfo_children():
                if w not in before:
                    w.destroy()
            self.mgr.save_servers([s for s in self.mgr.load_servers() if s["id"] in ids_before
                                   and s["id"] != "vsold"])

    def test_edit_server_game_port_moves_the_game(self):
        import app as app_mod
        from unittest import mock
        d = self.tmp / "vh94"
        d.mkdir(exist_ok=True)
        srv = {"id": "vh94", "name": "Port test", "type": "steamcmd", "appId": "896660", "directory": str(d),
               "executable": str(d / "x.exe"), "launchArgs": "-name x -port 2456", "port": 2456}
        self.mgr.save_servers(self.mgr.load_servers() + [srv])
        before = set(self.app.winfo_children())
        try:
            with mock.patch("tkinter.messagebox.showwarning"), mock.patch("tkinter.messagebox.showerror"):
                app_mod.ServerFormMixin._open_server_form(self.app, "Edit Server", dict(srv), "Save")
                for _ in range(10):
                    self.app.update()
                dlg = [w for w in self.app.winfo_children() if w not in before][0]
                ws = []

                def walk(w):
                    for c in w.winfo_children():
                        ws.append(c)
                        walk(c)
                walk(dlg)
                port = [e for e in ws if isinstance(e, ctk.CTkEntry) and e.get() == "2456"][0]
                port.delete(0, "end")
                port.insert(0, "2600")
                [b for b in ws if isinstance(b, ctk.CTkButton) and b.cget("text") == "Save"][0].invoke()
                for _ in range(5):
                    self.app.update()
            saved = self.mgr.get_server("vh94")
            self.assertIn("-port 2600", saved["launchArgs"])
        finally:
            for w in self.app.winfo_children():
                if w not in before:
                    w.destroy()
            self.mgr.save_servers([s for s in self.mgr.load_servers() if s["id"] != "vh94"])

    def test_edit_server_save_keeps_changes_made_meanwhile(self):
        import app as app_mod
        from unittest import mock
        d = self.tmp / "es80"
        d.mkdir(exist_ok=True)
        srv = {"id": "es80", "name": "Edit test", "type": "steamcmd", "appId": "294420", "directory": str(d),
               "executable": str(d / "x.exe"), "launchArgs": "-port 1", "port": 26900}
        self.mgr.save_servers(self.mgr.load_servers() + [srv])
        before = set(self.app.winfo_children())
        with mock.patch("tkinter.messagebox.showwarning"), mock.patch("tkinter.messagebox.showerror"):
            app_mod.ServerFormMixin._open_server_form(self.app, "Edit Server", dict(srv), "Save")
            for _ in range(10):
                self.app.update()
            dlg = [w for w in self.app.winfo_children() if w not in before][0]
            # the web panel changes the launch options while the window is open
            servers = self.mgr.load_servers()
            for s in servers:
                if s["id"] == "es80":
                    s["launchArgs"] = "-port 1 -quiet"
                    s["mods"] = ["123"]
            self.mgr.save_servers(servers)
            ws = []

            def walk(w):
                for c in w.winfo_children():
                    ws.append(c)
                    walk(c)
            walk(dlg)
            name = [e for e in ws if isinstance(e, ctk.CTkEntry) and e.get() == "Edit test"][0]
            name.delete(0, "end")
            name.insert(0, "Edit test 2")
            [b for b in ws if isinstance(b, ctk.CTkButton) and b.cget("text") == "Save"][0].invoke()
            for _ in range(5):
                self.app.update()
        saved = self.mgr.get_server("es80")
        for w in self.app.winfo_children():
            if w not in before:
                w.destroy()
        self.mgr.save_servers([s for s in self.mgr.load_servers() if s["id"] != "es80"])
        self.assertEqual(saved["name"], "Edit test 2")               # the change made in the window
        self.assertEqual(saved["launchArgs"], "-port 1 -quiet")      # the web panel's change stays
        self.assertEqual(saved["mods"], ["123"])

    def test_edit_server_form_picks_a_steam_branch_from_a_list(self):
        import app as app_mod
        from unittest import mock
        from core import steam_branch
        d = self.tmp / "sd7"
        d.mkdir(exist_ok=True)
        srv = {"id": "sd7", "name": "7DTD test", "type": "steamcmd", "appId": "294420", "directory": str(d),
               "executable": str(d / "x.exe"), "launchArgs": ""}
        servers = self.mgr.load_servers()
        self.mgr.save_servers(servers + [srv])
        before = set(self.app.winfo_children())
        try:
            with mock.patch.object(self.mgr, "steam_branches",
                                   return_value=steam_branch.parse_branches(self.T.APP_INFO_SAMPLE)), \
                    mock.patch("tkinter.messagebox.showwarning"), mock.patch("tkinter.messagebox.showerror"):
                app_mod.ServerFormMixin._open_server_form(self.app, "Edit Server", dict(srv), "Save")
                for _ in range(20):
                    self.app.update()
                dlg = [w for w in self.app.winfo_children() if w not in before][0]
                ws = []

                def walk(w):
                    for c in w.winfo_children():
                        ws.append(c)
                        walk(c)
                walk(dlg)
                btn = lambda t: [b for b in ws if isinstance(b, ctk.CTkButton) and b.cget("text") == t][0]
                pw_entries = [e for e in ws if isinstance(e, ctk.CTkEntry) and e.cget("show")]
                self.assertTrue(pw_entries)
                self.assertFalse(pw_entries[0].winfo_manager())          # hidden until a locked branch
                btn("List versions").invoke()
                for _ in range(40):
                    self.app.update()
                    time.sleep(0.05)
                    pick = [m for m in ws if isinstance(m, ctk.CTkOptionMenu)][0]
                    if pick.winfo_manager():
                        break
                self.assertTrue(pick.winfo_manager())
                labels = pick.cget("values")
                self.assertEqual(labels[0], "Default (public)")
                devs = [x for x in labels if x.startswith("devs")][0]
                pick._command(devs)
                self.app.update()
                self.assertTrue(pw_entries[0].winfo_manager())           # devs needs a password
                pw_entries[0].delete(0, "end")
                pw_entries[0].insert(0, "s3cretpw")
                btn("Save").invoke()
                for _ in range(5):
                    self.app.update()
            saved = self.mgr.get_server("sd7")
            self.assertEqual(saved["steamBranch"], "devs")
            self.assertTrue(saved["steamBranchPassword"])
            self.assertNotIn("s3cretpw", saved["steamBranchPassword"])      # kept encrypted
            from core.secrets import unprotect
            self.assertEqual(unprotect(saved["steamBranchPassword"]), "s3cretpw")
        finally:
            for w in self.app.winfo_children():
                if w not in before:
                    w.destroy()
            self.mgr.save_servers([s for s in self.mgr.load_servers() if s["id"] != "sd7"])

    def test_app_module_imports(self):
        import app
        for name in ("_open_server_form", "show_settings_dialog", "show_ark_cluster_dialog", "install_game",
                     "bring_servers_here", "show_first_run", "show_discord_bot_dialog",
                     "show_players_dialog", "show_update_dialog",
                     "show_linked_pcs_dialog"):
            self.assertTrue(hasattr(app.TofuApp, name), name)


if __name__ == "__main__":
    unittest.main()
