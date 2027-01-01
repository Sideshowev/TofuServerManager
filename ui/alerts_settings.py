"""Desktop dialog: which alerts to send, and where (Discord, a phone, Slack, Home Assistant...)."""

from __future__ import annotations

import threading

import customtkinter as ctk
import tkinter.messagebox as messagebox


def open_alerts_dialog(app, theme):
    from core.alerts import ALL_EVENTS, EVENT_LABELS, AlertCenter, valid_webhook
    mgr = app.manager
    dlg = ctk.CTkToplevel(app)
    dlg.title("Alerts")
    dlg.grab_set()
    dlg.transient(app)
    app.center_window(dlg, 600, 700, fit=True)
    form = ctk.CTkScrollableFrame(dlg, fg_color=theme["bg_card"], corner_radius=10)
    form.pack(fill="both", expand=True, padx=20, pady=(20, 0))

    def label(text, muted=False, bold=False, pady=(10, 0)):
        ctk.CTkLabel(form, text=text, anchor="w", justify="left", wraplength=520,
                     text_color=theme["text_muted"] if muted else theme["text_light"],
                     font=("Bahnschrift SemiBold", 14, "bold") if bold else None).pack(
            fill="x", padx=10, pady=pady)

    ctk.CTkLabel(form, text="Alerts", font=("Bahnschrift SemiBold", 18, "bold")).pack(pady=(12, 0))
    label("Get a message on Discord or your phone when something goes wrong, even when nobody is "
          "looking at Tofu. "
          "Alerts are sent by the Watchdog (Tofu's background service).", muted=True)

    on_var = ctk.BooleanVar(value=mgr.get_setting("alerts_enabled", True) is not False)
    ctk.CTkCheckBox(form, text="Send alerts", variable=on_var,
                    fg_color=theme["accent_blue"]).pack(anchor="w", padx=10, pady=(12, 0))

    label("Where to send them", bold=True, pady=(16, 0))
    label("If the Tofu Discord bot is running, alerts go to its channel (set alert_channel_id in "
          "discord_config.json for a separate channel). Without the bot, paste a webhook: Discord "
          "channel > Edit Channel > Integrations > Webhooks > New Webhook > Copy Webhook URL.", muted=True)
    has_hook = bool(mgr.get_setting("alert_webhook_url", ""))
    label("Webhook URL" + ("  (saved - leave blank to keep it)" if has_hook else ""))
    hook_var = ctk.StringVar()
    ctk.CTkEntry(form, textvariable=hook_var, show="*").pack(fill="x", padx=10)
    clear_var = ctk.BooleanVar(value=False)
    if has_hook:
        ctk.CTkCheckBox(form, text="Remove the saved webhook", variable=clear_var,
                        fg_color=theme["accent_blue"]).pack(anchor="w", padx=10, pady=(4, 0))

    from core import alert_targets
    label("Also send them to your phone or other apps (optional)", bold=True, pady=(16, 0))
    label("One address per line, up to %d. For your phone: install the free ntfy app, subscribe to a "
          "topic name only you know, and paste https://ntfy.sh/that-name here. Slack, Mattermost, Google "
          "Chat, Home Assistant and n8n webhook addresses work too. For Telegram: make a bot with @BotFather "
          "and paste https://api.telegram.org/bot<its token>/sendMessage?chat_id=<your chat id>."
          % alert_targets.MAX_TARGETS, muted=True)
    push_box = ctk.CTkTextbox(form, height=70)
    push_box.pack(fill="x", padx=10, pady=(4, 0))
    saved_push = mgr.get_setting("alert_push_urls", "") or ""
    if saved_push:
        push_box.insert("1.0", saved_push)

    from core import alert_email
    label("Also send them by email (optional)", bold=True, pady=(16, 0))
    label("Any mail server works. For Gmail: server smtp.gmail.com, port 587, STARTTLS, your Gmail "
          "address as the sign-in name and an app password (Google Account > Security > App passwords).",
          muted=True)
    email_vars = {}

    def email_row(key, text, secret=False, placeholder=""):
        row = ctk.CTkFrame(form, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=2)
        ctk.CTkLabel(row, text=text, width=150, anchor="w").pack(side="left")
        var = ctk.StringVar(value="" if secret else str(mgr.get_setting(key, "") or ""))
        ctk.CTkEntry(row, textvariable=var, show="*" if secret else "",
                     placeholder_text=placeholder).pack(side="left", fill="x", expand=True)
        email_vars[key] = var

    email_row("alert_email_to", "Send to", placeholder="you@example.com")
    email_row("alert_smtp_host", "Mail server", placeholder="smtp.gmail.com")
    email_row("alert_smtp_port", "Port", placeholder="587")
    email_row("alert_smtp_user", "Sign-in name", placeholder="often your email address")
    has_smtp_pw = bool(mgr.get_setting("alert_smtp_password", ""))
    email_row("alert_smtp_password", "Password" + (" (saved)" if has_smtp_pw else ""), secret=True,
              placeholder="leave blank to keep it" if has_smtp_pw else "")
    email_row("alert_smtp_from", "Send from", placeholder="blank = the sign-in name")
    sec_var = ctk.StringVar(value="SSL" if str(mgr.get_setting("alert_smtp_security", "")).lower() == "ssl"
                            else "STARTTLS")
    sec_row = ctk.CTkFrame(form, fg_color="transparent")
    sec_row.pack(fill="x", padx=10, pady=2)
    ctk.CTkLabel(sec_row, text="Security", width=150, anchor="w").pack(side="left")
    ctk.CTkSegmentedButton(sec_row, values=["STARTTLS", "SSL"], variable=sec_var).pack(side="left")

    label("What to alert on", bold=True, pady=(16, 0))
    chosen = set(mgr.get_setting("alert_events", list(ALL_EVENTS)) or [])
    ev_vars = {}
    for ev in ALL_EVENTS:
        v = ctk.BooleanVar(value=ev in chosen)
        ev_vars[ev] = v
        ctk.CTkCheckBox(form, text=EVENT_LABELS[ev], variable=v,
                        fg_color=theme["accent_blue"]).pack(anchor="w", padx=10, pady=2)

    label("Alert when the whole PC's RAM use reaches (%)")
    ram_var = ctk.StringVar(value=str(mgr.get_setting("alert_ram_percent", 90)))
    ctk.CTkEntry(form, textvariable=ram_var, width=100).pack(anchor="w", padx=10)
    label("Alert when a server drive has less free space than (GB)")
    disk_var = ctk.StringVar(value=str(mgr.get_setting("alert_disk_gb", 5)))
    ctk.CTkEntry(form, textvariable=disk_var, width=100).pack(anchor="w", padx=10)
    label("Per-server RAM limits are in Edit Server > Advanced.", muted=True)

    btns = ctk.CTkFrame(dlg, fg_color="transparent")
    btns.pack(fill="x", padx=20, pady=12)
    from core.window_fit import keep_on_screen
    keep_on_screen(form, btns)

    def collect():
        try:
            ram = max(10, min(100, int(float(ram_var.get()))))
            disk = max(0.0, float(disk_var.get()))
        except ValueError:
            messagebox.showerror("Alerts", "RAM % and free GB must be numbers.", parent=dlg)
            return None
        url = hook_var.get().strip()
        if url and not valid_webhook(url):
            messagebox.showerror("Alerts", "That doesn't look like a Discord webhook URL. It should "
                                 "start with https://discord.com/api/webhooks/", parent=dlg)
            return None
        try:
            push = alert_targets.parse(push_box.get("1.0", "end"))
        except ValueError as e:
            messagebox.showerror("Alerts", str(e), parent=dlg)
            return None
        email = {k: v.get().strip() for k, v in email_vars.items()}
        email["alert_smtp_security"] = sec_var.get().lower()
        if not email["alert_smtp_password"]:
            email["alert_smtp_password"] = mgr.get_setting("alert_smtp_password", "") or ""
        if email["alert_email_to"] or email["alert_smtp_host"]:
            try:
                alert_email.check(email)
            except ValueError as e:
                messagebox.showerror("Alerts", "Email: " + str(e), parent=dlg)
                return None
        return ram, disk, url, push, email

    def save(close=True):
        vals = collect()
        if vals is None:
            return False
        ram, disk, url, push, email = vals
        mgr.set_setting("alert_push_urls", "\n".join(push))
        if not email["alert_email_to"] and not email["alert_smtp_host"]:
            email["alert_smtp_password"] = ""      # email turned off: forget the password too
        for key, value in email.items():
            mgr.set_setting(key, value)
        mgr.set_setting("alerts_enabled", bool(on_var.get()))
        mgr.set_setting("alert_events", [e for e, v in ev_vars.items() if v.get()])
        mgr.set_setting("alert_ram_percent", ram)
        mgr.set_setting("alert_disk_gb", disk)
        if url:
            mgr.set_setting("alert_webhook_url", url)
        elif clear_var.get():
            mgr.set_setting("alert_webhook_url", "")
        if close:
            dlg.destroy()
            app._show_status("Alert settings saved")
        return True

    def test():
        if not save(close=False):
            return
        test_btn.configure(state="disabled", text="Sending...")

        def work():
            client = mgr.agent_client()
            result = None
            if client is not None:
                resp = client.call("alerts.test", {}, timeout=30)
                result = resp.get("data") if resp.get("success") else {"sent": False, "reason": resp.get("error")}
            else:  # no agent: try the webhook directly from here
                result = AlertCenter(mgr).test()

            def show():
                try:
                    test_btn.configure(state="normal", text="Send test alert")
                except Exception:
                    pass
                if result and result.get("sent") and not result.get("reason"):
                    messagebox.showinfo("Alerts", "Test alert sent - check Discord or your phone.", parent=dlg)
                elif result and result.get("sent"):
                    messagebox.showwarning("Alerts", "The test alert was sent, but not everywhere.\n\n"
                                           + str(result.get("reason")), parent=dlg)
                else:
                    messagebox.showwarning("Alerts", "The test alert wasn't sent.\n\n"
                                           + str((result or {}).get("reason") or "Check the webhook URL "
                                                 "or that the bot is online (logs\\agent.log)."), parent=dlg)
            app.after(0, show)
        threading.Thread(target=work, daemon=True).start()

    ctk.CTkButton(btns, text="Save", command=save, fg_color=theme["accent_blue"]).pack(side="right", padx=4)
    ctk.CTkButton(btns, text="Cancel", command=dlg.destroy, fg_color="transparent", border_width=1,
                  border_color=theme["border"]).pack(side="right", padx=4)
    test_btn = ctk.CTkButton(btns, text="Send test alert", command=test, fg_color="transparent",
                             border_width=1, border_color=theme["border"])
    test_btn.pack(side="left", padx=4)
