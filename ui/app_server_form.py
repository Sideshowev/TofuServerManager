"""The Add / Edit Server form. Part of the desktop app (TofuApp in app.py)."""
# flake8: noqa
import os

import customtkinter as ctk
import tkinter.messagebox as messagebox
from tkinter import ttk
from tkinter import filedialog

from ui.app_common import THEME
from core.hosting import format_core_list, parse_core_list, suggest_core_block, PRIORITIES
from core.game_catalog import GAME_PRESETS


class ServerFormMixin:
    # ------------------------------------------------------------------ #
    # Add / edit server
    # ------------------------------------------------------------------ #
    def _open_server_form(self, title, existing, submit_text):
        dlg = ctk.CTkToplevel(self)
        dlg.title(title)
        try:
            height = max(520, min(820, int(self.winfo_screenheight()) - 100))
        except Exception:
            height = 720
        dlg.geometry("600x%d" % height)
        dlg.grab_set()
        dlg.transient(self)
        self.center_window(dlg, 600, height, fit=False)
        ctk.CTkLabel(dlg, text=title, font=("Bahnschrift SemiBold", 18, "bold")).pack(pady=(16, 8))
        # Save and Cancel sit at the bottom and the form scrolls above them, so they're always
        # on screen (on a 1080p screen the long form used to push them out of the window)
        btn_frame = ctk.CTkFrame(dlg, fg_color="transparent")
        btn_frame.pack(side="bottom", fill="x", padx=20, pady=(0, 16))
        form_frame = ctk.CTkScrollableFrame(dlg, fg_color=THEME["bg_card"], corner_radius=10)
        form_frame.pack(fill="both", expand=True, padx=20, pady=(0, 10))
        existing = existing or {}

        name_var = ctk.StringVar(value=existing.get("name", ""))
        folder_var = ctk.StringVar(value=existing.get("folder", ""))
        type_var = ctk.StringVar(value=existing.get("type", "steamcmd"))
        dir_var = ctk.StringVar(
            value=existing.get("directory")
            or self.manager.get_setting("default_install_dir", "")
            or "",
        )
        exec_var = ctk.StringVar(value=existing.get("executable") or "")
        args_var = ctk.StringVar(value=existing.get("launchArgs", ""))
        appid_var = ctk.StringVar(value=existing.get("appId") or "")
        update_var = ctk.BooleanVar(value=bool(existing.get("updateBeforeStart", True)))
        auto_restart_var = ctk.BooleanVar(value=bool(existing.get("autoRestart", True)))
        requires_account_var = ctk.BooleanVar(
            value=bool(existing.get("requiresAccount", False))
        )
        port_var = ctk.StringVar(value=str(existing.get("port", "") or ""))
        # editing: show the game this server is, not "Custom / Other" (picking another still fills
        # in that game's defaults)
        from core.game_catalog import game_label
        _game = game_label(existing, GAME_PRESETS) if existing else ""
        preset_var = ctk.StringVar(value=_game if _game in GAME_PRESETS else "Custom / Other")
        manual_var = ctk.BooleanVar(value=bool(
            existing.get("manualStart", bool(existing.get("clusterId")))))
        stopcmd_var = ctk.StringVar(value=existing.get("stopCommand", "") or "")
        try:
            _cores0 = format_core_list(parse_core_list(existing.get("cpuAffinity")))
        except ValueError:
            _cores0 = str(existing.get("cpuAffinity") or "")
        cores_var = ctk.StringVar(value=_cores0)
        prio_var = ctk.StringVar(value=existing.get("priority") or "normal")
        idle_var = ctk.StringVar(value=str(existing.get("idleStopMinutes") or ""))
        ram_alert_var = ctk.StringVar(value=str(existing.get("ramAlertMB") or ""))
        mem_limit_var = ctk.StringVar(value=str(existing.get("memLimitMB") or ""))
        freeze_var = ctk.StringVar(value=str(existing.get("freezeRestartMinutes") or ""))
        from core import server_access
        access_var = ctk.StringVar(value=", ".join(server_access.read(existing)["operators"]))

        def make_field(label_text, var, placeholder=""):
            ctk.CTkLabel(
                form_frame, text=label_text, anchor="w", text_color=THEME["text_light"],
            ).pack(fill="x", pady=(8, 0))
            ctk.CTkEntry(form_frame, textvariable=var, placeholder_text=placeholder).pack(
                fill="x", pady=(0, 6),
            )

        make_field("Name *", name_var)
        make_field("Group in the server list (optional)", folder_var, "e.g. ARK, Friends, Public")
        ctk.CTkLabel(form_frame, text="Install type *", anchor="w", text_color=THEME["text_light"]).pack(
            fill="x", pady=(8, 0),
        )
        combo_type = ttk.Combobox(
            form_frame, textvariable=type_var,
            values=["steamcmd", "custom", "vintage-story"], state="readonly",
        )
        combo_type.pack(fill="x", pady=(0, 6))

        ctk.CTkLabel(
            form_frame, text="Game (picking one fills in its defaults)",
            anchor="w", text_color=THEME["text_light"],
        ).pack(fill="x", pady=(8, 0))
        combo_preset = ttk.Combobox(
            form_frame, textvariable=preset_var,
            values=list(GAME_PRESETS.keys()), state="readonly",
        )
        combo_preset.pack(fill="x", pady=(0, 6))
        preset_desc_label = ctk.CTkLabel(
            form_frame, text=GAME_PRESETS.get(preset_var.get(), {}).get("description", "")
            if preset_var.get() != "Custom / Other" else "",
            anchor="w", justify="left", text_color=THEME["text_muted"], wraplength=500,
        )
        preset_desc_label.pack(fill="x", padx=10, pady=(0, 6))

        def on_preset_change(*_args):
            preset = GAME_PRESETS.get(preset_var.get(), {})
            desc = preset.get("description", "")
            if preset_var.get() != "Custom / Other":
                type_var.set(preset.get("type", "custom"))
                p = preset.get("port")
                port_var.set(str(p) if p else "")
                a = preset.get("appId")
                appid_var.set(str(a) if a else "")
                exec_var.set(preset.get("executable") or "")
                requires_account_var.set(
                    not bool(preset.get("anonymous_login", True)))
                on_type_change()
                if requires_account_var.get():
                    desc = desc + "  [Needs Steam account login]"
            preset_desc_label.configure(text=desc)

        preset_var.trace_add("write", on_preset_change)

        ctk.CTkLabel(
            form_frame, text="Game port", anchor="w", text_color=THEME["text_light"],
        ).pack(fill="x", pady=(8, 0))
        ctk.CTkEntry(
            form_frame, textvariable=port_var, placeholder_text="e.g. 42420 for Vintage Story",
        ).pack(fill="x", pady=(0, 6))

        dir_row = ctk.CTkFrame(form_frame, fg_color="transparent")
        dir_row.pack(fill="x", pady=(8, 0))
        ctk.CTkLabel(dir_row, text="Server folder *", anchor="w", text_color=THEME["text_light"]).pack(
            fill="x",
        )
        dir_entry = ctk.CTkEntry(dir_row, textvariable=dir_var)
        dir_entry.pack(side="left", fill="x", expand=True, pady=(0, 6))

        def browse_dir():
            chosen = filedialog.askdirectory(initialdir=dir_var.get() or os.path.expanduser("~"))
            if chosen:
                dir_var.set(chosen)

        ctk.CTkButton(
            dir_row, text="Browse...", width=70, fg_color=THEME["border"], command=browse_dir,
        ).pack(side="left", padx=(6, 0), pady=(0, 6))

        make_field("Program to run (optional)", exec_var, "empty = Tofu finds it")
        make_field("Launch options (optional)", args_var, "the game's defaults")
        from core.minecraft import looks_minecraft as _looks_mc
        is_mc = bool(existing) and not existing.get("appId") and _looks_mc(existing)
        java_mem_var = ctk.StringVar(value=str(existing.get("javaMemoryMB") or "") if existing else "")
        java_path_var = ctk.StringVar(value=(existing or {}).get("javaPath") or "")
        java_args_var = ctk.StringVar(value=(existing or {}).get("javaArgs") or "")
        if is_mc:
            make_field("Minecraft memory in MB (blank = 4096)", java_mem_var, "e.g. 6144")
            make_field("Java to use (blank = Tofu picks the right one)", java_path_var,
                       "e.g. C:\\Program Files\\Eclipse Adoptium\\jdk-21\\bin\\java.exe")
            make_field("Extra Java flags (optional)", java_args_var, "e.g. -XX:+UseG1GC")

        steam_frame = ctk.CTkFrame(form_frame, fg_color=THEME["bg_input"], corner_radius=8)
        ctk.CTkLabel(steam_frame, text="Steam App ID", anchor="w", text_color=THEME["text_light"]).pack(
            fill="x", pady=(8, 0),
        )
        ctk.CTkEntry(steam_frame, textvariable=appid_var, placeholder_text="e.g. 730 for CS2").pack(
            fill="x", pady=(0, 6),
        )
        ws_appid_var = ctk.StringVar(value=str(existing.get("workshopAppId") or ""))
        ctk.CTkLabel(steam_frame, text="Workshop App ID (the game's own ID, for mods; blank = same as above)",
                     anchor="w", text_color=THEME["text_light"]).pack(fill="x", pady=(4, 0))
        ctk.CTkEntry(steam_frame, textvariable=ws_appid_var, placeholder_text="e.g. 108600 for Project Zomboid").pack(
            fill="x", pady=(0, 6),
        )
        # Game version: a Steam branch (beta) such as latest_experimental or public-test
        branch_var = ctk.StringVar(value=str(existing.get("steamBranch") or ""))
        try:
            from core.secrets import unprotect
            branch_pw_existing = unprotect(existing.get("steamBranchPassword") or "")
        except Exception:
            branch_pw_existing = ""
        branch_pw_var = ctk.StringVar(value=branch_pw_existing)
        ctk.CTkLabel(steam_frame, text="Game version (Steam branch; blank = the normal version)",
                     anchor="w", text_color=THEME["text_light"]).pack(fill="x", pady=(4, 0))
        branch_row = ctk.CTkFrame(steam_frame, fg_color="transparent")
        branch_row.pack(fill="x", pady=(0, 2))
        ctk.CTkEntry(branch_row, textvariable=branch_var,
                     placeholder_text="e.g. latest_experimental").pack(side="left", fill="x", expand=True)
        branch_pick = ctk.CTkOptionMenu(branch_row, values=["-"], width=220)
        branch_msg = ctk.CTkLabel(steam_frame, text="", anchor="w", justify="left", wraplength=500,
                                  text_color=THEME["text_light"])
        branch_pw_lbl = ctk.CTkLabel(steam_frame, text="Branch password (only for a locked branch)",
                                     anchor="w", text_color=THEME["text_light"])
        branch_pw_entry = ctk.CTkEntry(steam_frame, textvariable=branch_pw_var, show="\u2022")
        branch_found = {}

        def show_branch_pw(*_a):
            name = branch_var.get().strip()
            want = bool(name and name.lower() != "public") and (
                bool(branch_pw_var.get()) or branch_found.get(name, {}).get("locked", False))
            if want and not branch_pw_entry.winfo_manager():
                branch_pw_lbl.pack(fill="x", pady=(2, 0), after=branch_row)
                branch_pw_entry.pack(fill="x", pady=(0, 4), after=branch_pw_lbl)
            elif not want and branch_pw_entry.winfo_manager():
                branch_pw_lbl.pack_forget()
                branch_pw_entry.pack_forget()
        branch_var.trace_add("write", show_branch_pw)

        def pick_branch(text):
            for b in branch_found.values():
                if b["label"] == text:
                    branch_var.set("" if b["name"] == "public" else b["name"])
            show_branch_pw()

        def list_branches():
            appid = appid_var.get().strip()
            if not appid.isdigit():
                branch_msg.configure(text="Fill in the Steam App ID first.")
                branch_msg.pack(fill="x", after=branch_row)
                return
            import queue
            import threading
            q = queue.Queue()
            list_btn.configure(state="disabled", text="Asking Steam\u2026")
            threading.Thread(target=lambda: q.put(self.manager.steam_branches(appid)), daemon=True).start()

            def wait():
                if not dlg.winfo_exists():
                    return
                try:
                    found = q.get_nowait()
                except queue.Empty:
                    dlg.after(300, wait)
                    return
                from core import steam_branch
                list_btn.configure(state="normal", text="List versions")
                branch_found.clear()
                if not found:
                    branch_msg.configure(text="Steam didn't answer, or this game has no other versions. "
                                              "You can still type a branch name.")
                    branch_msg.pack(fill="x", after=branch_row)
                    branch_pick.pack_forget()
                    return
                for b in found:
                    branch_found[b["name"]] = dict(b, label=steam_branch.label(b))
                labels = [b["label"] for b in branch_found.values()]
                branch_pick.configure(values=labels, command=pick_branch)
                cur = branch_var.get().strip() or "public"
                branch_pick.set(branch_found[cur]["label"] if cur in branch_found else "Pick a version")
                branch_pick.pack(side="left", padx=(6, 0), after=list_btn)
                branch_msg.configure(text="%d versions on Steam. Changing it reinstalls that version at the "
                                          "next update." % len(labels))
                branch_msg.pack(fill="x", after=branch_row)
                show_branch_pw()
            dlg.after(300, wait)
        list_btn = ctk.CTkButton(branch_row, text="List versions", width=120, command=list_branches,
                                 fg_color=THEME["accent_blue"])
        list_btn.pack(side="left", padx=(6, 0))
        show_branch_pw()
        ctk.CTkCheckBox(
            steam_frame, text="Update before start (validate files every launch)",
            variable=update_var, fg_color=THEME["accent_blue"],
        ).pack(anchor="w", pady=(0, 4))
        auto_update_var = ctk.BooleanVar(value=bool(existing.get("autoUpdateWhenEmpty")))
        ctk.CTkCheckBox(
            steam_frame, text="Update the game automatically when nobody is online",
            variable=auto_update_var, fg_color=THEME["accent_blue"],
        ).pack(anchor="w", pady=(0, 4))
        ctk.CTkCheckBox(
            steam_frame, text="Auto-restart on crash",
            variable=auto_restart_var, fg_color=THEME["accent_blue"],
        ).pack(anchor="w", pady=(0, 8))

        adv = ctk.CTkFrame(form_frame, fg_color="transparent")
        # the rarely changed options fold away; open them with one click (opened by itself when
        # any of them is already set, so nothing set is hidden)
        adv_set = any(existing.get(k) for k in ("stopCommand", "cpuAffinity", "idleStopMinutes", "ramAlertMB",
                                                "memLimitMB", "freezeRestartMinutes", "webAccess")) or \
            (existing.get("priority") or "normal") != "normal"
        adv_btn = ctk.CTkButton(form_frame, text="", anchor="w", fg_color="transparent", border_width=1,
                                border_color=THEME["border"], text_color=THEME["text_light"])

        def toggle_adv(show=None):
            show = (not adv.winfo_ismapped()) if show is None else show
            if show:
                adv.pack(fill="x", pady=(4, 4), after=adv_btn)
            else:
                adv.pack_forget()
            adv_btn.configure(text=("\u25BE  Fewer options" if show else
                                    "\u25B8  More options: stop command, CPU cores, auto-stop, RAM and "
                                    "freeze restarts, web panel access"))
        adv_btn.configure(command=toggle_adv)
        adv_btn.pack(fill="x", pady=(8, 0))
        toggle_adv(bool(adv_set))
        ctk.CTkCheckBox(
            form_frame, text="Manual start only (never auto-start at boot)",
            variable=manual_var, fg_color=THEME["accent_blue"],
        ).pack(anchor="w", pady=(8, 0), before=adv_btn)
        ctk.CTkLabel(adv, text="Stop command (optional, e.g. /stop or quit; separate several with ;)",
                     anchor="w", text_color=THEME["text_light"]).pack(fill="x")
        ctk.CTkEntry(adv, textvariable=stopcmd_var,
                     placeholder_text="Leave empty to use the game's default").pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(adv, text="CPU cores (e.g. 0-15; empty = all cores)  \u00b7  priority",
                     anchor="w", text_color=THEME["text_light"]).pack(fill="x")
        cpu_row = ctk.CTkFrame(adv, fg_color="transparent")
        cpu_row.pack(fill="x", pady=(0, 4))
        ctk.CTkEntry(cpu_row, textvariable=cores_var, placeholder_text="all cores").pack(
            side="left", fill="x", expand=True)

        def auto_cores():
            used = []
            for s in self.manager.load_servers():
                if s.get("id") == existing.get("id"):
                    continue
                try:
                    used.append(parse_core_list(s.get("cpuAffinity")))
                except ValueError:
                    pass
            cores_var.set(format_core_list(suggest_core_block(used)))
        ctk.CTkButton(cpu_row, text="Auto", width=60, fg_color=THEME["border"],
                      command=auto_cores).pack(side="left", padx=(6, 0))
        ctk.CTkOptionMenu(cpu_row, variable=prio_var, values=list(PRIORITIES), width=130).pack(
            side="left", padx=(6, 0))
        ctk.CTkLabel(adv, text="Auto-stop after this many minutes with no players (empty = never; "
                     "needs a game that reports players)", anchor="w", wraplength=480, justify="left",
                     text_color=THEME["text_light"]).pack(fill="x")
        ctk.CTkEntry(adv, textvariable=idle_var, width=120, placeholder_text="e.g. 30").pack(
            anchor="w", pady=(0, 4))
        ctk.CTkLabel(adv, text="Discord alert when this server uses more RAM than (MB, empty = off)",
                     anchor="w", wraplength=480, justify="left",
                     text_color=THEME["text_light"]).pack(fill="x")
        ctk.CTkEntry(adv, textvariable=ram_alert_var, width=120, placeholder_text="e.g. 16000").pack(
            anchor="w", pady=(0, 4))
        ctk.CTkLabel(adv, text="Restart it cleanly when it stays above this much RAM for 3 minutes (MB, empty = "
                     "off). Players get a 5 and 1 minute warning.", anchor="w", wraplength=480, justify="left",
                     text_color=THEME["text_light"]).pack(fill="x")
        ctk.CTkEntry(adv, textvariable=mem_limit_var, width=120, placeholder_text="e.g. 24000").pack(
            anchor="w", pady=(0, 4))
        ctk.CTkLabel(adv, text="Restart it when it freezes: the program still runs but the game stopped answering "
                     "for this many minutes (empty = off). Only counts once it has answered since it started.",
                     anchor="w", wraplength=480, justify="left", text_color=THEME["text_light"]).pack(fill="x")
        ctk.CTkEntry(adv, textvariable=freeze_var, width=120, placeholder_text="e.g. 5").pack(
            anchor="w", pady=(0, 4))
        ctk.CTkLabel(adv, text="Web panel: Discord user or role IDs that may use only this server - see it, start, "
                     "stop, restart and use the console (empty = admins and operators only)", anchor="w",
                     wraplength=480, justify="left", text_color=THEME["text_light"]).pack(fill="x")
        ctk.CTkEntry(adv, textvariable=access_var, placeholder_text="e.g. 123456789012345678, 234567890123456789"
                     ).pack(fill="x", pady=(0, 4))

        def on_type_change(*_args):
            if type_var.get() == "steamcmd":
                steam_frame.pack(fill="x", padx=10, pady=(8, 0), before=adv_btn)
            else:
                steam_frame.pack_forget()

        type_var.trace_add("write", on_type_change)
        if type_var.get() == "steamcmd":
            steam_frame.pack(fill="x", padx=10, pady=(8, 0), before=adv_btn)
        else:
            steam_frame.pack_forget()

        def save():
            name_val = name_var.get().strip()
            dir_val = dir_var.get().strip()
            appid_val = appid_var.get().strip()
            if not name_val:
                messagebox.showwarning("Name required", "Server name cannot be empty.")
                return
            if not dir_val:
                messagebox.showwarning("Directory required", "Choose the server install directory.")
                return
            if type_var.get() == "steamcmd" and not appid_val:
                messagebox.showwarning("App ID required", "Steam App ID is required for SteamCMD servers.")
                return

            installed = False
            if not existing.get("id"):
                from core import new_server
                have = self.manager.load_servers()
                why = new_server.problem(name_val, dir_val, have)
                if why:
                    messagebox.showwarning("Can't add it like this", why)
                    return
                installed = new_server.holds_server(dir_val, exec_var.get().strip(), have)
            if not existing.get("id") and not installed:      # an installed server is added where it is
                safe_name = "".join(
                    c if c.isalnum() or c in " -_." else "_" for c in name_val
                ).strip()
                if not safe_name:
                    safe_name = "server"
                # "Name (2)" when another server already has that folder: two servers in
                # one folder overwrite each other's worlds
                target_dir = new_server.server_dir(dir_val, safe_name, have)
                try:
                    os.makedirs(target_dir, exist_ok=True)
                except Exception as e:
                    messagebox.showerror(
                        "Folder creation failed", "Could not create server folder: " + str(e),
                    )
                    return
                dir_val = target_dir

            port_int = None
            port_val = port_var.get().strip()
            if port_val:
                try:
                    port_int = int(port_val)
                    if port_int < 1 or port_int > 65535:
                        raise ValueError()
                except ValueError:
                    messagebox.showwarning("Invalid port", "Port must be a number between 1 and 65535.")
                    return
                for s in self.manager.load_servers():
                    if s.get("id") == existing.get("id"):
                        continue
                    if s.get("port") == port_int:
                        messagebox.showwarning(
                            "Port conflict",
                            "Another server ('" + s.get("name", "unknown") + "') already uses port "
                            + str(port_int) + ". Please choose a different port.",
                        )
                        return

            entry = {
                "name": name_val,
                "type": type_var.get(),
                "directory": dir_val,
                "port": port_int,
                "executable": exec_var.get().strip() or None,
                "launchArgs": args_var.get().strip(),
                "appId": (appid_val if type_var.get() == "steamcmd"
                          else (appid_val or existing.get("appId"))),
                "requiresAccount": bool(requires_account_var.get()),
                "updateBeforeStart": bool(update_var.get()),
                "autoRestart": bool(auto_restart_var.get()),
                "maxRestarts": existing.get("maxRestarts"),
                "folder": folder_var.get().strip(),
                "manualStart": bool(manual_var.get()),
                "stopCommand": stopcmd_var.get().strip(),
            }
            try:
                cores = parse_core_list(cores_var.get())
            except ValueError:
                messagebox.showwarning("CPU cores", "Use core numbers like 0-15 or 0-7, 16-23.")
                return
            entry["cpuAffinity"] = format_core_list(cores) if cores else ""
            entry["priority"] = prio_var.get() if prio_var.get() in PRIORITIES else "normal"
            try:
                entry["idleStopMinutes"] = max(0, int(idle_var.get())) if idle_var.get().strip() else 0
            except ValueError:
                messagebox.showwarning("Auto-stop", "Minutes must be a whole number.")
                return
            try:
                ram_cap = int(ram_alert_var.get()) if ram_alert_var.get().strip() else 0
            except ValueError:
                messagebox.showwarning("RAM alert", "Use a whole number of MB, e.g. 16000.")
                return
            entry["ramAlertMB"] = max(0, ram_cap)   # 0 = no alert
            try:
                mem_cap = int(mem_limit_var.get()) if mem_limit_var.get().strip() else 0
            except ValueError:
                messagebox.showwarning("RAM limit", "Use a whole number of MB, e.g. 24000.")
                return
            if 0 < mem_cap < 512:
                messagebox.showwarning("RAM limit", "That's too low for a game server - use at least 512 MB.")
                return
            entry["memLimitMB"] = max(0, mem_cap)   # 0 = no restarts
            try:
                freeze = int(freeze_var.get()) if freeze_var.get().strip() else 0
            except ValueError:
                messagebox.showwarning("Frozen server", "Use a whole number of minutes, e.g. 5.")
                return
            if freeze and not 2 <= freeze <= 120:
                messagebox.showwarning("Frozen server", "Use 2 to 120 minutes, or leave it empty for off.")
                return
            entry["freezeRestartMinutes"] = freeze   # 0 = off
            try:
                access = server_access.clean_ids(access_var.get())
            except ValueError as e:
                messagebox.showwarning("Web panel access", str(e))
                return
            entry["webAccess"] = {"operators": access} if access else None
            entry["workshopAppId"] = ws_appid_var.get().strip()
            from core import steam_branch
            try:
                branch = steam_branch.clean(branch_var.get())
                branch_pw = steam_branch.clean_password(branch_pw_var.get()) if branch else ""
            except ValueError as e:
                messagebox.showwarning("Game version", str(e))
                return
            entry["steamBranch"] = branch or None
            if branch_pw:
                from core.secrets import protect
                entry["steamBranchPassword"] = protect(branch_pw)
            else:
                entry["steamBranchPassword"] = None
            entry["autoUpdateWhenEmpty"] = bool(auto_update_var.get())
            if is_mc:
                try:
                    mem = int(java_mem_var.get()) if java_mem_var.get().strip() else None
                    if mem is not None and not 512 <= mem <= 262144:
                        raise ValueError
                except ValueError:
                    messagebox.showwarning("Minecraft memory", "Use a number of MB between 512 and 262144.")
                    return
                entry["javaMemoryMB"] = mem
                entry["javaPath"] = java_path_var.get().strip().strip('"') or None
                entry["javaArgs"] = java_args_var.get().strip() or None
            if not entry["stopCommand"]:
                entry.pop("stopCommand")
            if entry.get("maxRestarts") is None:
                entry.pop("maxRestarts")
            try:
                servers = self.manager.load_servers()
                if existing.get("id"):
                    entry["id"] = existing["id"]
                    from core import server_edit
                    fresh = next((s for s in servers if s.get("id") == existing["id"]), None)
                    if "stopCommand" not in entry and existing.get("stopCommand"):
                        entry["stopCommand"] = None      # cleared in the window
                    # only what was changed here goes on top of the server as it is now (the
                    # Watchdog, web panel or quick settings may have changed it meanwhile)
                    entry = server_edit.merge(existing, fresh, entry, (
                        "javaMemoryMB", "javaPath", "javaArgs", "webAccess", "steamBranch",
                        "steamBranchPassword", "stopCommand"))
                    for i, s in enumerate(servers):
                        if s["id"] == existing["id"]:
                            servers[i] = entry
                            break
                else:
                    entry["id"] = new_server.new_id(servers)
                    if not entry.get("webAccess"):
                        entry.pop("webAccess", None)
                    for k in ("steamBranch", "steamBranchPassword"):
                        if not entry.get(k):
                            entry.pop(k, None)
                    try:      # Project Zomboid / Vintage Story: settings and world of its own
                        from core import game_defaults, importer, last_launch
                        if installed:      # it may have run before: keep the world and options it had
                            if not entry["launchArgs"]:
                                entry["launchArgs"] = last_launch.recover(
                                    dir_val, str(entry.get("appId") or ""), entry.get("executable") or "")[0]
                            importer._vintage_data(entry, servers)
                        entry["launchArgs"] = game_defaults.new_server_args(entry, servers)
                    except Exception:
                        pass
                    servers.append(entry)
                self.manager.save_servers(servers)
            except Exception as e:
                messagebox.showerror("Save failed", "Could not save server definition: " + str(e))
                return
            if existing.get("id") and port_int and port_int != existing.get("port"):
                try:      # where the game reads it (launch options or its settings file)
                    from core import port_plan
                    moved = port_plan.set_game_port(self.manager, existing["id"], port_int, user="gui")
                    if moved and moved.get("note"):
                        self._show_status(moved["note"])
                except Exception as e:
                    messagebox.showwarning("Game port", "Saved, but the new port couldn't be written into "
                                                        "the game's settings: " + str(e))
            moved = ""
            if not existing.get("id"):
                from core import port_plan
                moved = (port_plan.setup_new(self.manager, entry["id"], pinned_game=port_int) or {}).get("moved") or ""
                entry = self.manager.get_server(entry["id"]) or entry
            dlg.destroy()
            self.refresh_servers()
            try:      # what would stop it starting, said now rather than at its first start
                from core.setup_check import check
                found = check(self.manager, entry)
            except Exception:
                found = []
            if moved:
                messagebox.showinfo("The port was changed", moved)
            if found:
                messagebox.showwarning(
                    "Saved - a few things to check",
                    "Saved %s. Before it can run well:\n\n" % entry.get("name", "the server") +
                    "\n\n".join("- %s: %s" % (i["title"], i["fix"]) for i in found[:5]))

        ctk.CTkButton(btn_frame, text=submit_text, fg_color=THEME["success"], command=save).pack(
            side="right", padx=(6, 0),
        )
        ctk.CTkButton(btn_frame, text="Cancel", fg_color="transparent", border_width=1,
                      border_color=THEME["border"], text_color=THEME["text_light"], command=dlg.destroy).pack(
            side="right", padx=6,
        )
