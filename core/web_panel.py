"""Tofu web panel: control servers from any authorised PC with a browser.

Runs inside the background agent. Safe defaults:
  * Only answers requests from this PC and from Tailscale addresses
    (100.64.0.0/10, fd7a:115c:a1e0::/48), plus - only if "Allow my home
    network" is on - private LAN addresses (192.168.x, 10.x, 172.16-31.x).
    The internet always gets "403".
  * Sign-in is "Log in with Discord" (core.web_auth); every action is checked
    against the user's role and written to the audit log as "web:<name>".
  * Server programs, folders and Tofu's own settings (Steam login, tokens)
    can't be changed from the web: servers are added from game presets only.

Traffic inside Tailscale is already encrypted end to end.
"""

from __future__ import annotations

import html
import ipaddress
import json
import os
import shutil
import subprocess
import threading
import time
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import parse_qs, urlparse

from core.paths import bundle_dir
from core.web_auth import DiscordAuth, SESSION_MAX

DEFAULT_PORT = 8765
ALLOWED_NETS = [ipaddress.ip_network(n) for n in
                ("127.0.0.0/8", "::1/128", "100.64.0.0/10", "fd7a:115c:a1e0::/48")]
# "Allow my home network": private LAN ranges (never the internet). Off by default.
LAN_NETS = [ipaddress.ip_network(n) for n in
            ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "fe80::/10", "fc00::/7")]
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def client_allowed(addr: str, allow_lan: bool = False) -> bool:
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        nets = ALLOWED_NETS + (LAN_NETS if allow_lan else [])
        return any(ip in n for n in nets)
    except ValueError:
        return False


def tailscale_info() -> Tuple[Optional[str], Optional[str]]:
    """(tailscale IPv4, MagicDNS name) of this PC, or (None, None)."""
    exe = shutil.which("tailscale")
    if not exe and os.name == "nt":
        cand = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe"
        exe = str(cand) if cand.is_file() else None
    if exe:
        try:
            out = subprocess.run([exe, "status", "--json"], capture_output=True, text=True,
                                 timeout=10, creationflags=_NO_WINDOW)
            data = json.loads(out.stdout or "{}")
            me = data.get("Self") or {}
            ips = [i for i in me.get("TailscaleIPs") or [] if ":" not in i]
            return (ips[0] if ips else None), ((me.get("DNSName") or "").rstrip(".") or None)
        except Exception:
            pass
    try:
        import psutil
        for addrs in psutil.net_if_addrs().values():
            for a in addrs:
                try:
                    if ipaddress.ip_address(a.address) in ipaddress.ip_network("100.64.0.0/10"):
                        return a.address, None
                except ValueError:
                    continue
    except Exception:
        pass
    return None, None


def suggested_panel_url(port: int = DEFAULT_PORT, allow_lan: bool = False) -> Optional[str]:
    ip, dns = tailscale_info()
    host = dns or ip
    if not host and allow_lan:
        try:
            from core.network import lan_ips
            host = (lan_ips() or [None])[0]
        except Exception:
            host = None
    return "http://%s:%d" % (host, port) if host else None


def _mod_img_hosts():
    """Mod-site image hosts the mod browser may show (see core.mod_browse.safe_img)."""
    from core.mod_browse import IMG_HOSTS
    return IMG_HOSTS


def _page(title: str, body: str) -> bytes:
    return ("""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport"
content="width=device-width,initial-scale=1"><title>%s</title><style>
body{margin:0;font-family:Segoe UI,system-ui,sans-serif;background:#0a0a0a;color:#e8e0d0;
display:flex;min-height:100vh;align-items:center;justify-content:center}
.box{background:#121212;border:1px solid #3d3d3d;border-radius:16px;padding:36px 40px;max-width:440px;text-align:center}
h1{color:#e6c87e;font-size:22px;margin:0 0 8px}p{color:#9a8a70;line-height:1.5}
a.btn{display:inline-block;margin-top:14px;background:#5865F2;color:#fff;text-decoration:none;
padding:12px 22px;border-radius:10px;font-weight:600}ul{text-align:left;color:#fbbf24}
form{text-align:left;margin-top:10px}label{display:block;color:#9a8a70;font-size:13px;margin-top:10px}
input{width:100%%;box-sizing:border-box;padding:10px;border-radius:8px;border:1px solid #3d3d3d;background:#0a0a0a;
color:#e8e0d0;font-size:15px}button{margin-top:16px;width:100%%;padding:12px;border:0;border-radius:10px;
background:#e6c87e;color:#111;font-weight:700;font-size:15px;cursor:pointer}.err{color:#f87171}
.or{margin:18px 0 0;color:#6b6152;font-size:13px}
</style></head><body><div class="box">%s</div></body></html>""" % (title, body)).encode("utf-8")


