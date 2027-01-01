"""More places for alerts: a phone (ntfy), Slack and the many chat apps that take Slack's
format (Mattermost, Rocket.Chat, Google Chat, Teams), Home Assistant, n8n and anything
else that takes a JSON web request.

Saved as ``alert_push_urls`` (encrypted, one address per line). Every alert goes to each
of them as well as to Discord. The kind of address is worked out from the address:

  ntfy.sh/<topic> or a host starting "ntfy."    -> a phone notification through ntfy
  hooks.slack.com/...                           -> Slack's {"text": ...}
  api.telegram.org/bot<token>/sendMessage?chat_id=<chat>
                                                -> a Telegram message from your own bot
  a Discord webhook                             -> a Discord message (a second channel)
  anything else                                 -> JSON: text, title, message, level, event, server, time

https only, except plain http to a computer on the home network (Home Assistant on
http://homeassistant.local:8123, say), which never leaves the house.
"""

from __future__ import annotations

import ipaddress
import json
import re
import time
import urllib.parse
import urllib.request
from typing import Dict, List, Tuple

MAX_TARGETS = 5
PRIORITY = {"error": 5, "warn": 4, "info": 3}
TAGS = {"error": "rotating_light", "warn": "warning", "info": "information_source"}


def _host(url: str) -> str:
    return (urllib.parse.urlsplit(url).hostname or "").lower()


def _home_network(host: str) -> bool:
    if host in ("localhost",) or host.endswith((".local", ".lan", ".home", ".internal")) or "." not in host:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def kind(url: str) -> str:
    from core.alerts import valid_webhook
    host = _host(url)
    if valid_webhook(url):
        return "discord"
    if host == "ntfy.sh" or host.startswith("ntfy."):
        return "ntfy"
    if host == "hooks.slack.com":
        return "slack"
    if host == "api.telegram.org":
        return "telegram"
    return "json"


KIND_NAMES = {"discord": "Discord", "ntfy": "ntfy (phone)", "slack": "Slack", "telegram": "Telegram",
              "json": "web request"}

_TELEGRAM_PATH = re.compile(r"^/bot(\d+:[A-Za-z0-9_-]{20,})/sendMessage/?$")


def _telegram_chat(url: str) -> str:
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    return (q.get("chat_id") or [""])[0].strip()


def check(url: str) -> str:
    """The cleaned address, or ValueError with a plain reason."""
    url = (url or "").strip()
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("https", "http") or not host or any(c.isspace() for c in url):
        raise ValueError("%s isn't a web address. It should start with https://" % (url[:60] or "That"))
    if parts.username or parts.password:
        raise ValueError("Leave the user name and password out of the address.")
    if parts.scheme == "http" and not _home_network(host):
        raise ValueError("Use https:// for %s. Plain http:// only works for a computer on your home "
                         "network." % host)
    if kind(url) == "ntfy" and not parts.path.strip("/"):
        raise ValueError("Add your ntfy topic to the address, like https://ntfy.sh/my-tofu-alerts")
    if kind(url) == "telegram":
        if parts.scheme != "https" or not _TELEGRAM_PATH.match(parts.path):
            raise ValueError("A Telegram address looks like https://api.telegram.org/bot<your bot's token>/"
                             "sendMessage?chat_id=<your chat id>")
        if not re.fullmatch(r"-?\d+|@[A-Za-z0-9_]{5,}", _telegram_chat(url)):
            raise ValueError("Add your chat id to the Telegram address: ...sendMessage?chat_id=123456789")
    return url


def parse(text: str) -> List[str]:
    """The saved list: one address per line (or separated by spaces or commas)."""
    urls = [u for u in re.split(r"[\s,]+", text or "") if u]
    out = []
    for u in urls:
        u = check(u)
        if u not in out:
            out.append(u)
    if len(out) > MAX_TARGETS:
        raise ValueError("Up to %d addresses, please." % MAX_TARGETS)
    return out


def _plain(text: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"\1", text or "")


def request_for(url: str, title: str, text: str, level: str = "error", event: str = "",
                server: str = "") -> Tuple[str, bytes, Dict[str, str]]:
    """(address, body, headers) to send one alert to one place."""
    k = kind(url)
    headers = {"Content-Type": "application/json", "User-Agent": "TofuServerManager"}
    if k == "discord":
        from core.alerts import COLORS
        body = {"username": "Tofu", "allowed_mentions": {"parse": []},
                "embeds": [{"title": title[:250], "description": text[:3900],
                            "color": COLORS.get(level, COLORS["info"])}]}
        return url, json.dumps(body).encode("utf-8"), headers
    if k == "ntfy":
        parts = urllib.parse.urlsplit(url)
        topic = parts.path.strip("/").split("/")[0]
        root = urllib.parse.urlunsplit((parts.scheme, parts.netloc, "/", "", ""))
        body = {"topic": topic, "title": _plain(title)[:250], "message": _plain(text)[:3900] or _plain(title),
                "priority": PRIORITY.get(level, 3), "tags": [TAGS.get(level, "information_source")]}
        return root, json.dumps(body).encode("utf-8"), headers
    if k == "telegram":
        from html import escape
        parts = urllib.parse.urlsplit(url)
        addr = urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
        body = {"chat_id": _telegram_chat(url), "parse_mode": "HTML", "disable_web_page_preview": True,
                "text": ("<b>%s</b>" % escape(_plain(title)[:250])
                         + ("\n" + escape(_plain(text)[:3500]) if text else ""))}
        return addr, json.dumps(body).encode("utf-8"), headers
    if k == "slack":
        body = {"text": "*%s*\n%s" % (_plain(title), _plain(text)) if text else "*%s*" % _plain(title)}
        return url, json.dumps(body).encode("utf-8"), headers
    message = _plain(text)
    body = {"text": _plain(title) + ("\n" + message if message else ""), "title": _plain(title),
            "message": message, "level": level, "event": event, "server": server,
            "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "source": "Tofu"}
    return url, json.dumps(body).encode("utf-8"), headers


def send(url: str, title: str, text: str, level: str = "error", event: str = "", server: str = "",
         log=print) -> bool:
    addr, body, headers = request_for(url, title, text, level, event, server)
    req = urllib.request.Request(addr, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return 200 <= r.status < 300
    except Exception as e:
        log("[WARN] alert to %s (%s) failed: %s" % (_host(url), KIND_NAMES[kind(url)], e))
        return False


def describe(url: str) -> str:
    """A safe one-line name for an address (its kind and host, never the secret path)."""
    return "%s at %s" % (KIND_NAMES[kind(url)], _host(url))
