"""Desktop dialog: find game servers already installed in a folder and add them."""

from __future__ import annotations

import threading
from tkinter import filedialog

import customtkinter as ctk


def row_title(f: dict) -> str:
    """The bold line of a found server: the game, its name from another manager, and why
    it can't be ticked."""
    title = f.get("game") or "Server"
    if f.get("name") and f.get("from"):          # its name in the other manager (every row has a name to edit)
        title += "  -  " + f["name"]
    if f.get("already_added"):
        title += "   (already added)"
    elif f.get("not_recognized"):
        title += "   (game not known yet)"
    return title


def row_details(f: dict) -> list:
    """Small lines under a found server: what comes over from another manager and what doesn't."""
    out = []
    if f.get("from") and not f.get("not_recognized"):
        st = f.get("settings") or {}
        bits = []
        if st.get("port"):
            bits.append("port %s" % st["port"])
        if f.get("schedule"):
            bits.append("restart schedule")
        out.append("Settings from %s" % f["from"] + (": " + ", ".join(bits) if bits else ""))
    out += list(f.get("notes") or [])
    return out


def named(f: dict, typed: str) -> dict:
    """The found server with the name typed for it (an empty box keeps the suggested one)."""
    typed = " ".join(str(typed or "").split())[:60]
    return dict(f, name=typed) if typed else f


def head_text(found: list) -> str:
    have = sum(1 for f in found if f.get("already_added"))
    unknown = sum(1 for f in found if f.get("not_recognized") and not f.get("already_added"))
    text = "Found %d server(s)" % len(found)
    if have:
        text += " - %d already in Tofu" % have
    if unknown:
        text += (", " if have else " - ") + "%d of a game Tofu doesn't know yet" % unknown
    return text + (". Tick the ones to add." if len(found) - have - unknown else ".")


def added_text(added: list) -> str:
    manual = sum(1 for s in added if s.get("manualStart", True))
    text = "Added %d server(s)." % len(added)
    if manual == len(added):
        return text + " They start only when you press Start (change that in Edit Server)."
    if manual:
        return text + " %d start only when you press Start (change that in Edit Server)." % manual
    return text + " They start with Tofu, as they did before."


def open_import_dialog(app, theme):
    t = theme
    folder = filedialog.askdirectory(title="Where are your game servers? (e.g. D:\\GameServers)")
    if not folder:
        return
    dlg = ctk.CTkToplevel(app)
    dlg.title("Find existing servers")
    dlg.transient(app)
    app.center_window(dlg, 680, 560, fit=True)
    head = ctk.CTkLabel(dlg, text="Looking for game servers in %s ..." % folder, anchor="w", justify="left",
                        wraplength=620, text_color=t["text_light"])
    head.pack(fill="x", padx=18, pady=(16, 6))
    body = ctk.CTkScrollableFrame(dlg, fg_color=t["bg_card"], corner_radius=10)
    body.pack(fill="both", expand=True, padx=16, pady=6)
    btns = ctk.CTkFrame(dlg, fg_color="transparent")
    btns.pack(fill="x", padx=16, pady=(4, 14))
    from core.window_fit import keep_on_screen
    keep_on_screen(body, btns)
    picks = []

    def show(found, err):
        if err:
            head.configure(text="Couldn't scan that folder: " + err)
            return
        head.configure(text=head_text(found))
        if not found:
            ctk.CTkLabel(body, text="No known game servers found (Tofu looks 3 folders deep).",
                         text_color=t["text_muted"]).pack(pady=20)
        for f in found:
            row = ctk.CTkFrame(body, fg_color=t["bg_dark"], corner_radius=8)
            row.pack(fill="x", padx=6, pady=3)
            can_add = not f.get("already_added") and not f.get("not_recognized")
            var = ctk.BooleanVar(value=can_add)
            cb = ctk.CTkCheckBox(row, text="", variable=var, width=24, fg_color=t["accent_blue"])
            cb.pack(side="left", padx=(10, 4))
            if not can_add:
                cb.configure(state="disabled")
            left = ctk.CTkFrame(row, fg_color="transparent")
            left.pack(side="left", fill="x", expand=True, pady=6)
            ctk.CTkLabel(left, text=row_title(f), anchor="w", font=("Segoe UI", 13, "bold"),
                         text_color=t["text_light"]).pack(fill="x")
            ctk.CTkLabel(left, text=f["directory"], anchor="w", text_color=t["text_muted"],
                         font=("Segoe UI", 11)).pack(fill="x")
            for line in row_details(f):
                ctk.CTkLabel(left, text=line, anchor="w", justify="left", wraplength=540,
                             text_color=t["text_muted"], font=("Segoe UI", 11)).pack(fill="x")
            if can_add:
                # the name it gets in Tofu: from another manager or its own settings, and theirs to change
                name_row = ctk.CTkFrame(left, fg_color="transparent")
                name_row.pack(fill="x", pady=(2, 0))
                ctk.CTkLabel(name_row, text="Name in Tofu", text_color=t["text_muted"],
                             font=("Segoe UI", 11)).pack(side="left", padx=(0, 6))
                name_var = ctk.StringVar(value=f.get("name") or "")
                ctk.CTkEntry(name_row, textvariable=name_var, height=26).pack(side="left", fill="x", expand=True,
                                                                              padx=(0, 10))
                picks.append((var, f, name_var))

        def do_import():
            chosen = [named(f, name_var.get()) for var, f, name_var in picks if var.get()]
            if not chosen:
                dlg.destroy()
                return
            from core.importer import import_servers
            try:
                added = import_servers(app.manager, chosen)
            except Exception as e:
                app.show_error("Import", str(e))
                return
            dlg.destroy()
            app.refresh_servers()
            app._toast("Servers added", added_text(added))
        if picks:
            ctk.CTkButton(btns, text="Add selected", fg_color=t["accent_blue"], command=do_import).pack(side="right")

    ctk.CTkButton(btns, text="Close", fg_color="transparent", border_width=1, border_color=t["border"],
                  command=dlg.destroy).pack(side="right", padx=6)

    def work():
        from core.importer import scan
        try:
            servers = app.manager.load_servers()
            known = [s.get("directory") for s in servers]
            found, err = scan(folder, known_dirs=known, known_servers=servers,
                              own_list=str(app.manager.config_path)), None
        except Exception as e:
            found, err = None, str(e)
        app.after(0, lambda: show(found, err))
    threading.Thread(target=work, daemon=True).start()