class WebPanel:
    def __init__(self, engine, base_dir, log=print):
        self.engine = engine
        self.mgr = engine.manager
        self.base_dir = Path(base_dir)
        self.auth = DiscordAuth(base_dir)
        self.auth.require_mfa = lambda: self.mgr.get_setting("web_admin_require_mfa", False) is True
        from core import server_access
        self.auth.server_grants = lambda uid, roles: server_access.grants(self.mgr.load_servers(), uid, roles)
        from core import web_users
        self.auth.local_check = lambda name, version: web_users.still_valid(self.mgr, name, version)
        self.log = log
        self._httpd = None
        self.port = DEFAULT_PORT
        self.url = None

    # -- lifecycle -------------------------------------------------------------
    def start(self) -> Optional[str]:
        if self.mgr.get_setting("web_panel_enabled", False) is not True:
            return None
        try:
            self.port = int(self.mgr.get_setting("web_panel_port", DEFAULT_PORT) or DEFAULT_PORT)
        except (TypeError, ValueError):
            self.port = DEFAULT_PORT
        panel = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "Tofu"
            timeout = 30    # a browser that opens a connection and goes quiet doesn't hold a worker forever

            def log_message(self, *a):
                pass

            def handle_one_request(self):
                try:
                    super().handle_one_request()
                except Exception as e:  # never let one request kill the panel
                    panel.log(f"[WARN] web panel request failed: {e}")

            def do_GET(self):
                panel._route(self, "GET")

            def do_POST(self):
                panel._route(self, "POST")

        bind = "::" if self._ipv6_ok() else "0.0.0.0"
        server_cls = ThreadingHTTPServer
        if bind == "::":
            import socket

            class DualStack(ThreadingHTTPServer):
                address_family = socket.AF_INET6

                def server_bind(self):
                    try:
                        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
                    except Exception:
                        pass
                    super().server_bind()
            server_cls = DualStack
        self._httpd = server_cls((bind, self.port), Handler)
        self._httpd.daemon_threads = True
        threading.Thread(target=self._httpd.serve_forever, daemon=True, name="web-panel").start()
        cfg = self.auth.config()
        self.allow_lan = self.mgr.get_setting("web_panel_allow_lan", False) is True
        self.url = (cfg.get("panel_url") or suggested_panel_url(self.port, self.allow_lan)
                    or "http://localhost:%d" % self.port)
        self.log(f"[INFO] web panel on port {self.port} - open {self.url} ("
                 + ("home network + " if self.allow_lan else "") + "Tailscale + this PC only)")
        from core import web_users
        if not web_users.any_users(self.mgr):
            for p in self.auth.problems():
                self.log(f"[WARN] web panel: {p}")
        return self.url

    @staticmethod
    def _ipv6_ok() -> bool:
        import socket
        try:
            s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            s.close()
            return True
        except OSError:
            return False

    def stop(self):
        if self._httpd:
            self._httpd.shutdown()
            self._httpd.server_close()

    # -- plumbing ----------------------------------------------------------------
    @staticmethod
    def _send(h, code, body: bytes, ctype="application/json", headers=None):
        h.send_response(code)
        h.send_header("Content-Type", ctype + ("; charset=utf-8" if ctype.startswith(("text", "application/json")) else ""))
        h.send_header("Content-Length", str(len(body)))
        if "Cache-Control" not in (headers or {}):
            h.send_header("Cache-Control", "no-store")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.send_header("X-Frame-Options", "DENY")
        h.send_header("Referrer-Policy", "same-origin")
        for k, v in (headers or {}).items():
            h.send_header(k, v)
        h.end_headers()
        h.wfile.write(body)

    def _json(self, h, code, obj, headers=None):
        self._send(h, code, json.dumps(obj, default=str).encode("utf-8"), headers=headers)

    def _redirect(self, h, where, headers=None):
        hdr = {"Location": where}
        hdr.update(headers or {})
        self._send(h, 302, b"", "text/plain", hdr)

    @staticmethod
    def _token(h, name: str = "bb_session") -> Optional[str]:
        raw = h.headers.get("Cookie")
        if not raw:
            return None
        c = cookies.SimpleCookie()
        try:
            c.load(raw)
        except cookies.CookieError:
            return None
        m = c.get(name)
        return m.value if m else None

    def _to_discord(self, h):
        """Send the browser to Discord, remembering in this browser which sign-in it started, so a
        link to the callback made in someone else's browser can't sign this one in as them."""
        url = self.auth.login_url()
        state = parse_qs(urlparse(url).query).get("state", [""])[0]
        return self._redirect(h, url, {"Set-Cookie": "bb_oauth=%s; Path=/auth; HttpOnly; SameSite=Lax; "
                                                     "Max-Age=600" % state})

    # -- routing ------------------------------------------------------------------
    def _route(self, h, method):
        if not client_allowed(h.client_address[0], getattr(self, "allow_lan", False)):
            return self._send(h, 403, _page("Not allowed", "<h1>Not allowed</h1><p>This panel only "
                              "answers this PC and devices on your Tailscale network%s.</p>"
                              % ("" if getattr(self, "allow_lan", False) else
                                 " (the owner can also allow the home network in Tofu \u2192 "
                                 "Web Panel)")), "text/html")
        url = urlparse(h.path)
        path = url.path
        sess = self.auth.session(self._token(h))

        if path == "/login" and method == "GET":
            from core import web_users
            if web_users.any_users(self.mgr):
                return self._send(h, 200, self._login_page(), "text/html")
            probs = self.auth.problems()
            if probs:
                return self._send(h, 200, _page("Tofu", "<h1>Web panel isn't set up yet</h1><p>The owner "
                                  "needs to finish setup in Tofu \u2192 Settings \u2192 Web Panel:</p><ul>"
                                  + "".join("<li>%s</li>" % p for p in probs) + "</ul><p>Or make a panel account "
                                  "there (Panel accounts) to sign in without Discord.</p>"), "text/html")
            return self._to_discord(h)
        if path == "/login/discord":
            if self.auth.problems():
                return self._redirect(h, "/login")
            return self._to_discord(h)
        if path == "/auth/local" and method == "POST":
            return self._local_sign_in(h)
        if path == "/auth/callback":
            q = parse_qs(url.query)
            if "error" in q:
                return self._send(h, 200, _page("Tofu", "<h1>Login cancelled</h1><a class='btn' href='/login'>"
                                  "Try again</a>"), "text/html")
            state = q.get("state", [""])[0]
            if not state or self._token(h, "bb_oauth") != state:
                return self._send(h, 403, _page("Tofu", "<h1>No access</h1><p>This sign-in wasn't started in "
                                  "this browser. Please try again.</p><a class='btn' href='/login'>Try again</a>"),
                                  "text/html")
            try:
                s = self.auth.complete_login(q.get("code", [""])[0], state)
            except PermissionError as e:
                return self._send(h, 403, _page("Tofu", "<h1>No access</h1><p>%s</p><a class='btn' "
                                  "href='/login'>Try again</a>" % html.escape(str(e))), "text/html")
            except Exception as e:
                return self._send(h, 500, _page("Tofu", "<h1>Login failed</h1><p>%s</p>" % html.escape(str(e)[:300])),
                                  "text/html")
            s["ip"] = h.client_address[0] if getattr(h, "client_address", None) else ""
            self.log(f"[INFO] web panel: {s['name']} signed in ({s['role']})")
            try:
                self.mgr._audit("web_sign_in", "host", user="web:" + s["name"], role=s["role"],
                                ip=s["ip"], mfa_needed=bool(s.get("note")))
            except Exception:
                pass
            cookie = "bb_session=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=%d" % (s["token"], SESSION_MAX)
            return self._redirect(h, "/", {"Set-Cookie": cookie})
        if path == "/logout":
            if method != "POST":
                # a link or picture on another page could sign people out with a plain GET
                return self._send(h, 200, _page("Tofu", "<h1>Sign out?</h1><form method='post' action='/logout'>"
                                  "<button class='btn' type='submit'>Sign out</button></form>"), "text/html")
            self.auth.logout(self._token(h))
            return self._redirect(h, "/", {"Set-Cookie": "bb_session=; Path=/; Max-Age=0"})

        if path in ("/logo.png", "/favicon.png"):
            for d in (self.base_dir / "assets", bundle_dir() / "assets"):
                f = d / path.lstrip("/")
                if f.is_file():
                    return self._send(h, 200, f.read_bytes(), "image/png", {"Cache-Control": "max-age=86400"})
            return self._send(h, 404, b"", "text/plain")

        if path in ("/", "/index.html"):
            if not sess:
                from core import web_users
                if web_users.any_users(self.mgr):
                    return self._redirect(h, "/login")
                return self._send(h, 200, _page("Tofu", "<h1>Tofu Server Manager</h1><p>Sign in with the "
                                  "Discord account you use in the server's guild.</p><a class='btn' "
                                  "href='/login'>Log in with Discord</a>"), "text/html")
            return self._send(h, 200, self._index(), "text/html",
                              {"Content-Security-Policy": "default-src 'self'; img-src 'self' https://cdn.discordapp.com data: "
                               + " ".join("https://%s https://*.%s" % (h, h) for h in _mod_img_hosts()) + "; "
                               "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'"})

        if not path.startswith("/api/"):
            return self._send(h, 404, b'{"error":"not found"}')
        by_key = (h.headers.get("Authorization") or "").startswith("Bearer ")
        if by_key:      # a bot or script with an access key (core/api_keys.py)
            from core import api_keys
            ip = h.client_address[0] if getattr(h, "client_address", None) else ""
            if api_keys.locked_out(ip):
                return self._json(h, 429, {"error": "Too many wrong access keys from this address - "
                                                    "try again in 10 minutes."})
            sess = api_keys.check(self.mgr, h.headers.get("Authorization")[7:], ip)
            if not sess:
                return self._json(h, 401, {"error": "That access key isn't valid (it may have been deleted)."})
            if path not in api_keys.PATHS:
                return self._json(h, 403, {"error": "Access keys can't use %s." % path})
        if not sess:
            return self._json(h, 401, {"error": "Please sign in again."})
        if method == "POST" and not by_key and h.headers.get("X-CSRF") != sess["csrf"]:
            return self._json(h, 403, {"error": "Security check failed - reload the page."})
        try:
            if path == "/api/me":
                return self._json(h, 200, {"name": sess["name"], "role": sess["role"],
                                           "avatar": sess["avatar"], "csrf": sess["csrf"],
                                           "note": sess.get("note") or "", "local": sess.get("local") or "",
                                           "servers": sorted(sess.get("servers") or {})})
            if path == "/api/status":
                return self._json(h, 200, self._status(sess))
            if path == "/api/diagnostics":
                return self._diagnostics_download(h, sess)
            if path == "/api/backup_download":
                q = parse_qs(url.query)
                return self._backup_download(h, sess, q.get("server_id", [""])[0], q.get("name", [""])[0])
            if path == "/api/logs":
                q = parse_qs(url.query)
                if not self.auth.sees(sess, q.get("server_id", [""])[0]):
                    return self._json(h, 403, {"error": "You can't see this server."})
                return self._json(h, 200, self._logs(q.get("server_id", [""])[0],
                                                     int(q.get("offset", ["-1"])[0] or -1)))
            if path == "/api/log_download":
                q = parse_qs(url.query)
                return self._log_download(h, sess, q.get("server_id", [""])[0], q.get("source", ["console"])[0])
            if path == "/api/file_download":
                q = parse_qs(url.query)
                return self._file_download(h, sess, q.get("server_id", [""])[0], q.get("path", [""])[0])
            if path == "/api/file_upload" and method == "POST":
                q = parse_qs(url.query)
                return self._file_upload(h, sess, q.get("server_id", [""])[0], q.get("dir", [""])[0],
                                         q.get("name", [""])[0], q.get("overwrite", ["0"])[0] == "1")
            if path == "/api/action" and method == "POST":
                length = int(h.headers.get("Content-Length") or 0)
                if length > 2_000_000:
                    h.close_connection = True   # the body was not read, so this connection can't be reused
                    return self._json(h, 413, {"error": "Request too large"}, headers={"Connection": "close"})
                req = json.loads(h.rfile.read(length) or b"{}")
                return self._json(h, 200, self._action(sess, req.get("action", ""), req.get("params") or {}))
        except Exception as e:
            return self._json(h, 500, {"error": str(e)})
        return self._json(h, 404, {"error": "not found"})

    def _user_action(self, sess: dict, action: str, params: dict, user: str) -> dict:
        """Panel accounts (core/web_users.py): admins manage them; anyone with one can set up
        their own authenticator app."""
        from core import web_users
        name = str(params.get("name") or "")[:40]
        mine = bool(sess.get("local")) and sess["local"].lower() == name.strip().lower()
        try:
            if action == "web.users":
                return {"success": True, "data": {"users": web_users.listing(self.mgr), "roles": list(web_users.ROLES),
                                                  "you": sess.get("local") or ""}}
            if action == "web.user_create":
                u = web_users.create(self.mgr, name, str(params.get("password") or ""),
                                     str(params.get("role") or "operator"), by=sess["name"])
                self.mgr._audit("web_user_create", "host", user=user, account=u["name"], role=u["role"])
                return {"success": True, "data": {"user": u}}
            admin = self.auth.allowed(sess, "web.user_create")
            if action in ("web.user_password", "web.user_2fa_stop") and not admin and not mine:
                return {"success": False, "error": "Your role (%s) can't do that." % sess["role"]}
            if action == "web.user_password":
                if mine and not web_users.verify(self.mgr, name, str(params.get("current") or "")):
                    return {"success": False, "error": "Your current password isn't right."}
                u = web_users.set_password(self.mgr, name, str(params.get("password") or ""))
                self.mgr._audit("web_user_password", "host", user=user, account=u["name"])
                return {"success": True, "data": {"user": u}}
            if action == "web.user_role":
                if mine:
                    return {"success": False, "error": "Another admin has to change your own role."}
                u = web_users.set_role(self.mgr, name, str(params.get("role") or ""))
                self.mgr._audit("web_user_role", "host", user=user, account=u["name"], role=u["role"])
                return {"success": True, "data": {"user": u}}
            if action == "web.user_delete":
                if mine:
                    return {"success": False, "error": "You can't delete the account you're signed in with."}
                gone = web_users.delete(self.mgr, name)
                if gone is None:
                    return {"success": False, "error": "That account is already gone."}
                self.mgr._audit("web_user_delete", "host", user=user, account=gone)
                return {"success": True, "data": {"deleted": gone}}
            if action in ("web.user_2fa_start", "web.user_2fa_confirm"):
                if not mine:
                    return {"success": False, "error": "Each person sets up the authenticator app on their own "
                                                       "account (signed in with it), or the owner does it in Tofu."}
                if action == "web.user_2fa_start":
                    secret, link = web_users.start_two_step(self.mgr, name)
                    return {"success": True, "data": {"secret": secret, "uri": link}}
                u = web_users.confirm_two_step(self.mgr, name, str(params.get("code") or ""))
                self.mgr._audit("web_user_2fa_on", "host", user=user, account=u["name"])
                return {"success": True, "data": {"user": u, "note": "Two-step sign-in is on. Please sign in again."}}
            if action == "web.user_2fa_stop":
                u = web_users.stop_two_step(self.mgr, name)
                self.mgr._audit("web_user_2fa_off", "host", user=user, account=u["name"])
                return {"success": True, "data": {"user": u}}
        except ValueError as e:
            return {"success": False, "error": str(e)}
        return {"success": False, "error": "Unknown action."}

    # -- signing in without Discord ---------------------------------------------------
    def _login_page(self, error: str = "", name: str = "") -> bytes:
        body = ("<h1>Tofu Server Manager</h1>"
                + ("<p class='err'>%s</p>" % html.escape(error) if error else "")
                + "<form method='post' action='/auth/local' autocomplete='on'>"
                "<input type='hidden' name='t' value='%s'>"
                "<label>Account name</label><input name='name' autocomplete='username' required value='%s'>"
                "<label>Password</label><input name='password' type='password' autocomplete='current-password' "
                "required>"
                "<label>Code from your authenticator app (if it has one)</label>"
                "<input name='code' inputmode='numeric' autocomplete='one-time-code' maxlength='7'>"
                "<button type='submit'>Sign in</button></form>"
                % (self.auth.form_token(), html.escape(name)))
        if not self.auth.problems():
            body += "<p class='or'>or</p><a class='btn' href='/login/discord'>Log in with Discord</a>"
        return _page("Tofu - sign in", body)

    def _local_sign_in(self, h):
        from core import web_users
        length = int(h.headers.get("Content-Length") or 0)
        if length > 4096:
            h.close_connection = True
            return self._send(h, 413, b"too large", "text/plain", {"Connection": "close"})
        form = parse_qs((h.rfile.read(length) or b"").decode("utf-8", "replace"))
        get = lambda k: (form.get(k) or [""])[0]       # noqa: E731
        name = get("name").strip()[:40]
        if not self.auth.take_form_token(get("t")):
            return self._send(h, 400, self._login_page("The sign-in page was open too long. Try again.", name),
                              "text/html")
        ip = h.client_address[0] if getattr(h, "client_address", None) else ""
        try:
            acct = web_users.sign_in(self.mgr, name, get("password"), get("code"), ip=ip,
                                     need_two_step_for_admin=self.auth.require_mfa())
        except PermissionError as e:
            self.log("[WARN] web panel: failed sign-in for %r from %s" % (name.replace("\n", " "), ip))
            return self._send(h, 403, self._login_page(str(e), name), "text/html")
        s = self.auth.local_session(acct, ip)
        self.log(f"[INFO] web panel: {s['name']} signed in with a panel account ({s['role']})")
        try:
            self.mgr._audit("web_sign_in", "host", user="web:" + s["name"], role=s["role"], ip=ip,
                            account="tofu", two_step=acct.get("two_step"))
        except Exception:
            pass
        cookie = "bb_session=%s; Path=/; HttpOnly; SameSite=Lax; Max-Age=%d" % (s["token"], SESSION_MAX)
        return self._redirect(h, "/", {"Set-Cookie": cookie})

    # -- handlers ------------------------------------------------------------------
    def _diagnostics_download(self, h, sess):
        """Build a diagnostics zip (secrets removed) and send it (admins only)."""
        if not self.auth.allowed(sess, "diagnostics.download"):
            return self._json(h, 403, {"error": "Only admins can save diagnostics."})
        from core import diagnostics
        try:
            path = diagnostics.build(self.mgr)
        except Exception as e:
            return self._json(h, 500, {"error": "Couldn't collect diagnostics: %s" % e})
        size = os.path.getsize(path)
        h.send_response(200)
        h.send_header("Content-Type", "application/zip")
        h.send_header("Content-Length", str(size))
        h.send_header("Content-Disposition", 'attachment; filename="%s"' % os.path.basename(path))
        h.send_header("Cache-Control", "no-store")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.end_headers()
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                h.wfile.write(chunk)
        try:
            self.mgr._audit("diagnostics_download", "host", user="web:" + sess["name"])
        except Exception:
            pass
        return None

    def _log_download(self, h, sess, server_id, source):
        """One of a server's log files, picked by id from its list (never a path)."""
        if not self.auth.allowed_on(sess, "logs.download", server_id):
            return self._json(h, 403, {"error": "Your role can't download logs."})
        from core import console_logs
        try:
            src = next((s for s in console_logs.sources(self.mgr, server_id) if s["id"] == source), None)
        except console_logs.LogError as e:
            return self._json(h, 404, {"error": str(e)})
        if not src:
            return self._json(h, 404, {"error": "That log isn't there any more."})
        size = os.path.getsize(src["path"])
        srv = self.mgr.get_server(server_id) or {}
        stem = "".join(c for c in (srv.get("name") or server_id) if c.isalnum() or c in "-_ ") or "server"
        name = "%s - %s" % (stem, os.path.basename(src["path"]))
        if not name.lower().endswith((".log", ".txt")):
            name += ".txt"
        h.send_response(200)
        h.send_header("Content-Type", "text/plain; charset=utf-8")
        h.send_header("Content-Length", str(size))
        h.send_header("Content-Disposition", 'attachment; filename="%s"' % name.replace('"', ""))
        h.send_header("Cache-Control", "no-store")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.end_headers()
        left = size   # the game may still be writing; send what was there when we started
        with open(src["path"], "rb") as f:
            while left > 0:
                chunk = f.read(min(1 << 20, left))
                if not chunk:
                    break
                h.wfile.write(chunk)
                left -= len(chunk)
        return None

    def _file_download(self, h, sess, server_id, rel):
        """Send one server file, or a folder as a zip (admins only, inside the server's folder)."""
        if not self.auth.allowed(sess, "files.download"):
            return self._json(h, 403, {"error": "Only admins can download server files."})
        from core import server_files as sf
        tmp_zip = None
        try:
            box, full, is_dir, name = sf.download_source(self.mgr, server_id, rel)
            if is_dir:
                tmp_dir = self.mgr.config_path.parent / "runtime"
                tmp_dir.mkdir(parents=True, exist_ok=True)
                tmp_zip = str(tmp_dir / ("download-%s.zip" % os.urandom(4).hex()))
                sf.zip_folder(box, full, tmp_zip)
                send, name = tmp_zip, name + ".zip"
            else:
                send = full
            size = os.path.getsize(send)
            h.send_response(200)
            h.send_header("Content-Type", "application/zip" if is_dir else "application/octet-stream")
            h.send_header("Content-Length", str(size))
            safe = "".join(c for c in name if c.isalnum() or c in "._- ()") or "download"
            h.send_header("Content-Disposition", 'attachment; filename="%s"' % safe)
            h.send_header("Cache-Control", "no-store")
            h.send_header("X-Content-Type-Options", "nosniff")
            h.end_headers()
            left = size
            with open(send, "rb") as f:
                while left > 0:
                    chunk = f.read(min(1 << 20, left))
                    if not chunk:
                        break
                    h.wfile.write(chunk)
                    left -= len(chunk)
            try:
                self.mgr._audit("file_download", server_id, user="web:" + sess["name"], path=box.rel(full))
            except Exception:
                pass
            return None
        except sf.FileError as e:
            return self._json(h, 404 if e.code == "not_found" else 400, {"error": str(e)})
        finally:
            if tmp_zip and os.path.exists(tmp_zip):
                try:
                    os.remove(tmp_zip)
                except OSError:
                    pass

    def _file_upload(self, h, sess, server_id, rel_dir, name, overwrite):
        """Raw file body -> the server's folder (admins only). Checked before it's read."""
        if not self.auth.allowed(sess, "files.upload"):
            return self._json(h, 403, {"error": "Only admins can upload server files."})
        from core import server_files as sf
        try:
            length = int(h.headers.get("Content-Length") or -1)
        except ValueError:
            length = -1
        try:
            if length < 0:
                raise sf.FileError("The browser didn't say how big the file is.", "bad_value")
            if length > sf.MAX_UPLOAD:
                raise sf.FileError("Uploads can be up to 1 GB each.", "too_big")
            sf.upload_target(self.mgr, server_id, rel_dir, name, overwrite)
            res = sf.save_upload(self.mgr, server_id, rel_dir, name, h.rfile, length, overwrite,
                                 user="web:" + sess["name"])
            return self._json(h, 200, {"success": True, "data": res})
        except sf.FileError as e:
            h.close_connection = True   # the body may not have been read
            return self._json(h, 413 if e.code == "too_big" else 200, {"success": False, "error": str(e),
                                                                       "code": e.code},
                              headers={"Connection": "close"})

    def _backup_download(self, h, sess, server_id, name):
        """Stream one of a server's backup zips to the browser (admins only)."""
        if not self.auth.allowed(sess, "backup.download"):
            return self._json(h, 403, {"error": "Only admins can download backups."})
        if self.mgr.get_server(server_id) is None:
            return self._json(h, 404, {"error": "Server not found"})
        match = next((b for b in self.mgr.list_server_backups(server_id, include_mirror=True)
                      if b["name"] == name), None)
        if not match:
            return self._json(h, 404, {"error": "Backup not found"})
        size = os.path.getsize(match["path"])
        h.send_response(200)
        h.send_header("Content-Type", "application/zip")
        h.send_header("Content-Length", str(size))
        safe = "".join(c for c in name if c.isalnum() or c in "._-") or "backup.zip"
        h.send_header("Content-Disposition", 'attachment; filename="%s"' % safe)
        h.send_header("Cache-Control", "no-store")
        h.send_header("X-Content-Type-Options", "nosniff")
        h.end_headers()
        with open(match["path"], "rb") as f:
            while True:
                chunk = f.read(1 << 20)
                if not chunk:
                    break
                h.wfile.write(chunk)
        try:
            self.mgr._audit("backup_download", server_id, user="web:" + sess["name"], backup=name)
        except Exception:
            pass
        return None

    def _index(self) -> bytes:
        for d in (self.base_dir / "ui" / "web", bundle_dir() / "ui" / "web"):
            f = d / "index.html"
            if f.is_file():
                return f.read_bytes()
        return _page("Tofu", "<h1>Panel files missing</h1><p>ui/web/index.html was not found.</p>")

    SAFE_FIELDS = ("name", "type", "appId", "port", "queryPort", "launchArgs", "stopCommand",
                   "stopTimeout", "idleStopMinutes", "manualStart", "autoRestart", "maxRestarts",
                   "cpuAffinity", "priority", "updateBeforeStart", "folder", "clusterId", "discordVisible", "ramAlertMB", "memLimitMB", "freezeRestartMinutes", "workshopAppId", "autoUpdateWhenEmpty",
                   "mcFlavor", "mcVersion", "javaMemoryMB", "steamBranch")

    WEB_BLOCKED_PARAMS = {"dest_dir", "keep", "user", "user_id", "directory", "executable"}

    def _status(self, sess: Optional[dict] = None) -> dict:
        out = self._status_all()
        if sess is None or sess.get("role") in ("admin", "operator"):
            return out
        mine = set(sess.get("servers") or {})       # a member sees only their servers
        return {"statuses": [x for x in out["statuses"] if x.get("id") in mine],
                "servers": {k: v for k, v in out["servers"].items() if k in mine},
                "summary": None, "pcs": [], "agent": out["agent"]}

    def _status_all(self) -> dict:
        from core.hosting import dashboard_summary
        from core.api_layer import redact
        statuses = self.mgr.get_all_statuses()
        servers = {}
        for s in self.mgr.load_servers():
            if s.get("id"):
                d = {k: s.get(k) for k in self.SAFE_FIELDS if k in s}
                try:
                    from core.game_installers import kind
                    d["kind"] = kind(s)
                except Exception:
                    d["kind"] = None
                servers[s["id"]] = redact(d)   # hides passwords inside launch arguments
        try:
            summary = dashboard_summary(self.mgr, statuses, self.base_dir)
        except Exception:
            summary = None
        pcs = []
        try:      # servers on linked PCs (kept fresh by the Watchdog)
            from core import linked_pcs
            f = linked_pcs.fleet(self.mgr)
            if f.pcs():
                statuses = list(statuses) + f.statuses(refresh=False)
                servers.update(f.servers())
                pcs = f.state(refresh=False)
        except Exception:
            pass
        return {"statuses": statuses, "servers": servers, "summary": summary, "pcs": pcs,
                "agent": {"pid": os.getpid(), "time": time.time()}}

    def _logs(self, server_id: str, offset: int) -> dict:
        from core.api_layer import console_tail
        if str(server_id).startswith("@"):        # a server on a linked PC
            from core import linked_pcs
            try:
                return linked_pcs.fleet(self.mgr).call(server_id, "logs.since", {"offset": offset}, timeout=10)
            except Exception as e:
                return {"error": str(e)}
        return console_tail(self.mgr, server_id, offset)

    def _action(self, sess: dict, action: str, params: dict) -> dict:
        if not self.auth.allowed_on(sess, action, params.get("server_id")):
            if sess.get("role") == "member":
                return {"success": False, "error": "You can only use the servers you were given."}
            return {"success": False, "error": "Your role (%s) can't do that." % sess["role"]}
        user = "web:" + sess["name"]
        # Parameters a browser must never choose (where backups go, who did it).
        params = {k: v for k, v in params.items() if k not in self.WEB_BLOCKED_PARAMS}
        if sess.get("key") and action.startswith("web."):
            return {"success": False, "error": "Access keys can't manage sign-ins or keys."}
        if action == "web.keys":
            from core import api_keys
            names = {s["id"]: s.get("name") or s["id"] for s in self.mgr.load_servers() if s.get("id")}
            rows = api_keys.listing(self.mgr)
            for r in rows:
                r["server_names"] = [names.get(x, x) for x in r.get("servers") or []]
            return {"success": True, "data": {"keys": rows, "max": api_keys.MAX_KEYS}}
        if action == "web.key_create":
            from core import api_keys
            servers = params.get("servers") or []
            if not isinstance(servers, list):
                return {"success": False, "error": "servers must be a list"}
            try:
                key, entry = api_keys.create(self.mgr, str(params.get("name") or ""), servers, by=sess["name"])
            except ValueError as e:
                return {"success": False, "error": str(e)}
            self.mgr._audit("access_key_create", "host", user=user, key=entry["name"],
                            servers=", ".join(entry["servers"]) or "all")
            return {"success": True, "data": {"key": key, "entry": entry}}
        if action == "web.key_delete":
            from core import api_keys
            name = api_keys.delete(self.mgr, str(params.get("id") or "")[:16])
            if name is None:
                return {"success": False, "error": "That key is already gone."}
            self.mgr._audit("access_key_delete", "host", user=user, key=name)
            return {"success": True, "data": {"deleted": name}}
        if action == "web.sessions":
            rows = self.auth.list_sessions()
            for r in rows:
                r["you"] = r["id"] == sess.get("id")
            return {"success": True, "data": {"sessions": rows,
                                              "require_mfa": self.mgr.get_setting("web_admin_require_mfa", False) is True}}
        if action == "web.sign_out":
            gone = self.auth.sign_out(str(params.get("id") or "")[:40], sess["token"],
                                      everyone_else=params.get("everyone_else") is True)
            if gone:
                self.mgr._audit("web_sign_out", "host", user=user, who=", ".join(gone))
            return {"success": True, "data": {"signed_out": gone}}
        if action.startswith("web.user"):
            return self._user_action(sess, action, params, user)
        if action == "activity.list":
            db = self.engine.db
            rows = db.get_audit_log(limit=int(params.get("limit", 30)), target_type="server") if db else []
            names = {s["id"]: s.get("name") for s in self.mgr.load_servers()}
            if sess.get("role") == "member":
                rows = [r for r in rows if r.get("target_id") in (sess.get("servers") or {})]
            for r in rows:
                r["server"] = names.get(r.get("target_id"), r.get("target_id"))
                r.pop("details", None)
            return {"success": True, "data": {"activity": rows}}
        resp = self.engine.api.process(action, dict(params, user=user), user_id=user)
        out = resp.to_dict()
        if action == "metrics.sparklines" and sess.get("role") == "member" and isinstance(out.get("data"), dict):
            mine = sess.get("servers") or {}
            out["data"] = {"sparklines": {k: v for k, v in (out["data"].get("sparklines") or {}).items()
                                          if k in mine}}
        return out
