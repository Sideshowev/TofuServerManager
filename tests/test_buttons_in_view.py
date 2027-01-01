"""Every window keeps its buttons in view, and turning on start-at-boot retires the old BaoBun program.

Both came from real use on Dec 1: the setup walkthrough lost its Next button, Edit Server lost Save, and the
program from before the rename was still the one running the servers. The layout is checked with a small copy
of the packing rule tkinter uses (each row gets room in the order it was packed), so it runs without a display."""

from __future__ import annotations

import ast
import importlib
import sys
import types
import unittest
from collections import defaultdict
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core.window_fit import keep_on_screen
from test_desktop_fake_ui import _Var, _Widget, _fake_ctk


class Box(_Widget):
    """A stand-in widget that remembers how it was packed."""
    HEIGHT = 40

    def __init__(self, master=None, *a, **k):
        super().__init__(master, *a, **k)
        self.order = []
        self.how = {}
        self._parent_frame = None

    def _slaves(self):
        return self.master.order

    def pack(self, **k):
        me = self._slaves()
        if self in me:
            me.remove(self)
        self.how = dict(k)
        self._place(k, me)

    def pack_configure(self, **k):              # keeps what isn't named, like Tk
        me = self._slaves()
        me.remove(self)
        self.how.update(k)
        self._place(k, me)

    def _place(self, k, me):
        if k.get("before") is not None:
            me.insert(me.index(k["before"]), self)      # ValueError when it isn't packed there (Tk: TclError)
        else:
            me.append(self)

    def pack_forget(self):
        if self in self._slaves():
            self._slaves().remove(self)

    def destroy(self):
        if isinstance(self.master, Box) and self in self.master.order:
            self.master.order.remove(self)
        super().destroy()


class ScrollBox(Box):
    """Like CTkScrollableFrame: what is packed in the window is the frame around it."""

    def __init__(self, master=None, *a, **k):
        super().__init__(master, *a, **k)
        self._parent_frame = Box(master)
        self._parent_canvas = types.SimpleNamespace(yview_moveto=lambda *_: None)

    def pack(self, **k):
        self._parent_frame.pack(**k)

    def pack_configure(self, **k):
        raise AssertionError("tkinter would pack the inner frame here")


def seen(window, height, want):
    """{widget: height it really gets} for a window this high. want(widget) = the height it asks for."""
    top, bottom, out = 0, height, {}
    for w in window.order:
        h = max(0, min(want(w), bottom - top))
        out[w] = h
        if w.how.get("side") == "bottom":
            bottom -= h
        else:
            top += h
    return out


def toolkit():
    ctk = _fake_ctk()
    for n in list(vars(ctk)):
        if n.startswith("CTk") and n != "CTkInputDialog":
            setattr(ctk, n, type(n, (ScrollBox if n == "CTkScrollableFrame" else Box,), {}))
    return ctk


class KeepOnScreenTests(unittest.TestCase):
    def test_rows_keep_their_room_and_their_order(self):
        for kind in (Box, ScrollBox):
            win = Box()
            head, body, status, btns = Box(win), kind(win), Box(win), Box(win)
            head.pack(fill="x")
            body.pack(fill="both", expand=True)
            status.pack(fill="x", padx=18)
            btns.pack(fill="x", padx=16, pady=(4, 14))
            real = body._parent_frame or body
            want = lambda w: 900 if w is real else 40
            self.assertEqual(seen(win, 600, want)[btns], 0)         # the bug: no room left for the buttons
            keep_on_screen(body, status, btns)
            got = seen(win, 600, want)
            self.assertEqual((got[btns], got[status], got[real]), (40, 40, 480))
            self.assertEqual(win.order, [head, btns, status, real])  # packed from the bottom: buttons lowest
            self.assertEqual(btns.how["padx"], 16)                   # the rest of its layout is kept

    def test_a_window_still_opens_when_a_row_cannot_be_moved(self):
        win = Box()
        body, row = Box(win), Box(win)
        row.pack()
        with mock.patch("builtins.print"):
            keep_on_screen(body, row)                   # body was never packed


class EveryWindowTests(unittest.TestCase):
    """Reads the source of every window: a row packed under a part that takes all the room must be
    handed to keep_on_screen (or packed from the bottom), or it can end up outside a small window."""

    def _loose_rows(self, source):
        tree = ast.parse(source)
        tops, parent, packs, kept = set(), {}, [], set()
        name = ast.unparse
        for n in ast.walk(tree):
            if isinstance(n, ast.ClassDef) and any("Toplevel" in name(b) for b in n.bases):
                tops.add("self")
            elif isinstance(n, ast.Assign) and isinstance(n.value, ast.Call):
                for t in n.targets:
                    if "Toplevel" in name(n.value.func):
                        tops.add(name(t))
                    elif n.value.args:
                        parent.setdefault(name(t), []).append((n.lineno, name(n.value.args[0])))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "keep_on_screen":
                kept |= {(n.lineno, name(a)) for a in n.args[1:]}
        loose = []
        for fn in [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.Module))]:
            own, stack = [], list(ast.iter_child_nodes(fn))
            while stack:                                    # this function only, not the ones inside it
                n = stack.pop()
                if isinstance(n, ast.FunctionDef):
                    continue
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == "pack":
                    own.append(n)
                stack.extend(ast.iter_child_nodes(n))
            filled = set()
            for c in sorted(own, key=lambda c: c.lineno):
                w = c.func.value
                if isinstance(w, ast.Call):
                    label, master = "", name(w.args[0]) if w.args else ""
                else:
                    label = name(w)
                    known = [m for line, m in parent.get(label, []) if line <= c.lineno]
                    master = known[-1] if known else ""
                if master not in tops:
                    continue
                k = {x.arg: name(x.value) for x in c.keywords}
                if k.get("expand") == "True":
                    filled.add(master)
                elif master in filled and k.get("side") != "'bottom'" and not any(
                        a == label and line >= c.lineno for line, a in kept):
                    loose.append((c.lineno, label))
        return loose

    def test_the_check_finds_the_old_mistake(self):
        self.assertEqual(self._loose_rows("def f():\n d = ctk.CTkToplevel(a)\n b = ctk.CTkFrame(d)\n"
                                          " b.pack(expand=True)\n r = ctk.CTkFrame(d)\n r.pack()\n"), [(6, "r")])

    def test_no_window_can_push_its_buttons_out(self):
        bad = {p.name: rows for p in sorted((ROOT / "ui").glob("*.py"))
               for rows in [self._loose_rows(p.read_text(encoding="utf-8"))] if rows}
        self.assertEqual(bad, {})


