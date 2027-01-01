"""Alerts by email, through any mail server (Gmail, Outlook, your host's SMTP...).

Settings (the password is encrypted like the other secrets):

  alert_email_to         who gets them; several addresses separated by commas
  alert_smtp_host        the mail server, like smtp.gmail.com
  alert_smtp_port        587 for STARTTLS (most), 465 for SSL; left blank it follows the security
  alert_smtp_security    "starttls" (default) or "ssl"
  alert_smtp_user        the sign-in name (often the email address)
  alert_smtp_password    the sign-in password (for Gmail: an app password)
  alert_smtp_from        the sender address; blank uses the sign-in name

The connection is always encrypted. The password is never logged or shown.
"""

from __future__ import annotations

import re
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Callable, Dict, List, Optional

KEYS = ("alert_email_to", "alert_smtp_host", "alert_smtp_port", "alert_smtp_security",
        "alert_smtp_user", "alert_smtp_password", "alert_smtp_from")
DEFAULT_PORT = {"starttls": 587, "ssl": 465}
MAX_TO = 5
_ADDRESS = re.compile(r"^[^@\s,;<>\"]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
_HOST = re.compile(r"^[A-Za-z0-9.-]+$")


def addresses(text: str) -> List[str]:
    out = []
    for a in re.split(r"[\s,;]+", text or ""):
        if a and a.lower() not in [o.lower() for o in out]:
            out.append(a)
    return out


def read(get: Callable[[str, object], object]) -> Optional[Dict]:
    """The saved email settings, or None when email alerts aren't set up (no address or server)."""
    cfg = {k: get(k, "") for k in KEYS}
    cfg = {k: ("" if v is None else v) for k, v in cfg.items()}
    if not str(cfg["alert_email_to"]).strip() or not str(cfg["alert_smtp_host"]).strip():
        return None
    return cfg


def check(cfg: Dict) -> Dict:
    """Tidy and check the settings; raises ValueError with a plain message when something is off."""
    to = addresses(str(cfg.get("alert_email_to", "")))
    if not to:
        raise ValueError("Add the email address alerts should go to.")
    if len(to) > MAX_TO:
        raise ValueError("Up to %d email addresses, please." % MAX_TO)
    bad = [a for a in to if not _ADDRESS.match(a)]
    if bad:
        raise ValueError("This doesn't look like an email address: %s" % bad[0])
    host = str(cfg.get("alert_smtp_host", "")).strip()
    if not host or not _HOST.match(host) or "." not in host and host != "localhost":
        raise ValueError("The mail server should be a name like smtp.gmail.com.")
    security = str(cfg.get("alert_smtp_security", "") or "starttls").strip().lower()
    if security not in DEFAULT_PORT:
        raise ValueError("Security must be STARTTLS or SSL.")
    port_text = str(cfg.get("alert_smtp_port", "") or "").strip()
    try:
        port = int(port_text) if port_text else DEFAULT_PORT[security]
    except ValueError:
        raise ValueError("The mail server port must be a number, like 587.") from None
    if not 1 <= port <= 65535:
        raise ValueError("The mail server port must be between 1 and 65535.")
    user = str(cfg.get("alert_smtp_user", "") or "").strip()
    sender = str(cfg.get("alert_smtp_from", "") or "").strip() or user
    if not sender or not _ADDRESS.match(sender):
        raise ValueError("Add the sender address (or a sign-in name that is an email address).")
    return {"to": to, "host": host, "port": port, "security": security, "user": user,
            "password": str(cfg.get("alert_smtp_password", "") or ""), "from": sender}


def build(cfg: Dict, title: str, text: str, level: str = "error", server: str = "") -> EmailMessage:
    msg = EmailMessage()
    plain_title = re.sub(r"\*\*(.+?)\*\*", r"\1", title or "Tofu alert")
    subject = "[Tofu] " + plain_title
    if server and server not in plain_title:
        subject += " (%s)" % server
    msg["Subject"] = re.sub(r"[\r\n]+", " ", subject)[:200]
    msg["From"] = "Tofu Server Manager <%s>" % cfg["from"]
    msg["To"] = ", ".join(cfg["to"])
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=cfg["from"].split("@", 1)[1])
    msg["X-Tofu-Level"] = level
    body = re.sub(r"\*\*(.+?)\*\*", r"\1", text or "")
    msg.set_content((plain_title + "\n\n" + body).strip() + "\n\nSent by Tofu Server Manager at "
                    + time.strftime("%Y-%m-%d %H:%M") + ".\n")
    return msg


def send(cfg: Dict, title: str, text: str, level: str = "error", server: str = "",
         log=print, smtp=smtplib) -> bool:
    """Send one alert email. Never raises; never logs the password."""
    try:
        c = check(cfg)
    except ValueError as e:
        log("[WARN] email alert not sent: %s" % e)
        return False
    msg = build(c, title, text, level, server)
    context = ssl.create_default_context()
    try:
        if c["security"] == "ssl":
            conn = smtp.SMTP_SSL(c["host"], c["port"], timeout=20, context=context)
        else:
            conn = smtp.SMTP(c["host"], c["port"], timeout=20)
        with conn:
            if c["security"] == "starttls":
                conn.ehlo()
                conn.starttls(context=context)
                conn.ehlo()
            if c["user"] and c["password"]:
                conn.login(c["user"], c["password"])
            conn.send_message(msg)
        return True
    except smtplib.SMTPAuthenticationError:
        log("[WARN] email alert failed: the mail server didn't accept the sign-in name or password "
            "(for Gmail, use an app password)")
    except Exception as e:  # noqa: BLE001 - an alert must never take the agent down
        reason = str(e).replace(c["password"], "***") if c["password"] else str(e)
        log("[WARN] email alert via %s failed: %s" % (c["host"], reason[:200]))
    return False


def describe(cfg: Dict) -> str:
    return "Email to " + ", ".join(addresses(str(cfg.get("alert_email_to", ""))))
