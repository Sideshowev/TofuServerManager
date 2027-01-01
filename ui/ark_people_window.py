"""Desktop window: put one ARK player or tribe back from a backup (core/ark_profiles.py)."""

from __future__ import annotations

from tkinter import messagebox

import customtkinter as ctk


def open_people_window(app, theme, mgr, server_id, backup_path):
    from core import ark_profiles
    t = theme
    try:
        got = ark_profiles.in_backup(mgr, server_id, backup_path)
    except Exception as e:
        messagebox.showerror("One player or tribe", str(e))
        return None
    dlg = ctk.CTkToplevel(app)
    dlg.title("Put back one player or tribe")
    dlg.transient(app)
    app.center_window(dlg, 640, 560, fit=True)
    ctk.CTkLabel(dlg, text="Put one survivor or tribe back the way they were in this backup. Everyone else and the "
                 "world stay as they are now. The map must be stopped.", anchor="w", justify="left",
                 wraplength=590, text_color=t["text_light"]).pack(fill="x", padx=18, pady=(16, 4))
    btns = ctk.CTkFrame(dlg, fg_color="transparent")          # packed before the list: always in view
    btns.pack(side="bottom", fill="x", padx=16, pady=(4, 14))
    ctk.CTkButton(btns, text="Close", width=90, fg_color=t["border"], command=dlg.destroy).pack(side="right")
    msg = ctk.CTkLabel(dlg, text="", anchor="w", justify="left", wraplength=590, text_color=t["text_muted"])
    msg.pack(side="bottom", fill="x", padx=18)
    body = ctk.CTkScrollableFrame(dlg, fg_color=t["bg_card"], corner_radius=10)
    body.pack(fill="both", expand=True, padx=16, pady=8)

    def put_back(row, kind):
        who = row["name"] or row["id"]
        if not messagebox.askyesno("Put back", "Put %s %s back the way they were in this backup? The file there "
                                   "now is kept in a small safety backup first." % (kind, who), parent=dlg):
            return
        try:
            r = ark_profiles.restore(mgr, server_id, backup_path, row["file"], user="desktop")
        except Exception as e:
            msg.configure(text="⚠ " + str(e), text_color=t["warning"])
            return
        msg.configure(text="✓ " + r["note"], text_color=t["status_online"])

    def section(title, rows, kind):
        ctk.CTkLabel(body, text=title, anchor="w", text_color=t["text_light"],
                     font=("Bahnschrift SemiBold", 14, "bold")).pack(fill="x", padx=8, pady=(8, 2))
        if not rows:
            ctk.CTkLabel(body, text="None in this backup.", anchor="w", text_color=t["text_muted"]).pack(
                fill="x", padx=8)
        for r in rows[:300]:
            f = ctk.CTkFrame(body, fg_color=t["bg_dark"], corner_radius=8)
            f.pack(fill="x", padx=4, pady=2)
            label = (r["name"] or "Unknown name") + "  ·  " + r["id"][:20] + ("" if r["now"] else "  ·  gone now")
            ctk.CTkLabel(f, text=label, anchor="w", text_color=t["text_light"]).pack(side="left", padx=10, pady=5)
            ctk.CTkButton(f, text="Put back", width=90, fg_color=t["accent_blue"],
                          command=lambda r=r: put_back(r, kind)).pack(side="right", padx=8)
    section("Survivors", got["players"], "player")
    section("Tribes", got["tribes"], "tribe")
    return dlg
