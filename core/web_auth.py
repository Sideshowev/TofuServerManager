"""Web panel sign-in: "Log in with Discord" + sessions + permissions.

Who gets in is decided by your Discord guild:
  * admins    - user IDs in ``web_admin_ids`` or members with a role in ``web_admin_role_ids``
                (everything the panel offers)
  * operators - members with a role in ``web_operator_role_ids``
                (view, start/stop/restart, console)
  * members   - people with no panel-wide role who were given some servers (core/server_access.py):
                they see and operate only those
Anyone else (or anyone not in the guild) is refused. Roles are read fresh from
Discord at every login, so removing someone's role removes their access at
their next login; sessions last 12 hours.

Settings live in discord_config.json: oauth_client_id, oauth_client_secret
(encrypted on first start into oauth_client_secret_protected), guild_id,
panel_url, web_admin_ids, web_admin_role_ids, web_operator_role_ids
(separate from the bot's admin_ids, so bot stop-rights never grant panel access).
"""

from __future__ import annotations

import base64
import json
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Dict, Optional

DISCORD_API = "https://discord.com/api/v10"
AUTHORIZE_URL = "https://discord.com/oauth2/authorize"
SESSION_TTL = 12 * 3600    # a sign-in lasts this long after the last use
SESSION_MAX = 7 * 24 * 3600  # and never longer than this in all
RECHECK = 15 * 60          # roles are read again this often, so a removed role ends access soon
MFA_NOTE = ("Admin tools need two-step sign-in (2FA) on your Discord account. Turn it on in Discord "
            "(User Settings > My Account), then sign in here again.")
USER_AGENT = "DiscordBot (https://github.com/tofu-server-manager, 1.0) TofuServerManager"

VIEW = {"server.status", "logs.since", "backup.list",
        "schedules.get", "schedules.overview", "server.get", "server.check_update", "games.list", "activity.list",
        "mods.list", "mods.check", "mods.updates", "mods.search", "metrics.history", "metrics.series", "server.connect_info", "server.reach", "server.game_settings", "server.quick_commands",
        "metrics.sparklines", "server.install_status", "server.install_options",
        "server.install_versions", "health.checkup", "mods.details", "ports.plan",
        "ark.cluster", "ark.rules", "ark.spawns", "ark.loot", "ark.loot_tool", "ark.stacks", "ark.engrams", "ark.crafting", "ark.levels", "ark.catalog", "ark.api",
        "ark.things", "ark.things_parse", "ark.homes",
        "agent.update_status", "host.settings", "app.version", "fleet.status",
        "logs.sources", "logs.search", "logs.read", "logs.download"}
OPERATE = {"server.start", "server.stop", "server.restart", "ark.power", "console.send", "server.broadcast",
           # earlier commands can hold things like admin passwords typed into the console
           "console.history", "players.kick",
           # a Tofu panel account's own password and authenticator app (others' need an admin)
           "web.user_password", "web.user_2fa_start", "web.user_2fa_confirm", "web.user_2fa_stop"}
# config files can hold passwords in plain text, so reading them is for admins too
MANAGE = {"ark.backup_people", "ark.restore_person", "ark.map_search", "ark.map_details", "ark.things_scan", "ark.things_add", "ark.things_remove", "ark.homes_save", "ark.drops_add",
          "ark.drops_remove",
          "server.web_access", "server.web_access_save", "config.list", "config.read", "config.form_files", "config.form", "config.form_save", "config.write", "schedules.set", "schedules.delete", "schedules.run", "schedules.switchable", "schedules.weekend_boost", "templates.list", "templates.save", "templates.preview", "templates.apply", "templates.delete", "templates.export", "templates.import", "server.update_settings", "backup.create",
          "backup.restore", "backup.note", "backup.delete", "server.update", "server.add_preset", "server.install", "server.hytale_signin", "server.remove",
          "mods.install", "mods.update", "mods.set_enabled", "mods.remove", "mods.install_deps",
          "mods.move", "mods.pin", "mods.auto_update", "mods.set_field", "mods.set_option", "mods.setup", "server.upnp",
          "server.save_game_settings", "backup.download", "ports.fix", "ports.set", "rcon.setup",
          "ark.fix", "web.sessions", "web.sign_out", "web.keys", "web.key_create", "web.key_delete", "web.users", "web.user_create", "web.user_password", "web.user_role", "web.user_delete", "server.copy_plan", "server.copy", "server.copy_status", "server.steam_branches", "ark.separate_plan", "ark.separate", "ark.rules_save", "ark.spawns_save", "ark.loot_save", "ark.stacks_save", "ark.engrams_save", "ark.crafting_save", "ark.levels_save", "ark.setup_plan", "ark.setup", "ark.wipe_wild", "ark.api_zips", "ark.api_use", "ark.api_plugin", "ark.api_remove", "ark.api_install", "agent.update_now", "host.settings_save", "host.mirror_test", "host.mirror_catchup", "host.cloud_test", "host.cloud_catchup", "diagnostics.download",
          "servers.bring_scan", "servers.bring", "servers.bring_job",
          "players.access", "players.access_change", "players.ban_online", "players.allow_on", "app.update_check",
          # server files can hold passwords and change how the game runs: admins only
          "files.list", "files.read", "files.write", "files.mkdir", "files.rename", "files.move",
          "files.delete", "files.unzip", "files.trash", "files.restore", "files.history",
          "files.restore_version", "files.download", "files.upload"}
