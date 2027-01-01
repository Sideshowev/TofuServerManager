"""Desktop "Search logs" window: find text in a server's logs (earlier runs and the
game's own log files included), open a run Tofu recorded, see what happened around
a line, and save a log as a file. Engine: core/console_logs.py through the API."""

from __future__ import annotations

import os
import shutil
import threading
import tkinter as tk
from tkinter import filedialog

import customtkinter as ctk
from ui.app_common import later


def open_log_search(app, theme, server_id, text=""):
    t = theme
    api = app.engine.api
    srv = app.manager.get_server(server_id) or {}
    win = ctk.CTkToplevel(app)
    win.title("Search logs")
    win.transient(app)
    app.center_window(win, 980, 680, fit=True)

    top = ctk.CTkFrame(win, fg_color="transparent")
    top.pack(fill="x", padx=16, pady=(14, 4))
    ctk.CTkLabel(top, text="Logs - %s" % (srv.get("name") or server_id), text_color=t["text_light"],
                 font=("Bahnschrift SemiBold", 17, "bold")).pack(side="left")
    ctk.CTkButton(top, text="Save this log...", width=130, fg_color="transparent", border_width=1,
                  border_color=t["border"], command=lambda: save_log()).pack(side="right")

    bar = ctk.CTkFrame(win, fg_color="transparent")
    bar.pack(fill="x", padx=16, pady=4)
    q_var = ctk.StringVar(value=text)
    q = ctk.CTkEntry(bar, textvariable=q_var, placeholder_text="Find text in this server's logs, earlier runs included")
    q.pack(side="left", fill="x", expand=True)
    q.bind("<Return>", lambda e: search())
    src_var = ctk.StringVar(value="All logs")
    src_menu = ctk.CTkOptionMenu(bar, values=["All logs"], variable=src_var, width=230, dynamic_resizing=False)
    src_menu.pack(side="left", padx=(8, 0))
    re_var = ctk.BooleanVar(value=False)
    ctk.CTkCheckBox(bar, text="Pattern (regex)", variable=re_var, fg_color=t["accent_blue"]).pack(side="left", padx=8)
    ctk.CTkButton(bar, text="Search", width=90, fg_color=t["accent_blue"], command=lambda: search()).pack(side="left")

    note = ctk.CTkLabel(win, text="Loading...", anchor="w", justify="left", wraplength=920, text_color=t["text_muted"])
    note.pack(fill="x", padx=18)

    pane = ctk.CTkFrame(win, fg_color="transparent")
    pane.pack(fill="both", expand=True, padx=16, pady=(4, 6))
    hits = tk.Listbox(pane, height=9, activestyle="none", bg=t["code_bg"], fg=t["code_fg"], relief="flat",
                      borderwidth=0, highlightthickness=0, selectbackground=t["accent_blue"],
                      font=("Cascadia Mono", 10))
    hits.pack(fill="x")
    view = tk.Text(pane, wrap="none", bg=t["code_bg"], fg=t["code_fg"], relief="flat", borderwidth=0,
                   font=("Cascadia Mono", 10), state="disabled")
    view.pack(fill="both", expand=True, pady=(6, 0))
    view.tag_configure("here", background="#3a3420")
    view.tag_configure("error", foreground="#f87171")

    foot = ctk.CTkFrame(win, fg_color="transparent")
    foot.pack(fill="x", padx=16, pady=(0, 12))
    from core.window_fit import keep_on_screen
    keep_on_screen(pane, foot)
    ctk.CTkLabel(foot, text="Click a line in the list to see what happened around it.", text_color=t["text_muted"],
                 font=("Segoe UI", 11)).pack(side="left")
    ctk.CTkButton(foot, text="Close", width=90, fg_color="transparent", border_width=1, border_color=t["border"],
                  command=win.destroy).pack(side="right")

    st = {"sources": [], "runs": [], "rows": [], "shown": "console"}

    def bg(fn, done):
        def work():
            try:
                r = fn()
            except Exception as e:     # pragma: no cover - API returns errors, this is a safety net
                r = e
            later(win, lambda: done(r))
        threading.Thread(target=work, daemon=True).start()

    def call(action, **p):
        r = api.process(action, dict(p, server_id=server_id, user="desktop"))
        if not r.success:
            raise RuntimeError(r.error)
        return r.data

    def label_of(sid):
        return next((s["label"] for s in st["sources"] if s["id"] == sid), sid)

    def source_id():
        v = src_var.get()
        return next((s["id"] for s in st["sources"] if s["label"] == v), "all")

    def show_rows(rows):
        st["rows"] = rows
        hits.delete(0, "end")
        for r in rows:
            hits.insert("end", r[0])

    def show_runs():
        rows = []
        for r in st["runs"]:
            rows.append(("%s  -  %d lines%s" % (r["started"] or "Run", r["lines"],
                                               ", %d error line%s" % (r["errors"], "" if r["errors"] == 1 else "s") if r["errors"] else ""),
                         r["source"], r["line"], 2000, r["line"]))
        note.configure(text="Search above, or pick one of the runs Tofu recorded:" if st["sources"]
                       else "This server has no logs yet. They appear once it has run.")
        show_rows(rows)

    def loaded(d):
        if isinstance(d, Exception):
            note.configure(text=str(d))
            return
        st["sources"], st["runs"] = d["sources"], d["runs"]
        src_menu.configure(values=["All logs"] + [s["label"] for s in st["sources"]])
        if q_var.get().strip():
            search()
        else:
            show_runs()

    def search():
        text = q_var.get().strip()
        if not text:
            show_runs()
            return
        note.configure(text="Searching...")

        def done(d):
            if isinstance(d, Exception):
                note.configure(text=str(d))
                return
            total = d["total"]
            note.configure(text=("Found %d line%s%s%s." % (total, "" if total == 1 else "s",
                                 ", showing the first %d" % len(d["matches"]) if len(d["matches"]) < total else "",
                                 " (stopped early: the logs are very big)" if d["truncated"] else ""))
                           if total else "Nothing found.")
            show_rows([("%s:%d  %s" % (label_of(m["source"]), m["line"], m["text"][:300]), m["source"],
                        max(1, m["line"] - 60), 160, m["line"]) for m in d["matches"]])
        bg(lambda: call("logs.search", text=text, regex=bool(re_var.get()), source=source_id()), done)

    def open_row(_e=None):
        sel = hits.curselection()
        if not sel:
            return
        _label, src, start, count, here = st["rows"][sel[0]]
        st["shown"] = src

        def done(d):
            if isinstance(d, Exception):
                note.configure(text=str(d))
                return
            view.configure(state="normal")
            view.delete("1.0", "end")
            for i, line in enumerate(d["lines"]):
                n = d["start"] + i
                tags = ("here",) if n == here else ("error",) if " error" in line.lower() else ()
                view.insert("end", line + "\n", tags)
            view.configure(state="disabled")
            if here >= d["start"]:
                view.see("%d.0" % (here - d["start"] + 1))
            note.configure(text="%s, lines %d to %d of %d." % (d["source"]["label"], d["start"],
                                                                d["start"] + len(d["lines"]) - 1, d["total"]))
        bg(lambda: call("logs.read", source=src, start=start, count=count), done)

    hits.bind("<<ListboxSelect>>", open_row)

    def save_log():
        sid = st["shown"] if st["shown"] in [s["id"] for s in st["sources"]] else "console"
        from core import console_logs
        try:
            src = next(s for s in console_logs.sources(app.manager, server_id) if s["id"] == sid)
        except StopIteration:
            note.configure(text="This server has no log to save yet.")
            return
        except Exception as e:
            note.configure(text=str(e))
            return
        name = "%s - %s" % (srv.get("name") or server_id, os.path.basename(src["path"]))
        dest = filedialog.asksaveasfilename(parent=win, initialfile=name if name.endswith((".log", ".txt"))
                                            else name + ".txt", defaultextension=".txt",
                                            filetypes=[("Log files", "*.log *.txt"), ("All files", "*.*")])
        if not dest:
            return
        try:
            shutil.copyfile(src["path"], dest)
            note.configure(text="Saved %s." % os.path.basename(dest))
        except OSError as e:
            note.configure(text="Couldn't save it: %s" % (e.strerror or e))

    bg(lambda: call("logs.sources"), loaded)
    q.focus_set()
    return win
