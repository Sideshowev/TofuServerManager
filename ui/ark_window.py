"""Desktop "ARK World" window: cluster health and parity, creature spawns, loot
tables and server rules for an ARK cluster (or a single ARK server).
Engine: core/ark_cluster.py, core/ark_ini.py, core/ark_catalog.py.
The pages for mod creatures and mod items (the mod list, where creatures live, mod
items into many drops) are in ui/ark_mods_ui.py."""

from __future__ import annotations

import os
import threading
import time

import customtkinter as ctk
from ui.app_common import later

FIX = {"sync_maps": "Sync all maps", "cluster_dir": "Share one cluster folder",
       "copy_settings": "Copy settings", "long_uploads": "Keep uploads 30 days", "update_all": "Update all maps",
       "fix_ports": "Move to free ports", "plugins_all": "Turn it on", "remove_copies": "Remove the copies"}
# fixes that delete something: asked first
ASK = {"remove_copies": "Delete the copied game folders named here? The originals stay where they are, "
                        "and ARK doesn't use the copies."}
DOT = {"problem": "danger", "warning": "warning", "tip": "text_muted"}


def ark_targets(mgr):
    """[(label, server_id, where)] - one entry per cluster, one per cluster map that has
    its own install folder (its own settings), plus each stand-alone ARK server."""
    from core.ark_cluster import is_ark, own_install
    out, seen = [], set()
    servers = mgr.load_servers()
    for s in servers:
        if not is_ark(s) and not s.get("clusterId"):
            continue
        cid = s.get("clusterId")
        if cid:
            if cid in seen:
                continue
            seen.add(cid)
            members = [x for x in servers if x.get("clusterId") == cid]
            out.append(("Cluster %s (%d maps)" % (cid, len(members)), s["id"], "all"))
            dirs = {os.path.normcase(os.path.normpath(x.get("directory") or "")) for x in members}
            if len(dirs) > 1:
                for m in members:
                    if own_install(members, m):
                        out.append(("    \u21b3 %s only (own settings)" % (m.get("name") or m["id"]), m["id"], "this"))
        else:
            out.append((s.get("name") or s["id"], s["id"], "all"))
    return out


def scope_text(where, name, shared):
    """The line under the ARK World title saying where changes go ("" when the menu already says it)."""
    if where == "this":
        return "%s - spawns, loot and rules for this map; transfer settings still go to every map" % name
    return ("%s - changes apply to every map in the cluster" % name) if shared else ""


