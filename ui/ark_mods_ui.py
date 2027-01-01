"""ARK World pages for mod creatures and mod items (desktop):

* mod_list_dialog - the cluster's own list of mod creatures and items: paste spawn
                    codes, or look through the mods the server downloaded
* show_homes      - "Where creatures live": tick the maps each creature spawns on
* drops_dialog    - put mod items into many supply drops in one go
* map_finder_dialog - find a community map on CurseForge for the cluster setup screen

Engine: core/ark_modlib.py, core/ark_homes.py, core/ark_drops.py, core/ark_map_finder.py. The window
(ui/ark_window.py) hands in what these pages need as ``c``: the toolkit (c.ctk), the
app, the window, the theme and its own helpers (note, bg, clear, dirty, saved, load).
"""

from __future__ import annotations

from types import SimpleNamespace


def context(**k) -> SimpleNamespace:
    return SimpleNamespace(**k)


def _outline(c, parent, text, cmd, width=110):
    return c.ctk.CTkButton(parent, text=text, width=width, fg_color="transparent", border_width=1,
                           border_color=c.t["border"], command=cmd)


def _title(c, parent, text):
    lb = c.ctk.CTkLabel(parent, text=text, anchor="w", text_color=c.t["accent_gold"],
                        font=("Bahnschrift SemiBold", 14, "bold"))
    lb.pack(fill="x", padx=14, pady=(10, 2))
    return lb


# --------------------------------------------------------------------------- #
# the mod list
# --------------------------------------------------------------------------- #
def mod_list_dialog(c, kind=None, on_change=None):
    """kind: "creature" / "item" - what a pasted name is when it doesn't say itself."""
    from core import ark_modlib
    ctk, t, app = c.ctk, c.t, c.app
    sid = c.state["sid"]
    d = ctk.CTkToplevel(c.win)
    d.title("Mod creatures and items")
    d.transient(c.win)
    app.center_window(d, 780, 700, fit=True)
    c.note(d, "Tofu knows ARK's own creatures and items. For a mod's, it needs their class names once. Paste what "
              "the mod's page lists - spawn codes, blueprint paths or class names, one per line. A name in front "
              "is kept, like  Thorny Dragon: Thorn_Character_BP_C", wrap=730)
    txt = ctk.CTkTextbox(d, height=110)
    txt.pack(fill="x", padx=14, pady=(2, 6))
    row = ctk.CTkFrame(d, fg_color="transparent")
    row.pack(fill="x", padx=14)
    status = ctk.CTkLabel(d, text="", anchor="w", justify="left", wraplength=730, text_color=t["text_muted"],
                          font=("Segoe UI", 12))
    status.pack(fill="x", padx=14, pady=(4, 0))
    found_box = ctk.CTkFrame(d, fg_color="transparent")
    found_box.pack(fill="x", padx=8)
    _title(c, d, "On your list")
    lst = ctk.CTkScrollableFrame(d, fg_color=t["bg_card"], corner_radius=8)
    lst.pack(fill="both", expand=True, padx=14, pady=(2, 8))
    changed = {"any": False}

    def say(text, color=None):
        status.configure(text=text, text_color=color or t["text_muted"])

    def fail(err):
        say(err, t["danger"])

    def refresh(rows=None):
        c.clear(lst)
        rows = ark_modlib.things(c.mgr, sid) if rows is None else rows
        if not rows:
            c.note(lst, "Nothing yet. Paste the codes above, or look in the mods your server downloaded.", wrap=700)
            return
        for n, th in enumerate(rows):
            r = ctk.CTkFrame(lst, fg_color=t["bg_dark"] if n % 2 else "transparent", corner_radius=6)
            r.pack(fill="x", padx=4, pady=1)
            ctk.CTkLabel(r, text=th["name"], anchor="w", width=220, text_color=t["text_light"]).pack(
                side="left", padx=(8, 4))
            ctk.CTkLabel(r, text="creature" if th["kind"] == "creature" else "item", anchor="w", width=70,
                         text_color=t["text_muted"]).pack(side="left")
            ctk.CTkLabel(r, text=th["cls"], anchor="w", text_color=t["text_muted"],
                         font=("Cascadia Mono", 10)).pack(side="left", padx=6)
            _outline(c, r, "Remove", lambda th=th: remove(th), 70).pack(side="right", padx=6, pady=2)

    def after(res, err):
        if err:
            fail(err)
            return
        changed["any"] = True
        say(res.get("note", ""))
        refresh(res.get("things"))

    def remove(th):
        c.bg(lambda: ark_modlib.remove(c.mgr, sid, [th["cls"]], user="desktop"), after)

    def add_pasted():
        text = txt.get("1.0", "end")
        if not str(text or "").strip():
            say("Paste the codes into the box first.")
            return

        def work():
            got = ark_modlib.parse(text, kind)
            res = ark_modlib.add(c.mgr, sid, got["found"], user="desktop") if got["found"] else \
                {"note": "No creature or item found in the pasted text.", "things": None}
            res["skipped"] = got["skipped"]
            return res

        def done(res, err):
            after(res, err)
            if not err and res.get("skipped"):
                lines = ["%s\n    %s" % (s["line"], s["why"]) for s in res["skipped"][:12]]
                app.show_info("Lines Tofu couldn't use", "\n".join(lines), parent=d)
        c.bg(work, done)

    def look():
        say("Looking through the downloaded mods...")

        def done(res, err):
            c.clear(found_box)
            if err:
                fail(err)
                return
            say(res["note"])
            new = [x for x in res["found"] if not x.get("listed")]
            if not new:
                if res["found"]:
                    say("Everything found in the downloaded mods is already on your list.")
                return
            picks = []
            fl = ctk.CTkScrollableFrame(found_box, fg_color=t["bg_card"], corner_radius=8, height=150)
            fl.pack(fill="x", padx=6, pady=4)
            for x in new[:300]:
                v = ctk.BooleanVar(value=False)
                picks.append((v, x))
                ctk.CTkCheckBox(fl, text="%s  (%s)  %s" % (x["name"], x["kind"], x["cls"]), variable=v,
                                text_color=t["text_light"]).pack(anchor="w", padx=8, pady=1)

            def add_ticked():
                rows = [x for v, x in picks if v.get()]
                if not rows:
                    say("Tick the ones you want first.")
                    return
                c.clear(found_box)
                c.bg(lambda: ark_modlib.add(c.mgr, sid, rows, user="desktop"), after)
            _outline(c, found_box, "Add the ticked ones", add_ticked, 160).pack(anchor="e", padx=8, pady=(0, 4))
        c.bg(lambda: ark_modlib.scan(c.mgr, sid), done)

    ctk.CTkButton(row, text="Add what I pasted", width=150, command=add_pasted).pack(side="left")
    _outline(c, row, "Look in downloaded mods", look, 190).pack(side="left", padx=8)

    def close():
        d.destroy()
        if changed["any"] and on_change:
            on_change()
    _outline(c, row, "Close", close, 80).pack(side="right")
    d.protocol("WM_DELETE_WINDOW", close)
    refresh()
    return d


