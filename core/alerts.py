"""Discord alerts: crashes, crash loops, failed updates/backups, high RAM, low disk.

Runs in the background agent. Alerts go to Discord in one of two ways:
  * through the Tofu bot, if it is running (channel ``alert_channel_id`` in
    discord_config.json, else its log channel, else its panel channel), or
  * through a Discord webhook URL (Settings > Alerts), which needs no bot.

Settings (settings.json):
  alerts_enabled      True/False (default True)
  alert_webhook_url   Discord webhook (stored encrypted)
  alert_push_urls     more places, one per line: ntfy, Telegram, Slack, Home Assistant... (core.alert_targets)
  alert_email_to ...  email through a mail server (core.alert_email)
  alert_events        list of: crash, gave_up, frozen, update_failed, backup_failed, ram, disk
  alert_ram_percent   whole-PC RAM use that triggers an alert (default 90)
  alert_disk_gb       free space on a server's drive that triggers an alert (default 5)
Per server: ``ramAlertMB`` alerts when that server alone uses more.

The same alert for the same server is sent at most once per cooldown, so a
crash loop sends one "crashed" and one "gave up", not ten messages.
"""

from __future__ import annotations

import json
import os
import shutil
import threading
import time
import urllib.request
from typing import Callable, Dict, Optional

ALL_EVENTS = ("crash", "gave_up", "frozen", "start_failed", "stop_failed", "update_failed", "backup_failed", "ram",
              "disk", "task_failed", "discord_off")
# the events there were before "frozen": a saved list with all of these ticked gets new ones too
_FIRST_EVENTS = ("crash", "gave_up", "update_failed", "backup_failed", "ram", "disk")
EVENT_LABELS = {
    "crash": "A server crashed",
    "gave_up": "A server keeps crashing (auto-restart gave up)",
    "frozen": "A server stopped responding (still running but frozen)",
    "start_failed": "A server couldn't restart, or start by itself",
    "stop_failed": "A server couldn't be stopped",
    "update_failed": "A game update failed",
    "backup_failed": "A backup failed",
    "ram": "RAM is running high",
    "disk": "Disk space is low",
    "task_failed": "A scheduled settings change or command failed",
    "discord_off": "The Discord bot can't sign in",
}
COOLDOWN = {"crash": 600, "gave_up": 60, "start_failed": 300, "stop_failed": 3600, "frozen": 3600,
            "update_failed": 1800, "backup_failed": 3600,
            "ram": 3600, "disk": 6 * 3600, "task_failed": 600, "discord_off": 3600, "test": 0}
RETRY_AFTER_FAILURE = 60      # seconds before an alert that reached nobody may be sent again
# an alert that reached nobody (no internet yet after a power cut) is kept and tried again after these waits
RETRY_STEPS = (60, 120, 300, 600)
KEEP_TRYING = 6 * 3600
MAX_WAITING = 20
COLORS = {"error": 0xEF4444, "warn": 0xF59E0B, "info": 0xE6C87E}
WEBHOOK_PREFIXES = ("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/",
                    "https://ptb.discord.com/api/webhooks/", "https://canary.discord.com/api/webhooks/")


def valid_webhook(url: str) -> bool:
    return bool(url) and url.startswith(WEBHOOK_PREFIXES)


