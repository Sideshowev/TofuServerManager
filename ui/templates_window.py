"""Desktop "Settings templates" window (core/settings_templates.py): save this server's
gameplay settings under a name, use a template on any servers of the same game, and
share templates as small .json files."""

from __future__ import annotations

import threading
from tkinter import filedialog, messagebox

import customtkinter as ctk

from core import settings_templates as T


def open_templates_window(app, theme, server_id, on_done=None):
    mgr = app.manager
    srv = mgr.get_server(server_id) or {}
    game = T.game_of(srv)
    dlg = ctk.CTkToplevel(app)
    dlg.title("Settings templates")
    dlg.transient(app)
    app.center_window(dlg, 700, 640, fit=True)
    ctk.CTkLabel(dlg, text="Settings templates - %s" % (srv.get("name") or server_id), anchor="w",
                 font=("Bahnschrift SemiBold", 17, "bold")).pack(fill="x", padx=18, pady=(14, 2))
    ctk.CTkLabel(dlg, text="A template keeps gameplay settings (rates, difficulty, PvP, max players...) so you can "
                 "put the same setup on other servers of this game. Server names, passwords and ports are never "
                 "part of a template.", anchor="w", justify="left", wraplength=650,
                 text_color=theme["text_muted"]).pack(fill="x", padx=18)

    top = ctk.CTkFrame(dlg, fg_color="transparent")
    top.pack(fill="x", padx=16, pady=(10, 4))
    name_var = ctk.StringVar(value="")
    ctk.CTkEntry(top, textvariable=name_var, placeholder_text="Template name, e.g. 3x weekend rates",
                 width=320).pack(side="left")
    box = ctk.CTkScrollableFrame(dlg, fg_color=theme["bg_card"], corner_radius=10)
    box.pack(fill="both", expand=True, padx=16, pady=6)
    msg = ctk.CTkLabel(dlg, text="", anchor="w", justify="left", wraplength=650, text_color=theme["text_muted"])
    msg.pack(fill="x", padx=18, pady=(2, 4))
    same = [s for s in mgr.load_servers() if s.get("id") and not str(s["id"]).startswith("@")
            and T.game_of(s) == game]

    def say(text, ok=True):
        msg.configure(text=("✓ " if ok else "⚠ ") + text,
                      text_color=theme["status_online"] if ok else theme["warning"])

    def save():
        try:
            t = T.save_from(mgr, server_id, name_var.get())
        except (T.TemplateError, ValueError) as e:
            say(str(e), False)
            return
        name_var.set("")
        say("Saved \"%s\" with %d settings." % (t["name"], t["count"]))
        show()
    ctk.CTkButton(top, text="Save this server's settings", width=200, fg_color=theme["accent_blue"],
                  command=save).pack(side="left", padx=(8, 0))

    def use(t):
        for w in box.winfo_children():
            w.destroy()
        try:
            p = T.preview(mgr, t["id"], server_id)
        except (T.TemplateError, ValueError) as e:
            say(str(e), False)
            show()
            return
        ctk.CTkLabel(box, text="Use \"%s\"" % t["name"], anchor="w",
                     font=("Bahnschrift SemiBold", 14, "bold")).pack(fill="x", padx=8, pady=(6, 2))
        changes = p["changes"]
        text = ("On %s this changes:\n" % p["server"] + "\n".join(
            "  %s: %s → %s" % (c["label"], c["now"] if c["now"] not in (None, "") else "default", c["new"])
            for c in changes[:25]) + ("\n  ...and %d more" % (len(changes) - 25) if len(changes) > 25 else "")) \
            if changes else "%s already matches this template." % p["server"]
        ctk.CTkLabel(box, text=text, anchor="w", justify="left", wraplength=620).pack(fill="x", padx=8)
        ctk.CTkLabel(box, text="Put it on:", anchor="w", text_color=theme["text_muted"]).pack(fill="x", padx=8,
                                                                                            pady=(8, 0))
        picks = []
        for s in same:
            v = ctk.BooleanVar(value=s["id"] == server_id)
            picks.append((s["id"], v))
            ctk.CTkCheckBox(box, text=s.get("name") or s["id"], variable=v,
                            fg_color=theme["accent_blue"]).pack(anchor="w", padx=12, pady=1)
        row = ctk.CTkFrame(box, fg_color="transparent")
        row.pack(fill="x", padx=8, pady=(8, 4))

        def go():
            sids = [sid for sid, v in picks if v.get()]
            if not sids:
                say("Tick at least one server.", False)
                return
            if not messagebox.askyesno("Settings templates", "Put \"%s\" on %d server%s? Running servers pick it "
                                       "up at their next restart." % (t["name"], len(sids),
                                                                      "" if len(sids) == 1 else "s"), parent=dlg):
                return
            say("Working…")

            def work():
                res = T.apply(mgr, t["id"], sids, user="gui")
                text = "\n".join(r.get("text") or ("⚠ " + r.get("error", "")) for r in res.values())
                ok = not any("error" in r for r in res.values())

                def done():
                    say(text, ok)
                    show()
                    if on_done:
                        on_done()
                app.after(0, done)
            threading.Thread(target=work, daemon=True).start()
        ctk.CTkButton(row, text="Use it", width=100, fg_color=theme["accent_blue"], command=go).pack(side="left")
        ctk.CTkButton(row, text="Back", width=80, fg_color=theme["border"], command=show).pack(side="left",
                                                                                            padx=(8, 0))

    def share(t):
        path = filedialog.asksaveasfilename(parent=dlg, defaultextension=".json", initialfile="%s.json" % "".join(
            c if c.isalnum() or c in " -_" else "_" for c in t["name"]), filetypes=[("Tofu template", "*.json")])
        if not path:
            return
        try:
            with open(path, "w", encoding="utf-8") as f:
                f.write(T.export_text(mgr, t["id"]))
        except OSError as e:
            say("Couldn't save the file: %s" % e, False)
            return
        say("Saved %s - send it to a friend, who adds it with Add a shared template." % path)

    def add_shared():
        path = filedialog.askopenfilename(parent=dlg, filetypes=[("Tofu template", "*.json")])
        if not path:
            return
        try:
            with open(path, encoding="utf-8") as f:
                t = T.import_text(mgr, f.read(250_000))
        except (OSError, UnicodeDecodeError) as e:
            say("Couldn't read the file: %s" % e, False)
            return
        except (T.TemplateError, ValueError) as e:
            say(str(e), False)
            return
        say("Added \"%s\" (%s, %d settings)." % (t["name"], t["game_name"], t["count"]))
        show()

    def drop(t):
        if messagebox.askyesno("Settings templates", "Delete the template \"%s\"? Servers keep their "
                               "settings." % t["name"], parent=dlg):
            T.delete(mgr, t["id"])
            show()

    def show():
        for w in box.winfo_children():
            w.destroy()
        rows = T.for_server(mgr, server_id)
        if not rows:
            ctk.CTkLabel(box, text="No templates for this game yet. Name one above and save this server's "
                         "settings.", anchor="w", justify="left", wraplength=620,
                         text_color=theme["text_muted"]).pack(fill="x", padx=8, pady=8)
        for t in rows:
            r = ctk.CTkFrame(box, fg_color="transparent")
            r.pack(fill="x", padx=6, pady=2)
            ctk.CTkLabel(r, text="%s  -  %d settings%s" % (t["name"], t["count"],
                                                           ", from " + t["from"] if t.get("from") else ""),
                         anchor="w").pack(side="left", fill="x", expand=True)
            ctk.CTkButton(r, text="Delete", width=64, fg_color=theme["border"],
                          command=lambda x=t: drop(x)).pack(side="right")
            ctk.CTkButton(r, text="Share", width=64, fg_color=theme["border"],
                          command=lambda x=t: share(x)).pack(side="right", padx=(0, 4))
            ctk.CTkButton(r, text="Use...", width=64, fg_color=theme["accent_blue"],
                          command=lambda x=t: use(x)).pack(side="right", padx=(0, 4))
    bottom = ctk.CTkFrame(dlg, fg_color="transparent")
    bottom.pack(fill="x", padx=16, pady=(0, 12))
    from core.window_fit import keep_on_screen
    keep_on_screen(box, msg, bottom)
    ctk.CTkButton(bottom, text="Add a shared template...", width=180, fg_color=theme["border"],
                  command=add_shared).pack(side="left")
    ctk.CTkButton(bottom, text="Close", width=90, fg_color=theme["border"], command=dlg.destroy).pack(side="right")
    show()
    return dlg
