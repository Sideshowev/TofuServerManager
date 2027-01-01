"""Web panel accounts that don't need Discord: a name, a password and, if wanted, a code
from an authenticator app (two-step sign-in, TOTP as in Google Authenticator, Authy,
Microsoft Authenticator, 1Password...).

Made in Tofu (Settings > Web Panel > Panel accounts) or by a panel admin. Each account is
an admin (everything) or an operator (view, start, stop, restart, console).

* passwords are kept only as a slow salted hash (PBKDF2-SHA256), never as text;
* the authenticator secret is encrypted like Tofu's other secrets;
* 5 wrong tries for a name, or 10 from one address, within 10 minutes lock it for 10 minutes;
* a code works once, so a code seen over someone's shoulder can't be used again;
* deleting an account or changing its password or role signs it out everywhere.

Stored in web_users.json next to Tofu's settings.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import secrets
import struct
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROLES = ("admin", "operator")
MIN_PASSWORD = 10
MAX_USERS = 25
ITERATIONS = 310_000
NAME_RX = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._-]{1,30}$")
NAME_FAILS, IP_FAILS, FAIL_WINDOW = 5, 10, 600
STEP = 30

_lock = threading.RLock()
_fails: Dict[str, List[float]] = {}
_used_codes: Dict[str, List[int]] = {}


def _path(mgr) -> Path:
    return Path(mgr.config_path).parent / "web_users.json"


def _load(mgr) -> List[dict]:
    try:
        data = json.loads(_path(mgr).read_text(encoding="utf-8"))
        return [u for u in data.get("users", []) if isinstance(u, dict) and u.get("name")]
    except Exception:
        return []


def _save(mgr, users: List[dict]) -> None:
    from core.paths import atomic_write_json
    atomic_write_json(_path(mgr), {"users": users})


# --------------------------------------------------------------------------- #
# passwords and codes
# --------------------------------------------------------------------------- #
def hash_password(password: str, salt: Optional[bytes] = None, iterations: int = ITERATIONS) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, iterations)
    return "pbkdf2_sha256$%d$%s$%s" % (iterations, base64.b64encode(salt).decode(), base64.b64encode(dk).decode())


def check_password(password: str, stored: str) -> bool:
    try:
        algo, it, salt, want = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), base64.b64decode(salt), int(it))
        return hmac.compare_digest(got, base64.b64decode(want))
    except Exception:
        return False


def password_problem(password: str, name: str = "") -> Optional[str]:
    if len(password or "") < MIN_PASSWORD:
        return "Use a password of at least %d characters." % MIN_PASSWORD
    if name and name.lower() in password.lower():
        return "The password can't contain the account name."
    if len(set(password)) < 4:
        return "That password is too easy to guess."
    return None


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def totp(secret: str, at: Optional[float] = None, step: int = STEP) -> str:
    """The 6-digit code for `secret` at time `at` (RFC 6238, SHA-1, as every authenticator app uses)."""
    key = base64.b32decode(secret.upper() + "=" * (-len(secret) % 8))
    counter = int((time.time() if at is None else at) // step)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    n = (struct.unpack(">I", mac[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return "%06d" % n


def _code_step(secret: str, code: str, now: float) -> Optional[int]:
    """Which 30-second step the code belongs to (now, one before or one after), or None."""
    code = re.sub(r"\s", "", str(code or ""))
    if not re.fullmatch(r"\d{6}", code):
        return None
    for d in (0, -1, 1):
        if hmac.compare_digest(totp(secret, now + d * STEP), code):
            return int((now + d * STEP) // STEP)
    return None


def uri(name: str, secret: str, issuer: str = "Tofu Server Manager") -> str:
    """The otpauth:// address an authenticator app takes (or type the secret in by hand)."""
    label = urllib.parse.quote("%s:%s" % (issuer, name))
    return "otpauth://totp/%s?secret=%s&issuer=%s" % (label, secret, urllib.parse.quote(issuer))


# --------------------------------------------------------------------------- #
# accounts
# --------------------------------------------------------------------------- #
def _public(u: dict) -> dict:
    return {"name": u["name"], "role": u.get("role"), "two_step": bool(u.get("totp")),
            "created": u.get("created"), "created_by": u.get("created_by"), "last_login": u.get("last_login"),
            "last_ip": u.get("last_ip", "")}


def listing(mgr) -> List[dict]:
    with _lock:
        return [_public(u) for u in _load(mgr)]


def any_users(mgr) -> bool:
    return bool(_load(mgr))


def _find(users, name) -> Optional[dict]:
    return next((u for u in users if u["name"].lower() == str(name or "").strip().lower()), None)


def create(mgr, name: str, password: str, role: str = "operator", by: str = "") -> dict:
    name = " ".join(str(name or "").split())
    if not NAME_RX.match(name):
        raise ValueError("Use 2 to 31 letters, digits, spaces, dots, dashes or underscores for the name.")
    if role not in ROLES:
        raise ValueError("Pick admin or operator.")
    bad = password_problem(password, name)
    if bad:
        raise ValueError(bad)
    with _lock:
        users = _load(mgr)
        if len(users) >= MAX_USERS:
            raise ValueError("There are already %d accounts - delete one first." % MAX_USERS)
        if _find(users, name):
            raise ValueError("An account called \"%s\" already exists." % name)
        u = {"name": name, "role": role, "hash": hash_password(password), "totp": "", "created": time.time(),
             "created_by": by, "last_login": None, "last_ip": "", "version": 1}
        users.append(u)
        _save(mgr, users)
        return _public(u)