# --------------------------------------------------------------------------- #
# where creatures live
# --------------------------------------------------------------------------- #
def show_homes(c, r):
    """The grid: one row per creature, one tick per map. r = core.ark_homes.read()."""
    from core import ark_catalog, ark_homes
    ctk, t, app = c.ctk, c.t, c.app
    sid = c.state["sid"]
    maps = r["maps"]
    rows = {x["cls"]: x for x in r["creatures"]}          # class -> row from the engine
    ticks = {}                                            # class -> {map id: BooleanVar}
    touched = set()
    c.say_scope("%s - where each creature spawns in the wild" % r["scope"])

    def collect():
        return {cls: [m["id"] for m in maps if ticks[cls][m["id"]].get()] for cls in touched if cls in ticks}

    def do_save():
        homes = collect()
        if not homes:
            app._show_status("Nothing changed")
            return
        c.bg(lambda: ark_homes.save(c.mgr, sid, homes, user="desktop"), c.saved, "Saving where creatures live...")

    _outline(c, c.bar, "\u2190 Creatures", lambda: c.back(), 110).pack(side="left")
    _outline(c, c.bar, "Add a creature...", lambda: pick_creature(), 140).pack(side="left", padx=8)
    _outline(c, c.bar, "Mod list...", lambda: mod_list_dialog(c, "creature", c.load), 100).pack(side="left")
    save_btn = ctk.CTkButton(c.bar, text="Save", width=90, fg_color=t["success"], state="disabled", command=do_save)
    save_btn.pack(side="right")
    c.note(c.body, "Tick the maps where a creature spawns in the wild. Its tames can be brought to every map, "
                   "because the whole cluster loads the same mods - so a creature that lives on two maps gives "
                   "players a reason to travel there.")
    c.note(c.body, r["note"], t["warning"] if any(len(g) > 1 for g in r["groups"]) and len(maps) > 1 else None)
    grid = ctk.CTkFrame(c.body, fg_color="transparent")
    grid.pack(fill="x", padx=6, pady=4)
    group_of = {m["id"]: m["group"] for m in maps}

    def ticked(cls, mid):
        # maps on one install folder always match: move them together
        v = ticks[cls][mid].get()
        for m in maps:
            if m["id"] != mid and group_of[m["id"]] == group_of[mid] and ticks[cls][m["id"]].get() != v:
                ticks[cls][m["id"]].set(v)
        touched.add(cls)
        c.dirty(save_btn)

    def all_maps(cls, on):
        for m in maps:
            ticks[cls][m["id"]].set(on)
        touched.add(cls)
        c.dirty(save_btn)

    def render():
        c.clear(grid)
        if not rows:
            c.note(grid, "No creature here yet. Put your mod creatures on the list with Mod list..., or pick one of "
                         "the game's own with Add a creature...")
            return
        ctk.CTkLabel(grid, text="Creature", anchor="w", text_color=t["text_muted"]).grid(
            row=0, column=0, sticky="w", padx=8)
        for n, m in enumerate(maps, start=1):
            ctk.CTkLabel(grid, text=m["name"], text_color=t["text_muted"], wraplength=110).grid(
                row=0, column=n, padx=6)
        for rn, (cls, x) in enumerate(rows.items(), start=1):
            label = x["name"] + ("  (mod)" if x.get("mod") else "")
            ctk.CTkLabel(grid, text=label, anchor="w", width=230, text_color=t["text_light"]).grid(
                row=rn, column=0, sticky="w", padx=8, pady=2)
            ticks.setdefault(cls, {})
            for n, m in enumerate(maps, start=1):
                v = ticks[cls].get(m["id"])
                if v is None:
                    v = ticks[cls][m["id"]] = ctk.BooleanVar(value=bool(x["on"].get(m["id"], True)))
                swap = (x.get("replaced") or {}).get(m["id"])
                ctk.CTkCheckBox(grid, text=("\u2192 " + swap) if swap else "", variable=v, width=24,
                                command=lambda cls=cls, mid=m["id"]: ticked(cls, mid)).grid(row=rn, column=n, padx=6)
            _outline(c, grid, "All", lambda cls=cls: all_maps(cls, True), 44).grid(
                row=rn, column=len(maps) + 1, padx=(8, 2))
            _outline(c, grid, "None", lambda cls=cls: all_maps(cls, False), 52).grid(
                row=rn, column=len(maps) + 2, padx=2)

    def pick_creature():
        d = ctk.CTkToplevel(c.win)
        d.title("Add a creature")
        d.transient(c.win)
        app.center_window(d, 360, 480, fit=True)
        fv = ctk.StringVar()
        ctk.CTkEntry(d, textvariable=fv, placeholder_text="Find...").pack(fill="x", padx=12, pady=10)
        lst = ctk.CTkScrollableFrame(d, fg_color=t["bg_card"])
        lst.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        def take(name, cls):
            rows[cls] = {"cls": cls, "name": name, "mod": False, "on": {m["id"]: True for m in maps}, "replaced": {}}
            d.destroy()
            render()

        def fill(*_):
            c.clear(lst)
            q = fv.get().strip().lower()
            shown = 0
            for name, cls, _g in ark_catalog.CREATURES:
                if cls in rows or (q and q not in name.lower()):
                    continue
                shown += 1
                if shown > 60:
                    break
                ctk.CTkButton(lst, text=name, anchor="w", fg_color="transparent", hover_color=t["border"],
                              text_color=t["text_light"], command=lambda n=name, k=cls: take(n, k)).pack(fill="x")
        fv.trace_add("write", fill)
        fill()
    render()