class AlertCenter:
    def __init__(self, manager, log: Callable[[str], None] = print,
                 bot_sender: Optional[Callable[[str, str, int], bool]] = None):
        self.mgr = manager
        self.log = log
        self.bot_sender = bot_sender      # returns True if the bot posted it
        self._last: Dict[tuple, float] = {}
        self._lock = threading.Lock()
        self._waiting = {}                # (kind, server id) -> an alert nobody got yet
        self._retry_thread = None
        self.sent = []                    # recent alerts (for tests and the UI)

    # -- settings -------------------------------------------------------------
    def _setting(self, key, default=None):
        try:
            v = self.mgr.get_setting(key, default)
        except Exception:
            return default
        return default if v is None or v == "" else v

    def enabled(self, kind: str) -> bool:
        if self._setting("alerts_enabled", True) is False:
            return False
        events = list(self._setting("alert_events", list(ALL_EVENTS)) or [])
        if kind in ALL_EVENTS and kind not in _FIRST_EVENTS and set(_FIRST_EVENTS) <= set(events):
            return True       # added after the list was saved, and nothing was ever unticked
        return kind == "test" or kind in events

    # -- sending ----------------------------------------------------------------
    def notify(self, kind: str, server_id: Optional[str], title: str, text: str = "",
               level: str = "error", force: bool = False) -> bool:
        if not force and not self.enabled(kind):
            return False
        key = (kind, server_id)
        now = time.time()
        with self._lock:
            if not force and now - self._last.get(key, 0) < COOLDOWN.get(kind, 600):
                return False
            self._last[key] = now
        self.sent.append({"kind": kind, "server_id": server_id, "title": title, "text": text,
                          "at": now})
        del self.sent[:-50]
        color = COLORS.get(level, COLORS["info"])

        def go():
            try:
                try:
                    ok = self._deliver(title, text, color, server_id=server_id, kind=kind)
                except TypeError:       # a replacement _deliver that only takes the basics
                    ok = self._deliver(title, text, color)
            except Exception as e:      # noqa: BLE001 - never let an alert take the agent down
                self.log(f"[WARN] alert failed: {e}")
                ok = False
            if ok is False and self._has_target():
                # nobody got it (Discord down, network out): don't let the cooldown
                # swallow the next one - it may be sent again after a minute
                with self._lock:
                    if self._last.get(key) == now:
                        self._last[key] = now - COOLDOWN.get(kind, 600) + RETRY_AFTER_FAILURE
                if kind != "test":
                    self._keep(key, title, text, color, now)
            elif ok:
                with self._lock:        # a newer one got through: the older one isn't news any more
                    self._waiting.pop(key, None)
        threading.Thread(target=go, daemon=True, name="alert").start()
        return True

    def _keep(self, key, title, text, color, at):
        """Store an alert to retry later, replacing older alerts of the same key."""
        with self._lock:
            self._waiting.pop(key, None)
            self._waiting[key] = {"title": title, "text": text, "color": color, "at": at}
            while len(self._waiting) > MAX_WAITING:
                self._waiting.pop(next(iter(self._waiting)))
            if self._retry_thread is None:
                self._retry_thread = threading.Thread(target=self._retry_loop, daemon=True, name="alert-retry")
                self._retry_thread.start()

    def _send_waiting(self, now=None) -> int:
        """Attempt to deliver each waiting alert once; return how many are still waiting."""
        if now is None:
            now = time.time()
        with self._lock:
            items = list(self._waiting.items())
        for key, a in items:
            if now - a["at"] > KEEP_TRYING:
                self.log("[WARN] alert never delivered: %s" % a["title"])
                with self._lock:
                    if self._waiting.get(key) is a:
                        self._waiting.pop(key, None)
                continue
            late = "(This happened at %s. Tofu couldn't send it until now.)" % time.strftime(
                "%H:%M", time.localtime(a["at"]))
            text = a["text"] + "\n" + late if a["text"] else late
            try:
                ok = self._deliver(a["title"], text, a["color"], server_id=key[1], kind=key[0])
            except Exception as e:      # noqa: BLE001 - an alert must never take the agent down
                ok = False
                self.log("[WARN] alert failed: %s" % e)
            if ok:
                with self._lock:
                    if self._waiting.get(key) is a:     # a newer one may have taken its place meanwhile
                        self._waiting.pop(key, None)
        with self._lock:
            return len(self._waiting)

    def _retry_loop(self):
        """Background loop that retries waiting alerts with increasing delays."""
        step = 0
        while True:
            time.sleep(RETRY_STEPS[min(step, len(RETRY_STEPS) - 1)])
            step += 1
            self._send_waiting()
            with self._lock:
                if not self._waiting:
                    self._retry_thread = None
                    return

    def _deliver(self, title: str, text: str, color: int, server_id=None, kind=None, push=True) -> bool:
        ok = False
        if self.bot_sender is not None:
            try:
                try:
                    ok = bool(self.bot_sender(title, text, color, server_id=server_id, kind=kind))
                except TypeError:
                    ok = bool(self.bot_sender(title, text, color))
            except Exception as e:
                self.log(f"[WARN] alert via bot failed: {e}")
        if not ok:
            url = self._webhook_url()
            if url:
                ok = self.post_webhook(url, title, text, color)
        if push:
            ok = any(self._push(title, text, color, server_id, kind).values()) or ok
        if not ok:
            self.log(f"[ALERT] {title} - {text}" if text else f"[ALERT] {title}")
        return ok

    def _has_target(self) -> bool:
        """Is there anywhere an alert is meant to go (bot, webhook, push addresses)?"""
        try:
            return bool(self.bot_sender is not None or self._webhook_url() or self.push_urls()
                        or self.email_config())
        except Exception:
            return False

    def push_urls(self) -> list:
        from core import alert_targets
        try:
            return alert_targets.parse(self._setting("alert_push_urls", "") or "")
        except ValueError as e:
            self.log(f"[WARN] alert addresses: {e}")
            return []

    def email_config(self):
        from core import alert_email
        try:
            return alert_email.read(self._setting)
        except Exception:
            return None

    def _push(self, title, text, color, server_id=None, kind=None) -> dict:
        """Send to every extra place (phone, Slack, Home Assistant...); {description: sent?}."""
        from core import alert_targets
        level = next((k for k, v in COLORS.items() if v == color), "info")
        server = ""
        if server_id:
            try:
                server = (self.mgr.get_server(server_id) or {}).get("name", server_id)
            except Exception:
                server = str(server_id)
        out = {}
        for url in self.push_urls():
            out[alert_targets.describe(url)] = alert_targets.send(
                url, title, text, level=level, event=kind or "", server=server, log=self.log)
        cfg = self.email_config()
        if cfg:
            from core import alert_email
            out[alert_email.describe(cfg)] = alert_email.send(cfg, title, text, level=level,
                                                              server=server, log=self.log)
        return out

    def _webhook_url(self) -> str:
        url = self._setting("alert_webhook_url", "") or ""
        return url if valid_webhook(url) else ""

    def post_webhook(self, url: str, title: str, text: str, color: int) -> bool:
        body = json.dumps({"username": "Tofu", "allowed_mentions": {"parse": []},
                           "embeds": [{"title": title[:250], "description": text[:3900],
                                       "color": color, "timestamp": time.strftime(
                                           "%Y-%m-%dT%H:%M:%SZ", time.gmtime())}]}).encode("utf-8")
        req = urllib.request.Request(url, data=body, headers={
            "Content-Type": "application/json", "User-Agent": "TofuServerManager"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return 200 <= r.status < 300
        except Exception as e:
            self.log(f"[WARN] Discord webhook alert failed: {e}")
            return False

    def test(self) -> dict:
        has_bot = self.bot_sender is not None
        has_hook = bool(self._webhook_url())
        extra = self.push_urls() or self.email_config()
        if not (has_bot or has_hook or extra):
            return {"sent": False, "reason": "No Discord bot is running and no webhook URL, email or other "
                                             "address is set."}
        title = "Tofu test alert"
        text = ("Alerts are working. You'll get a message like this when a server crashes, an update "
                "or backup fails, or RAM/disk runs low.")
        ok = False
        if has_bot or has_hook:
            ok = self._deliver(title, text, COLORS["info"], push=False)
        pushed = self._push(title, text, COLORS["info"], None, "test")
        failed = [d for d, sent in pushed.items() if not sent]
        result = {"sent": ok or any(pushed.values()),
                  "via": "bot" if has_bot else "webhook" if has_hook else "other",
                  "places": [{"place": d, "sent": sent} for d, sent in pushed.items()]}
        if failed:
            result["reason"] = "Not sent to: " + ", ".join(failed) + ". Check those addresses."
        return result

    # -- events from ServerManager ---------------------------------------------------
    def on_event(self, event: str, server_id: str, info: dict):
        name = info.get("name", server_id)
        reason = info.get("reason") or ""
        fix = ""
        if info.get("help"):
            fix = info["help"][0].get("fix") or ""
        if event == "crashed":
            up = int(info.get("uptime") or 0)
            text = (f"**Why:** {reason}\n{fix}\n" if reason else "") + \
                   f"Exit code {info.get('exit_code')}, ran for {_dur(up)}."
            srv = self.mgr.get_server(server_id) or {}
            if srv.get("autoRestart"):
                text += " Tofu will restart it."
            self.notify("crash", server_id, f"⚠️ {name} crashed", text)
        elif event == "gave_up":
            text = (f"**Why:** {reason}\n{fix}\n" if reason else "") + \
                   f"It crashed {info.get('restarts')} times in a row, so auto-restart is paused. " \
                   "Start it again from Tofu once it's fixed."
            self.notify("gave_up", server_id, f"\U0001F6D1 {name} keeps crashing", text)
        elif event == "start_failed":
            first = {"schedule": "Its scheduled start didn't work: ",
                     "boot": "It should have started by itself, but it couldn't: "}.get(
                info.get("when"), "Tofu stopped it to restart it, but it couldn't start again: ")
            self.notify("start_failed", server_id, f"\U0001F6D1 {name} is down",
                        first + f"{str(info.get('error') or '')[:1200]}\nStart it from Tofu once that's fixed.")
        elif event == "stop_failed":
            self.notify("stop_failed", server_id, f"\u26A0\uFE0F {name} won't stop",
                        str(info.get("error") or "")[:1500], level="warn")
        elif event == "task_failed":
            text = "%s: %s" % (info.get("task") or "Scheduled task", str(info.get("error") or "")[:1200])
            self.notify("task_failed", server_id, f"\u26A0\uFE0F {name}: a scheduled task didn't work", text,
                        level="warn")
        elif event == "discord_off":
            self.notify("discord_off", None, "\u26A0\uFE0F Tofu's Discord bot is off",
                        str(info.get("error") or "") + " Until then there are no buttons and no alerts in Discord.",
                        level="warn")
        elif event == "discord_on":
            # started again: an alert still waiting to say it's off would be wrong by now
            with self._lock:
                self._waiting.pop(("discord_off", None), None)
                self._last.pop(("discord_off", None), None)
        elif event == "update_failed":
            self.notify("update_failed", server_id, f"⚠️ Update failed: {name}",
                        str(info.get("error") or "")[:1500], level="warn")

        elif event == "backup_problem":
            self.backup_failed(server_id, "The backup before the game update: " + str(info.get("error") or ""))

    def backup_failed(self, server_id: str, error: str):
        name = (self.mgr.get_server(server_id) or {}).get("name", server_id)
        self.notify("backup_failed", server_id, f"⚠️ Backup failed: {name}", str(error)[:1500],
                    level="warn")

    # -- periodic checks (agent metrics loop, every minute) --------------------------
    def _drive_folders(self) -> list:
        """(folder, what it holds) for everything that has to keep fitting on a drive: the games, Tofu with
        its backups, and the worlds that games keep somewhere else (AppData on the Windows drive)."""
        out = []
        servers = self.mgr.load_servers()
        for srv in servers:
            directory = srv.get("directory") or ""
            if directory:
                out.append((directory, "servers"))
        out.append((str(self.mgr.config_path.parent), "Tofu and its backups"))
        for srv in servers:
            try:
                for prefix, full in self.mgr._backup_sources(srv):
                    if prefix.startswith("_external/"):
                        out.append((full, "the worlds of %s" % (srv.get("name") or srv.get("id"))))
            except Exception:
                continue
        return out

    def check_resources(self, statuses):
        try:
            import psutil
            vm = psutil.virtual_memory()
            limit = float(self._setting("alert_ram_percent", 90) or 90)
            if vm.percent >= limit:
                top = sorted((s for s in statuses if s.get("memUsageMB")),
                             key=lambda s: -s["memUsageMB"])[:3]
                who = ", ".join("%s %s" % (s["name"], _mb(s["memUsageMB"])) for s in top)
                self.notify("ram", None, f"\U0001F4C8 RAM is at {vm.percent:.0f}%",
                            f"{_mb(vm.used / 1048576)} of {_mb(vm.total / 1048576)} in use."
                            + (f" Biggest servers: {who}." if who else ""), level="warn")
        except Exception:
            pass
        for st in statuses:
            if not st.get("isRunning"):
                continue
            srv = self.mgr.get_server(st["id"]) or {}
            try:
                cap = float(srv.get("ramAlertMB") or 0)
            except (TypeError, ValueError):
                cap = 0
            if cap and (st.get("memUsageMB") or 0) >= cap:
                self.notify("ram", st["id"], f"\U0001F4C8 {st['name']} is using {_mb(st['memUsageMB'])}",
                            f"Its alert limit is {_mb(cap)}. A restart usually frees memory.", level="warn")
        try:
            min_gb = float(self._setting("alert_disk_gb", 5) or 5)
        except (TypeError, ValueError):
            min_gb = 5.0
        drives = {}
        for folder, what in self._drive_folders():
            if not os.path.exists(folder):
                continue
            drive = os.path.splitdrive(folder)[0].upper() or "/"
            _first, holds = drives.setdefault(drive, (folder, []))
            if what not in holds:
                holds.append(what)
        for drive, (folder, holds) in drives.items():
            try:
                free = shutil.disk_usage(folder).free / (1024 ** 3)
            except Exception:
                continue
            if free < min_gb:
                self.notify("disk", "drive:" + drive, f"\U0001F4BE Only {free:.1f} GB free on {drive}",
                            "It holds %s. Worlds can't be saved, and updates and backups fail, when a drive is full. "
                            "Delete old backups or move a server to another drive." % ", ".join(holds), level="warn")


def _mb(v) -> str:
    v = float(v or 0)
    return "%.1f GB" % (v / 1024) if v >= 1024 else "%d MB" % v


def _dur(s: int) -> str:
    return "%dh %dm" % (s // 3600, s % 3600 // 60) if s >= 3600 else ("%dm" % (s // 60) if s >= 60 else "%ds" % s)
