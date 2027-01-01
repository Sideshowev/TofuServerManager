"""Desktop "Scheduled tasks" window: every task of one server in a list (restart,
backup, game update, announcement, console command, start, stop), each with when it
runs next, Run now / Edit / Delete, and an editor with weekdays and "same task on the
other maps of this cluster". Engine: core/schedules.py through the API, so the desktop,
web panel and Watchdog agree on what a valid task is."""

from __future__ import annotations

import threading
import time

import customtkinter as ctk
from ui.app_common import later

KINDS = {"restart": "Restart", "backup": "Backup", "update": "Game update", "message": "Announcement",
         "command": "Console command", "start": "Start", "stop": "Stop", "settings": "Change settings"}
HELP = {"restart": "Warns players, then restarts.",
        "settings": "Changes settings (like double XP on weekends), then restarts so they take effect.",
        "backup": "Zips the world. Old backups are cleared as set in Settings.",
        "update": "Checks for a game update. Only if there is one: warns, stops, updates and starts again.",
        "message": "Says one line in game.",
        "command": "Sends console commands in order, like saveworld or save-all.",
        "start": "Starts the server if it isn't running.", "stop": "Warns players, then stops the server."}
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def when_text(ts):
    return time.strftime("%a %H:%M", time.localtime(ts)) if ts else "-"