# --------------------------------------------------------------------------- #
# mod items into many drops
# --------------------------------------------------------------------------- #
def drops_dialog(c, on_done=None):
    from core import ark_catalog, ark_drops, ark_modlib
    ctk, t, app = c.ctk, c.t, c.app
    sid = c.state["sid"]
    if c.state.get("dirty"):
        app.show_error("ARK World", "Save the changes on this page first (or leave and come back), then add the "
                                    "mod items.", parent=c.win)
        return None
    d = ctk.CTkToplevel(c.win)
    d.title("Mod items into supply drops")
    d.transient(c.win)
    app.center_window(d, 820, 720, fit=True)
    c.note(d, "Puts the items you tick into every drop you tick, as one extra item set called \"Mod items\". A "
              "drop's normal loot stays. You can change any single drop afterwards on the Loot page.", wrap=770)
    cols = ctk.CTkFrame(d, fg_color="transparent")
    cols.pack(fill="both", expand=True, padx=8)
    left = ctk.CTkFrame(cols, fg_color="transparent")
    left.pack(side="left", fill="both", expand=True)
    right = ctk.CTkFrame(cols, fg_color="transparent")
    right.pack(side="left", fill="both", expand=True)

    # ---- items
    _title(c, left, "Items")
    items_box = ctk.CTkScrollableFrame(left, fg_color=t["bg_card"], corner_radius=8, height=250)
    items_box.pack(fill="both", expand=True, padx=6)
    item_vars = []

    def fill_items():
        c.clear(items_box)
        item_vars.clear()
        mine = ark_modlib.things(c.mgr, sid, "item")
        if not mine:
            c.note(items_box, "No mod items on your list yet. Add them with Mod list..., or type class names "
                              "below.", wrap=340)
        for th in mine:
            v = ctk.BooleanVar(value=False)
            item_vars.append((v, th["cls"]))
            ctk.CTkCheckBox(items_box, text=th["name"], variable=v, text_color=t["text_light"]).pack(
                anchor="w", padx=8, pady=1)
    fill_items()
    extra = ctk.StringVar()
    ctk.CTkEntry(left, textvariable=extra, placeholder_text="More class names, separated by commas").pack(
        fill="x", padx=6, pady=6)
    _outline(c, left, "Mod list...", lambda: mod_list_dialog(c, "item", fill_items), 100).pack(anchor="w", padx=6)

    # ---- drops
    _title(c, right, "Drops")
    groups = []
    for _n, _cls, g, k in ark_catalog.CRATES:
        if k == "crate" and g not in groups:
            groups.append(g)
    group_var = ctk.StringVar(value=groups[0] if groups else "")
    picked = set()
    drops_box = ctk.CTkScrollableFrame(right, fg_color=t["bg_card"], corner_radius=8, height=250)

    def fill_drops(*_):
        c.clear(drops_box)
        for name, cls, g, k in ark_catalog.CRATES:
            if k != "crate" or g != group_var.get():
                continue
            v = ctk.BooleanVar(value=cls in picked)
            ctk.CTkCheckBox(drops_box, text=name, variable=v, text_color=t["text_light"],
                            command=lambda v=v, cls=cls: (picked.add(cls) if v.get() else picked.discard(cls),
                                                          count())).pack(anchor="w", padx=8, pady=1)

    def all_in_group(on):
        for _name, cls, g, k in ark_catalog.CRATES:
            if k == "crate" and g == group_var.get():
                picked.add(cls) if on else picked.discard(cls)
        fill_drops()
        count()
    top = ctk.CTkFrame(right, fg_color="transparent")
    top.pack(fill="x", padx=6)
    ctk.CTkOptionMenu(top, values=groups or [""], variable=group_var, width=200, command=fill_drops).pack(side="left")
    _outline(c, top, "All of these", lambda: all_in_group(True), 100).pack(side="left", padx=6)
    _outline(c, top, "None", lambda: all_in_group(False), 60).pack(side="left")
    drops_box.pack(fill="both", expand=True, padx=6, pady=(6, 0))
    count_lbl = ctk.CTkLabel(right, text="", anchor="w", text_color=t["text_muted"])
    count_lbl.pack(fill="x", padx=8)

    def count():
        count_lbl.configure(text="%d drop%s picked" % (len(picked), "" if len(picked) == 1 else "s"))
    fill_drops()
    count()

    # ---- amounts
    how = _title(c, d, "How they come out")
    opt = ctk.CTkFrame(d, fg_color="transparent")
    opt.pack(fill="x", padx=14)
    tiers = [q[0] for q in ark_catalog.QUALITY_TIERS]
    tier_val = dict(ark_catalog.QUALITY_TIERS)
    v_qmin, v_qmax = ctk.StringVar(value="1"), ctk.StringVar(value="1")
    v_lmin, v_lmax = ctk.StringVar(value=tiers[0]), ctk.StringVar(value=tiers[1])
    v_bp, v_picks = ctk.StringVar(value="0"), ctk.StringVar(value="1")

    opt2 = ctk.CTkFrame(d, fg_color="transparent")          # a second line: six fields don't fit on one
    opt2.pack(fill="x", padx=14, pady=(6, 0))

    def field(line, text, make):
        ctk.CTkLabel(line, text=text, text_color=t["text_muted"]).pack(side="left", padx=(0, 4))
        make(line).pack(side="left", padx=(0, 12))
    field(opt, "Amount", lambda p: ctk.CTkEntry(p, textvariable=v_qmin, width=46))
    field(opt, "to", lambda p: ctk.CTkEntry(p, textvariable=v_qmax, width=46))
    field(opt, "Quality", lambda p: ctk.CTkOptionMenu(p, values=tiers, variable=v_lmin, width=130))
    field(opt, "to", lambda p: ctk.CTkOptionMenu(p, values=tiers, variable=v_lmax, width=130))
    field(opt2, "Blueprint chance %", lambda p: ctk.CTkEntry(p, textvariable=v_bp, width=46))
    field(opt2, "Items per drop, up to", lambda p: ctk.CTkEntry(p, textvariable=v_picks, width=40))
    status = ctk.CTkLabel(d, text="", anchor="w", justify="left", wraplength=770, text_color=t["text_muted"],
                          font=("Segoe UI", 12))
    status.pack(fill="x", padx=14, pady=(6, 0))

    def num(var, default):
        try:
            return float(str(var.get()).strip().replace(",", "."))
        except ValueError:
            return default

    def chosen_items():
        out = [cls for v, cls in item_vars if v.get()]
        out += [x.strip() for x in extra.get().replace("\n", ",").split(",") if x.strip()]
        return out

    def finished(res, err, verb):
        if err:
            status.configure(text=err, text_color=t["danger"])
            return
        lines = [res["note"]]
        ex = res.get("example") or {}
        if ex.get("odds"):
            lines.append("")
            lines.append("In one %s, from this set:" % ex["crate_name"])
            lines += ["  %5.1f%%  %s" % (x["chance"], x["name"]) for x in ex["odds"][:12]]
            if ex.get("add_mode"):
                lines.append("ARK mixes this set in with the drop's own sets, so the real chance is lower than "
                             "this.")
        d.destroy()
        app.show_info(verb, "\n".join(lines), parent=c.win)
        (on_done or c.load)()

    def add():
        items, crates = chosen_items(), sorted(picked)
        if not items or not crates:
            status.configure(text="Tick at least one item and one drop.", text_color=t["danger"])
            return
        opts = {"qty_min": num(v_qmin, 1), "qty_max": num(v_qmax, 1), "quality_min": tier_val.get(v_lmin.get(), 0),
                "quality_max": tier_val.get(v_lmax.get(), 0), "blueprint": num(v_bp, 0) / 100.0,
                "picks_min": 1, "picks_max": num(v_picks, 1)}
        c.bg(lambda: ark_drops.add_items(c.mgr, sid, crates, items, opts, user="desktop", where=c.state["where"]),
             lambda res, err: finished(res, err, "Mod items added"), "Adding mod items to the drops...")

    def take_out():
        crates = sorted(picked)
        if not app.ask_yes_no("Take mod items out", "Take the \"Mod items\" set out of %s?" % (
                ("the %d picked drops" % len(crates)) if crates else "every drop"), parent=d):
            return
        c.bg(lambda: ark_drops.remove_set(c.mgr, sid, crates or None, user="desktop", where=c.state["where"]),
             lambda res, err: finished(res, err, "Mod items taken out"))

    foot = ctk.CTkFrame(d, fg_color="transparent")
    foot.pack(fill="x", padx=14, pady=12)
    from core.window_fit import keep_on_screen
    keep_on_screen(cols, how, opt, opt2, status, foot)
    ctk.CTkButton(foot, text="Add to these drops", width=170, fg_color=t["success"], command=add).pack(side="right")
    _outline(c, foot, "Take them out again...", take_out, 170).pack(side="right", padx=8)
    _outline(c, foot, "Close", d.destroy, 80).pack(side="left")
    return d