def _change(mgr, name: str, fn) -> dict:
    with _lock:
        users = _load(mgr)
        u = _find(users, name)
        if not u:
            raise ValueError("There's no account called \"%s\"." % name)
        out = fn(u)
        _save(mgr, users)
        return out if out is not None else _public(u)


def set_password(mgr, name: str, password: str) -> dict:
    bad = password_problem(password, name)
    if bad:
        raise ValueError(bad)

    def fn(u):
        u["hash"] = hash_password(password)
        u["version"] = int(u.get("version") or 1) + 1     # signs it out everywhere
    return _change(mgr, name, fn)


def set_role(mgr, name: str, role: str) -> dict:
    if role not in ROLES:
        raise ValueError("Pick admin or operator.")

    def fn(u):
        if u.get("role") != role:
            u["role"] = role
            u["version"] = int(u.get("version") or 1) + 1
    return _change(mgr, name, fn)


def delete(mgr, name: str) -> Optional[str]:
    with _lock:
        users = _load(mgr)
        u = _find(users, name)
        if not u:
            return None
        _save(mgr, [x for x in users if x is not u])
        return u["name"]


def verify(mgr, name: str, password: str) -> bool:
    """Is this the account's password? (No lockout counting: for changing your own password.)"""
    with _lock:
        u = _find(_load(mgr), name)
    return bool(u) and check_password(password, u.get("hash") or "")


def start_two_step(mgr, name: str) -> Tuple[str, str]:
    """A new authenticator secret for the account (not switched on until confirm_two_step)."""
    secret = new_secret()

    def fn(u):
        from core.secrets import protect
        u["totp_new"] = protect(secret)
    _change(mgr, name, fn)
    return secret, uri(name, secret)


def confirm_two_step(mgr, name: str, code: str, now: Optional[float] = None) -> dict:
    now = time.time() if now is None else now

    def fn(u):
        from core.secrets import unprotect
        if not u.get("totp_new"):
            raise ValueError("Start setting up the authenticator app first.")
        if _code_step(unprotect(u["totp_new"]), code, now) is None:
            raise ValueError("That code doesn't match. Check the phone's clock and type the newest code.")
        u["totp"] = u.pop("totp_new")
        u["version"] = int(u.get("version") or 1) + 1
    return _change(mgr, name, fn)


def stop_two_step(mgr, name: str) -> dict:
    def fn(u):
        u["totp"] = ""
        u.pop("totp_new", None)
        u["version"] = int(u.get("version") or 1) + 1
    return _change(mgr, name, fn)


# --------------------------------------------------------------------------- #
# signing in
# --------------------------------------------------------------------------- #
def _recent(key: str, now: float) -> List[float]:
    recent = [t for t in _fails.get(key, []) if now - t < FAIL_WINDOW]
    _fails[key] = recent
    return recent


_DUMMY: List[str] = []


def _dummy() -> str:
    if not _DUMMY:
        _DUMMY.append(hash_password(secrets.token_urlsafe(12)))
    return _DUMMY[0]


def locked(name: str, ip: str, now: Optional[float] = None) -> bool:
    now = time.time() if now is None else now
    with _lock:
        return (len(_recent("n:" + str(name or "").strip().lower(), now)) >= NAME_FAILS
                or len(_recent("i:" + str(ip), now)) >= IP_FAILS)


def _fail(name: str, ip: str, now: float) -> None:
    with _lock:
        _fails.setdefault("n:" + str(name or "").strip().lower(), []).append(now)
        _fails.setdefault("i:" + str(ip), []).append(now)
        if len(_fails) > 2000:
            for k in list(_fails)[:1000]:
                _fails.pop(k, None)


def sign_in(mgr, name: str, password: str, code: str = "", ip: str = "", need_two_step_for_admin: bool = False,
            now: Optional[float] = None) -> dict:
    """The account that signs in, or PermissionError with a plain reason (never which part was wrong)."""
    now = time.time() if now is None else now
    if locked(name, ip, now):
        raise PermissionError("Too many wrong tries. Wait 10 minutes and try again.")
    with _lock:
        users = _load(mgr)
        u = _find(users, name)
        # an unknown name takes as long as a known one, so names can't be found by timing
        ok = check_password(str(password or ""), u["hash"] if u else _dummy()) and u is not None
        if ok and u.get("totp"):
            from core.secrets import unprotect
            key = u["name"].lower()
            step = _code_step(unprotect(u["totp"]), code, now)
            if step is None or step in _used_codes.get(key, []):
                ok = False
            else:
                _used_codes[key] = [s for s in _used_codes.get(key, []) if s >= step - 2] + [step]
        if not ok:
            _fail(name, ip, now)
            raise PermissionError("Wrong name, password or code.")
        if u.get("role") == "admin" and need_two_step_for_admin and not u.get("totp"):
            raise PermissionError("Admin accounts need two-step sign-in. Set up an authenticator app for "
                                  "this account in Tofu (Settings > Web Panel > Panel accounts).")
        u["last_login"], u["last_ip"] = now, ip
        try:
            _save(mgr, users)
        except OSError:
            pass
        return dict(_public(u), version=u.get("version") or 1)


def still_valid(mgr, name: str, version: int) -> Optional[str]:
    """The account's role if it still exists unchanged since the session began, else None."""
    u = _find(_load(mgr), name)
    if not u or int(u.get("version") or 1) != int(version or 0):
        return None
    return u.get("role")