def open_schedules_window(app, theme, server_id, add_kind=None):
    t = theme
    api = app.engine.api
    mgr = app.manager
    srv = mgr.get_server(server_id) or {}
    win = ctk.CTkToplevel(app)
    win.title("Scheduled tasks")
    win.transient(app)
    app.center_window(win, 860, 640, fit=True)
    top = ctk.CTkFrame(win, fg_color="transparent")
    top.pack(fill="x", padx=16, pady=(14, 4))
    ctk.CTkLabel(top, text="Scheduled tasks - %s" % (srv.get("name") or server_id), text_color=t["text_light"],
                 font=("Bahnschrift SemiBold", 17, "bold")).pack(side="left")
    add_var = ctk.StringVar(value="+ Add a task...")
    ctk.CTkOptionMenu(top, values=list(KINDS.values()), variable=add_var, width=180, dynamic_resizing=False,
                      command=lambda v: add(v)).pack(side="right")
    ctk.CTkButton(top, text="Weekend boost...", width=130, fg_color="transparent", border_width=1,
                  border_color=t["border"], command=lambda: boost()).pack(side="right", padx=6)
    warn = ctk.CTkLabel(win, text="", anchor="w", justify="left", wraplength=800, text_color=t["warning"])
    warn.pack(fill="x", padx=18)
    body = ctk.CTkScrollableFrame(win, fg_color=t["bg_card"], corner_radius=10, height=220)
    editor = ctk.CTkFrame(win, fg_color="transparent")
    foot = ctk.CTkFrame(win, fg_color="transparent")
    foot.pack(side="bottom", fill="x", padx=16, pady=(0, 12))

    def layout(editing):
        """The task list fills the window; while a task is open the editor takes the room below it."""
        body.pack_forget()
        editor.pack_forget()
        body.pack(fill="x" if editing else "both", expand=not editing, padx=16, pady=6)
        if editing:
            editor.pack(fill="both", expand=True, padx=16, pady=(0, 6))
    layout(False)
    ctk.CTkLabel(foot, text="Tasks run in the Watchdog. Tasks due at the same minute run one after another, "
                            "backups first.", text_color=t["text_muted"], font=("Segoe UI", 11)).pack(side="left")
    ctk.CTkButton(foot, text="Close", width=90, fg_color="transparent", border_width=1, border_color=t["border"],
                  command=win.destroy).pack(side="right")
    state = {"tasks": []}

    def clear(f):
        for w in f.winfo_children():
            w.destroy()

    def close_editor():
        clear(editor)
        layout(False)

    def call(action, params, done):
        def work():
            r = api.process(action, dict(params, server_id=server_id), user_id="desktop")
            later(win, lambda: done(r) if win.winfo_exists() else None)
        threading.Thread(target=work, daemon=True).start()

    def load():
        call("schedules.get", {}, shown)

    def shown(r):
        clear(body)
        if not r.success:
            ctk.CTkLabel(body, text="Couldn't load: " + str(r.error), text_color=t["danger"]).pack(anchor="w")
            return
        state["tasks"] = r.data.get("tasks") or []
        warn.configure(text="" if r.data.get("watchdog", True) else
                       "The Watchdog is off, so these won't run until it's on (Watchdog button at the top).")
        if not state["tasks"]:
            ctk.CTkLabel(body, text="Nothing runs on its own yet. Most servers want a daily backup and a nightly "
                                    "restart.", anchor="w", text_color=t["text_muted"]).pack(fill="x", padx=8, pady=6)
            ctk.CTkButton(body, text="Add a daily backup at 03:30 and restart at 04:00", fg_color=t["success"],
                          command=starter).pack(anchor="w", padx=8, pady=(0, 8))
            return
        for col, h in enumerate(("Task", "When", "Next", "")):
            ctk.CTkLabel(body, text=h, text_color=t["text_muted"], font=("Segoe UI", 11)).grid(
                row=0, column=col, sticky="w", padx=6)
        for n, task in enumerate(state["tasks"], start=1):
            color = t["text_light"] if task.get("enabled") else t["text_muted"]
            cell = ctk.CTkFrame(body, fg_color="transparent")
            cell.grid(row=n, column=0, sticky="w", padx=6, pady=3)
            ctk.CTkLabel(cell, text=task.get("label") or KINDS.get(task["kind"], task["kind"]), anchor="w",
                         text_color=color, font=("Segoe UI", 13, "bold")).pack(anchor="w")
            ctk.CTkLabel(cell, text=task.get("what") or "", anchor="w", text_color=t["text_muted"],
                         font=("Segoe UI", 11), wraplength=300, justify="left").pack(anchor="w")
            ctk.CTkLabel(body, text=(task.get("text_when") or "") + ("" if task.get("enabled") else " (off)"),
                         text_color=color).grid(row=n, column=1, sticky="w", padx=6)
            ctk.CTkLabel(body, text=when_text(task.get("next")), text_color=t["text_muted"]).grid(
                row=n, column=2, sticky="w", padx=6)
            btns = ctk.CTkFrame(body, fg_color="transparent")
            btns.grid(row=n, column=3, sticky="e", padx=6)
            for label, fn, w in (("Run now", run_now, 80), ("Edit", edit, 60), ("✕", delete, 30)):
                ctk.CTkButton(btns, text=label, width=w, fg_color="transparent", border_width=1,
                              border_color=t["border"], command=lambda fn=fn, task=task: fn(task)).pack(
                    side="left", padx=2)

    def starter():
        def second(r):
            if not r.success:
                app.show_error("Scheduled tasks", r.error, parent=win)
            call("schedules.set", {"kind": "restart", "new": True,
                                   "config": {"enabled": True, "mode": "daily", "times": ["04:00"],
                                              "warn_minutes": [10, 5, 1]}}, lambda r2: (load(), app._show_status(
                                                  "Added a daily backup and restart")))
        call("schedules.set", {"kind": "backup", "new": True,
                               "config": {"enabled": True, "mode": "daily", "times": ["03:30"]}}, second)

    def boost():
        if not app.ask_yes_no("Weekend boost", "Add a weekend boost? Rates (XP, taming, harvest, breeding) double "
                              "every Friday at 18:00 and go back to today's values on Monday at 06:00. The "
                              "server restarts both times, with warnings. You can change the numbers after.",
                              parent=win):
            return

        def done(r):
            if not r.success:
                app.show_error("Scheduled tasks", r.error, parent=win)
                return
            app._show_status("Added the weekend boost")
            load()
        call("schedules.weekend_boost", {"factor": 2}, done)

    def run_now(task):
        if task["kind"] in ("restart", "stop", "update") and not app.ask_yes_no(
                "Run now?", "%s now? Players get the warnings set for this task." % KINDS[task["kind"]], parent=win):
            return
        call("schedules.run", {"task_id": task["id"]},
             lambda r: app._show_status("Started: " + r.data["what"]) if r.success
             else app.show_error("Scheduled tasks", r.error, parent=win))

    def delete(task):
        if not app.ask_yes_no("Delete?", "Delete this task?", parent=win):
            return
        call("schedules.delete", {"task_id": task["id"]},
             lambda r: (close_editor(), load()) if r.success else app.show_error("Scheduled tasks", r.error,
                                                                                 parent=win))

    def add(label):
        add_var.set("+ Add a task...")
        kind = next((k for k, v in KINDS.items() if v == label), None)
        if kind:
            edit({"kind": kind, "enabled": True, "mode": "daily", "times": ["03:30" if kind == "backup" else "04:00"],
                  "days": [], "hours": 6, "warn_minutes": [10, 5, 1]})

    def edit(task):
        clear(editor)
        layout(True)
        kind = task["kind"]
        box = ctk.CTkFrame(editor, fg_color=t["bg_dark"], corner_radius=10)
        box.pack(fill="both", expand=True)
        # the task's fields scroll; Save and Cancel stay under them
        area = ctk.CTkScrollableFrame(box, fg_color="transparent", height=150)
        area.pack(fill="both", expand=True, padx=2, pady=(4, 0))
        ctk.CTkLabel(area, text="%s: %s" % ("Edit" if task.get("id") else "New", KINDS[kind]), anchor="w",
                     text_color=t["text_light"], font=("Segoe UI", 14, "bold")).pack(fill="x", padx=12, pady=(10, 0))
        ctk.CTkLabel(area, text=HELP.get(kind, ""), anchor="w", text_color=t["text_muted"]).pack(fill="x", padx=12)
        grid = ctk.CTkFrame(area, fg_color="transparent")
        grid.pack(fill="x", padx=12, pady=6)
        on = ctk.BooleanVar(value=task.get("enabled", True) is not False)
        ctk.CTkCheckBox(grid, text="On", variable=on).grid(row=0, column=0, sticky="w", pady=3)
        from core.schedules import EVENTS, BAD_PAIRS
        mode = ctk.StringVar(value={"interval": "Every few hours", "event": "When something happens"}.get(
            task.get("mode"), "At set times"))
        ctk.CTkOptionMenu(grid, values=["At set times", "Every few hours", "When something happens"],
                          variable=mode, width=200, command=lambda v: shape()).grid(row=0, column=1, sticky="w",
                                                                                   padx=8)
        events = {label: key for key, label in EVENTS.items() if (kind, key) not in BAD_PAIRS}
        event_v = ctk.StringVar(value=EVENTS.get(task.get("event"), next(iter(events))))
        delay_v = ctk.StringVar(value=str(task.get("delay_minutes") or 0))
        times = ctk.StringVar(value=", ".join(task.get("times") or []))
        hours = ctk.StringVar(value=str(task.get("hours") or 6))
        when_row = ctk.CTkFrame(grid, fg_color="transparent")
        when_row.grid(row=1, column=0, columnspan=4, sticky="w", pady=3)
        day_vars = [ctk.BooleanVar(value=i in (task.get("days") or [])) for i in range(7)]
        text = ctk.StringVar(value=task.get("text") or "")
        label = ctk.StringVar(value=task.get("label") or "")
        warn_v = ctk.StringVar(value=", ".join(str(x) for x in task.get("warn_minutes") or []))
        skip = ctk.BooleanVar(value=bool(task.get("skip_if_players")))
        gap = ctk.StringVar(value=str(task.get("gap_seconds", 2)))
        cmds_box = {}

        def shape():
            clear(when_row)
            if mode.get() == "At set times":
                ctk.CTkLabel(when_row, text="Times (like 04:00, 16:00)").pack(side="left")
                ctk.CTkEntry(when_row, textvariable=times, width=140).pack(side="left", padx=6)
                ctk.CTkLabel(when_row, text="on", text_color=t["text_muted"]).pack(side="left", padx=(8, 4))
                for i, d in enumerate(DAYS):
                    ctk.CTkCheckBox(when_row, text=d, variable=day_vars[i], width=58).pack(side="left")
                ctk.CTkLabel(when_row, text="(none ticked = every day)", text_color=t["text_muted"],
                             font=("Segoe UI", 11)).pack(side="left", padx=6)
            elif mode.get() == "When something happens":
                ctk.CTkOptionMenu(when_row, values=list(events), variable=event_v, width=230).pack(side="left")
                ctk.CTkLabel(when_row, text="then wait").pack(side="left", padx=(10, 4))
                ctk.CTkEntry(when_row, textvariable=delay_v, width=60).pack(side="left")
                ctk.CTkLabel(when_row, text="minutes (0 = right away)", text_color=t["text_muted"]).pack(
                    side="left", padx=6)
            else:
                ctk.CTkLabel(when_row, text="Every").pack(side="left")
                ctk.CTkEntry(when_row, textvariable=hours, width=70).pack(side="left", padx=6)
                ctk.CTkLabel(when_row, text="hours, counting from when you save").pack(side="left")
        shape()
        row = 2
        if kind == "message":
            ctk.CTkLabel(grid, text="Message").grid(row=row, column=0, sticky="w")
            ctk.CTkEntry(grid, textvariable=text, width=520,
                         placeholder_text="e.g. Join our Discord: discord.gg/...").grid(row=row, column=1, columnspan=3,
                                                                                       sticky="w", padx=8, pady=3)
            row += 1
        if kind in ("message", "command"):
            ctk.CTkLabel(grid, text="{player} becomes the player's name and {server} the server's name, for "
                                    "tasks that run when something happens.", text_color=t["text_muted"],
                         font=("Segoe UI", 11)).grid(row=row, column=0, columnspan=4, sticky="w")
            row += 1
        if kind == "command":
            ctk.CTkLabel(grid, text="Commands,\none per line").grid(row=row, column=0, sticky="w")
            tb = ctk.CTkTextbox(grid, width=520, height=70)
            tb.insert("1.0", "\n".join(task.get("commands") or []))
            tb.grid(row=row, column=1, columnspan=3, sticky="w", padx=8, pady=3)
            cmds_box["tb"] = tb
            row += 1
            ctk.CTkLabel(grid, text="Seconds between").grid(row=row, column=0, sticky="w")
            ctk.CTkEntry(grid, textvariable=gap, width=70).grid(row=row, column=1, sticky="w", padx=8, pady=3)
            row += 1
        restart_v = ctk.BooleanVar(value=task.get("restart", True) is not False)
        if kind == "settings":
            ctk.CTkLabel(grid, text="Settings,\none per line").grid(row=row, column=0, sticky="w")
            tb = ctk.CTkTextbox(grid, width=520, height=90)
            tb.insert("1.0", "\n".join("%s = %s" % kv for kv in (task.get("values") or {}).items()))
            tb.grid(row=row, column=1, columnspan=3, sticky="w", padx=8, pady=3)
            cmds_box["values"] = tb
            row += 1
            names = ctk.CTkLabel(grid, text="Loading the settings this server has...", text_color=t["text_muted"],
                                 font=("Segoe UI", 11), wraplength=600, justify="left", anchor="w")
            names.grid(row=row, column=0, columnspan=4, sticky="w")
            row += 1

            def listed(r):
                if not r.success:
                    names.configure(text=str(r.error))
                    return
                rows = ["%s (now %s)" % (f["key"], f["value"] if f.get("value") not in (None, "") else "not set")
                        for f in r.data.get("fields") or []]
                names.configure(text="Like XPMultiplier = 2. This server has: " + ", ".join(rows[:40]))
            call("schedules.switchable", {}, listed)
            ctk.CTkCheckBox(grid, text="Restart the server so the change takes effect (otherwise it's used at "
                                       "the next restart)", variable=restart_v).grid(row=row, column=0, columnspan=4,
                                                                                    sticky="w", pady=3)
            row += 1
        if kind in ("restart", "update", "stop", "settings"):
            ctk.CTkLabel(grid, text="Warn players").grid(row=row, column=0, sticky="w")
            ctk.CTkEntry(grid, textvariable=warn_v, width=140, placeholder_text="10, 5, 1").grid(
                row=row, column=1, sticky="w", padx=8, pady=3)
            ctk.CTkLabel(grid, text="minutes before (blank = no warning)", text_color=t["text_muted"]).grid(
                row=row, column=2, columnspan=2, sticky="w")
            row += 1
        others = [s for s in mgr.load_servers() if s.get("id") != server_id]
        mates = {s["id"] for s in others if srv.get("clusterId") and s.get("clusterId") == srv.get("clusterId")}
        also = {}
        roll = ctk.BooleanVar(value=bool(task.get("one_by_one")))
        if kind == "restart" and mates:
            def rolled():
                if roll.get():
                    for sid in mates:
                        if sid in also:
                            also[sid].set(False)
            ctk.CTkCheckBox(grid, text="Restart every map of the cluster one at a time (set this on one map "
                                       "only: it restarts all %d maps)" % (len(mates) + 1),
                            variable=roll, command=rolled).grid(row=row, column=0, columnspan=4, sticky="w", pady=3)
            row += 1
        if kind in ("restart", "update", "stop", "command"):
            ctk.CTkCheckBox(grid, text="Wait while players are online (up to 2 hours, then skip)",
                            variable=skip).grid(row=row, column=0, columnspan=4, sticky="w", pady=3)
            row += 1
        ctk.CTkLabel(grid, text="Name (optional)").grid(row=row, column=0, sticky="w")
        ctk.CTkEntry(grid, textvariable=label, width=220, placeholder_text=KINDS[kind]).grid(
            row=row, column=1, sticky="w", padx=8, pady=3)
        if others:
            ab = ctk.CTkFrame(area, fg_color="transparent")
            ab.pack(fill="x", padx=12)
            ctk.CTkLabel(ab, text="Same task on:" + (" (the rest of this cluster is ticked)" if mates and not
                                                     task.get("id") else ""),
                         text_color=t["text_muted"]).pack(side="left")
            for s in others[:12]:
                v = ctk.BooleanVar(value=s["id"] in mates and not task.get("id") and not roll.get())
                also[s["id"]] = v
                ctk.CTkCheckBox(ab, text=s.get("name") or s["id"], variable=v).pack(side="left", padx=4)

        def save():
            cfg = {"kind": kind, "enabled": on.get(),
                   "mode": {"At set times": "daily", "Every few hours": "interval"}.get(mode.get(), "event"),
                   "event": events.get(event_v.get(), ""), "delay_minutes": delay_v.get(),
                   "times": [x.strip() for x in times.get().split(",") if x.strip()],
                   "days": [i for i, v in enumerate(day_vars) if v.get()], "label": label.get().strip(),
                   "warn_minutes": warn_v.get(), "skip_if_players": skip.get(), "text": text.get()}
            if kind == "restart" and mates and roll.get():
                cfg["one_by_one"] = True
            try:
                cfg["hours"] = float(hours.get() or 6)
            except ValueError:
                app.show_error("Scheduled tasks", "Hours must be a number.", parent=win)
                return
            if "values" in cmds_box:
                cfg["values"] = cmds_box["values"].get("1.0", "end")
                cfg["restart"] = restart_v.get()
            if "tb" in cmds_box:
                cfg["commands"] = cmds_box["tb"].get("1.0", "end").splitlines()
                cfg["gap_seconds"] = gap.get()
            p = {"kind": kind, "config": cfg, "also": [sid for sid, v in also.items() if v.get()]}
            if task.get("id"):
                p["task_id"] = task["id"]
            else:
                p["new"] = True

            def done(r):
                if not r.success:
                    app.show_error("Scheduled tasks", r.error, parent=win)
                    return
                n = len(r.data.get("also") or [])
                app._show_status("Task saved" + (" here and on %d other server%s" % (n, "s" if n > 1 else "")
                                                 if n else ""))
                close_editor()
                load()
            call("schedules.set", p, done)
        bar = ctk.CTkFrame(box, fg_color="transparent")
        bar.pack(fill="x", padx=12, pady=(6, 10))
        from core.window_fit import keep_on_screen
        keep_on_screen(area, bar)
        ctk.CTkButton(bar, text="Save", width=90, fg_color=t["success"], command=save).pack(side="left")
        ctk.CTkButton(bar, text="Cancel", width=90, fg_color="transparent", border_width=1, border_color=t["border"],
                      command=close_editor).pack(side="left", padx=8)

    load()
    if add_kind in KINDS:
        add(KINDS[add_kind])
    return win