def open_ark_window(app, theme, server_id=None):
    from core import ark_catalog
    t = theme
    mgr = app.manager
    targets = ark_targets(mgr)
    if not targets:
        app._show_status("No ARK servers yet - use ARK Cluster to create the maps first.")
        return
    labels = [x[0] for x in targets]
    pick = next((lbl for lbl, sid, w in targets if sid == server_id and w == "all"), None)
    if pick is None and server_id:
        srv = mgr.get_server(server_id) or {}
        pick = next((lbl for lbl, sid, w in targets
                     if srv.get("clusterId") and (mgr.get_server(sid) or {}).get("clusterId") == srv.get("clusterId")),
                    labels[0])
    by_label = {lbl: (sid, w) for lbl, sid, w in targets}
    first = by_label[pick or labels[0]]
    state = {"sid": first[0], "where": first[1], "view": "Health", "dirty": False, "sub": None}

    win = ctk.CTkToplevel(app)
    win.title("ARK World")
    win.transient(app)
    app.center_window(win, 1000, 760, fit=True)
    top = ctk.CTkFrame(win, fg_color="transparent")
    top.pack(fill="x", padx=16, pady=(14, 4))
    ctk.CTkLabel(top, text="ARK World", text_color=t["text_light"],
                 font=("Bahnschrift SemiBold", 18, "bold")).pack(side="left")
    target_var = ctk.StringVar(value=pick or labels[0])
    target_menu = ctk.CTkOptionMenu(top, values=labels, variable=target_var, width=300,
                                    command=lambda v: switch_target(v))
    target_menu.pack(side="left", padx=12)
    seg = ctk.CTkSegmentedButton(top, values=["Health", "Creatures", "Loot", "Stacks", "Engrams", "Crafting", "Levels", "Rules", "Plugins"],
                                 command=lambda v: switch_view(v))
    seg.set("Health")
    seg.pack(side="right")
    scope_lbl = ctk.CTkLabel(win, text="", anchor="w", text_color=t["text_muted"], font=("Segoe UI", 12))
    bar = ctk.CTkFrame(win, fg_color="transparent", height=1)   # empty on some views: no 200px gap then
    bar.pack(fill="x", padx=16, pady=(4, 0))
    body = ctk.CTkScrollableFrame(win, fg_color=t["bg_card"], corner_radius=10)
    body.pack(fill="both", expand=True, padx=16, pady=8)
    foot = ctk.CTkFrame(win, fg_color="transparent")
    foot.pack(fill="x", padx=16, pady=(0, 12))
    from core.window_fit import keep_on_screen
    keep_on_screen(body, foot)
    ctk.CTkButton(foot, text="Close", fg_color="transparent", border_width=1, border_color=t["border"],
                  command=lambda: close()).pack(side="right")
    ctk.CTkButton(foot, text="Passwords & names...", fg_color="transparent", border_width=1,
                  border_color=t["border"], text_color=t["text_muted"],
                  command=lambda: app.show_cluster_settings_dialog()).pack(side="left")

    def clear(frame):
        for w in frame.winfo_children():
            w.destroy()

    def close():
        if state["dirty"] and not app.ask_yes_no("Leave without saving?", "You have changes that aren't saved.",
                                                 parent=win):
            return
        win.destroy()

    def switch_target(v):
        state["sid"], state["where"] = by_label[v]
        state["sub"] = None
        load()

    def refresh_targets(select_sid=None, select_where="this"):
        nonlocal targets
        targets = ark_targets(mgr)
        by_label.clear()
        by_label.update({lbl: (sid, w) for lbl, sid, w in targets})
        target_menu.configure(values=[x[0] for x in targets])
        lbl = next((l for l, sid, w in targets if sid == select_sid and w == select_where), None)
        if lbl:
            target_var.set(lbl)
            switch_target(lbl)

    def switch_view(v):
        if state["dirty"] and not app.ask_yes_no("Leave without saving?", "You have changes that aren't saved.",
                                                 parent=win):
            seg.set(state["view"])
            return
        state["view"] = v
        state["sub"] = None
        load()

    def note(parent, text, color=None, wrap=900):
        lbl = ctk.CTkLabel(parent, text=text, anchor="w", justify="left", wraplength=wrap,
                           text_color=color or t["text_muted"], font=("Segoe UI", 12))
        lbl.pack(fill="x", padx=10, pady=(2, 4))
        return lbl

    def bg(fn, done, label=None):
        def work():
            try:
                res, err = fn(), None
            except Exception as e:
                res, err = None, str(e)
            later(app, lambda: done(res, err) if win.winfo_exists() else None)
        if label:
            app._show_status(label)
        threading.Thread(target=work, daemon=True).start()

    def saved(res, err):
        if err:
            app.show_error("ARK World", err, parent=win)
            return
        state["dirty"] = False
        app._show_status("Saved - " + (res or {}).get("note", ""))
        load()

    def set_scope(name, shared):
        say_scope(scope_text(state["where"], name, shared))

    def say_scope(text):
        scope_lbl.configure(text=text)
        # a lone server's name is already in the menu above: no second line repeating it
        if text and not scope_lbl.winfo_manager():
            scope_lbl.pack(fill="x", padx=18, before=bar)
        elif not text and scope_lbl.winfo_manager():
            scope_lbl.pack_forget()

    def separate(m):
        from core import ark_cluster
        from tkinter import filedialog

        def planned(plan, err):
            if err:
                app.show_error("ARK World", err, parent=win)
                return
            gb = plan["bytes"] / 1024 ** 3
            msg = ("Give %s its own install folder?\n\nTofu copies the install (%.1f GB) to:\n%s\n\n%s gets its "
                   "own Game.ini / GameUserSettings.ini, so its creatures, loot and rules can differ. Mods, the world and "
                   "transfers stay the same: every map is pointed at one shared cluster folder. Choose No to pick "
                   "another folder." % (m["name"], gb, plan["target"], m["name"]))
            if plan.get("left_out_note"):
                msg += "\n\n" + plan["left_out_note"]
            target = plan["target"]
            if not app.ask_yes_no("Own install folder", msg, parent=win):
                target = filedialog.askdirectory(parent=win, title="Pick an EMPTY folder for %s's install" % m["name"])
                if not target:
                    return
            prog = {"pct": 0.0}

            def tick():
                if win.winfo_exists() and prog.get("pct") is not None:
                    say_scope("Copying the install for %s... %.0f%%" % (m["name"], prog["pct"]))
                    win.after(700, tick)

            def done(res, err2):
                prog["pct"] = None
                if err2:
                    app.show_error("ARK World", err2, parent=win)
                    load()
                    return
                app._show_status(res["note"])
                refresh_targets(m["id"], "this")
            tick()
            bg(lambda: ark_cluster.separate(mgr, m["id"], target, user="desktop",
                                            progress=lambda p, _w: prog.__setitem__("pct", p) if prog.get("pct")
                                            is not None else None), done)
        bg(lambda: ark_cluster.separate_plan(mgr, m["id"]), planned, "Measuring the install...")

    def dirty(save_btn):
        state["dirty"] = True
        save_btn.configure(state="normal")

    def mod_pages():
        """What ui/ark_mods_ui.py needs from this window."""
        from ui import ark_mods_ui
        return ark_mods_ui, ark_mods_ui.context(
            ctk=ctk, app=app, win=win, t=t, mgr=mgr, state=state, bar=bar, body=body, note=note, bg=bg,
            clear=clear, dirty=dirty, saved=saved, load=lambda: load(), say_scope=say_scope,
            back=lambda: open_sub(None))

    def open_sub(name):
        if state["dirty"] and not app.ask_yes_no("Leave without saving?", "You have changes that aren't saved.",
                                                 parent=win):
            return
        state["sub"] = name
        load()

    # ------------------------------------------------------------------ health
    def live_text(m):
        bits = [m.get("state") or ("running" if m["running"] else "stopped")]
        if m["running"] and m.get("players") is not None:
            bits.append("%s%s playing" % (m["players"], "/%s" % m["max_players"] if m.get("max_players") else ""))
        if m["running"] and m.get("uptime"):
            u = int(m["uptime"])
            bits.append("up " + ("%dd %dh" % (u // 86400, u % 86400 // 3600) if u >= 86400 else
                                 "%dh %dm" % (u // 3600, u % 3600 // 60) if u >= 3600 else "%dm" % max(1, u // 60)))
        if (m.get("ports") or {}).get("game"):
            bits.append("port %s" % m["ports"]["game"])
        if m.get("update"):
            bits.append("update ready")
        return " · ".join(bits)

    def power_bar(r):
        from core import ark_cluster
        pw = r.get("power") or {}
        busy = pw.get("state") == "working"
        running = [m for m in r["maps"] if m["running"]]
        verbs = {"start": "Starting", "stop": "Stopping", "restart": "Restarting"}
        if busy:
            text = ark_cluster.power_text(pw)
        elif pw.get("note") and time.time() - (pw.get("finished") or 0) < 600:
            text = pw["note"]
        else:
            text = "%d playing across %d of %d maps running." % (r.get("players") or 0, len(running), len(r["maps"]))
        line = note(body, text, t["text_light"])
        row = ctk.CTkFrame(body, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=(0, 6))
        ask = {"start": ("Start all maps", "Start every stopped map, one at a time?"),
               "restart": ("Restart one by one", "Restart every running map one at a time? Players on each map get "
                                                 "a warning first and can move to another map while it restarts."),
               "stop": ("Stop all maps", "Stop every map? Players get a warning first, then everyone is "
                                         "disconnected.")}

        def go(op):
            if not app.ask_yes_no(ask[op][0], ask[op][1], parent=win):
                return
            bg(lambda: ark_cluster.power(mgr, state["sid"], op, user="desktop"), saved, verbs[op] + " maps...")
        for op, label, can in (("start", "Start all", len(running) < len(r["maps"])),
                               ("restart", "Restart one by one", bool(running)),
                               ("stop", "Stop all", bool(running))):
            ctk.CTkButton(row, text=label, width=150, fg_color=t["success"] if op == "start" else t["border"],
                          state="normal" if can and not busy else "disabled",
                          command=lambda o=op: go(o)).pack(side="left", padx=(0, 6))
        if busy and not state.get("pw_wait"):
            state["pw_wait"] = True
            drawn = (pw.get("done"), pw.get("current"), pw.get("phase"), time.time())

            def again():
                state["pw_wait"] = False
                if not (win.winfo_exists() and state["view"] == "Health" and not state["dirty"]):
                    return
                # the whole page is only drawn again when a map got done or a minute passed: redrawing
                # it every few seconds made it flicker and jump back to the top while you read it
                same = (pw.get("done"), pw.get("current"), pw.get("phase")) == drawn[:3]
                if pw.get("state") == "working" and same and time.time() - drawn[3] < 60:
                    try:
                        if line is not None and line.winfo_exists():
                            line.configure(text=ark_cluster.power_text(pw))
                    except Exception:
                        pass
                    state["pw_wait"] = True
                    win.after(5000, again)
                    return
                load()
            win.after(5000, again)

    def show_health(r):
        from core import ark_cluster
        set_scope(r["name"], len(r["maps"]) > 1)
        if not r["issues"]:
            note(body, "✅  Every map matches - mods, cluster ID and save folders are in order.", t["status_online"])
        for it in r["issues"]:
            row = ctk.CTkFrame(body, fg_color=t["bg_dark"], corner_radius=8)
            row.pack(fill="x", padx=6, pady=3)
            ctk.CTkLabel(row, text="●", width=16, text_color=t[DOT.get(it["level"], "text_muted")]).pack(
                side="left", padx=(10, 4), anchor="n", pady=8)
            left = ctk.CTkFrame(row, fg_color="transparent")
            left.pack(side="left", fill="x", expand=True, pady=6)
            ctk.CTkLabel(left, text=it["title"], anchor="w", justify="left", wraplength=700,
                         text_color=t["text_light"], font=("Segoe UI", 13, "bold")).pack(fill="x")
            ctk.CTkLabel(left, text=it["fix"], anchor="w", justify="left", wraplength=700,
                         text_color=t["text_muted"], font=("Segoe UI", 11)).pack(fill="x")
            if it.get("action") in FIX:
                def press(a=it["action"]):
                    if a in ASK:
                        from tkinter import messagebox
                        if not messagebox.askyesno("ARK World", ASK[a], parent=win):
                            return
                    bg(lambda: ark_cluster.fix(mgr, state["sid"], a, user="desktop"), saved, "Fixing...")
                ctk.CTkButton(row, text=FIX[it["action"]], width=150, fg_color=t["border"],
                              command=press).pack(side="right", padx=10)
        ctk.CTkLabel(body, text=("Maps in cluster " + r["cluster"]) if r["cluster"] else "Server", anchor="w",
                     text_color=t["text_light"], font=("Bahnschrift SemiBold", 14, "bold")).pack(
            fill="x", padx=10, pady=(14, 2))
        grid = ctk.CTkFrame(body, fg_color="transparent")
        grid.pack(fill="x", padx=10)
        for n, m in enumerate(r["maps"]):
            ctk.CTkLabel(grid, text="●", text_color=t["status_online"] if m["running"] else t["status_inactive"],
                         width=14).grid(row=n, column=0)
            ctk.CTkLabel(grid, text=m["name"], anchor="w", width=260, text_color=t["text_light"]).grid(
                row=n, column=1, sticky="w")
            ctk.CTkLabel(grid, text="%d mod%s" % (len(m["mods"]), "" if len(m["mods"]) == 1 else "s"),
                         anchor="w", width=90, text_color=t["text_muted"]).grid(row=n, column=2, sticky="w")
            ctk.CTkLabel(grid, text=live_text(m), anchor="w", width=250,
                         text_color=t["text_light"] if m["running"] else t["text_muted"]).grid(
                row=n, column=5, sticky="w", padx=(0, 8))
            ctk.CTkLabel(grid, text=("saves in " + m["save_dir"]) if m["save_dir"] else "default save folder",
                         anchor="w", text_color=t["text_muted"]).grid(row=n, column=3, sticky="w", padx=(0, 12))
            if r["cluster"] and m.get("own_install"):
                ctk.CTkLabel(grid, text="own settings", anchor="w", text_color=t["status_online"]).grid(
                    row=n, column=4, sticky="w", padx=8)
            elif r["cluster"] and len(r["maps"]) > 1:
                ctk.CTkButton(grid, text="Own settings...", width=120, height=24, fg_color=t["border"],
                              command=lambda m=m: separate(m)).grid(row=n, column=4, sticky="w", padx=8, pady=2)
        if r["cluster"] and len(r["maps"]) > 1:
            power_bar(r)
        if r["cluster"] and len(r["maps"]) > 1:
            note(body, "Want different creatures, loot or rules on one map? ARK keeps one set of settings per install "
                       "folder. Own settings copies the install for that map (it must be stopped; needs as much free "
                       "space as the install), then pick it in the list at the top to change its settings alone.")
        if r["cluster"]:
            note(body, "Cluster mods: %s. Change them in the Mods tab of any map (it updates every map). Before a "
                       "map starts Tofu puts this list back on it, so creatures can't vanish because one map is "
                       "missing a mod." % (", ".join(r["mods"] or []) or "none"))

    # --------------------------------------------------------------- creatures
    def show_creatures(r):
        from core import ark_cluster
        set_scope(r["scope"], r["shared"])
        rules = {x["from"]: x["to"] for x in r["rules"]}
        names = {c[1]: c[0] for c in ark_catalog.CREATURES}
        groups = []
        for c in ark_catalog.CREATURES:
            if c[2] not in groups:
                groups.append(c[2])
        mod_names = {x["cls"]: x["name"] for x in r.get("mod_things") or [] if x["kind"] == "creature"}
        extra = [k for k in rules if k not in names]
        extra += [k for k in mod_names if k not in extra and k not in names]
        by_map = set(r.get("by_map") or [])        # set apart per map on the By map page
        touched = set()                            # changed on this page: only these are written to every map
        extra += [k for k in by_map if k not in extra and k not in names]
        if extra:
            groups.insert(0, "Other / mods")
        groups.insert(0, "Changed")
        group_var = ctk.StringVar(value="Changed" if rules or r.get("by_map") else groups[1])
        q_var = ctk.StringVar()
        save_btn = ctk.CTkButton(bar, text="Save", width=90, fg_color=t["success"], state="disabled",
                                 command=lambda: bg(lambda: ark_cluster.save_spawns(
                                     mgr, state["sid"], [{"from": k, "to": v} for k, v in rules.items()],
                                     user="desktop", where=state["where"], touched=sorted(touched)),
                                     saved, "Saving creatures..."))
        ctk.CTkOptionMenu(bar, values=groups, variable=group_var, width=170,
                          command=lambda _v: render_rows()).pack(side="left")
        ctk.CTkEntry(bar, textvariable=q_var, placeholder_text="Find a creature...", width=150).pack(
            side="left", padx=8)
        q_var.trace_add("write", lambda *_: render_rows())
        ctk.CTkButton(bar, text="By map...", width=84, fg_color="transparent", border_width=1,
                      border_color=t["border"], command=lambda: open_sub("homes")).pack(side="left")
        ctk.CTkButton(bar, text="Mod list...", width=88, fg_color="transparent", border_width=1,
                      border_color=t["border"], command=lambda: open_mod_list("creature")).pack(side="left", padx=6)
        save_btn.pack(side="right")
        ctk.CTkButton(bar, text="Wipe wild creatures...", width=150, fg_color="transparent", border_width=1,
                      border_color=t["border"], command=lambda: wipe()).pack(side="right", padx=6)
        ctk.CTkButton(bar, text="Add mod creature...", width=140, fg_color="transparent", border_width=1,
                      border_color=t["border"], command=lambda: add_custom()).pack(side="right")
        note(body, "Turned-off creatures stop spawning on every map that uses these settings (ARK keeps one creature "
                   "list per install folder). Tamed ones are never touched; wild ones already out there stay until "
                   "they die - or wipe them once the maps have restarted.")
        if by_map:
            note(body, "%d creature%s set apart per map (By map...) and marked \"Set by map\". Changing one here "
                       "sets it the same on every map." % (len(by_map), " is" if len(by_map) == 1 else "s are"))
        rows_box = ctk.CTkFrame(body, fg_color="transparent")
        rows_box.pack(fill="x")

        def label_for(cls):
            to = rules.get(cls)
            if cls in by_map and cls not in touched:
                return "Set by map"
            if cls not in rules:
                return "Spawns"
            return "Never spawns" if not to else "→ " + names.get(to, to)

        def choose(cls, value, menu):
            if value == "Spawns":
                rules.pop(cls, None)
            elif value == "Never spawns":
                rules[cls] = ""
            else:
                pick_replacement(cls, menu)
                return
            touched.add(cls)
            menu.set(label_for(cls))
            dirty(save_btn)

        def pick_replacement(cls, menu):
            d = ctk.CTkToplevel(win)
            d.title("Replace " + names.get(cls, cls))
            d.transient(win)
            app.center_window(d, 360, 480, fit=True)
            fv = ctk.StringVar()
            ctk.CTkEntry(d, textvariable=fv, placeholder_text="Find...").pack(fill="x", padx=12, pady=10)
            lst = ctk.CTkScrollableFrame(d, fg_color=t["bg_card"])
            lst.pack(fill="both", expand=True, padx=12, pady=(0, 12))

            def fill(*_):
                clear(lst)
                q = fv.get().strip().lower()
                for n, c, _g in ark_catalog.CREATURES:
                    if c != cls and (not q or q in n.lower()):
                        ctk.CTkButton(lst, text=n, anchor="w", fg_color="transparent", hover_color=t["border"],
                                      text_color=t["text_light"],
                                      command=lambda c=c: (rules.__setitem__(cls, c), touched.add(cls),
                                                           menu.set(label_for(cls)),
                                                           dirty(save_btn), d.destroy())).pack(fill="x")
            fv.trace_add("write", fill)
            fill()
            d.protocol("WM_DELETE_WINDOW", lambda: (menu.set(label_for(cls)), d.destroy()))

        def render_rows():
            clear(rows_box)
            g = group_var.get()
            q = q_var.get().strip().lower()
            def mod_label(k):
                return mod_names.get(k) or names.get(k) or ark_catalog.pretty(k)
            items = [(mod_label(k), k) for k in extra] if g == "Other / mods" else \
                [(n, c) for n, c, gg in ark_catalog.CREATURES
                 if g == "Changed" and (c in rules or c in by_map) or gg == g]
            if g == "Changed":
                items += [(mod_label(k), k) for k in extra if k in rules or k in by_map]
            if q:
                items = [(n, c) for n, c, _g in ark_catalog.CREATURES if q in n.lower() or q in c.lower()]
                items += [(mod_label(k), k) for k in extra if q in mod_label(k).lower() or q in k.lower()]
            if not items:
                note(rows_box, "Nothing changed yet - every creature spawns normally." if g == "Changed"
                     else "No creature matches.")
                return
            for n, (name, cls) in enumerate(items[:80]):
                row = ctk.CTkFrame(rows_box, fg_color=t["bg_dark"] if cls in rules or cls in by_map else "transparent",
                                   corner_radius=6)
                row.grid(row=n // 2, column=n % 2, sticky="ew", padx=6, pady=2)
                rows_box.grid_columnconfigure(n % 2, weight=1)
                ctk.CTkLabel(row, text=name, anchor="w", width=200, text_color=t["text_light"]).pack(
                    side="left", padx=(8, 4))
                menu = ctk.CTkOptionMenu(row, values=["Spawns", "Never spawns", "Replace with..."], width=170)
                menu.configure(command=lambda v, c=cls, mm=menu: choose(c, v, mm))
                menu.set(label_for(cls))
                menu.pack(side="right", padx=6, pady=3)

        def add_custom():
            d = ctk.CTkInputDialog(text="Class name of the mod creature (e.g. MyDino_Character_BP_C):",
                                   title="Turn off a mod creature")
            v = (d.get_input() or "").strip()
            if not v:
                return
            import re
            if not re.match(r"^[\w\-.]+$", v):
                app.show_error("ARK World", "That doesn't look like a class name.", parent=win)
                return
            rules[v] = ""
            touched.add(v)
            if v not in extra:
                extra.append(v)
            group_var.set("Changed")
            render_rows()
            dirty(save_btn)

        def open_mod_list(kind):
            pages, c = mod_pages()
            pages.mod_list_dialog(c, kind, lambda: load())

        def wipe():
            if not app.ask_yes_no("Wipe wild creatures", "Kill every WILD creature on the running maps now? Tamed "
                                  "creatures are safe. New ones spawn using the current rules (restart the maps "
                                  "first if you just changed them).", parent=win):
                return
            bg(lambda: ark_cluster.wipe_wild(mgr, state["sid"], user="desktop", where=state["where"]),
               lambda res, err: app.show_error("ARK World", err, parent=win) if err
               else app._show_status(res["note"]), "Wiping wild creatures...")
        render_rows()

    # -------------------------------------------------------------------- loot
    def show_loot(r):
        from core import ark_cluster
        set_scope(r["scope"], r.get("shared"))
        loot = r["loot"]
        crate_names = {c[0]: c[1] for c in ark_catalog.CRATES}
        item_names = [i[0] for i in ark_catalog.ITEMS]
        item_cls = {i[0]: i[1] for i in ark_catalog.ITEMS}
        mod_items = {}                         # class -> name, from the cluster's mod list
        for x in r.get("mod_things") or []:
            if x["kind"] == "item":
                label = x["name"] if x["name"] not in item_cls else "%s (mod)" % x["name"]
                mod_items[x["cls"]] = label
                item_cls[label] = x["cls"]
        item_names = sorted(mod_items.values(), key=str.lower) + item_names
        tiers = [q[0] for q in ark_catalog.QUALITY_TIERS]
        tier_val = dict(ark_catalog.QUALITY_TIERS)

        def tier_of(v):
            best = min(ark_catalog.QUALITY_TIERS, key=lambda q: abs(q[1] - float(v or 0)))
            return best[0]

        def new_entry():
            return {"items": [{"cls": "", "weight": 1}], "weight": 1, "qty_min": 1, "qty_max": 1,
                    "quality_min": 0, "quality_max": 1.25, "blueprint": 0}

        def new_set(n=1):
            return {"name": "Set %d" % n, "weight": 1, "picks_min": 1, "picks_max": 1, "no_repeat": True,
                    "entries": [new_entry()]}

        def has_items(c):
            if c.get("advanced"):
                return True
            for s in c.get("sets") or []:
                if any(k[0].lower() in ("itemsetoverride", "itemsclasses") for k in s.get("keep") or []):
                    return True
                for e in s.get("entries") or []:
                    if any(i.get("cls") for i in e.get("items") or []):
                        return True
            return False

        def plain(c):
            return c if c.get("advanced") else {k: v for k, v in c.items() if k != "crate_name"}

        def do_save():
            for c in loot:
                if not has_items(c):
                    app.show_error("ARK World", "Add an item to %s or remove it." % c.get("crate_name"), parent=win)
                    return
            clean = [{"crate": c["crate"], "advanced": True, "raw": c["raw"]} if c.get("advanced") else plain(c)
                     for c in loot]
            bg(lambda: ark_cluster.save_loot(mgr, state["sid"], clean, user="desktop", where=state["where"]),
               saved, "Saving loot...")
        save_btn = ctk.CTkButton(bar, text="Save", width=90, fg_color=t["success"], state="disabled", command=do_save)
        add_var = ctk.StringVar(value="Change what a drop or crate gives...")
        ctk.CTkOptionMenu(bar, values=list(crate_names) + ["Other (type its class name)..."], variable=add_var,
                          width=300, dynamic_resizing=False, command=lambda v: add_crate(v)).pack(side="left")
        ctk.CTkButton(bar, text="Paste lines...", width=110, fg_color="transparent", border_width=1,
                      border_color=t["border"], command=lambda: paste_lines()).pack(side="left", padx=8)
        ctk.CTkButton(bar, text="Mod items into drops...", width=170, fg_color="transparent", border_width=1,
                      border_color=t["border"], command=lambda: mod_drops()).pack(side="left")
        save_btn.pack(side="right")
        note(body, "Supply drops, cave crates and boss / alpha drops. Add mixes your items into what the crate "
                   "normally gives; Replace means it only gives your items. A crate opens one or more item sets, "
                   "picked by how likely each is; each set gives a few of its items. Used after the maps restart.")
        box = ctk.CTkFrame(body, fg_color="transparent")
        box.pack(fill="x")

        def changed():
            dirty(save_btn)

        def mod_drops():
            pages, c = mod_pages()
            pages.drops_dialog(c, lambda: load())

        def add_crate(v):
            add_var.set("Change what a drop or crate gives...")
            cls = crate_names.get(v)
            if cls is None:
                d = ctk.CTkInputDialog(text="Class name of the crate or creature drop:", title="Other crate")
                cls = (d.get_input() or "").strip()
                if not cls:
                    return
            if any(c.get("crate") == cls for c in loot):
                app._show_status("That crate is already in the list")
                return
            loot.append({"crate": cls, "crate_name": ark_catalog.crate_name(cls), "mode": "add", "sets_min": 1,
                         "sets_max": 1, "no_repeat_sets": True, "sets": [new_set()]})
            render()
            changed()

        def paste_lines():
            d = ctk.CTkToplevel(win)
            d.title("Paste loot lines")
            d.transient(win)
            app.center_window(d, 720, 420, fit=True)
            note(d, "Paste ConfigOverrideSupplyCrateItems lines from a guide, another server or another tool. "
                    "Crates that are already in the list are replaced.")
            txt = ctk.CTkTextbox(d, height=260)
            txt.pack(fill="both", expand=True, padx=14, pady=6)

            def ok():
                text = txt.get("1.0", "end")
                d.destroy()

                def got(res, err):
                    if err:
                        app.show_error("ARK World", err, parent=win)
                        return
                    for c in res["loot"]:
                        old = next((x for x in loot if x.get("crate") == c.get("crate")), None)
                        if old is not None:
                            loot[loot.index(old)] = c
                        else:
                            loot.append(c)
                    render()
                    changed()
                    app._show_status("Added %d crate(s) from the pasted lines" % len(res["loot"]))
                bg(lambda: ark_cluster.loot_tools("paste", text=text), got)
            add_btn = ctk.CTkButton(d, text="Add these", command=ok)
            add_btn.pack(anchor="e", padx=14, pady=(0, 12))
            keep_on_screen(txt, add_btn)

        def show_odds(c):
            def got(res, err):
                if err:
                    app.show_error("ARK World", err, parent=win)
                    return
                rows = res["odds"]
                lines = ["%5.1f%%  %s  (about %g each time)" % (x["chance"], x["name"], x["avg_amount"])
                         for x in rows] or ["No items yet."]
                if res.get("add"):
                    lines.append("")
                    lines.append("The crate's normal loot comes on top of this (Add mode).")
                app.show_info("Odds for one opening - " + (c.get("crate_name") or c["crate"]), "\n".join(lines),
                              parent=win)
            bg(lambda: ark_cluster.loot_tools("odds", plain(c)), got)

        def copy_line(c):
            def got(res, err):
                if err:
                    app.show_error("ARK World", err, parent=win)
                    return
                win.clipboard_clear()
                win.clipboard_append(res["line"])
                app._show_status("Copied the Game.ini line for %s" % (c.get("crate_name") or c["crate"]))
            bg(lambda: ark_cluster.loot_tools("line", plain(c)), got)

        def copy_to(c, v):
            cls = crate_names.get(v)
            if not cls:
                return
            import copy as _copy
            dup = _copy.deepcopy(c)
            dup["crate"], dup["crate_name"] = cls, ark_catalog.crate_name(cls)
            old = next((x for x in loot if x.get("crate") == cls), None)
            if old is not None:
                if not app.ask_yes_no("Replace?", "%s already has its own items. Replace them?" % v, parent=win):
                    return
                loot[loot.index(old)] = dup
            else:
                loot.append(dup)
            render()
            changed()

        def num_entry(parent, value, width, on):
            v = ctk.StringVar(value=("%g" % value) if isinstance(value, (int, float)) else str(value))
            e = ctk.CTkEntry(parent, textvariable=v, width=width)

            def edited(*_):
                try:
                    on(float(v.get()))
                    changed()
                except ValueError:
                    pass
            v.trace_add("write", edited)
            return e

        def small_btn(parent, text, cmd, width=30):
            return ctk.CTkButton(parent, text=text, width=width, fg_color="transparent", border_width=1,
                                 border_color=t["border"], command=cmd)

        def item_box(parent, it):
            cb = ctk.CTkComboBox(parent, values=item_names, width=220,
                                 command=lambda v, it=it: (it.__setitem__("cls", item_cls.get(v, v)), changed()))
            cb.set((mod_items.get(it["cls"]) or ark_catalog.item_name(it["cls"])) if it.get("cls") else "")
            cb.bind("<FocusOut>", lambda e, it=it, cb=cb: (it.__setitem__(
                "cls", item_cls.get(cb.get(), cb.get().strip())), changed()))
            return cb

        def render_set(card, c, s):
            multi = len(c["sets"]) > 1
            sf = ctk.CTkFrame(card, fg_color="transparent", border_width=1 if multi else 0,
                              border_color=t["border"], corner_radius=8)
            sf.pack(fill="x", padx=10, pady=4)
            hd = ctk.CTkFrame(sf, fg_color="transparent")
            hd.pack(fill="x", padx=6, pady=(6, 2))
            if multi:
                nv = ctk.StringVar(value=s.get("name") or "")
                ctk.CTkEntry(hd, textvariable=nv, width=150).pack(side="left")
                nv.trace_add("write", lambda *_, s=s, nv=nv: (s.__setitem__("name", nv.get()), changed()))
                ctk.CTkLabel(hd, text="how likely", text_color=t["text_muted"]).pack(side="left", padx=(10, 4))
                num_entry(hd, s.get("weight") or 1, 50, lambda v, s=s: s.__setitem__("weight", max(0.0, v))).pack(
                    side="left")
                small_btn(hd, "Remove set", lambda c=c, s=s: (c["sets"].remove(s), render(), changed()),
                          90).pack(side="right")
            ctk.CTkLabel(hd, text="gives", text_color=t["text_muted"]).pack(side="left", padx=(10, 4))
            num_entry(hd, s.get("picks_min", 1), 46, lambda v, s=s: s.__setitem__("picks_min", max(0, int(v)))).pack(
                side="left")
            ctk.CTkLabel(hd, text="to", text_color=t["text_muted"]).pack(side="left", padx=4)
            num_entry(hd, s.get("picks_max", 1), 46, lambda v, s=s: s.__setitem__("picks_max", max(1, int(v)))).pack(
                side="left")
            ctk.CTkLabel(hd, text="of these", text_color=t["text_muted"]).pack(side="left", padx=4)
            nr = ctk.BooleanVar(value=bool(s.get("no_repeat", True)))
            ctk.CTkCheckBox(hd, text="no repeats", variable=nr,
                            command=lambda s=s, nr=nr: (s.__setitem__("no_repeat", nr.get()), changed())).pack(
                side="left", padx=10)
            if s.get("keep"):
                note(sf, "Has extra settings from another tool - kept as they are.")
            tbl = ctk.CTkFrame(sf, fg_color="transparent")
            tbl.pack(fill="x", padx=6, pady=(0, 4))
            for col, h in enumerate(("Item", "Amount", "up to", "Quality from", "to", "Blueprint %",
                                     "How likely", "", "")):
                ctk.CTkLabel(tbl, text=h, text_color=t["text_muted"], font=("Segoe UI", 11)).grid(
                    row=0, column=col, sticky="w", padx=3)
            row = 1
            for e in s["entries"]:
                if not e.get("items"):
                    e["items"] = [{"cls": "", "weight": 1}]
                item_box(tbl, e["items"][0]).grid(row=row, column=0, padx=3, pady=2)
                num_entry(tbl, e.get("qty_min", 1), 60, lambda v, e=e: e.__setitem__("qty_min", v)).grid(
                    row=row, column=1, padx=3)
                num_entry(tbl, e.get("qty_max", 1), 60, lambda v, e=e: e.__setitem__("qty_max", v)).grid(
                    row=row, column=2, padx=3)
                for col, key in ((3, "quality_min"), (4, "quality_max")):
                    om = ctk.CTkOptionMenu(tbl, values=tiers, width=120,
                                           command=lambda v, e=e, key=key: (e.__setitem__(key, tier_val[v]),
                                                                            changed()))
                    om.set(tier_of(e.get(key)))
                    om.grid(row=row, column=col, padx=3)
                num_entry(tbl, round(float(e.get("blueprint") or 0) * 100), 60,
                          lambda v, e=e: e.__setitem__("blueprint", min(100.0, max(0.0, v)) / 100)).grid(
                    row=row, column=5, padx=3)
                num_entry(tbl, e.get("weight") or 1, 60, lambda v, e=e: e.__setitem__("weight", v)).grid(
                    row=row, column=6, padx=3)
                small_btn(tbl, "+ or", lambda e=e: (e["items"].append({"cls": "", "weight": 1}), render()),
                          50).grid(row=row, column=7, padx=3)
                small_btn(tbl, "✕", lambda s=s, e=e: (s["entries"].remove(e), render(), changed())).grid(
                    row=row, column=8, padx=3)
                if e.get("keep"):
                    ctk.CTkLabel(tbl, text="+ kept settings", text_color=t["text_muted"],
                                 font=("Segoe UI", 10)).grid(row=row + 1, column=0, sticky="w", padx=3)
                row += 1
                for it in e["items"][1:]:
                    ctk.CTkLabel(tbl, text="or", text_color=t["text_muted"]).grid(row=row, column=0, sticky="w",
                                                                                padx=3)
                    item_box(tbl, it).grid(row=row, column=0, padx=(28, 3), pady=2, sticky="e")
                    ctk.CTkLabel(tbl, text="how likely", text_color=t["text_muted"],
                                 font=("Segoe UI", 11)).grid(row=row, column=5, sticky="e", padx=3)
                    num_entry(tbl, it.get("weight") or 1, 60, lambda v, it=it: it.__setitem__("weight", v)).grid(
                        row=row, column=6, padx=3)
                    small_btn(tbl, "✕", lambda e=e, it=it: (e["items"].remove(it), render(), changed())).grid(
                        row=row, column=8, padx=3)
                    row += 1
                if e.get("keep"):
                    row += 1
            small_btn(sf, "+ Item", lambda s=s: (s["entries"].append(new_entry()), render(), changed()),
                      80).pack(anchor="w", padx=6, pady=(0, 6))

        def render():
            clear(box)
            if not loot:
                note(box, "No changes yet - every drop gives ARK's normal loot.")
            others = list(crate_names)
            for c in loot:
                card = ctk.CTkFrame(box, fg_color=t["bg_dark"], corner_radius=10)
                card.pack(fill="x", padx=6, pady=5)
                hd = ctk.CTkFrame(card, fg_color="transparent")
                hd.pack(fill="x", padx=10, pady=(8, 4))
                ctk.CTkLabel(hd, text=c.get("crate_name") or c.get("crate"), anchor="w", text_color=t["text_light"],
                             font=("Segoe UI", 13, "bold")).pack(side="left")
                small_btn(hd, "Remove", lambda c=c: (loot.remove(c), render(), changed()), 70).pack(side="right")
                if c.get("advanced"):
                    note(card, "This line couldn't be read as a list - kept exactly as it is.")
                    continue
                cv = ctk.StringVar(value="Copy to...")
                ctk.CTkOptionMenu(hd, values=others, variable=cv, width=120, dynamic_resizing=False,
                                  command=lambda v, c=c, cv=cv: (cv.set("Copy to..."), copy_to(c, v))).pack(
                    side="right", padx=4)
                small_btn(hd, "Copy line", lambda c=c: copy_line(c), 80).pack(side="right", padx=4)
                small_btn(hd, "Odds", lambda c=c: show_odds(c), 60).pack(side="right", padx=4)
                mode = ctk.CTkOptionMenu(hd, values=["Add to its normal loot", "Replace its loot"], width=190,
                                         command=lambda v, c=c: (c.__setitem__("mode", "add" if v.startswith("Add")
                                                                               else "replace"), changed()))
                mode.set("Add to its normal loot" if c.get("mode") == "add" else "Replace its loot")
                mode.pack(side="right", padx=8)
                c.setdefault("sets", [])
                if not c["sets"]:
                    c["sets"].append(new_set())
                if len(c["sets"]) > 1:
                    rw = ctk.CTkFrame(card, fg_color="transparent")
                    rw.pack(fill="x", padx=10)
                    ctk.CTkLabel(rw, text="Opens", text_color=t["text_muted"]).pack(side="left")
                    num_entry(rw, c.get("sets_min", 1), 46,
                              lambda v, c=c: c.__setitem__("sets_min", max(0, int(v)))).pack(side="left", padx=4)
                    ctk.CTkLabel(rw, text="to", text_color=t["text_muted"]).pack(side="left")
                    num_entry(rw, c.get("sets_max", 1), 46,
                              lambda v, c=c: c.__setitem__("sets_max", max(1, int(v)))).pack(side="left", padx=4)
                    ctk.CTkLabel(rw, text="sets", text_color=t["text_muted"]).pack(side="left")
                    nrs = ctk.BooleanVar(value=bool(c.get("no_repeat_sets", True)))
                    ctk.CTkCheckBox(rw, text="never the same set twice", variable=nrs,
                                    command=lambda c=c, nrs=nrs: (c.__setitem__("no_repeat_sets", nrs.get()),
                                                                  changed())).pack(side="left", padx=10)
                if c.get("keep"):
                    note(card, "Has extra settings from another tool - kept as they are.")
                for s in c["sets"]:
                    render_set(card, c, s)
                small_btn(card, "+ Item set", lambda c=c: (c["sets"].append(new_set(len(c["sets"]) + 1)), render(),
                                                         changed()), 100).pack(anchor="w", padx=10, pady=(0, 8))
        render()

    # ------------------------------------------------------------------ stacks
    def show_stacks(r):
        from core import ark_cluster
        set_scope(r["scope"], r.get("shared"))
        rows = r["rows"]
        item_names = [i[0] for i in ark_catalog.ITEMS]
        item_cls = {i[0]: i[1] for i in ark_catalog.ITEMS}
        mod_items = {}                         # class -> name, from the cluster's mod list
        for x in r.get("mod_things") or []:
            if x["kind"] == "item":
                label = x["name"] if x["name"] not in item_cls else "%s (mod)" % x["name"]
                mod_items[x["cls"]] = label
                item_cls[label] = x["cls"]
        item_names = sorted(mod_items.values(), key=str.lower) + item_names
        groups = []
        for i in ark_catalog.ITEMS:
            if i[2] not in groups:
                groups.append(i[2])
        mult = {"value": None}

        def do_save():
            good = [x for x in rows if x.get("cls")]

            def work():
                if mult["value"] is not None:
                    ark_cluster.save_rules(mgr, state["sid"], {"ItemStackSizeMultiplier": mult["value"]},
                                           user="desktop", where=state["where"])
                return ark_cluster.save_stacks(mgr, state["sid"], good, user="desktop", where=state["where"])
            bg(work, saved, "Saving stack sizes...")
        save_btn = ctk.CTkButton(bar, text="Save", width=90, fg_color=t["success"], state="disabled", command=do_save)
        ctk.CTkLabel(bar, text="Every item ×", text_color=t["text_muted"]).pack(side="left")
        mv = ctk.StringVar(value=r.get("multiplier") or "")
        ctk.CTkEntry(bar, textvariable=mv, width=70, placeholder_text="1").pack(side="left", padx=6)
        mv.trace_add("write", lambda *_: (mult.__setitem__("value", mv.get().strip()), dirty(save_btn)))
        gv = ctk.StringVar(value="Set a whole group...")

        def set_group(g):
            gv.set("Set a whole group...")
            d = ctk.CTkInputDialog(text="Stack size for every item in %s:" % g, title="Stack size")
            try:
                n = int((d.get_input() or "").strip())
            except ValueError:
                return
            if n < 1:
                return
            for name, cls, grp in ark_catalog.ITEMS:
                if grp != g:
                    continue
                hit = next((x for x in rows if x.get("cls") == cls), None)
                if hit:
                    hit["max"] = n
                else:
                    rows.append({"cls": cls, "max": n, "ignore_multiplier": True})
            render()
            dirty(save_btn)
        ctk.CTkOptionMenu(bar, values=groups, variable=gv, width=190, dynamic_resizing=False,
                          command=set_group).pack(side="left", padx=8)
        save_btn.pack(side="right")
        note(body, "How many of an item fit in one slot. The multiplier changes every item; the list sets exact "
                   "sizes. Exact means the multiplier doesn't apply to that item. Used after the maps restart.")
        box = ctk.CTkFrame(body, fg_color="transparent")
        box.pack(fill="x")

        def render():
            clear(box)
            for col, h in enumerate(("Item", "Stack size", "Exact", "")):
                ctk.CTkLabel(box, text=h, text_color=t["text_muted"], font=("Segoe UI", 11)).grid(
                    row=0, column=col, sticky="w", padx=4)
            for n, x in enumerate(rows, start=1):
                cb = ctk.CTkComboBox(box, values=item_names, width=260,
                                     command=lambda v, x=x: (x.__setitem__("cls", item_cls.get(v, v)),
                                                             dirty(save_btn)))
                cb.set(ark_catalog.item_name(x["cls"]) if x.get("cls") else "")
                cb.bind("<FocusOut>", lambda e, x=x, cb=cb: (x.__setitem__(
                    "cls", item_cls.get(cb.get(), cb.get().strip())), dirty(save_btn)))
                cb.grid(row=n, column=0, padx=4, pady=2)
                sv = ctk.StringVar(value=str(x.get("max") or 1))

                def size(*_, x=x, sv=sv):
                    try:
                        x["max"] = max(1, int(sv.get()))
                        dirty(save_btn)
                    except ValueError:
                        pass
                sv.trace_add("write", size)
                ctk.CTkEntry(box, textvariable=sv, width=90).grid(row=n, column=1, padx=4)
                ev = ctk.BooleanVar(value=x.get("ignore_multiplier", True) is not False)
                ctk.CTkCheckBox(box, text="", variable=ev, width=30,
                                command=lambda x=x, ev=ev: (x.__setitem__("ignore_multiplier", ev.get()),
                                                            dirty(save_btn))).grid(row=n, column=2, padx=4)
                ctk.CTkButton(box, text="✕", width=30, fg_color="transparent", border_width=1,
                              border_color=t["border"],
                              command=lambda x=x: (rows.remove(x), render(), dirty(save_btn))).grid(
                    row=n, column=3, padx=4)
            ctk.CTkButton(box, text="+ Item", width=80, fg_color="transparent", border_width=1,
                          border_color=t["border"],
                          command=lambda: (rows.append({"cls": "", "max": 100, "ignore_multiplier": True}), render(),
                                           dirty(save_btn))).grid(row=len(rows) + 1, column=0, sticky="w", padx=4,
                                                                  pady=6)
        render()

    # ----------------------------------------------------------------- engrams
    def show_engrams(r):
        from core import ark_cluster, ark_engrams
        set_scope(r["scope"], r.get("shared"))
        model = {"rows": r["rows"], "only_listed": bool(r.get("only_listed")), "unlock_all": bool(r.get("unlock_all")),
                 "points_per_level": list(r.get("points_per_level") or [])}
        touched = set()
        cat = ark_engrams.catalog()
        known = {e["cls"].lower() for e in cat}
        by_cls = {x["cls"].lower(): x for x in model["rows"]}
        groups = []
        for e in cat:
            if e["group"] not in groups:
                groups.append(e["group"])
        view = {"q": "", "g": "All engrams"}
        MAX = 60

        def is_set(x):
            return bool(x and (x.get("hidden") or x.get("remove_prereq") or x.get("level") is not None
                               or x.get("points") is not None or x.get("auto") is not None or x.get("keep")))

        def get(e):
            k = e["cls"].lower()
            if k not in by_cls:
                by_cls[k] = {"cls": e["cls"], "name": e["name"], "hidden": False, "remove_prereq": False,
                             "level": None, "points": None, "auto": None, "keep": []}
                model["rows"].append(by_cls[k])
            return by_cls[k]

        def drop(e):
            x = by_cls.pop(e["cls"].lower(), None)
            if x:
                model["rows"].remove(x)

        def shown():
            q, g = view["q"].lower(), view["g"]
            items = list(cat) + [{"name": x.get("name") or x["cls"], "cls": x["cls"], "level": None, "points": None,
                                  "group": "Mods and others"} for x in model["rows"] if x["cls"].lower() not in known]
            out = []
            for e in items:
                if q and q not in e["name"].lower() and q not in e["cls"].lower():
                    continue
                x = by_cls.get(e["cls"].lower())
                if g == "Changed only" and not (is_set(x) or (model["only_listed"] and x)):
                    continue
                if g not in ("All engrams", "Changed only") and e["group"] != g:
                    continue
                out.append(e)
            return out

        def do_save():
            m = {"rows": [x for x in model["rows"] if model["only_listed"] or is_set(x)]}
            for k in touched:
                m[k] = model[k]
            bg(lambda: ark_cluster.save_engrams(mgr, state["sid"], m, user="desktop", where=state["where"]),
               saved, "Saving engrams...")
        save_btn = ctk.CTkButton(bar, text="Save", width=90, fg_color=t["success"], state="disabled", command=do_save)
        qv = ctk.StringVar(value="")
        ctk.CTkEntry(bar, textvariable=qv, width=180, placeholder_text="Search engrams").pack(side="left")
        gv = ctk.StringVar(value="All engrams")
        ctk.CTkOptionMenu(bar, values=["All engrams", "Changed only"] + groups + ["Mods and others"], variable=gv,
                          width=170, dynamic_resizing=False,
                          command=lambda v: (view.__setitem__("g", v), render())).pack(side="left", padx=6)
        BULK = {"Hide them": "hide", "Show them": "show", "Free at their level": "free", "Free at level 1": "free1",
                "No prerequisites": "prereq", "Set the level...": "level", "Set the points...": "points",
                "Undo my changes": "clear"}
        bv = ctk.StringVar(value="For the engrams shown...")

        def bulk(label):
            bv.set("For the engrams shown...")
            op, items = BULK[label], shown()
            if not items:
                return
            n = None
            if op in ("level", "points"):
                d = ctk.CTkInputDialog(text="%s for the %d engrams shown:" % (
                    "Level needed" if op == "level" else "Engram points", len(items)), title="Engrams")
                try:
                    n = int((d.get_input() or "").strip())
                except ValueError:
                    return
                if n < 0:
                    return
            if len(items) > 40 and not app.ask_yes_no("Change them all?", "Change all %d engrams shown?" % len(items),
                                                      parent=win):
                return
            for e in items:
                x = by_cls.get(e["cls"].lower())
                if op == "clear":
                    if x and model["only_listed"]:
                        x.update(hidden=False, remove_prereq=False, level=None, points=None, auto=None)
                    elif x:
                        drop(e)
                    continue
                if not x and op == "show" and not model["only_listed"]:
                    continue
                x = get(e)
                if op == "hide":
                    x["hidden"] = True
                elif op == "show":
                    x["hidden"] = False
                elif op == "prereq":
                    x["remove_prereq"] = True
                elif op == "free":
                    x["auto"] = x["level"] if x["level"] is not None else (e["level"] or 1)
                elif op == "free1":
                    x["auto"] = 1
                else:
                    x[op] = n
            render()
            dirty(save_btn)
        ctk.CTkOptionMenu(bar, values=list(BULK), variable=bv, width=190, dynamic_resizing=False,
                          command=bulk).pack(side="left", padx=6)
        save_btn.pack(side="right")

        opts = ctk.CTkFrame(body, fg_color="transparent")
        opts.pack(fill="x", padx=6, pady=(4, 2))
        av = ctk.BooleanVar(value=model["unlock_all"])
        ov = ctk.BooleanVar(value=model["only_listed"])

        def flag(k, var):
            if k == "only_listed" and var.get() and not app.ask_yes_no(
                    "Only listed engrams?", "Only engrams ticked in the Allowed column can be learned, and everything "
                    "else is hidden. Turn it on?", parent=win):
                var.set(False)
                return
            model[k] = var.get()
            touched.add(k)
            render()
            dirty(save_btn)
        ctk.CTkCheckBox(opts, text="Everyone knows every engram right away (no points needed)", variable=av,
                        command=lambda: flag("unlock_all", av)).pack(anchor="w", pady=2)
        ctk.CTkCheckBox(opts, text="Only the engrams I tick can be learned - everything else is hidden", variable=ov,
                        command=lambda: flag("only_listed", ov)).pack(anchor="w", pady=2)
        pts_lbl = note(body, "")
        prow = ctk.CTkFrame(body, fg_color="transparent")
        prow.pack(fill="x", padx=6)
        pv, lv, sv = ctk.StringVar(value=""), ctk.StringVar(value=""), ctk.StringVar(value="")
        for text, var, w, ph in (("Give", pv, 70, "20"), ("points every level, for", lv, 70, "105"),
                                 ("levels, plus", sv, 60, "0")):
            ctk.CTkLabel(prow, text=text, text_color=t["text_muted"]).pack(side="left", padx=(0, 4))
            ctk.CTkEntry(prow, textvariable=var, width=w, placeholder_text=ph).pack(side="left", padx=(0, 6))
        ctk.CTkLabel(prow, text="more every 10 levels", text_color=t["text_muted"]).pack(side="left", padx=(0, 6))

        def fill():
            try:
                model["points_per_level"] = ark_engrams.points_plan(pv.get().strip(), lv.get().strip(),
                                                                    sv.get().strip() or 0)
            except ValueError as e:
                app.show_error("Engram points", str(e), parent=win)
                return
            touched.add("points_per_level")
            summary()
            dirty(save_btn)

        def default_points():
            model["points_per_level"] = []
            touched.add("points_per_level")
            summary()
            dirty(save_btn)
        small = dict(fg_color="transparent", border_width=1, border_color=t["border"])
        ctk.CTkButton(prow, text="Use these", width=90, command=fill, **small).pack(side="left", padx=4)
        ctk.CTkButton(prow, text="ARK's amounts", width=110, command=default_points, **small).pack(side="left", padx=4)
        note(body, "Make the points list as long as your highest player level - levels past the end give no points."
             + (" %d older engram lines by number from another tool stay as they are." % r["old_lines"]
                if r.get("old_lines") else ""))
        shown_lbl = note(body, "")
        box = ctk.CTkFrame(body, fg_color="transparent")
        box.pack(fill="x")
        mrow = ctk.CTkFrame(body, fg_color="transparent")
        mrow.pack(fill="x", padx=6, pady=6)
        mv = ctk.StringVar(value="")
        ctk.CTkEntry(mrow, textvariable=mv, width=320,
                     placeholder_text="Engram class from a mod, e.g. EngramEntry_MyItem_C").pack(side="left")

        def add_mod():
            v = mv.get().strip()
            if not v or not all(c.isalnum() or c in "_-." for c in v):
                app.show_error("Engrams", "Type a class name like EngramEntry_MyItem_C", parent=win)
                return
            get({"cls": v, "name": v})
            mv.set("")
            qv.set(v)
            dirty(save_btn)
        ctk.CTkButton(mrow, text="+ Add", width=70, command=add_mod, **small).pack(side="left", padx=6)

        def summary():
            ppl = model["points_per_level"]
            need = 0
            for e in cat:
                x = by_cls.get(e["cls"].lower())
                if e["level"] == 0 or (x and x.get("hidden")) or (model["only_listed"] and not x):
                    continue
                need += x["points"] if x and x.get("points") is not None else e["points"]
            changed = len([x for x in model["rows"] if is_set(x)])
            pts_lbl.configure(text="%s. Engram points per level: %s. Learning every engram costs %d points." % (
                "%d engrams changed" % changed if changed else "No engrams changed",
                "%d levels set, %d points in total" % (len(ppl), sum(ppl)) if ppl else "ARK's normal amounts", need))

        def num_entry(parent, x_getter, e, field, width=60):
            x = by_cls.get(e["cls"].lower()) or {}
            var = ctk.StringVar(value="" if x.get(field) is None else str(x[field]))
            ph = "no" if field == "auto" else ("" if e.get(field) is None else str(e[field]))

            def edited(*_):
                s = var.get().strip()
                if s and not s.isdigit():
                    return
                x_getter(e)[field] = int(s) if s else None
                summary()
                dirty(save_btn)
            var.trace_add("write", edited)
            return ctk.CTkEntry(parent, textvariable=var, width=width, placeholder_text=ph)

        def render():
            clear(box)
            items = shown()
            shown_lbl.configure(text=("Showing %d of %d - search or pick a group to narrow it down." % (MAX, len(items)))
                                if len(items) > MAX else "%d engrams. Blank level or points = the game's normal value."
                                % len(items))
            heads = (["Allowed"] if model["only_listed"] else []) + ["Engram", "Level", "Points", "Hidden",
                                                                      "No prereq.", "Free at level"]
            for col, h in enumerate(heads):
                ctk.CTkLabel(box, text=h, text_color=t["text_muted"], font=("Segoe UI", 11)).grid(
                    row=0, column=col, sticky="w", padx=4)
            for n, e in enumerate(items[:MAX], start=1):
                x = by_cls.get(e["cls"].lower())
                col = 0
                if model["only_listed"]:
                    iv = ctk.BooleanVar(value=bool(x))

                    def allow(e=e, iv=iv):
                        get(e) if iv.get() else drop(e)
                        summary()
                        dirty(save_btn)
                    ctk.CTkCheckBox(box, text="", variable=iv, width=30, command=allow).grid(row=n, column=0, padx=4)
                    col = 1
                ctk.CTkLabel(box, text=e["name"] + (" (mod)" if e["group"] == "Mods and others" else ""),
                             anchor="w", text_color=t["accent_gold"] if is_set(x) else t["text_light"]).grid(
                    row=n, column=col, sticky="w", padx=4)
                num_entry(box, get, e, "level").grid(row=n, column=col + 1, padx=4, pady=1)
                num_entry(box, get, e, "points").grid(row=n, column=col + 2, padx=4)
                for c2, field in ((col + 3, "hidden"), (col + 4, "remove_prereq")):
                    bv2 = ctk.BooleanVar(value=bool(x and x.get(field)))
                    ctk.CTkCheckBox(box, text="", variable=bv2, width=30,
                                    command=lambda e=e, f=field, v=bv2: (get(e).__setitem__(f, v.get()), summary(),
                                                                         dirty(save_btn))).grid(row=n, column=c2, padx=4)
                num_entry(box, get, e, "auto").grid(row=n, column=col + 5, padx=4)
            summary()
        qv.trace_add("write", lambda *_: (view.__setitem__("q", qv.get().strip()), render()))
        render()

    # ---------------------------------------------------------------- crafting
    def show_crafting(r):
        from core import ark_cluster
        set_scope(r["scope"], r.get("shared"))
        rows = r["rows"]
        item_names = [i[0] for i in ark_catalog.ITEMS]
        item_cls = {i[0]: i[1] for i in ark_catalog.ITEMS}
        mod_items = {}                         # class -> name, from the cluster's mod list
        for x in r.get("mod_things") or []:
            if x["kind"] == "item":
                label = x["name"] if x["name"] not in item_cls else "%s (mod)" % x["name"]
                mod_items[x["cls"]] = label
                item_cls[label] = x["cls"]
        item_names = sorted(mod_items.values(), key=str.lower) + item_names

        def do_save():
            good = []
            for x in rows:
                if x.get("advanced"):
                    good.append({"advanced": True, "raw": x["raw"]})
                elif x.get("cls"):
                    good.append({"cls": x["cls"], "keep": x.get("keep") or [],
                                 "resources": [y for y in x["resources"] if y.get("cls")]})
            bg(lambda: ark_cluster.save_crafting(mgr, state["sid"], good, user="desktop", where=state["where"]),
               saved, "Saving crafting costs...")
        save_btn = ctk.CTkButton(bar, text="Save", width=90, fg_color=t["success"], state="disabled", command=do_save)
        ctk.CTkLabel(bar, text="What each item takes to craft. Items not listed cost what they normally do.",
                     text_color=t["text_muted"]).pack(side="left")
        save_btn.pack(side="right")
        box = ctk.CTkFrame(body, fg_color="transparent")
        box.pack(fill="x")
        small = dict(fg_color="transparent", border_width=1, border_color=t["border"])

        def combo(parent, x, width):
            cb = ctk.CTkComboBox(parent, values=item_names, width=width,
                                 command=lambda v, x=x: (x.__setitem__("cls", item_cls.get(v, v)), dirty(save_btn)))
            cb.set(ark_catalog.item_name(x["cls"]) if x.get("cls") else "")
            cb.bind("<FocusOut>", lambda e, x=x, cb=cb: (x.__setitem__(
                "cls", item_cls.get(cb.get(), cb.get().strip())), dirty(save_btn)))
            return cb

        def render():
            clear(box)
            if not rows:
                note(box, "No crafting costs changed yet. Add an item to set what it takes to craft.")
            for x in rows:
                card = ctk.CTkFrame(box, fg_color=t["bg_dark"], corner_radius=8)
                card.pack(fill="x", padx=6, pady=4)
                head = ctk.CTkFrame(card, fg_color="transparent")
                head.pack(fill="x", padx=8, pady=(6, 2))
                if x.get("advanced"):
                    ctk.CTkLabel(head, text="Line from another tool - kept as written", anchor="w",
                                 text_color=t["text_muted"]).pack(side="left")
                else:
                    combo(head, x, 280).pack(side="left")
                ctk.CTkButton(head, text="✕", width=30, command=lambda x=x: (rows.remove(x), render(),
                                                                          dirty(save_btn)), **small).pack(side="right")
                if x.get("advanced"):
                    note(card, x["raw"][:300])
                    continue
                grid = ctk.CTkFrame(card, fg_color="transparent")
                grid.pack(fill="x", padx=8)
                for col, h in enumerate(("Needs", "Amount", "Exact", "")):
                    ctk.CTkLabel(grid, text=h, text_color=t["text_muted"], font=("Segoe UI", 11)).grid(
                        row=0, column=col, sticky="w", padx=4)
                for n, y in enumerate(x["resources"], start=1):
                    combo(grid, y, 240).grid(row=n, column=0, padx=4, pady=2)
                    av = ctk.StringVar(value=("%g" % y.get("amount", 1)))

                    def amount(*_, y=y, av=av):
                        try:
                            y["amount"] = float(av.get())
                            dirty(save_btn)
                        except ValueError:
                            pass
                    av.trace_add("write", amount)
                    ctk.CTkEntry(grid, textvariable=av, width=80).grid(row=n, column=1, padx=4)
                    ev = ctk.BooleanVar(value=bool(y.get("exact")))
                    ctk.CTkCheckBox(grid, text="", variable=ev, width=30,
                                    command=lambda y=y, ev=ev: (y.__setitem__("exact", ev.get()),
                                                                dirty(save_btn))).grid(row=n, column=2, padx=4)
                    ctk.CTkButton(grid, text="✕", width=30, command=lambda x=x, y=y: (
                        x["resources"].remove(y), render(), dirty(save_btn)), **small).grid(row=n, column=3, padx=4)
                ctk.CTkButton(card, text="+ Resource", width=100, command=lambda x=x: (
                    x["resources"].append({"cls": "", "amount": 1, "exact": False}), render(), dirty(save_btn)),
                    **small).pack(anchor="w", padx=12, pady=(2, 8))
            ctk.CTkButton(box, text="+ Item", width=80, command=lambda: (
                rows.append({"cls": "", "keep": [], "resources": [{"cls": "", "amount": 1, "exact": False}]}),
                render(), dirty(save_btn)), **small).pack(anchor="w", padx=8, pady=6)
        render()

    # ------------------------------------------------------------------ levels
    def show_levels(r):
        from core import ark_cluster, ark_levels
        set_scope(r["scope"], r.get("shared"))
        model = {k: r.get(k) for k in ("player", "dino", "max_xp_player", "max_xp_dino")}
        model["player"], model["dino"] = list(model["player"] or []), list(model["dino"] or [])
        save_btn = ctk.CTkButton(bar, text="Save", width=90, fg_color=t["success"], state="disabled",
                                 command=lambda: bg(lambda: ark_cluster.save_levels(
                                     mgr, state["sid"], model, user="desktop", where=state["where"]),
                                     saved, "Saving levels..."))
        ctk.CTkLabel(bar, text="How much XP each level takes and how high players and tamed creatures can go.",
                     text_color=t["text_muted"]).pack(side="left")
        save_btn.pack(side="right")
        if r.get("advanced"):
            note(body, "These maps have level lines Tofu can't show. They stay as they are unless you make new "
                       "levels here and save.", t["warning"])
        small = dict(fg_color="transparent", border_width=1, border_color=t["border"])
        parts = {}

        def summary(who):
            xp = model[who]
            p = parts[who]
            p["sum"].configure(text=("%d levels, the top one needs {:,} XP".format(xp[-1]) % (len(xp) + 1))
                               if xp else "ARK's normal levels")
            picks = sorted({i for i in (0, 1, 3, 8, 18, 28, 48, 73, 98, len(xp) - 2, len(xp) - 1) if 0 <= i < len(xp)})
            p["preview"].configure(text="   ".join("Level %d: {:,}".format(xp[i]) % (i + 2) for i in picks))
            p["max"].set("" if model["max_xp_" + who] is None else str(model["max_xp_" + who]))

        def section(who, label, def_lv, def_xp):
            ctk.CTkLabel(body, text=label, anchor="w", text_color=t["accent_gold"],
                         font=("Bahnschrift SemiBold", 14, "bold")).pack(fill="x", padx=10, pady=(12, 2))
            p = parts[who] = {"sum": note(body, "")}
            row = ctk.CTkFrame(body, fg_color="transparent")
            row.pack(fill="x", padx=6)
            nv, xv, cv = ctk.StringVar(value=""), ctk.StringVar(value=""), ctk.StringVar(value="Normal curve")
            for text, var, w, ph in (("Levels", nv, 70, str(def_lv)), ("XP for the top level", xv, 110, str(def_xp))):
                ctk.CTkLabel(row, text=text, text_color=t["text_muted"]).pack(side="left", padx=(0, 4))
                ctk.CTkEntry(row, textvariable=var, width=w, placeholder_text=ph).pack(side="left", padx=(0, 8))
            ctk.CTkOptionMenu(row, values=["Gentle curve", "Normal curve", "Steep curve"], variable=cv,
                              width=140).pack(side="left", padx=4)

            def make():
                try:
                    model[who] = ark_levels.curve(nv.get().strip() or def_lv, xv.get().strip() or def_xp,
                                                  cv.get().split()[0].lower())
                except ValueError as e:
                    app.show_error("Levels", str(e), parent=win)
                    return
                model["max_xp_" + who] = model[who][-1]
                summary(who)
                dirty(save_btn)

            def default():
                model[who], model["max_xp_" + who] = [], None
                if who == "player":
                    model["dino"], model["max_xp_dino"] = [], None
                    summary("dino")
                summary(who)
                dirty(save_btn)
            ctk.CTkButton(row, text="Make levels", width=100, command=make, **small).pack(side="left", padx=4)
            ctk.CTkButton(row, text="Back to ARK's levels", width=150, command=default, **small).pack(side="left",
                                                                                                    padx=4)
            mrow = ctk.CTkFrame(body, fg_color="transparent")
            mrow.pack(fill="x", padx=6, pady=(6, 0))
            ctk.CTkLabel(mrow, text="Most XP %s can hold" % ("a player" if who == "player" else "a creature"),
                         text_color=t["text_muted"]).pack(side="left", padx=(0, 6))
            p["max"] = ctk.StringVar(value="")
            ctk.CTkEntry(mrow, textvariable=p["max"], width=130, placeholder_text="game default").pack(side="left")

            def edited(*_):
                s = p["max"].get().strip()
                if s and not s.isdigit():
                    return
                v = int(s) if s else None
                if v != model["max_xp_" + who]:
                    model["max_xp_" + who] = v
                    dirty(save_btn)
            p["max"].trace_add("write", edited)
            p["preview"] = note(body, "")
        section("player", "Players", 105, 6000000)
        section("dino", "Tamed creatures", 88, 500000)
        summary("player")
        summary("dino")
        state["dirty"] = False
        save_btn.configure(state="disabled")

    # ------------------------------------------------------------------- rules
    def show_rules(r):
        from core import ark_cluster
        set_scope(r["scope"], r["shared"])
        values = {}
        save_btn = ctk.CTkButton(bar, text="Save", width=90, fg_color=t["success"], state="disabled",
                                 command=lambda: bg(lambda: ark_cluster.save_rules(mgr, state["sid"], values, user="desktop",
                                                                                   where=state["where"]),
                                                    saved, "Saving rules..."))
        ctk.CTkLabel(bar, text="Saved into GameUserSettings.ini / Game.ini. Blank = ARK's default.",
                     text_color=t["text_muted"]).pack(side="left")
        save_btn.pack(side="right")
        groups = []
        for x in r["rules"]:
            if x["group"] not in groups:
                groups.append(x["group"])
        for g in groups:
            ctk.CTkLabel(body, text=g, anchor="w", text_color=t["accent_gold"],
                         font=("Bahnschrift SemiBold", 14, "bold")).pack(fill="x", padx=10, pady=(12, 2))
            grid = ctk.CTkFrame(body, fg_color="transparent")
            grid.pack(fill="x", padx=10)
            grid.grid_columnconfigure((0, 1), weight=1)
            for n, x in enumerate([y for y in r["rules"] if y["group"] == g]):
                cell = ctk.CTkFrame(grid, fg_color="transparent")
                cell.grid(row=n // 2, column=n % 2, sticky="ew", padx=6, pady=4)
                ctk.CTkLabel(cell, text=x["label"], anchor="w", text_color=t["text_light"]).pack(fill="x")
                if x["kind"] == "bool":
                    om = ctk.CTkOptionMenu(cell, values=["Game default", "On", "Off"],
                                           command=lambda v, k=x["key"]: (values.__setitem__(
                                               k, {"On": "True", "Off": "False"}.get(v, "")), dirty(save_btn)))
                    cur = (x["value"] or "").lower()
                    om.set("On" if cur in ("true", "1") else "Off" if cur in ("false", "0") else "Game default")
                    om.pack(fill="x")
                else:
                    v = ctk.StringVar(value=x["value"] or "")
                    ctk.CTkEntry(cell, textvariable=v, placeholder_text="game default").pack(fill="x")
                    v.trace_add("write", lambda *_a, k=x["key"], v=v: (values.__setitem__(k, v.get().strip()),
                                                                       dirty(save_btn)))
                if x.get("help"):
                    ctk.CTkLabel(cell, text=x["help"], anchor="w", justify="left", wraplength=420,
                                 text_color=t["text_muted"], font=("Segoe UI", 11)).pack(fill="x")

    # ---------------------------------------------------------------- plugins
    def show_plugins(r):
        from core import ark_api
        sid = state["sid"]
        say_scope(("Plugins live in the install folder, so they're the same on " + ", ".join(r["maps"]))
                            if len(r["maps"]) > 1 else "")
        busy = bool(r["running"])

        def run(fn, label, msg):
            def done(res, err):
                if err:
                    app.show_error("Server plugins", err, parent=win)
                else:
                    app._show_status(msg(res) if callable(msg) else msg)
                load()
            bg(fn, done, label)

        if not r["installed"]:
            note(body, "AsaApi isn't installed. It lets ARK: Survival Ascended servers run plugins (shops, kits, "
                       "Discord chat and more). Download its zip from " + r["help"] + ", then use Add from zip "
                       "below. It also needs the Microsoft Visual C++ Redistributable (x64) on this PC.",
                 t["text_light"])
        else:
            on = r["in_use"] and not r["mixed"]
            note(body, ("Plugins are on: Tofu starts the server through AsaApiLoader.exe." if r["in_use"] else
                        "AsaApi is installed but not used: the server starts as the plain game, so no plugins load.")
                 + (" Some maps of this install start without it." if r["mixed"] else "")
                 + " After an ARK update, AsaApi and plugins often need an update too - if a map won't start, "
                   "turn plugins off here.", t["success"] if r["in_use"] else t["text_light"])
            ctk.CTkButton(bar, text="Turn plugins off" if on else "Turn plugins on", width=140,
                          state="disabled" if busy else "normal",
                          command=lambda: app.ask_yes_no(
                              "Server plugins", "Start %s %s from the next start?" % (
                                  ", ".join(r["maps"]), "without plugins" if on else "through AsaApi"), parent=win)
                          and run(lambda: ark_api.use(mgr, sid, not on, user="desktop"), "Saving...",
                                  "The next start skips plugins" if on else "Plugins load from the next start")
                          ).pack(side="left")

        def add_zip():
            path = app.ask_open_file("Pick AsaApi's or a plugin's zip", [("Zip files", "*.zip")], parent=win)
            if path:
                run(lambda: ark_api.install_zip(mgr, sid, path, user="desktop"), "Adding...",
                    lambda x: "AsaApi added - turn plugins on to use it" if x["kind"] == "asaapi"
                    else "%s added" % x["name"])
        ctk.CTkButton(bar, text="Add from zip...", width=120, fg_color="transparent", border_width=1,
                      border_color=t["border"], state="disabled" if busy else "normal",
                      command=add_zip).pack(side="right")
        if busy:
            note(body, "%s %s running. Stop %s to change plugins - the game keeps their files open." % (
                ", ".join(r["running"]), "is" if len(r["running"]) == 1 else "are",
                "it" if len(r["running"]) == 1 else "them"), t["warning"])

        ctk.CTkLabel(body, text="Plugins", anchor="w", text_color=t["accent_gold"],
                     font=("Bahnschrift SemiBold", 14, "bold")).pack(fill="x", padx=10, pady=(12, 2))
        if not r["plugins"]:
            note(body, "No plugins yet. Use Add from zip with a plugin's zip.")
        for p in r["plugins"]:
            row = ctk.CTkFrame(body, fg_color=t["bg_dark"], corner_radius=8)
            row.pack(fill="x", padx=10, pady=3)
            title = p["title"] + (("  v" + p["version"]) if p["version"] else "")
            ctk.CTkLabel(row, text=title, anchor="w", text_color=t["text_light"],
                         font=("Segoe UI", 13, "bold")).pack(side="left", padx=10, pady=6)
            sub = (p["description"] or p["name"]) + ("" if p["ok"] else "  · no .dll found - may not be a plugin")
            ctk.CTkLabel(row, text=sub, anchor="w", text_color=t["text_muted"]).pack(side="left", padx=4)
            if not p["on"]:
                ctk.CTkButton(row, text="Remove", width=70, fg_color="transparent", border_width=1,
                              border_color=t["border"], state="disabled" if busy else "normal",
                              command=lambda p=p: app.ask_yes_no(
                                  "Remove plugin", "Delete %s and its settings from this install?" % p["name"],
                                  parent=win) and run(lambda: ark_api.remove_plugin(mgr, sid, p["name"], user="desktop"),
                                                      "Removing...", p["name"] + " removed")).pack(side="right", padx=6)
            if p["config"]:
                ctk.CTkButton(row, text="Settings", width=80, fg_color="transparent", border_width=1,
                              border_color=t["border"],
                              command=lambda p=p: app.open_settings_file(sid, "rel:" + p["config"])
                              ).pack(side="right", padx=6)
            var = ctk.BooleanVar(value=p["on"])
            ctk.CTkSwitch(row, text="On", variable=var, state="disabled" if busy else "normal",
                          command=lambda p=p, var=var: run(
                              lambda: ark_api.set_plugin(mgr, sid, p["name"], var.get(), user="desktop"), "Saving...",
                              lambda x: "%s turned %s - it applies from the next start" % (
                                  x["name"], "on" if x["on"] else "off"))).pack(side="right", padx=6)
        if r.get("log"):
            ctk.CTkLabel(body, text="AsaApi log (last lines)", anchor="w", text_color=t["accent_gold"],
                         font=("Bahnschrift SemiBold", 14, "bold")).pack(fill="x", padx=10, pady=(12, 2))
            box = ctk.CTkTextbox(body, height=200, font=("Cascadia Mono", 10))
            box.pack(fill="x", padx=10)
            box.insert("end", "\n".join(r["log"]))
            box.configure(state="disabled")

    # ------------------------------------------------------------------- load
    def load():
        from core import ark_cluster
        clear(body)
        clear(bar)
        state["dirty"] = False
        view, sub = state["view"], state["sub"]
        note(body, "Loading...")

        def mod_things():
            from core import ark_modlib
            try:
                return ark_modlib.things(mgr, state["sid"])
            except Exception:
                return []

        def fetch():
            if view == "Health":
                return ark_cluster.check(mgr, state["sid"])
            if view == "Creatures" and sub == "homes":
                from core import ark_homes
                return ark_homes.read(mgr, state["sid"])
            if view == "Creatures":
                return dict(ark_cluster.read_spawns(mgr, state["sid"], state["where"]), mod_things=mod_things())
            if view == "Loot":
                return dict(ark_cluster.read_loot(mgr, state["sid"], state["where"]), mod_things=mod_things())
            if view == "Stacks":
                return ark_cluster.read_stacks(mgr, state["sid"], state["where"])
            if view == "Engrams":
                return ark_cluster.read_engrams(mgr, state["sid"], state["where"])
            if view == "Crafting":
                return ark_cluster.read_crafting(mgr, state["sid"], state["where"])
            if view == "Levels":
                return ark_cluster.read_levels(mgr, state["sid"], state["where"])
            if view == "Plugins":
                from core import ark_api
                return ark_api.info(mgr, state["sid"], log=True)
            return ark_cluster.rules_info(mgr, state["sid"], state["where"])

        def done(res, err):
            if view != state["view"] or sub != state["sub"]:
                return
            clear(body)
            if err:
                note(body, "Couldn't load: " + err, t["danger"])
                return
            if view == "Creatures" and sub == "homes":
                pages, c = mod_pages()
                pages.show_homes(c, res)
                return
            {"Health": show_health, "Creatures": show_creatures, "Loot": show_loot, "Stacks": show_stacks,
             "Engrams": show_engrams, "Crafting": show_crafting,
             "Levels": show_levels, "Rules": show_rules, "Plugins": show_plugins}[view](res)
        bg(fetch, done)

    win.protocol("WM_DELETE_WINDOW", close)
    load()
