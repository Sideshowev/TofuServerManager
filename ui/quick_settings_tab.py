"""Essentials: server name, password, max players... as a simple form.

Only fields that were changed are saved, the Save button lights up when there is
something to save, Enter saves, and after a save the panel says what happened in
plain words - with a Restart now button when the server is running.
"""

from __future__ import annotations

import threading

import customtkinter as ctk

NOT_SET = "(not set - the game's default)"


class QuickSettingsPanel(ctk.CTkFrame):
    def __init__(self, master, theme, app, **kw):
        super().__init__(master, fg_color="transparent", **kw)
        self.t, self.app = theme, app
        self.sid = None
        self._loaded = None
        self.vars = {}
        self.start = {}           # field key -> value shown when the form was loaded
        self.clears = {}          # password field key -> "Remove" tick
        self.note = ctk.CTkLabel(self, text="Select a server.", anchor="w", justify="left", wraplength=880,
                                 text_color=theme["text_muted"])
        self.note.pack(fill="x", pady=(0, 6))
        self.form = ctk.CTkScrollableFrame(self, fg_color=theme["bg_dark"], corner_radius=8)
        self.form.pack(fill="both", expand=True)
        row = ctk.CTkFrame(self, fg_color="transparent")
        row.pack(fill="x", pady=(8, 0))
        self.btn = ctk.CTkButton(row, text="Save", width=110, fg_color=theme["accent_blue"], state="disabled",
                                 command=self._save)
        self.btn.pack(side="left")
        self.undo = ctk.CTkButton(row, text="Undo changes", width=110, fg_color="transparent", border_width=1,
                                  border_color=theme["border"], command=self.load)
        self.restart_btn = ctk.CTkButton(row, text="Restart now", width=110,
                                         fg_color=theme.get("accent_gold", theme["accent_blue"]),
                                         command=self._restart)
        self.tpl_btn = ctk.CTkButton(row, text="Templates...", width=110, fg_color="transparent", border_width=1,
                                     border_color=theme["border"], command=self._templates)
        self.tpl_btn.pack(side="right")
        self.status = ctk.CTkLabel(row, text="", anchor="w", justify="left", wraplength=560,
                                   text_color=theme["text_muted"])
        self.status.pack(side="left", padx=10, fill="x", expand=True)

    def set_server(self, sid, visible=False):
        self.sid = sid
        self._loaded = None
        self._show_restart(False)
        self.status.configure(text="")
        if visible:
            self.load()

    def on_shown(self):
        if self.sid and self._loaded != self.sid:
            self.load()

    def load(self):
        sid = self.sid
        if not sid:
            return

        def work():
            from core.quick_settings import get
            try:
                d, err = get(self.app.manager, sid), None
            except Exception as e:
                d, err = None, str(e)
            self.app.after(0, lambda: self._render(sid, d, err))
        threading.Thread(target=work, daemon=True).start()

    # -- form -----------------------------------------------------------------------
    def _render(self, sid, d, err):
        if sid != self.sid:
            return
        self._loaded = sid
        for w in self.form.winfo_children():
            w.destroy()
        self.vars, self.start, self.clears = {}, {}, {}
        self.btn.configure(state="disabled")
        self.undo.pack_forget()
        if err:
            self.note.configure(text="Couldn't read the game settings: " + err)
            return
        supported = bool(d.get("supported"))
        self.note.configure(text=(d.get("note") or "") + ("  Changes apply the next time the server starts."
                                                         if supported else ""))
        t = self.t
        for f in d.get("fields") or []:
            r = ctk.CTkFrame(self.form, fg_color="transparent")
            r.pack(fill="x", padx=8, pady=(6, 0))
            ctk.CTkLabel(r, text=f["label"], width=260, anchor="w", text_color=t["text_light"]).pack(side="left")
            if f["type"] in ("select", "bool"):
                choices = [list(c) for c in (f.get("choices") or [["true", "Yes"], ["false", "No"]])]
                value = str(f.get("value") or "")
                if not any(str(c[0]) == value for c in choices):
                    choices.insert(0, ["", NOT_SET])       # don't pretend the first choice is set
                labels = [c[1] for c in choices]
                cur = next((c[1] for c in choices if str(c[0]) == value), labels[0])
                var = ctk.StringVar(value=cur)
                ctk.CTkOptionMenu(r, variable=var, values=labels, width=300,
                                  command=lambda _v: self._changed()).pack(side="left")
                self.vars[f["key"]] = (var, {c[1]: c[0] for c in choices})
            else:
                var = ctk.StringVar(value=f.get("value") or "")
                ph = ("set - type a new one to change it" if f.get("has_value") else "none") \
                    if f["type"] == "password" else "the game's default"
                e = ctk.CTkEntry(r, textvariable=var, width=300, placeholder_text=ph,
                                 show="*" if f["type"] == "password" else None)
                e.pack(side="left")
                e.bind("<Return>", lambda _e: self._save())
                var.trace_add("write", lambda *_: self._changed())
                self.vars[f["key"]] = (var, None)
                if f["type"] == "password" and f.get("has_value"):
                    cv = ctk.BooleanVar(value=False)        # a blank box keeps the password; this removes it
                    ctk.CTkCheckBox(r, text="Remove", variable=cv, width=80,
                                    command=self._changed).pack(side="left", padx=(8, 0))
                    self.clears[f["key"]] = cv
            self.start[f["key"]] = self.vars[f["key"]][0].get()
            side, color = "", t["text_muted"]
            if f.get("pending"):
                side = "applies at the next start"
            if f.get("error"):
                side, color = f["error"], t["warning"]
            if side:
                ctk.CTkLabel(r, text=side, anchor="w", justify="left", wraplength=360,
                             text_color=color).pack(side="left", padx=10)

    def _dirty(self) -> dict:
        out = {}
        for k, (var, mapping) in self.vars.items():
            v = var.get()
            if v != self.start.get(k):
                out[k] = mapping.get(v, v) if mapping else v
        for k, cv in self.clears.items():
            if cv.get() and not out.get(k):
                out[k], out[k + "__clear"] = "", "1"
        return out

    def _changed(self):
        n = len([k for k in self._dirty() if not k.endswith("__clear")])
        self.btn.configure(state="normal" if n else "disabled")
        if n:
            self.undo.pack(side="left", padx=(8, 0), before=self.status)
            self.status.configure(text="%d unsaved change%s" % (n, "" if n == 1 else "s"),
                                  text_color=self.t["text_muted"])
        else:
            self.undo.pack_forget()
            self.status.configure(text="")

    # -- save / restart ---------------------------------------------------------------
    def _save(self):
        sid = self.sid
        values = self._dirty()
        if not sid or not values:
            return
        self.btn.configure(state="disabled")
        self.status.configure(text="Saving...", text_color=self.t["text_muted"])

        def work():
            from core.quick_settings import save, save_message
            try:
                r, err = save(self.app.manager, sid, values, user="gui"), None
            except Exception as e:
                r, err = None, str(e)

            def done():
                if sid != self.sid:
                    return
                if err:
                    self.status.configure(text="Not saved: " + err, text_color=self.t["warning"])
                    self.btn.configure(state="normal" if self._dirty() else "disabled")
                    return
                msg = r.get("message") or save_message(r)
                self.status.configure(text=msg, text_color=self.t["warning"] if r.get("failed")
                                      else self.t["text_muted"])
                self._show_restart(bool(r.get("restart_needed")))
                self.load()
            self.app.after(0, done)
        threading.Thread(target=work, daemon=True).start()

    def _templates(self):
        """Save these settings as a template, or use one (core/settings_templates.py)."""
        if not self.sid or str(self.sid).startswith("@"):
            return
        from ui.templates_window import open_templates_window
        open_templates_window(self.app, self.t, self.sid, on_done=self.load)

    def _show_restart(self, show: bool):
        if show and hasattr(self.app, "restart_server"):
            self.restart_btn.pack(side="left", padx=(8, 0), before=self.status)
        else:
            self.restart_btn.pack_forget()

    def _restart(self):
        self._show_restart(False)
        try:
            self.app.restart_server(self.sid)
        except Exception as e:
            self.status.configure(text="Couldn't restart: %s" % e, text_color=self.t["warning"])
