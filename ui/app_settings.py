"""Settings, schedules and help windows. Part of the desktop app (TofuApp in app.py)."""
# flake8: noqa
import json
import time
import threading

import customtkinter as ctk
import tkinter.messagebox as messagebox
from tkinter import filedialog

from ui.app_common import BASE_DIR, ACCENTS, THEME


class SettingsDialogsMixin:
    def show_settings_dialog(self):
        """Tofu's own settings, on five pages (General, Backups, Keep running, Discord &
        other PCs, Look) instead of one long list. Save checks every number first and
        says which box is wrong rather than quietly keeping the old value."""
        from core import settings_form
        dlg = ctk.CTkToplevel(self)
        dlg.title("Settings")
        dlg.geometry("760x640")
        dlg.grab_set()
        dlg.transient(self)
        self.center_window(dlg, 760, 640, fit=False)
        T = THEME
        get = self.manager.get_setting

        head = ctk.CTkFrame(dlg, fg_color="transparent")
        head.pack(fill="x", padx=20, pady=(16, 8))
        ctk.CTkLabel(head, text="Settings", font=("Bahnschrift SemiBold", 18, "bold"),
                     text_color=T["text_light"]).pack(side="left")
        page_var = ctk.StringVar(value=settings_form.PAGES[0])
        pages = {}
        for name in settings_form.PAGES:
            pages[name] = ctk.CTkScrollableFrame(dlg, fg_color=T["bg_card"], corner_radius=10)

        def show_page(name):
            page_var.set(name)
            for n, f in pages.items():
                if n == name:
                    f.pack(fill="both", expand=True, padx=20, pady=(0, 0))
                else:
                    f.pack_forget()
        ctk.CTkSegmentedButton(dlg, values=list(settings_form.PAGES), variable=page_var, command=show_page,
                               selected_color=T["accent_blue"], selected_hover_color=T["accent_blue"]).pack(
            fill="x", padx=20, pady=(0, 10))

        def heading(page, text, note=None):
            ctk.CTkLabel(page, text=text, anchor="w", text_color=T["text_light"],
                         font=("Bahnschrift SemiBold", 13, "bold")).pack(fill="x", padx=12, pady=(14, 0))
            if note:
                ctk.CTkLabel(page, text=note, anchor="w", justify="left", wraplength=640,
                             text_color=T["text_muted"]).pack(fill="x", padx=12, pady=(2, 0))

        def entry(page, label, var, ph="", width=None, show=None):
            ctk.CTkLabel(page, text=label, anchor="w", text_color=T["text_light"]).pack(
                fill="x", padx=12, pady=(10, 2))
            row = ctk.CTkFrame(page, fg_color="transparent")
            row.pack(fill="x", padx=12)
            kw = {"width": width} if width else {}
            e = ctk.CTkEntry(row, textvariable=var, placeholder_text=ph, show=show, **kw)
            e.pack(side="left", fill="x" if not width else None, expand=not width)
            return row, e

        def link_button(page, text, command, note=None):
            ctk.CTkButton(page, text=text, command=command, fg_color="transparent", border_width=1,
                          border_color=T["border"], text_color=T["text_light"], anchor="w").pack(
                anchor="w", padx=12, pady=(8, 0))
            if note:
                ctk.CTkLabel(page, text=note, anchor="w", justify="left", wraplength=640,
                             text_color=T["text_muted"]).pack(fill="x", padx=12, pady=(2, 0))

        # ---- General ----
        g = pages["General"]
        install_var = ctk.StringVar(value=get("default_install_dir", "") or "")
        steamcmd_var = ctk.StringVar(value=get("steamcmd_path", "") or "")
        user_var = ctk.StringVar(value=get("steam_username", "") or "")
        pass_var = ctk.StringVar(value=get("steam_password", "") or "")

        def browse_install():
            chosen = filedialog.askdirectory(title="Default install folder")
            if chosen:
                install_var.set(chosen)

        def browse_steamcmd():
            chosen = filedialog.askopenfilename(title="Select steamcmd.exe", filetypes=[("steamcmd.exe", "*.exe")])
            if chosen:
                steamcmd_var.set(chosen)
        heading(g, "Where games go")
        row, _e = entry(g, "New servers are installed in", install_var, "e.g. D:/GameServers")
        ctk.CTkButton(row, text="Browse", width=80, fg_color=T["border"], command=browse_install).pack(
            side="left", padx=(6, 0))
        row, _e = entry(g, "SteamCMD (leave empty and Tofu finds or downloads it)", steamcmd_var,
                        "Full path to steamcmd.exe")
        ctk.CTkButton(row, text="Browse", width=80, fg_color=T["border"], command=browse_steamcmd).pack(
            side="left", padx=(6, 0))
        heading(g, "Steam login", "Only for games you have to buy. Leave both empty for anonymous login, which "
                "works for most games. Use a separate Steam account; Steam Guard may ask once the first time.")
        entry(g, "Steam username", user_var, "empty = anonymous")
        row, pass_entry = entry(g, "Steam password", pass_var, "empty = anonymous", show="\u2022")
        show_pass = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(row, text="Show", variable=show_pass, width=60, fg_color=T["accent_blue"],
                        command=lambda: pass_entry.configure(show="" if show_pass.get() else "\u2022")).pack(
            side="left", padx=(8, 0))
        heading(g, "Help")
        link_button(g, "Run the setup walkthrough again...", lambda: (dlg.destroy(), self.show_first_run()))
        link_button(g, "Save diagnostics...", self.save_diagnostics,
                    "A zip to share when something goes wrong. Passwords are removed.")
        from core.version import VERSION
        link_button(g, "Check for updates", lambda: self._check_new_version(force=True),
                    "You have Tofu %s." % VERSION)

        # ---- Backups ----
        b = pages["Backups"]
        keep_var = ctk.StringVar(value=str(get("backup_keep", 10)))
        pre_update_var = ctk.BooleanVar(value=get("backup_before_update", True) is not False)
        reserve_var = ctk.StringVar(value=str(get("backup_min_free_gb", 2)))
        mirror_var = ctk.StringVar(value=str(get("backup_mirror_dir", "") or ""))
        heading(b, "Backups")
        entry(b, "Backups to keep per server (older ones are deleted)", keep_var, "10", width=120)
        daily_var = ctk.StringVar(value=str(get("backup_keep_daily", 0) or 0))
        weekly_var = ctk.StringVar(value=str(get("backup_keep_weekly", 0) or 0))
        monthly_var = ctk.StringVar(value=str(get("backup_keep_monthly", 0) or 0))
        max_gb_var = ctk.StringVar(value=str(get("backup_max_gb", 0) or 0))
        heading(b, "Older backups", "Besides the newest ones, also keep one backup a day, a week and a month "
                "going back, so you can return to last week or last month. 0 = off.")
        entry(b, "Also keep one a day for this many days", daily_var, "0", width=120)
        entry(b, "Also keep one a week for this many weeks", weekly_var, "0", width=120)
        entry(b, "Also keep one a month for this many months", monthly_var, "0", width=120)
        entry(b, "Use at most this much space per server (GB; oldest go first, 0 = no limit)", max_gb_var, "0",
              width=120)
        ctk.CTkCheckBox(
            b, text="Back up the world before every game update (so a bad update can be rolled back)",
            variable=pre_update_var, fg_color=T["accent_blue"],
        ).pack(anchor="w", padx=12, pady=(12, 0))
        entry(b, "Skip a backup rather than leave less than this much free space (GB) - the game servers "
                 "need room to save", reserve_var, "2", width=120)
        heading(b, "Second copy", "Copy every backup to another drive or a network folder too, so a dead "
                "drive doesn't take the backups with it. Leave empty for no second copy.")
        mrow, _e = entry(b, "Also copy every backup to", mirror_var, "e.g. E:/Tofu backups or \\\\NAS\\backups")

        def browse_mirror():
            chosen = filedialog.askdirectory(title="Second backup folder")
            if chosen:
                mirror_var.set(chosen)
        ctk.CTkButton(mrow, text="Browse", width=80, fg_color=T["border"], command=browse_mirror).pack(
            side="left", padx=(6, 0))
        from core import backup_mirror
        ms = self.manager.mirror_status() or {}
        mirror_lbl = ctk.CTkLabel(
            b, anchor="w", justify="left", wraplength=640,
            text_color=T["danger"] if (ms.get("waiting") or ms.get("ok") is False) else T["text_muted"],
            text=backup_mirror.text(ms))
        mirror_lbl.pack(fill="x", padx=12, pady=(4, 0))

        def copy_missed():
            mirror_lbl.configure(text="Copying the missed backups…", text_color=T["text_muted"])

            def work():
                try:
                    r = backup_mirror.catch_up(self.manager, log=lambda *a: None)
                    msg = (("Copied %d, %d still waiting" % (r["copied"], r["left"])
                            + (": " + str(r["error"]) if r.get("error") else "")) if r.get("left")
                           else "Copied %d - every backup is in the second folder" % r["copied"])
                    bad = bool(r.get("left"))
                except Exception as e:
                    msg, bad = "Couldn't copy: %s" % e, True
                try:
                    self.after(0, lambda: mirror_lbl.configure(
                        text=msg, text_color=T["danger"] if bad else T["status_online"]))
                except Exception:
                    pass
            threading.Thread(target=work, daemon=True).start()
        if ms.get("waiting"):
            ctk.CTkButton(b, text="Copy now", width=100, fg_color=T["border"],
                          command=copy_missed).pack(anchor="w", padx=12, pady=(4, 0))
        self.mirror_copy_missed = copy_missed

        def test_mirror():
            target = mirror_var.get().strip()
            mirror_lbl.configure(text="Checking %s\u2026" % target if target else "", text_color=T["text_muted"])

            def show(r):
                try:
                    mirror_lbl.configure(
                        text=("\u2705 Tofu can write there (%.1f GB free)." % r["free_gb"]) if r.get("ok")
                        else "\u274C Can't write there: " + str(r.get("error")),
                        text_color=T["status_online"] if r.get("ok") else T["danger"])
                except Exception:
                    pass        # Settings was closed meanwhile

            def work():         # off the window thread: an offline NAS can take a while to answer
                r = self.manager.test_mirror(target)
                try:
                    mirror_lbl.after(0, lambda: show(r))
                except Exception:
                    pass
            threading.Thread(target=work, daemon=True, name="mirror-test").start()
        ctk.CTkButton(mrow, text="Test", width=60, fg_color=T["border"], command=test_mirror).pack(
            side="left", padx=(6, 0))

        # cloud copy through rclone (core/backup_cloud.py)
        from core import backup_cloud
        cloud_var = ctk.StringVar(value=backup_cloud.remote(self.manager))
        cloud_prune_var = ctk.BooleanVar(value=backup_cloud.prune_on(self.manager))
        heading(b, "Cloud copy", "Upload every backup Tofu keeps to Google Drive, OneDrive, Dropbox, Backblaze, "
                "S3 or any other storage rclone can reach. Install rclone from rclone.org, run \"rclone config\" "
                "once to sign in to your cloud, then write the remote's name and a folder here. Tofu never sees "
                "your cloud password. Leave empty for no cloud copy.")
        crow, _ce = entry(b, "Upload backups to (rclone remote:folder)", cloud_var, "e.g. gdrive:Tofu backups")
        ctk.CTkCheckBox(b, text="Also remove backups there that Tofu no longer keeps here (saves cloud space)",
                        variable=cloud_prune_var, fg_color=T["accent_blue"]).pack(anchor="w", padx=12, pady=(8, 0))
        cst = backup_cloud.status(self.manager)
        cloud_lbl = ctk.CTkLabel(b, anchor="w", justify="left", wraplength=640, text=backup_cloud.text(cst),
                                 text_color=T["danger"] if (cst.get("waiting") or cst.get("ok") is False)
                                 else T["text_muted"])
        cloud_lbl.pack(fill="x", padx=12, pady=(4, 0))

        def cloud_say(text, bad):
            try:
                cloud_lbl.after(0, lambda: cloud_lbl.configure(
                    text=text, text_color=T["danger"] if bad else T["status_online"]))
            except Exception:
                pass        # Settings was closed meanwhile

        def test_cloud():
            cloud_lbl.configure(text="Checking %s\u2026" % cloud_var.get().strip(), text_color=T["text_muted"])

            def work():
                r = backup_cloud.test(self.manager, cloud_var.get())
                cloud_say("\u2705 Tofu can upload to %s." % r["remote"] if r.get("ok")
                          else "\u274C " + str(r.get("error")), not r.get("ok"))
            threading.Thread(target=work, daemon=True, name="cloud-test").start()

        def upload_now():
            cloud_lbl.configure(text="Uploading\u2026 (big worlds can take a while)", text_color=T["text_muted"])

            def work():
                try:
                    r = backup_cloud.catch_up(self.manager, log=lambda *a: None)
                    if r.get("off"):
                        msg, bad = "Save Settings with a cloud copy set first.", True
                    elif r.get("left") or r.get("error"):
                        msg, bad = "Uploaded %d, %d still waiting%s" % (
                            r["copied"], r["left"], ": " + str(r["error"]) if r.get("error") else ""), True
                    else:
                        msg, bad = "Uploaded %d%s - every backup is in the cloud" % (
                            r["copied"], ", removed %d old" % r["removed"] if r.get("removed") else ""), False
                except Exception as e:
                    msg, bad = "Couldn't upload: %s" % e, True
                cloud_say(msg, bad)
            threading.Thread(target=work, daemon=True, name="cloud-upload").start()
        ctk.CTkButton(crow, text="Test", width=60, fg_color=T["border"], command=test_cloud).pack(
            side="left", padx=(6, 0))
        ctk.CTkButton(crow, text="Upload now", width=96, fg_color=T["border"], command=upload_now).pack(
            side="left", padx=(6, 0))

        # ---- Keep running ----
        k = pages["Keep running"]
        agent_var = ctk.BooleanVar(value=get("use_background_agent", True) is not False)
        startup_var = ctk.BooleanVar(value=self.is_run_at_startup())
        restart_var = ctk.StringVar(value=str(get("loop_max_restarts", "5")))
        stable_var = ctk.StringVar(value=str(get("loop_stability_minutes", "5")))
        heading(k, "Watchdog", "The Watchdog keeps servers running when this window is closed, restarts them "
                "after a crash and runs scheduled tasks.")
        ctk.CTkCheckBox(
            k, text="Run servers through the Watchdog (keeps them running when this window closes)",
            variable=agent_var, fg_color=T["accent_blue"],
        ).pack(anchor="w", padx=12, pady=(10, 0))
        ctk.CTkCheckBox(
            k, text="Start the Watchdog when I sign in to Windows",
            variable=startup_var, fg_color=T["accent_blue"],
        ).pack(anchor="w", padx=12, pady=(8, 0))
        shutdown_var = ctk.BooleanVar(value=get("save_on_windows_shutdown", True) is not False)
        ctk.CTkCheckBox(
            k, text="Save every world and stop servers cleanly when Windows shuts down or restarts",
            variable=shutdown_var, fg_color=T["accent_blue"],
        ).pack(anchor="w", padx=12, pady=(8, 0))
        awake_var = ctk.BooleanVar(value=get("keep_pc_awake", True) is not False)
        ctk.CTkCheckBox(
            k, text="Keep the PC from going to sleep while a server runs (the screen can still turn off)",
            variable=awake_var, fg_color=T["accent_blue"],
        ).pack(anchor="w", padx=12, pady=(8, 0))
        heading(k, "After a crash", "Tofu restarts a crashed server, up to this many times in a row. A server "
                "that stays up for the stability window starts the count again.")
        entry(k, "Max restarts on crash", restart_var, "5", width=120)
        entry(k, "Stability window (minutes)", stable_var, "5", width=120)
        heading(k, "The server PC")
        link_button(k, "Nightly restart & start at boot...", lambda: (dlg.destroy(), self.show_nightly_dialog()),
                    "Restart the server PC every night, bring back the servers people use, and start Tofu "
                    "when the PC turns on (no sign-in needed).")
        link_button(k, "PC-down alerts...", lambda: (dlg.destroy(), self.show_watchdog_dialog()),
                    "A Discord message when the server PC stops answering.")

        # ---- Discord & other PCs ----
        d = pages["Discord & other PCs"]

        def open_alerts():
            from ui.alerts_settings import open_alerts_dialog
            open_alerts_dialog(self, T)
        heading(d, "Discord")
        link_button(d, "Set up alerts...", open_alerts,
                    "Discord or phone messages for crashes, failed updates or backups, high RAM and low disk.")
        link_button(d, "Discord bot...", self.show_discord_bot_dialog,
                    "A control panel in your Discord server, alerts and game nights.")
        heading(d, "Other PCs")
        link_button(d, "Linked PCs...", self.show_linked_pcs_dialog,
                    "Control servers on other PCs from this window.")

        # ---- Look ----
        lk = pages["Look"]
        accent_var = ctk.StringVar(value=get("theme_accent", "gold") or "gold")
        mode_var = ctk.StringVar(value=get("appearance_mode", "dark") or "dark")
        scale_var = ctk.StringVar(value=settings_form.scale_choice(self.ui_scale))
        heading(lk, "Accent colour")
        swatch_row = ctk.CTkFrame(lk, fg_color="transparent")
        swatch_row.pack(fill="x", padx=12, pady=(6, 0))
        accent_name_var = ctk.StringVar(value=accent_var.get().capitalize())

        def pick_accent(name):
            accent_var.set(name)
            accent_name_var.set(name.capitalize())

        for name, cfg in ACCENTS.items():
            ctk.CTkButton(
                swatch_row, text="", width=30, height=30, corner_radius=6,
                fg_color=cfg["p"], hover_color=cfg["s"],
                border_width=2, border_color=T["border"],
                command=lambda n=name: pick_accent(n),
            ).pack(side="left", padx=4)
        ctk.CTkLabel(swatch_row, textvariable=accent_name_var, width=80, anchor="w",
                     text_color=T["text_muted"]).pack(side="left", padx=10)
        heading(lk, "Brightness")
        mode_row = ctk.CTkFrame(lk, fg_color="transparent")
        mode_row.pack(fill="x", padx=12, pady=(6, 0))
        for text, value in (("Dark", "dark"), ("Light", "light")):
            ctk.CTkRadioButton(mode_row, text=text, variable=mode_var, value=value,
                               fg_color=T["accent_blue"]).pack(side="left", padx=(0, 16))
        heading(lk, "Size", "Larger for high-DPI (4K) screens, smaller for 1080p.")
        scale_row = ctk.CTkFrame(lk, fg_color="transparent")
        scale_row.pack(fill="x", padx=12, pady=(6, 0))
        for _val in settings_form.SCALES:
            ctk.CTkRadioButton(scale_row, text=_val, variable=scale_var, value=_val,
                               fg_color=T["accent_blue"]).pack(side="left", padx=(0, 12))
        ctk.CTkLabel(lk, text="Colours change as soon as you save.", anchor="w",
                     text_color=T["text_muted"]).pack(fill="x", padx=12, pady=(14, 0))

        # ---- Save ----
        btns = ctk.CTkFrame(dlg, fg_color="transparent")
        btns.pack(side="bottom", fill="x", padx=20, pady=(8, 16))
        problem_lbl = ctk.CTkLabel(btns, text="", anchor="w", justify="left", wraplength=480,
                                   text_color=T["warning"])

        def save():
            values = {"install_dir": install_var.get(), "steamcmd": steamcmd_var.get(),
                      "steam_user": user_var.get(), "steam_password": pass_var.get(),
                      "max_restarts": restart_var.get(), "stability": stable_var.get(),
                      "keep": keep_var.get(), "reserve": reserve_var.get(),
                      "keep_daily": daily_var.get(), "keep_weekly": weekly_var.get(),
                      "keep_monthly": monthly_var.get(), "max_gb": max_gb_var.get(),
                      "pre_update": pre_update_var.get(), "mirror": mirror_var.get(),
                      "cloud": cloud_var.get(), "cloud_prune": cloud_prune_var.get(),
                      "agent": agent_var.get(), "shutdown_save": shutdown_var.get(), "keep_awake": awake_var.get(), "accent": accent_var.get(), "mode": mode_var.get(),
                      "scale": scale_var.get()}
            out, problems = settings_form.read(values)
            if problems:
                show_page(problems[0][0])
                problem_lbl.configure(text="Not saved: " + " ".join(p for _pg, p in problems))
                return
            for key, value in out.items():
                if key != "ui_scale":
                    self.manager.set_setting(key, value)
            self.set_run_at_startup(startup_var.get())
            try:
                self.manager.set_setting("ui_scale", out["ui_scale"])
                ctk.set_window_scaling(out["ui_scale"])
                ctk.set_widget_scaling(out["ui_scale"])
            except Exception:
                pass
            self._retheme(out["theme_accent"], out["appearance_mode"])
            dlg.destroy()
            self._show_status("Settings saved")

        ctk.CTkButton(btns, text="Save", fg_color=T["success"], command=save).pack(side="right")
        ctk.CTkButton(btns, text="Cancel", fg_color="transparent", border_width=1, border_color=T["border"],
                      text_color=T["text_light"], command=dlg.destroy).pack(side="right", padx=8)
        problem_lbl.pack(side="left", fill="x", expand=True)
        show_page(settings_form.PAGES[0])

    # ------------------------------------------------------------------ #
    # Schedules
    # ------------------------------------------------------------------ #
    def _show_schedule_dialog(self, kind=None):
        """The server's scheduled tasks. kind: open the editor for a new task of that kind
        when the server has none yet."""
        if not self.selected_server_id:
            messagebox.showwarning("No server selected", "Select a server first.")
            return
        from core import schedules
        from ui.schedules_window import open_schedules_window
        sid = self.selected_server_id
        has = kind and any(t["kind"] == kind for t in schedules.tasks(self.manager.config_path.parent, sid))
        open_schedules_window(self, THEME, sid, add_kind=None if has else kind)

    # ------------------------------------------------------------------ #
    # Help
    # ------------------------------------------------------------------ #
    def show_help_dialog(self):
        dlg = ctk.CTkToplevel(self)
        dlg.title("Tofu Server Manager - Getting Started")
        dlg.geometry("700x600")
        dlg.grab_set()
        dlg.transient(self)
        self.center_window(dlg, 700, 600, fit=False)
        scroll = ctk.CTkScrollableFrame(dlg, fg_color=THEME["bg_card"], corner_radius=10)
        scroll.pack(fill="both", expand=True, padx=20, pady=20)
        def para(text):
            return ("p", text)
        def bullet(text):
            return ("b", text)
        def note(text):
            return ("n", text)

        sections = [
            ("Welcome", [
                para("Tofu Server Manager manages many dedicated game servers from one window."),
                para("Each server gets its own install subfolder, so settings and configs never mix between games."),
                note("New to hosting? Work through the sections below top to bottom."),
            ]),
            ("Adding a server", [
                para("Follow these steps:"),
                bullet("Click + Add Server in the top bar."),
                bullet("Give it a name, then pick a Game Preset."),
                note("The preset auto-fills the port, Steam app ID, and executable for you."),
                bullet("Choose a parent folder."),
                note("Tofu creates a subfolder named after your server inside it."),
                bullet("Click Add Server, then Install Game to download the files."),
            ]),
            ("Game presets & installing", [
                para("Presets carry all the per-game defaults so you never look them up by hand."),
                bullet("Each preset sets the correct port, app ID, and launch executable."),
                bullet("Free SteamCMD games install using anonymous login."),
                bullet("Games that require a purchase need a real Steam account."),
                note("Enter your Steam username/password in Settings before installing those."),
            ]),
            ("Running servers", [
                bullet("Start / Stop / Restart act on the selected server."),
                bullet("Start All / Stop All control every server at once."),
                bullet("Refresh re-reads live status; Update All runs SteamCMD updates."),
                bullet("Install Game fetches missing files for the selected server."),
                bullet("Remove deletes the entry while keeping its subfolder on disk."),
            ]),
            ("Watchdog", [
                para("The Watchdog is Tofu's background service: it keeps working when this window is closed."),
                bullet("Keeps servers alive after you close the Tofu window."),
                bullet("Auto-restarts a server if it crashes."),
                bullet("Runs your scheduled tasks on a 30-second tick."),
                note("The Watchdog button at the top shows whether it's on (green) and turns it on or off."),
            ]),
            ("Schedules", [
                para("Each server supports three schedulers:"),
                bullet("Backup Schedule - zips the server's config files."),
                bullet("Restart Schedule - restarts the server on a timer."),
                bullet("Update Schedule - runs SteamCMD updates on a timer."),
                para("Two scheduling modes:"),
                bullet("Interval - every N hours."),
                bullet("Daily - at a fixed HH:MM time."),
                note("Schedules only run while the Watchdog is on."),
            ]),
            ("Backups & profiles", [
                bullet("Backup Now - snapshot a server's config files immediately."),
                bullet("Restore - recover configs from a previous backup."),
                bullet("Export Profile - save a server's settings to share or move."),
                bullet("Import Profile - load a saved profile."),
            ]),
            ("Workshop mods", [
                para("Subscribe to Steam Workshop content and copy it into your server."),
            ]),
            ("ARK cluster", [
                para("Set up multiple ARK maps that share progression."),
                bullet("ARK Cluster - spin up maps in one go."),
                bullet("ARK World - cluster health, creature spawns, loot tables and rules for every map at once."),
                bullet("Apply to all maps - push one setting to every map."),
                bullet("Gameplay Settings - tweak rates, tames, and rules."),
                note("ASA and ASE are handled separately - their maps and behavior differ."),
            ]),
            ("Detail tabs", [
                bullet("Logs - live server output with a line-count selector."),
                bullet("Config - edit the selected server's config in place."),
                bullet("Settings - every game setting as a form (Essentials and All settings), with Edit as text for experts."),
                bullet("Console - send commands to the server's console."),
                bullet("RCON - remote admin commands where supported."),
            ]),
            ("Discord bot", [
                para("An optional bot lets people start servers from chat."),
                bullet("Settings > Discord bot: paste the bot token and press Invite the bot."),
                bullet("In Discord, type /tofu-setup to pick channels and who may start servers."),
                bullet("Anyone allowed can START; only admins (server owner, Manage Server) can STOP."),
                note("This prevents griefing from non-admin users."),
            ]),
            ("Port forwarding", [
                para("To let friends join over the internet, open your ports."),
                bullet("Click Ports to see each server's port and protocol."),
                bullet("Forward those ports to this machine's LAN IP on your router."),
                note("Vintage Story uses 42420 by default."),
                note("ARK: Game + Query ports use UDP; RCON uses TCP."),
                note("If the router shows a different LAN IP (e.g. .100 vs .45), forward to the address this machine actually uses."),
            ]),
            ("Settings", [
                bullet("Accent color - 6 swatches, applied live."),
                bullet("Theme brightness - Dark or Light."),
                bullet("Default install folder - where new servers go."),
                bullet("steamcmd.exe path - location of your SteamCMD binary."),
                bullet("Steam login - for purchase-required games."),
                bullet("Run at startup - launch Tofu when you sign in."),
            ]),
        ]
        for title, items in sections:
            ctk.CTkLabel(
                scroll, text=title, font=("Bahnschrift SemiBold", 15, "bold"),
                text_color=THEME["accent_gold"],
            ).pack(anchor="w", padx=10, pady=(14, 4))
            for kind, text in items:
                if kind == "p":
                    ctk.CTkLabel(
                        scroll, text=text, anchor="w",
                        text_color=THEME["text_light"], wraplength=620,
                    ).pack(anchor="w", padx=22, pady=(0, 2))
                elif kind == "b":
                    ctk.CTkLabel(
                        scroll, text="- " + text, anchor="w",
                        text_color=THEME["text_light"], wraplength=600,
                    ).pack(anchor="w", padx=34, pady=(0, 2))
                else:
                    ctk.CTkLabel(
                        scroll, text=text, anchor="w",
                        text_color=THEME["text_muted"], wraplength=580,
                    ).pack(anchor="w", padx=46, pady=(1, 3))
        close_btn = ctk.CTkButton(dlg, text="Close", command=dlg.destroy, fg_color=THEME["success"])
        close_btn.pack(pady=(0, 20))
        from core.window_fit import keep_on_screen
        keep_on_screen(scroll, close_btn)