# --------------------------------------------------------------------------- #
# community maps from CurseForge (for ARK Cluster setup)
# --------------------------------------------------------------------------- #
def map_finder_dialog(c, on_pick):
    """Search CurseForge's ARK maps. on_pick(details) gets the picked map: its "custom" entry holds
    the name, map ID and Project ID for the setup screen's custom map fields, "note" what to check."""
    from core import ark_map_finder
    ctk, t, app = c.ctk, c.t, c.app
    d = ctk.CTkToplevel(c.win)
    d.title("Find a map on CurseForge")
    d.transient(c.win)
    app.center_window(d, 640, 620, fit=True)
    c.note(d, "Community maps from CurseForge's ARK: Survival Ascended Maps list, most popular first. Pick one and "
              "Tofu fills in its name, map ID and Project ID for you to check.", wrap=590)
    top = ctk.CTkFrame(d, fg_color="transparent")
    top.pack(fill="x", padx=14, pady=(4, 6))
    q = ctk.StringVar()
    ctk.CTkEntry(top, textvariable=q, placeholder_text="Map name or author...", width=320).pack(side="left")
    status = ctk.CTkLabel(d, text="", anchor="w", justify="left", wraplength=590, text_color=t["text_muted"],
                          font=("Segoe UI", 12))
    status.pack(fill="x", padx=14)
    lst = ctk.CTkScrollableFrame(d, fg_color=t["bg_card"], corner_radius=8)
    lst.pack(fill="both", expand=True, padx=14, pady=8)
    foot = ctk.CTkFrame(d, fg_color="transparent")
    foot.pack(fill="x", padx=14, pady=(0, 12))
    from core.window_fit import keep_on_screen
    keep_on_screen(lst, foot)
    state = {"page": 0, "text": ""}

    def say(text, color=None):
        status.configure(text=text, text_color=color or t["text_muted"])

    def amount(n):
        n = int(n or 0)
        return "%.1fM" % (n / 1e6) if n >= 1e6 else "%.1fK" % (n / 1e3) if n >= 1000 else str(n)

    def show(res, err):
        c.clear(lst)
        if err:
            say(err, t["danger"])
            return
        rows = res["maps"]
        say(("%d maps on CurseForge. " % res["total"] if res.get("total") else "") +
            ("Page %d." % (res["page"] + 1) if rows else "No map matches."))
        for m in rows:
            row = ctk.CTkFrame(lst, fg_color="transparent")
            row.pack(fill="x", padx=4, pady=1)
            label = m["name"] + (("  by " + m["author"]) if m.get("author") else "")
            ctk.CTkLabel(row, text=label, anchor="w", text_color=t["text_light"]).pack(side="left", padx=(6, 4))
            ctk.CTkLabel(row, text=("in Tofu's list" if m.get("in_tofu") else amount(m.get("downloads")) + " downloads"),
                         anchor="e", text_color=t["text_muted"]).pack(side="left", padx=6)
            _outline(c, row, "Use this map", lambda m=m: pick(m), 110).pack(side="right", padx=4, pady=2)
        more_btn.configure(state="normal" if res.get("more") else "disabled")
        back_btn.configure(state="normal" if res["page"] > 0 else "disabled")

    def load(page=0):
        state["page"] = page
        say("Asking CurseForge...")
        c.bg(lambda: ark_map_finder.search(c.mgr, state["text"], page), show)

    def find():
        state["text"] = str(q.get() or "").strip()
        load(0)

    def pick(m):
        say("Reading %s's page..." % m["name"])

        def got(res, err):
            if err:
                say(err, t["danger"])
                return
            d.destroy()
            on_pick(res)
        c.bg(lambda: ark_map_finder.details(c.mgr, m["id"]), got)

    ctk.CTkButton(top, text="Find", width=80, command=find).pack(side="left", padx=8)
    back_btn = _outline(c, foot, "\u2190 Back", lambda: load(state["page"] - 1), 90)
    back_btn.pack(side="left")
    more_btn = _outline(c, foot, "More \u2192", lambda: load(state["page"] + 1), 90)
    more_btn.pack(side="left", padx=8)
    _outline(c, foot, "Close", d.destroy, 80).pack(side="right")
    load(0)
    return d