class OpenedWindowTests(unittest.TestCase):
    """The windows from the Dec 1 reports, opened with the stand-in toolkit."""

    def setUp(self):
        import test_engine as T
        self.tmp = T.make_env([{"id": "mc", "name": "MC", "type": "minecraft"}])
        self.engine = T.engine(self.tmp)
        self.mgr = self.engine.manager
        common = types.ModuleType("ui.app_common")
        common.later = lambda app, fn: fn()
        tk = types.ModuleType("tkinter")
        tk.filedialog = types.ModuleType("tkinter.filedialog")
        self.names = ("ui.first_run", "ui.schedules_window", "ui.wizard")
        self.patch = mock.patch.dict(sys.modules, {"customtkinter": toolkit(), "ui.app_common": common,
                                                   "tkinter": tk, "tkinter.filedialog": tk.filedialog})
        self.patch.start()
        for n in self.names:
            sys.modules.pop(n, None)
        _Widget.made = []
        mgr, engine = self.mgr, self.engine

        class App(Box):
            manager = mgr

            def __init__(self):
                super().__init__()
                self.engine = engine

            def after(self, _ms, fn=None):
                return None

            def center_window(self, *a, **k):
                pass
        self.app, self.theme = App(), defaultdict(lambda: "#000")

    def tearDown(self):
        self.patch.stop()
        for n in self.names:
            sys.modules.pop(n, None)

    def test_walkthrough_goes_past_step_5_with_next_in_view(self):
        first_run = importlib.import_module("ui.first_run")
        first_run.threading = types.SimpleNamespace(Thread=lambda **k: types.SimpleNamespace(start=lambda: None))
        with mock.patch.object(first_run.FirstRunWindow, "_save", lambda self: None):
            win = first_run.FirstRunWindow(self.app, self.theme)
            nav, page = win.next_btn.master, win.body._parent_frame or win.body
            shown = []
            for _ in range(len(win.PAGES) - 1):
                self.assertEqual(seen(win, 400, lambda w: 900 if w is page else 40)[nav], 40)
                win.next()
                shown.append(win.steps.k["text"])
        self.assertEqual(shown[-2:], ["Step 5 of 6", "Step 6 of 6"])
        self.assertEqual(win.next_btn.k["text"], "Finish")

    def test_task_editor_keeps_save_in_view(self):
        w = importlib.import_module("ui.schedules_window")
        w.threading = types.SimpleNamespace(Thread=lambda **k: types.SimpleNamespace(start=lambda: None))
        w.open_schedules_window(self.app, self.theme, "mc", add_kind="command")
        save = [b for b in _Widget.made if b.k.get("text") == "Save" and not b.dead][0]
        bar = save.master
        area = [x for x in bar.master.order if x is not bar][0]
        self.assertEqual(seen(bar.master, 260, lambda x: 500 if x is area else 40)[bar], 40)
        fields = [x for x in _Widget.made if x.k.get("text") == "Name (optional)"][0]
        self.assertIsInstance(fields.master.master, ScrollBox)      # the fields are in the part that scrolls


class RetireOldProgramTests(unittest.TestCase):
    def test_simple_setup_ends_the_old_program_after_the_new_task(self):
        from core import boot_task, hosting
        cmds = boot_task.install_commands("t.xml")
        self.assertIn("/Create", cmds[0])
        self.assertEqual(cmds[1:3], ['schtasks /Delete /F /TN "BaoBun Agent"', "taskkill /F /IM BaoBunCP.exe"])
        script = hosting.elevated_script(cmds)
        self.assertIn("taskkill /F /IM BaoBunCP.exe >nul 2>&1\r\n", script)
        self.assertNotIn("/T ", script.split("taskkill", 1)[1])     # game servers aren't closed with it
        self.assertNotIn("TofuSM.exe", script)

    def test_network_setup_does_it_too_but_only_when_it_worked(self):
        from core import boot_task
        lines = boot_task.password_script("t.xml", "PC\\me").split("\r\n")
        failed, kill = lines.index("if errorlevel 1 goto failed"), lines.index(
            "taskkill /F /IM BaoBunCP.exe >nul 2>&1")
        self.assertIn('schtasks /Delete /F /TN "BaoBun Agent" >nul 2>&1', lines)
        self.assertLess(failed, kill)
        self.assertLess(kill, lines.index("goto end"))
        self.assertLess(lines.index("goto end"), lines.index(":failed"))
        self.assertGreater(lines.index('del "t.xml" >nul 2>&1'), lines.index(":end"))

    def test_turning_start_at_boot_off_leaves_programs_running(self):
        from core import boot_task
        self.assertFalse([c for c in boot_task.remove_commands() if "taskkill" in c])

    def test_version_is_newer_than_the_unreleased_one(self):
        from core import version
        self.assertGreater(tuple(int(x) for x in version.VERSION.split(".")), (1, 1, 2))


if __name__ == "__main__":
    unittest.main()
