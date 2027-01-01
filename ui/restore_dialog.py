"""Desktop "pick a backup to restore": the newest backups here and on the second
backup folder (another PC), with the result of the last restore check."""

from __future__ import annotations

import time

import customtkinter as ctk


def _when(path_or_name: str) -> str:
    import re
    m = re.match(r"(\d{8})_(\d{6})", path_or_name)
    if not m:
        return path_or_name
    try:
        t = time.strptime(m.group(1) + m.group(2), "%Y%m%d%H%M%S")
        return time.strftime("%a %d %b %Y, %H:%M", t)
    except ValueError:
        return path_or_name


def _ask(parent, title, text) -> bool:
    from tkinter import messagebox
    return bool(messagebox.askyesno(title, text, parent=parent))


def _error(parent, text) -> None:
    from tkinter import messagebox
    messagebox.showerror("Backup", text, parent=parent)


def pick_backup(app, theme, backups, check=None, initial_dir="", manage=None, people=None):
    """Shows a list; returns the chosen zip path or None.
    manage: optional {"keep": fn(name, bool), "note": fn(name, text), "delete": fn(name),
    "reload": fn() -> backups} so the same window can keep, note and delete backups.
    people: optional fn(path) - ARK: put back one player or tribe from that backup."""
    t = theme
    result = {"path": None}
    dlg = ctk.CTkToplevel(app)
    dlg.title("Restore a backup")
    dlg.transient(app)
    app.center_window(dlg, 680, 540, fit=True)
    ctk.CTkLabel(dlg, text="Pick a backup to put back (newest first). The current world is saved first."
                 + ("\nTick Keep on one you never want cleared; kept backups don't count towards the number "
                    "Tofu keeps." if manage else ""),
                 anchor="w", justify="left", wraplength=620, text_color=t["text_light"]).pack(fill="x", padx=18,
                                                                                              pady=(16, 4))
    if check:
        ctk.CTkLabel(dlg, text=("✅ " if check["ok"] else "⚠ ") + check["text"], anchor="w",
                     justify="left", wraplength=620,
                     text_color=t["status_online"] if check["ok"] else t["warning"]).pack(fill="x", padx=18)
    body = ctk.CTkScrollableFrame(dlg, fg_color=t["bg_card"], corner_radius=10)
    body.pack(fill="both", expand=True, padx=16, pady=8)
    state = {"list": list(backups)}

    def act(fn, *a):
        try:
            fn(*a)
        except Exception as e:
            _error(dlg, str(e))
        try:
            state["list"] = list(manage["reload"]())
        except Exception:
            pass
        draw()

    def ask_note(b):
        d = ctk.CTkInputDialog(text="A short note for this backup (blank to clear):", title="Backup note")
        v = d.get_input()
        if v is not None:
            act(manage["note"], b["name"], v)

    def ask_delete(b):
        if _ask(dlg, "Delete backup", "Delete this backup for good? The world in it can't be brought back."):
            act(manage["delete"], b["name"])

    def draw():
        for w in body.winfo_children():
            w.destroy()
        for b in state["list"][:30]:
            row = ctk.CTkFrame(body, fg_color=t["bg_dark"], corner_radius=8)
            row.pack(fill="x", padx=4, pady=3)
            here = b.get("location") != "copy"
            bits = [_when(b["name"].replace("pre_restore_", "")), "%.1f MB" % (b["size"] / 1048576)]
            if b.get("reason"):
                bits.append(b["reason"])
            if not here:
                bits.append("copy on the other PC")
            text = "  ·  ".join(bits) + (("\n" + b["note"]) if b.get("note") else "")
            ctk.CTkLabel(row, text=text, anchor="w", justify="left",
                         text_color=t["text_light"]).pack(side="left", padx=10, pady=6)
            ctk.CTkButton(row, text="Restore this", width=100, fg_color=t["accent_blue"],
                          command=lambda p=b["path"]: (result.update(path=p), dlg.destroy())).pack(side="right",
                                                                                                  padx=8)
            if people:
                ctk.CTkButton(row, text="One player...", width=96, fg_color="transparent", border_width=1,
                              border_color=t["border"],
                              command=lambda p=b["path"]: people(p)).pack(side="right", padx=2)
            if manage and here:
                if not b.get("keep"):
                    ctk.CTkButton(row, text="Delete", width=60, fg_color="transparent", border_width=1,
                                  border_color=t["border"],
                                  command=lambda b=b: ask_delete(b)).pack(side="right", padx=2)
                ctk.CTkButton(row, text="Note", width=54, fg_color="transparent", border_width=1,
                              border_color=t["border"], command=lambda b=b: ask_note(b)).pack(side="right", padx=2)
                var = ctk.BooleanVar(value=bool(b.get("keep")))
                ctk.CTkCheckBox(row, text="Keep", width=60, variable=var,
                                command=lambda b=b, v=var: act(manage["keep"], b["name"], bool(v.get()))
                                ).pack(side="right", padx=4)
    draw()
    dlg._draw = draw   # for tests
    btns = ctk.CTkFrame(dlg, fg_color="transparent")
    btns.pack(fill="x", padx=16, pady=(0, 14))
    from core.window_fit import keep_on_screen
    keep_on_screen(body, btns)

    def other():
        from tkinter import filedialog
        p = filedialog.askopenfilename(parent=dlg, title="Pick a backup zip", initialdir=initial_dir,
                                       filetypes=[("Backup zip", "*.zip")])
        if p:
            result["path"] = p
            dlg.destroy()
    ctk.CTkButton(btns, text="Cancel", fg_color="transparent", border_width=1, border_color=t["border"],
                  command=dlg.destroy).pack(side="right")
    ctk.CTkButton(btns, text="Another file...", fg_color=t["border"], command=other).pack(side="left")
    try:
        dlg.grab_set()
    except Exception:
        pass
    app.wait_window(dlg)
    return result["path"]
