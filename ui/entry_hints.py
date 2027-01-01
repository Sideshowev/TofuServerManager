"""Grey hint text in empty boxes, also for boxes tied to a variable.

customtkinter only shows an entry's placeholder_text when the entry has no
textvariable - and nearly every box in Tofu has one. So hints like "e.g. 42420 for
Vintage Story", "game default" or "set - type a new one to change it" never showed:
people saw an empty box and guessed. install() makes every CTkEntry that is given
both a textvariable and a placeholder_text show the hint as a grey label over the
empty box. The hint never goes into the variable, so nothing that reads the box sees
it, and it goes away as soon as the box holds text - like the hints in the web panel,
so a search box that gets the cursor when its window opens still says what it's for.
"""

from __future__ import annotations

import tkinter as tk


def hint_shown(value: str) -> bool:
    """The rule: the hint shows while the box is empty (cursor in it or not)."""
    return not value


class _Hint:
    def __init__(self, entry, var, text):
        self.entry, self.var, self.text = entry, var, text
        inner = entry._entry
        self.label = tk.Label(entry, text=text, anchor="w", justify="left", bd=0, padx=0, pady=0,
                              cursor="xterm")
        self.label.bind("<Button-1>", lambda _e: self._focus())
        try:
            self._trace = var.trace_add("write", lambda *_: self.update())
        except Exception:
            self._trace = None
        entry.bind("<Destroy>", self._gone, add="+")
        entry.after_idle(self.update)

    def _focus(self):
        try:
            if str(self.entry._entry.cget("state")) != "disabled":
                self.entry._entry.focus_set()
        except tk.TclError:
            pass

    def _gone(self, event=None):
        if event is not None and event.widget is not self.entry:
            return
        if self._trace is not None:
            try:
                self.var.trace_remove("write", self._trace)
            except Exception:
                pass
            self._trace = None

    def update(self):
        inner = self.entry._entry
        try:
            if not self.entry.winfo_exists():
                return
        except tk.TclError:
            return
        try:
            value = self.var.get()
        except Exception:
            value = ""
        try:
            if hint_shown(str(value)):
                color = self.entry._apply_appearance_mode(self.entry._placeholder_text_color)
                self.label.configure(text=self.text, fg=color, bg=inner.cget("bg"), font=inner.cget("font"))
                # sit exactly where typed text starts; never wider than the box
                self.label.place(in_=inner, x=1, rely=0.5, anchor="w", relwidth=1.0, width=-2)
                self.label.lift()
            else:
                self.label.place_forget()
        except tk.TclError:
            pass


def install():
    """Patch CTkEntry once so placeholder_text also works with a textvariable."""
    try:
        from customtkinter import CTkEntry
    except Exception:
        return False
    if getattr(CTkEntry, "_tofu_hints", False):
        return True
    orig_init = CTkEntry.__init__
    orig_configure = CTkEntry.configure

    def __init__(self, *args, **kw):
        orig_init(self, *args, **kw)
        self._tofu_hint = None
        var, text = kw.get("textvariable"), kw.get("placeholder_text")
        if var is not None and text:
            try:
                self._tofu_hint = _Hint(self, var, str(text))
            except Exception:
                self._tofu_hint = None

    def configure(self, require_redraw=False, **kw):
        text = kw.get("placeholder_text")
        out = orig_configure(self, require_redraw=require_redraw, **kw)
        hint = getattr(self, "_tofu_hint", None)
        if hint is not None and text is not None:
            hint.text = str(text)
            hint.update()
        elif hint is None and text and getattr(self, "_textvariable", None) is not None:
            try:
                self._tofu_hint = _Hint(self, self._textvariable, str(text))
            except Exception:
                pass
        elif hint is not None:
            hint.update()          # new colours or state: redraw the hint to match
        return out

    CTkEntry.__init__ = __init__
    CTkEntry.configure = configure
    CTkEntry._tofu_hints = True
    return True