ROLE_PERMS = {"admin": VIEW | OPERATE | MANAGE, "operator": VIEW | OPERATE, "member": set()}
# "member": no panel-wide role, only some servers (core/server_access.py) - see allowed_on()


def _ids(values):
    out = set()
    for v in values or []:
        try:
            out.add(str(int(v)))
        except (TypeError, ValueError):
            pass
    return out


class DiscordAuth:
    def __init__(self, base_dir):
        self.base_dir = Path(base_dir)
        self._sessions: Dict[str, dict] = {}
        self._states: Dict[str, float] = {}
        self._lock = threading.Lock()
        # set by the web panel: should admins need two-step sign-in on in Discord?
        self.require_mfa = lambda: False
        # set by the web panel: (name, version) -> the role of a Tofu panel account still as it was, or None
        self.local_check = None

    # -- config ------------------------------------------------------------------
    def config(self) -> dict:
        try:
            return json.loads((self.base_dir / "discord_config.json").read_text(encoding="utf-8"))
        except Exception:
            return {}

    def client_secret(self, cfg: dict) -> str:
        if cfg.get("oauth_client_secret"):
            return cfg["oauth_client_secret"]
        enc = cfg.get("oauth_client_secret_protected")
        if enc:
            from core.secrets import unprotect
            return unprotect(enc)
        return ""

    def problems(self) -> list:
        """What is missing before Discord login can work (shown on the login page)."""
        cfg = self.config()
        out = []
        if not cfg.get("oauth_client_id"):
            out.append("OAuth Client ID is not set")
        if not self.client_secret(cfg):
            out.append("OAuth Client Secret is not set")
        if not cfg.get("guild_id"):
            out.append("Discord server (guild) ID is not set")
        if not (cfg.get("web_admin_ids") or cfg.get("web_admin_role_ids") or cfg.get("web_operator_role_ids")):
            out.append("No admin users or roles are set, so nobody would be allowed in")
        return out

    def redirect_uri(self, cfg: dict) -> str:
        return (cfg.get("panel_url") or "").rstrip("/") + "/auth/callback"

    # -- OAuth flow ------------------------------------------------------------------
    def discord_ready(self) -> bool:
        return not self.problems()

    def form_token(self) -> str:
        """A one-time token for the sign-in form, so another site can't sign someone in as itself."""
        tok = secrets.token_urlsafe(24)
        with self._lock:
            now = time.time()
            self._states = {k: v for k, v in self._states.items() if now - v < 600}
            self._states["form:" + tok] = now
        return tok

    def take_form_token(self, tok: str) -> bool:
        with self._lock:
            t = self._states.pop("form:" + str(tok or ""), None)
        return t is not None and time.time() - t < 600

    def local_session(self, account: dict, ip: str = "") -> dict:
        """A session for a Tofu panel account (core/web_users.py)."""
        sess = self._new_session("local:" + account["name"].lower(), account["name"], account["role"], "")
        with self._lock:
            sess["local"] = account["name"]
            sess["version"] = account.get("version") or 1
            sess["ip"] = ip
        return sess

    def login_url(self) -> str:
        cfg = self.config()
        state = secrets.token_urlsafe(24)
        with self._lock:
            now = time.time()
            self._states = {k: v for k, v in self._states.items() if now - v < 600}
            self._states[state] = now
        q = urllib.parse.urlencode({
            "response_type": "code", "client_id": cfg.get("oauth_client_id", ""),
            "scope": "identify guilds.members.read", "state": state,
            "redirect_uri": self.redirect_uri(cfg),
        })
        return AUTHORIZE_URL + "?" + q

    def _http(self, url, data=None, headers=None):
        h = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        h.update(headers or {})
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        if body is not None:
            h["Content-Type"] = "application/x-www-form-urlencoded"
        req = urllib.request.Request(url, data=body, headers=h)
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))

    def complete_login(self, code: str, state: str) -> dict:
        """Exchange the code, check guild roles, create a session. Returns the session."""
        with self._lock:
            if self._states.pop(state, None) is None:
                raise PermissionError("Login expired or was not started here. Please try again.")
        cfg = self.config()
        basic = base64.b64encode(("%s:%s" % (cfg.get("oauth_client_id", ""), self.client_secret(cfg)))
                                 .encode()).decode()
        try:
            tok = self._http(DISCORD_API + "/oauth2/token",
                             data={"grant_type": "authorization_code", "code": code,
                                   "redirect_uri": self.redirect_uri(cfg)},
                             headers={"Authorization": "Basic " + basic})
            auth = {"Authorization": "Bearer " + tok["access_token"]}
            me = self._http(DISCORD_API + "/users/@me", headers=auth)
        except urllib.error.HTTPError as e:
            raise PermissionError("Discord refused the login (%s). Check the Client ID/Secret and "
                                  "that the redirect URL is added in the Discord Developer Portal." % e.code)
        try:
            member = self._http(DISCORD_API + "/users/@me/guilds/%s/member" % cfg.get("guild_id"), headers=auth)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise PermissionError("You are not a member of this Discord server.")
            raise PermissionError("Could not read your Discord roles (%s)." % e.code)
        role, note = self._role(me, member, cfg)
        servers = self._grants(me, member)
        if role is None and servers:
            role = "member"
        if role is None:
            raise PermissionError("Your Discord account doesn't have a role that may use this panel. "
                                  "Ask the owner to give you an admin or operator role.")
        name = member.get("nick") or me.get("global_name") or me.get("username") or "user"
        avatar = None
        if me.get("avatar"):
            avatar = "https://cdn.discordapp.com/avatars/%s/%s.png?size=64" % (me["id"], me["avatar"])
        sess = self._new_session(str(me["id"]), name, role, avatar)
        sess["note"] = note
        sess["servers"] = servers
        sess["_access"] = tok.get("access_token")        # memory only, for the role re-check
        return sess

    def _role(self, me: dict, member: dict, cfg: dict):
        """(role, note) - an admin without two-step sign-in gets operator tools when that's required."""
        role = self.role_for(str(me["id"]), set(map(str, member.get("roles") or [])), cfg)
        try:
            need = bool(self.require_mfa())
        except Exception:
            need = False
        if role == "admin" and need and not me.get("mfa_enabled"):
            return "operator", MFA_NOTE
        return role, ""

    # set by the web panel: (user_id, role_ids) -> {server_id: level} (core/server_access.py)
    server_grants = None

    def _grants(self, me: dict, member: dict) -> dict:
        if not callable(self.server_grants):
            return {}
        try:
            return dict(self.server_grants(str(me["id"]), [str(r) for r in member.get("roles") or []]) or {})
        except Exception:
            return {}

    def _recheck(self, sess: dict):
        """Read the person's roles again with their own Discord token. A removed role, leaving
        the guild or a revoked login ends the session; a Discord outage doesn't."""
        cfg = self.config()
        auth = {"Authorization": "Bearer " + (sess.get("_access") or "")}
        try:
            me = self._http(DISCORD_API + "/users/@me", headers=auth)
            member = self._http(DISCORD_API + "/users/@me/guilds/%s/member" % cfg.get("guild_id"), headers=auth)
            role, note = self._role(me, member, cfg)
            servers = self._grants(me, member)
            if role is None and servers:
                role = "member"
        except urllib.error.HTTPError as e:
            role, note = (None, "") if e.code in (401, 403, 404) else ("keep", "")
        except Exception:
            role, note = "keep", ""
        with self._lock:
            sess["_checking"] = False
            if role == "keep":
                sess["checked"] = time.time() - RECHECK + 120      # try again in 2 minutes
                return
            sess["checked"] = time.time()
            if role is None:
                self._sessions.pop(sess["token"], None)
                return
            sess["role"], sess["note"], sess["servers"] = role, note, servers

    @staticmethod
    def role_for(user_id: str, role_ids: set, cfg: dict) -> Optional[str]:
        if user_id in _ids(cfg.get("web_admin_ids")) or role_ids & _ids(cfg.get("web_admin_role_ids")):
            return "admin"
        if role_ids & _ids(cfg.get("web_operator_role_ids")):
            return "operator"
        return None

    # -- sessions ----------------------------------------------------------------------
    def _new_session(self, user_id, name, role, avatar) -> dict:
        now = time.time()
        sess = {"token": secrets.token_urlsafe(32), "csrf": secrets.token_urlsafe(24), "id": secrets.token_hex(6),
                "user_id": user_id, "name": name, "role": role, "avatar": avatar, "note": "",
                "since": now, "seen": now, "checked": now, "ip": "",
                "expires": now + SESSION_TTL}
        with self._lock:
            now = time.time()
            self._sessions = {k: v for k, v in self._sessions.items() if v["expires"] > now}
            self._sessions[sess["token"]] = sess
        return sess

    def session(self, token: Optional[str]) -> Optional[dict]:
        if not token:
            return None
        now = time.time()
        with self._lock:
            s = self._sessions.get(token)
            if not s or s["expires"] <= now:
                self._sessions.pop(token, None)
                return None
            if s.get("local") and callable(self.local_check):
                try:
                    role = self.local_check(s["local"], s.get("version"))
                except Exception:
                    role = s.get("role")        # a file being written right now: keep the session
                if role is None:                # deleted, or its password or role changed
                    self._sessions.pop(token, None)
                    return None
                s["role"] = role
            s["seen"] = now
            s["expires"] = max(s["expires"], min(s.get("since", now) + SESSION_MAX, now + SESSION_TTL))
            due = s.get("_access") and now - s.get("checked", now) > RECHECK and not s.get("_checking")
            if due:
                s["_checking"] = True
        if due:
            threading.Thread(target=self._recheck, args=(s,), daemon=True, name="web-recheck").start()
        return s

    def keep_sessions(self) -> dict:
        """The live sign-ins, to hand to a new panel when its settings change (stays in memory)."""
        now = time.time()
        with self._lock:
            return {k: v for k, v in self._sessions.items() if v["expires"] > now}

    def take_sessions(self, sessions: Optional[dict]):
        """Carry sign-ins over from the panel this one replaces. Roles are read again on next use,
        because the new settings may have changed who is an admin."""
        now = time.time()
        with self._lock:
            for tok, v in (sessions or {}).items():
                if isinstance(v, dict) and v.get("expires", 0) > now and tok not in self._sessions:
                    v["checked"] = 0
                    v.pop("_checking", None)
                    self._sessions[tok] = v

    def list_sessions(self) -> list:
        """Who is signed in now (no tokens)."""
        now = time.time()
        with self._lock:
            live = [v for v in self._sessions.values() if v["expires"] > now]
        return sorted(({k: v.get(k) for k in ("id", "name", "user_id", "role", "since", "seen", "ip", "note")}
                       for v in live), key=lambda x: -(x["seen"] or 0))

    def sign_out(self, session_id: str = "", keep_token: str = "", everyone_else: bool = False) -> list:
        """Sign out one session (by its public id) or everyone but the caller. Returns the names."""
        out = []
        with self._lock:
            for tok, v in list(self._sessions.items()):
                if (everyone_else and tok != keep_token) or (session_id and v.get("id") == session_id):
                    out.append(v.get("name"))
                    self._sessions.pop(tok, None)
        return out

    def logout(self, token: Optional[str]):
        with self._lock:
            self._sessions.pop(token or "", None)

    @staticmethod
    def allowed(sess: dict, action: str) -> bool:
        return action in ROLE_PERMS.get(sess.get("role"), set())

    @classmethod
    def allowed_on(cls, sess: dict, action: str, server_id=None) -> bool:
        """allowed(), or a per-server grant on this server that covers the action."""
        if cls.allowed(sess, action):
            return True
        from core import server_access
        if sess.get("role") == "member" and action in server_access.MEMBER_GLOBAL:
            return True
        lvl = (sess.get("servers") or {}).get(str(server_id or ""))
        return bool(lvl) and action in server_access.SCOPED and action in ROLE_PERMS.get(lvl, set())

    @staticmethod
    def sees(sess: dict, server_id) -> bool:
        """Can this person see the server at all (its status and console)?"""
        return sess.get("role") in ("admin", "operator") or str(server_id or "") in (sess.get("servers") or {})
