"""Desktop "Copy server" window: same game, settings and mods in a new folder with
its own ports - for a test server, an event map or a fresh world.
Engine: core/server_copy.py."""

from __future__ import annotations

import os
import threading
from tkinter import filedialog

import customtkinter as ctk
from ui.app_common import later


def open_copy_server(app, theme, server_id):
    from core import server_copy
    t = theme
    mgr = app.manager
    srv = mgr.get_server(server_id) or {}
    win = ctk.CTkToplevel(app)
    win.title("Copy server")
    win.transient(app)
    app.center_window(win, 620, 470, fit=True)

    ctk.CTkLabel(win, text="Copy %s" % (srv.get("name") or server_id), text_color=t["text_light"],
                 font=("Bahnschrift SemiBold", 17, "bold")).pack(anchor="w", padx=18, pady=(14, 2))
    ctk.CTkLabel(win, text="Makes a second server with the same game, settings and mods, in its own folder with "
                           "its own ports. Handy for a test server, an event map or a fresh world. The original "
                           "isn't changed.", wraplength=570, justify="left", anchor="w",
                 text_color=t["text_muted"]).pack(fill="x", padx=18)

    form = ctk.CTkFrame(win, fg_color="transparent")
    form.pack(fill="x", padx=18, pady=(10, 0))
    ctk.CTkLabel(form, text="Name", anchor="w", text_color=t["text_light"]).pack(fill="x")
    name_var = ctk.StringVar(value=server_copy.default_name(mgr, srv) if srv else "")
    name_entry = ctk.CTkEntry(form, textvariable=name_var)
    name_entry.pack(fill="x")
    ctk.CTkLabel(form, text="Folder for the copy (new or empty)", anchor="w",
                 text_color=t["text_light"]).pack(fill="x", pady=(8, 0))
    row = ctk.CTkFrame(form, fg_color="transparent")
    row.pack(fill="x")
    folder_var = ctk.StringVar(value="")
    folder_entry = ctk.CTkEntry(row, textvariable=folder_var)
    folder_entry.pack(side="left", fill="x", expand=True)
    ctk.CTkButton(row, text="Choose...", width=90, fg_color="transparent", border_width=1,
                  border_color=t["border"], command=lambda: choose()).pack(side="left", padx=(8, 0))
    world_var = ctk.BooleanVar(value=True)
    ctk.CTkCheckBox(form, text="Copy the world too (untick for a fresh world)", variable=world_var,
                    fg_color=t["accent_blue"], command=lambda: replan()).pack(anchor="w", pady=(10, 0))
    tasks_var = ctk.BooleanVar(value=True)
    ctk.CTkCheckBox(form, text="Copy scheduled tasks (they start switched off)", variable=tasks_var,
                    fg_color=t["accent_blue"]).pack(anchor="w", pady=(4, 0))

    info = ctk.CTkLabel(win, text="", wraplength=570, justify="left", anchor="w", text_color=t["text_muted"])
    info.pack(fill="x", padx=18, pady=(12, 0))
    bar = ctk.CTkProgressBar(win)
    bar.set(0)
    bottom = ctk.CTkFrame(win, fg_color="transparent")
    bottom.pack(fill="x", side="bottom", padx=18, pady=14)
    go = ctk.CTkButton(bottom, text="Copy", width=110, fg_color=t["accent_blue"], command=lambda: start())
    go.pack(side="right")
    ctk.CTkButton(bottom, text="Cancel", width=90, fg_color="transparent", border_width=1,
                  border_color=t["border"], command=lambda: win.destroy()).pack(side="right", padx=8)

    state = {"busy": False, "auto_folder": True, "done": None}

    def gb(b):
        return "?" if b is None else ("%.1f GB" % (b / 1024 ** 3) if b >= 1024 ** 3 else "%d MB" % max(1, b // 1024 ** 2))

    def plan():
        target = None if state["auto_folder"] else (folder_var.get().strip() or None)
        return server_copy.plan(mgr, server_id, name_var.get().strip(), target, bool(world_var.get()))

    def replan(*_):
        if state["busy"] or state["done"]:
            return None
        try:
            p = plan()
        except (ValueError, RuntimeError) as e:
            info.configure(text=str(e), text_color=t["danger"])
            go.configure(state="disabled")
            return None
        if state["auto_folder"]:
            folder_var.set(p["target"])          # follows the name until the user picks a folder
        warn = ""
        if p["running"]:
            warn = "Stop %s first, so its world is copied as it was last saved." % p["from"]
        elif not p["fits"]:
            warn = "There isn't enough free space on that drive."
        text = "About %s to copy%s." % (gb(p["bytes"]), (", %s free there" % gb(p["free"])) if p["free"] is not None else "")
        info.configure(text=text + ("\n" + warn if warn else ""), text_color=t["danger"] if warn else t["text_muted"])
        go.configure(state="disabled" if warn else "normal")
        return p

    def choose():
        d = filedialog.askdirectory(parent=win, title="Where should the copy go?")
        if not d:
            return
        d = os.path.normpath(d)
        if os.path.isdir(d) and os.listdir(d):
            d = os.path.join(d, server_copy._safe(name_var.get().strip() or "server"))
        state["auto_folder"] = False
        folder_var.set(d)
        replan()

    def start():
        if state["done"]:
            win.destroy()
            return
        p = replan()
        if not p or p["running"] or not p["fits"]:
            return
        state["busy"] = True
        go.configure(state="disabled", text="Copying...")
        name_entry.configure(state="disabled")
        folder_entry.configure(state="disabled")
        bar.pack(fill="x", padx=18, pady=(10, 0))
        info.configure(text="Copying... you can keep using Tofu meanwhile.", text_color=t["text_muted"])

        def prog(pct, _what):
            later(app, lambda: bar.set(min(1.0, pct / 100.0)))

        def work():
            try:
                r = server_copy.copy(mgr, server_id, p["name"], p["target"], p["world"], bool(tasks_var.get()),
                                     "gui", prog)
            except Exception as e:
                msg = str(e)
                later(app, lambda: failed(msg))
                return
            later(app, lambda: finished(r))
        threading.Thread(target=work, daemon=True, name="server-copy").start()

    def failed(msg):
        state["busy"] = False
        info.configure(text="The copy failed: %s. Nothing was added." % msg, text_color=t["danger"])
        go.configure(state="normal", text="Copy")
        name_entry.configure(state="normal")
        folder_entry.configure(state="normal")

    def finished(r):
        state["busy"], state["done"] = False, r
        bar.set(1.0)
        bits = ["%s is ready in %s." % (r["name"], r["target"]),
                "It has a copy of the world." if r["world"] else "It starts with a fresh world."]
        if r.get("tasks"):
            bits.append("%d scheduled task%s copied, switched off." % (r["tasks"], " was" if r["tasks"] == 1 else "s were"))
        bits.append("It won't start on its own until you start it once.")
        if r.get("note"):
            bits.append(r["note"])
        info.configure(text=" ".join(bits), text_color=t["text_light"])
        go.configure(state="normal", text="Close")
        try:
            app.refresh_servers()
            app.show_manage(r["id"])
        except Exception as e:
            print("[WARN] couldn't open the copied server: %s" % e)

    name_entry.bind("<KeyRelease>", lambda e: replan())
    folder_entry.bind("<KeyRelease>", lambda e: (state.update(auto_folder=False), replan()))
    replan()
    win.copy_state = state
    return win
