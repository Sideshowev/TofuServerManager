"""Full settings editor: turn a game's config file into form fields and back.

Every setting in the file becomes a field (toggle / number / text / dropdown),
grouped by section, with friendly labels and help from core/config_catalog.py
for the games Tofu knows. Saving changes only the values that changed, in
place: comments, blank lines, key order and quoting stay exactly as they were.

Formats: json, ini (Unreal-style too), toml, properties (key=value / .env),
cfg (Source/Arma "key value;"), yaml (scalars), xmlprop (7 Days to Die
<property name value>), paltuple (Palworld OptionSettings=(A=1,B="x")).

Files come from the server's config list (inside its folder) plus known files
per game that may live elsewhere (Vintage Story data folder, Zomboid folder...).
Passwords are never sent out: their fields only say whether one is set, and an
empty value on save keeps the current one.
"""

from __future__ import annotations

import json
import os
import re
import threading
import shutil
from collections import OrderedDict
from typing import Dict, Iterable, List, Optional, Tuple
from core import file_lock, safe_write

SECRET_WORDS = {"password", "passwd", "pass", "pw", "secret", "token", "apikey", "adminpw", "rconpw"}


def is_secret(key: str) -> bool:
    k = key.lower()
    if "password" in k or "passwd" in k:
        return True
    words = re.sub(r"[^a-z0-9 ]", " ", humanize(key).lower()).split()
    return any(w in SECRET_WORDS for w in words) or (len(words) > 1 and words[-1] == "key" and words[-2] == "api")
BOOL_WORDS = {"true": True, "false": False}


class FormError(Exception):
    pass


# --------------------------------------------------------------------------- #
# which files
# --------------------------------------------------------------------------- #
# game key (core.quick_settings.game_key) -> [(label, path template, format)]
KNOWN_FILES = {
    "vintage-story": [("Server settings", "{data}/serverconfig.json", "json")],
    "minecraft": [("Server settings", "server.properties", "properties")],
    "2394010": [("World settings", "{palini}", "paltuple")],
    "2430930": [("Server settings", "ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini", "ini"),
                ("Game rules", "ShooterGame/Saved/Config/WindowsServer/Game.ini", "ini")],
    "376030": [("Server settings", "ShooterGame/Saved/Config/WindowsServer/GameUserSettings.ini", "ini"),
               ("Game rules", "ShooterGame/Saved/Config/WindowsServer/Game.ini", "ini")],
    "294420": [("Server settings", "{sdtdcfg}", "xmlprop")],
    "2278520": [("Server settings", "enshrouded_server.json", "json")],
    # checked against WindowsGSM's notes for these games (paths inside the server folder)
    "403240": [("Server settings", "SquadGame/ServerConfig/Server.cfg", "properties")],
    "629800": [("Game settings", "Mordhau/Saved/Config/WindowsServer/Game.ini", "ini")],
    "443030": [("Server settings", "ConanSandbox/Saved/Config/WindowsServer/ServerSettings.ini", "ini"),
               ("Engine settings", "ConanSandbox/Saved/Config/WindowsServer/Engine.ini", "ini"),
               ("Game settings", "ConanSandbox/Saved/Config/WindowsServer/Game.ini", "ini")],
    "232130": [("Game settings", "KFGame/Config/PCServer-KFGame.ini", "ini"),
               ("Engine settings", "KFGame/Config/PCServer-KFEngine.ini", "ini")],
    "1690800": [("Game settings", "FactoryGame/Saved/Config/WindowsServer/Game.ini", "ini"),
                ("Engine settings", "FactoryGame/Saved/Config/WindowsServer/Engine.ini", "ini")],
    "380870": [("Server settings", "{pzini}", "properties")],
    "1829350": [("Host settings", "{vrising}", "json"),
                ("Game rules", "{vrising_game}", "json")],
    "1874900": [("Server settings", "{config}", "json")],
    "233780": [("Server settings", "{config}", "cfg")],
    "223350": [("Server settings", "{config}", "cfg")],
    "4020": [("Server settings", "garrysmod/cfg/server.cfg", "cfg")],
    "258550": [],
    "source": [("Server settings", "{srccfg}", "cfg")],
    "3792580": [("Server settings", "SCUM/Saved/Config/WindowsServer/ServerSettings.ini", "ini")],
    "3349480": [("Server settings", "MoriaServerConfig.ini", "ini")],
    "2465200": [("Server settings", "{sotf}", "json")],
    "530870": [("Server settings", "dedicated.yaml", "yaml")],
    "1110390": [("Server settings", "{unturned}/Server/Commands.dat", "dat")],
    "105600": [("Server settings", "{terrariacfg}", "properties")],
    # added with the researched settings lists (core/catalog_data/files.json)
    "3017310": [("Engine settings", "WS/Saved/Config/WindowsServer/Engine.ini", "ini")],
    "2089300": [("Server settings", "Icarus/Saved/Config/WindowsServer/ServerSettings.ini", "ini")],
    "412680": [("Game settings", "TheIsle/Saved/Config/WindowsServer/Game.ini", "ini")],
    "factorio": [("Server settings", "data/server-settings.json", "json")],
    "bedrock": [("Server settings", "server.properties", "properties")],
    "343050": [("Cluster settings", "{dst}/cluster.ini", "ini")],
    "2857200": [("World rules", "{abiotic}", "ini")],
    "1963720": [("Server settings", "{corekeeper}", "json")],
}
EXT_FORMAT = {".json": "json", ".ini": "ini", ".toml": "toml", ".properties": "properties", ".env": "properties",
              ".cfg": "cfg", ".conf": "properties", ".yaml": "yaml", ".yml": "yaml", ".xml": "xmlprop",
              ".txt": "properties"}


def _resolve(srv: dict, template: str) -> str:
    from core.quick_settings import _resolve as qs_resolve
    if "{terrariacfg}" in template:     # Terraria reads a settings file only when -config names one
        from core.mods_common import get_arg
        cfg = get_arg(srv.get("launchArgs") or "", "config")
        if not cfg:
            raise FormError("Terraria only reads a settings file named by -config")
        template = template.replace("{terrariacfg}", cfg)
    if "{vrising_game}" in template:
        host = qs_resolve(srv, "{vrising}")
        return os.path.join(os.path.dirname(host), "ServerGameSettings.json")
    return qs_resolve(srv, template)


def files(mgr, server_id: str, include_all: bool = False) -> List[dict]:
    """[{"id", "label", "path" (shown), "format", "exists", "known"}] known files first.
    include_all also lists files that only open as raw text (format None)."""
    from core.quick_settings import game_key
    srv = mgr.get_server(server_id)
    if not srv:
        raise FormError("Server not found")
    d = srv.get("directory") or ""
    out, seen = [], set()
    key = game_key(srv)
    if not key and srv.get("appId"):
        key = str(srv.get("appId"))
    for i, (label, tmpl, fmt) in enumerate(KNOWN_FILES.get(key or "", [])):
        try:
            p = _resolve(srv, tmpl)
        except Exception:
            continue
        seen.add(os.path.normcase(os.path.realpath(p)))
        out.append({"id": "known:%d" % i, "label": label, "path": _show(p, d), "format": fmt,
                    "exists": os.path.isfile(p), "known": True})
    from core import launch_catalog
    if launch_catalog.has_options(srv):
        out.append({"id": LAUNCH_ID, "label": "Startup", "path": "launch options", "format": "launch",
                    "exists": True, "known": True})
    try:
        listed = mgr.list_configs(server_id)
    except Exception:
        listed = []
    for c in listed:
        full = c.get("absolute") or os.path.join(d, c["relative"])
        if os.path.normcase(os.path.realpath(full)) in seen:
            continue
        fmt = _format_for(full)
        if not fmt and not include_all:
            continue
        out.append({"id": "rel:" + c["relative"], "label": c["relative"], "path": c["relative"], "format": fmt,
                    "exists": True, "known": False, "fresh": bool(c.get("fresh"))})
    return out


LAUNCH_ID = "launch:"        # the launch options, shown as a form (core/launch_catalog.py)


def _show(p: str, d: str) -> str:
    try:
        rel = os.path.relpath(p, d)
        return p if rel.startswith("..") else rel.replace("\\", "/")
    except ValueError:
        return p


def _format_for(path: str) -> Optional[str]:
    ext = os.path.splitext(path)[1].lower()
    fmt = EXT_FORMAT.get(ext)
    if fmt == "properties" and ext == ".txt":
        return _txt_kind(path)
    if fmt == "xmlprop":
        try:
            from core import text_codec
            return "xmlprop" if "<property" in text_codec.read(path)[0][:20000] else None
        except OSError:
            return None
    return fmt


def raw_read(mgr, server_id: str, file_id: str) -> dict:
    """The file as text (for the raw view)."""
    srv, path, fmt, label = _locate(mgr, server_id, file_id, raw=True)
    if fmt == "launch":
        return {"text": srv.get("launchArgs") or "", "exists": True, "format": fmt, "path": "launch options"}
    if not os.path.isfile(path):
        return {"text": "", "exists": False, "format": fmt, "path": _show(path, srv.get("directory") or "")}
    if os.path.getsize(path) > 600_000:
        raise FormError("This file is too big to edit here (over 600 KB) - it's probably game data, not settings.")
    from core import text_codec
    text, _enc = text_codec.read(path)
    return {"text": text, "exists": True, "format": fmt, "path": _show(path, srv.get("directory") or "")}


def _check_syntax(fmt: str, text: str) -> None:
    """Raises an error that says what's wrong when the text doesn't parse as its format."""
    if text.startswith("\ufeff"):
        text = text[1:]
    if fmt == "json":
        from core.mods_common import lenient_json
        lenient_json(text)
    elif fmt == "yaml":
        import yaml
        yaml.safe_load(text)
    elif fmt == "xmlprop":
        from xml.etree import ElementTree
        ElementTree.fromstring(text)
    elif fmt == "toml":
        try:
            import tomllib
        except ImportError:
            return  # an old Python can't check it
        tomllib.loads(text)


def raw_write(mgr, server_id: str, file_id: str, text: str, user: str = "system", force: bool = False) -> dict:
    """Save the raw text (keeps a .bak). JSON, YAML, XML or TOML that doesn't parse is refused unless force."""
    srv, path, fmt, label = _locate(mgr, server_id, file_id, raw=True)
    if not isinstance(text, str) or len(text) > 2_000_000:
        raise FormError("That text can't be saved here.")
    if fmt == "launch":
        return _save_launch_args(mgr, server_id, " ".join(text.split()), user)
    if not force:
        try:
            _check_syntax(fmt, text)
        except Exception as e:
            fmt_name = "XML" if fmt == "xmlprop" else fmt.upper()
            raise FormError("This doesn't look like valid %s (%s). Save anyway?" % (fmt_name, str(e)[:160]))
    if mgr.is_running(server_id) and rewritten_on_exit(path) and not _flushing():
        # the game writes this file when it stops and would undo the edit: save it right before the next start
        _queue(mgr, server_id, RAW_PREFIX + file_id, {"text": text})
        mgr._audit("config_edit_queued", server_id, user=user, file=_show(path, srv.get("directory") or ""))
        return {"saved": True, "restart_needed": True, "pending": True,
                "note": "The game rewrites this file when it stops, so Tofu will save your text right before "
                        "it next starts. Restart the server to use it."}
    flush_pending(mgr, server_id)
    from core import text_codec
    nl = "\n"
    enc = None
    if os.path.isfile(path):
        old_text, enc = text_codec.read(path)       # keeps UTF-16 / ANSI / a UTF-8 marker as it was
        nl = "\r\n" if "\r\n" in old_text else "\n"
        safe_write.backup(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    safe_write.write_bytes(path, text_codec.encode(text.replace("\r\n", "\n").replace("\n", nl), enc))
    mgr._audit("config_edit", server_id, user=user, file=_show(path, srv.get("directory") or ""))
    return {"saved": True, "restart_needed": mgr.is_running(server_id)}


def _txt_kind(path: str) -> str:
    """A .txt of key=value lines reads as settings; anything else (admin lists, ban
    lists, allowed IDs) as a list with one entry per line."""
    try:
        from core import text_codec
        body = [l.strip() for l in text_codec.read(path)[0][:200000].splitlines()]
    except OSError:
        return "properties"
    body = [l for l in body if l and not l.startswith(("#", "//", ";"))]
    if not body:
        return "lines"
    kv = sum(1 for l in body if re.match(r"^[^=:\s][^=:]*?\s*[=:]", l))
    return "properties" if kv * 2 >= len(body) else "lines"


def _is_comment(line: str) -> bool:
    t = line.strip()
    return not t or t.startswith(("#", "//", ";"))


def _locate(mgr, server_id: str, file_id: str, raw: bool = False) -> Tuple[dict, str, str, Optional[str]]:
    """(server, absolute path, format, known label) - only paths Tofu produced itself."""
    from core.quick_settings import game_key
    srv = mgr.get_server(server_id)
    if not srv:
        raise FormError("Server not found")
    if file_id.startswith("known:"):
        key = game_key(srv) or str(srv.get("appId") or "")
        try:
            label, tmpl, fmt = KNOWN_FILES.get(key, [])[int(file_id[6:])]
        except (ValueError, IndexError):
            raise FormError("Unknown settings file")
        return srv, _resolve(srv, tmpl), fmt, label
    if file_id == LAUNCH_ID:
        from core import launch_catalog
        if not launch_catalog.has_options(srv):
            raise FormError("Unknown settings file")
        return srv, "", "launch", "Startup"
    if file_id.startswith("rel:"):
        rel = file_id[4:].replace("\\", "/")
        allowed = {c["relative"] for c in mgr.list_configs(server_id)}
        if rel not in allowed:
            raise FormError("That file can't be edited here")
        full = mgr._safe_server_path(srv, rel)
        fmt = _format_for(full)
        if rel.lower().endswith((".bat", ".cmd", ".ps1", ".exe", ".dll", ".vbs")):
            raise FormError("That file can't be edited here")
        if not fmt and not raw:
            raise FormError("Tofu can't show this file as a form - use Edit as text")
        return srv, full, fmt, None
    raise FormError("Unknown settings file")


# --------------------------------------------------------------------------- #
# value helpers
# --------------------------------------------------------------------------- #
def infer_type(value) -> str:
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    s = str(value).strip()
    if s.lower() in BOOL_WORDS:
        return "bool"
    if re.fullmatch(r"-?\d+", s) and len(s) < 16:
        return "int"
    if re.fullmatch(r"-?\d+\.\d*|-?\.\d+", s):
        return "float"
    return "text"


def humanize(key: str) -> str:
    k = key.split(".")[-1].lstrip("+-")
    k = re.sub(r"^(b|f|i|n|s)(?=[A-Z])", "", k)            # bSomething / fRate prefixes
    k = re.sub(r"[_\-]+", " ", k)
    k = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", " ", k)
    k = re.sub(r"\s+", " ", k).strip()
    return (k[:1].upper() + k[1:]) if k else key


def _fmt_bool(new: bool, old: str) -> str:
    o = (old or "").strip()
    if o in ("0", "1"):
        return "1" if new else "0"
    word = "true" if new else "false"
    if o[:1].isupper():
        return word.capitalize() if not o.isupper() else word.upper()
    return word


def _fmt_float(new: float, old: str) -> str:
    """The file's own look (1.000000 stays six places), but never fewer places than the value needs:
    keeping only the old count turned a typed 2.25 into 2.2 and 0.05 into 0.1."""
    m = re.fullmatch(r"-?\d*\.(\d+)", (old or "").strip())
    txt = repr(float(new))
    if m:
        from decimal import Decimal
        plain = format(Decimal(txt), "f")               # 1e-07 -> 0.0000001
        need = len(plain.split(".", 1)[1]) if "." in plain else 0
        return ("%." + str(max(len(m.group(1)), need)) + "f") % new
    return txt[:-2] if txt.endswith(".0") and "." not in (old or ".") else txt


def coerce(typ: str, value, old_raw: str = "") -> Tuple[object, str]:
    """(python value, text for line formats) - raises FormError on bad input."""
    if typ == "bool":
        if isinstance(value, str):
            value = value.strip().lower() in ("1", "true", "yes", "on")
        return bool(value), _fmt_bool(bool(value), old_raw)
    if typ == "int":
        try:
            v = int(str(value).strip())
        except ValueError:
            raise FormError("“%s” isn't a whole number" % value)
        return v, str(v)
    if typ == "float":
        try:
            v = float(str(value).strip())
        except ValueError:
            raise FormError("“%s” isn't a number" % value)
        return v, _fmt_float(v, old_raw)
    v = "" if value is None else str(value)
    if "\n" in v or "\r" in v:
        raise FormError("Settings can't contain line breaks")
    return v, v


# --------------------------------------------------------------------------- #
# line-format scanners: each entry knows where its value sits in the line
# --------------------------------------------------------------------------- #
def _read(path: str) -> Tuple[List[str], str, str]:
    """(lines without the final newline, newline style, encoding - kept on save)."""
    from core import text_codec
    with open(path, "rb") as f:
        text, enc = text_codec.decode(f.read())
    nl = "\r\n" if "\r\n" in text else "\n"
    if text.endswith(nl):
        text = text[:-len(nl)]
    return text.split(nl) if text else [], nl, enc


def _write(path: str, lines: List[str], nl: str, enc):
    """enc: the encoding _read gave (True/False still mean UTF-8 with/without a marker)."""
    from core import text_codec
    if enc is True:
        enc = text_codec.UTF8_BOM
    elif enc is False:
        enc = text_codec.UTF8
    if os.path.isfile(path):
        safe_write.backup(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    safe_write.write_bytes(path, text_codec.encode(nl.join(lines) + nl, enc))


def _span_value(line: str, start: int, cfg_semicolon: bool = False, hash_comments: bool = False):
    """(value, start, end, quoted) for the value that begins at `start`."""
    n = len(line)
    while start < n and line[start] in " \t":
        start += 1
    if start < n and line[start] == '"':
        end = start + 1
        while end < n and line[end] != '"':
            end += 2 if line[end] == "\\" else 1
        return line[start + 1:end], start + 1, min(end, n), True
    end = n
    if hash_comments:
        h = line.find(" #", start)
        end = h if h >= 0 else end
    if cfg_semicolon:
        sc = line.find(";", start)
        end = sc if sc >= 0 else end
        cm = line.find("//", start)
        end = min(end, cm) if cm >= 0 else end
    while end > start and line[end - 1] in " \t":
        end -= 1
    return line[start:end], start, end, False


def scan(lines: List[str], fmt: str) -> List[dict]:
    entries = []
    section = None
    depth = 0
    ystack: List[Tuple[int, str]] = []
    if fmt == "xmlprop":
        from core.xml_comments import blank_lines
        live = blank_lines(lines)           # a commented-out <property> isn't a setting
    for i, line in enumerate(lines):
        s = line.strip()
        if not s:
            continue
        if fmt in ("ini", "toml", "properties"):
            if s[0] in ";#" or s.startswith("//"):
                continue
            if s.startswith("[") and s.endswith("]") and fmt != "properties":
                section = s[1:-1].strip()
                continue
            m = re.match(r"^(\s*)([^=:\s][^=]*?)\s*=", line) or (
                re.match(r"^(\s*)([^=:\s][^:]*?)\s*:", line) if fmt == "properties" else None)
            if not m:
                continue
            key = m.group(2).strip()
            val, a, b, q = _span_value(line, m.end(), hash_comments=(fmt == "toml"))
            if fmt == "toml" and val.startswith(("[", "{")):
                entries.append({"line": i, "section": section, "key": key, "value": val, "start": a, "end": b,
                                "quoted": q, "readonly": True})
                continue
            entries.append({"line": i, "section": section, "key": key, "value": val, "start": a, "end": b,
                            "quoted": q, "readonly": key[:1] in "-!"})
            if key[:1] == "+":
                entries[-1]["array"] = True
            if fmt == "ini" and key == "OptionSettings" and val.startswith("("):
                entries[-1]["readonly"] = True
        elif fmt == "paltuple":
            if s.startswith("[") and s.endswith("]"):
                section = s[1:-1]
                continue
            m = re.match(r"^\s*OptionSettings\s*=\s*\(", line)
            if not m:
                continue
            pos = m.end()
            n = len(line)
            while pos < n:
                km = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*=", line[pos:])
                if not km:
                    break
                key = km.group(1)
                vstart = pos + km.end()
                if vstart < n and line[vstart] == '"':
                    vend = line.find('"', vstart + 1)
                    vend = n if vend < 0 else vend
                    val, a, b, q = line[vstart + 1:vend], vstart + 1, vend, True
                    nxt = vend + 1
                elif vstart < n and line[vstart] == "(":
                    close = line.find(")", vstart)
                    close = n if close < 0 else close
                    val, a, b, q = line[vstart:close + 1], vstart, close + 1, False
                    nxt = close + 1
                    entries.append({"line": i, "section": "World settings", "key": key, "value": val,
                                    "start": a, "end": b, "quoted": q, "readonly": True})
                    pos = line.find(",", nxt)
                    pos = n if pos < 0 else pos + 1
                    continue
                else:
                    vend = vstart
                    while vend < n and line[vend] not in ",)":
                        vend += 1
                    val, a, b, q = line[vstart:vend], vstart, vend, False
                    nxt = vend
                entries.append({"line": i, "section": "World settings", "key": key, "value": val,
                                "start": a, "end": b, "quoted": q, "readonly": False})
                pos = line.find(",", nxt)
                if pos < 0:
                    break
                pos += 1
        elif fmt == "xmlprop":
            for m in re.finditer(r'<property\s+name="([^"]+)"\s+value="([^"]*)"', live[i]):
                import html as _html
                entries.append({"line": i, "section": None, "key": m.group(1), "value": _html.unescape(m.group(2)),
                                "start": m.start(2), "end": m.end(2), "quoted": True, "readonly": False})
        elif fmt == "cfg":
            if s.startswith("//"):
                continue
            opens, closes = s.count("{"), s.count("}")
            if depth == 0 and not opens and not closes:
                m = re.match(r'^(\s*)([A-Za-z_][\w.\[\]]*)\s*(=\s*|\s+)(?=\S)', line)
                if m:
                    key = m.group(2)
                    val, a, b, q = _span_value(line, m.end(), cfg_semicolon=True)
                    ro = key.endswith("[]") or val.startswith("{")
                    entries.append({"line": i, "section": None, "key": key, "value": val, "start": a, "end": b,
                                    "quoted": q, "readonly": ro, "style": "eq" if "=" in m.group(3) else "space"})
            depth = max(0, depth + opens - closes)
        elif fmt == "dat":                  # Unturned Commands.dat: "Key value" lines, or a bare "Key" switch
            if s.startswith("//") or s.startswith("#"):
                continue
            m = re.match(r"^(\s*)([A-Za-z_]\w*)(?:[ \t]+(.*?))?[ \t]*$", line)
            if not m:
                continue
            if not m.group(3):
                end = len(line.rstrip())
                entries.append({"line": i, "section": None, "key": m.group(2), "value": "true", "start": end,
                                "end": end, "quoted": False, "readonly": False, "flag": True})
            else:
                entries.append({"line": i, "section": None, "key": m.group(2), "value": m.group(3),
                                "start": m.start(3), "end": m.end(3), "quoted": False, "readonly": False})
        elif fmt == "yaml":
            if s.startswith("#") or s.startswith("- ") or s == "-" or s in ("---", "..."):
                continue
            m = re.match(r"^(\s*)([^:#\s][^:#]*?|\"[^\"]+\"|'[^']+')\s*:(\s+|$)", line)
            if not m:
                continue
            indent = len(m.group(1))
            key = m.group(2).strip().strip("'\"")
            while ystack and ystack[-1][0] >= indent:
                ystack.pop()
            path = ".".join([k for _, k in ystack])
            rest = line[m.end():]
            if not rest.strip() or rest.strip().startswith("#"):
                ystack.append((indent, key))
                continue
            val, a, b, q = _span_value(line, m.end(), hash_comments=True)
            qchar = '"' if q else None
            if not q and val[:1] == "'" and val.endswith("'") and len(val) >= 2:
                val, a, b, q, qchar = val[1:-1].replace("''", "'"), a + 1, b - 1, True, "'"
            ro = val[:1] in ("[", "{", "|", ">", "&", "*")
            entries.append({"line": i, "section": path or None, "key": key, "value": val, "start": a, "end": b,
                            "quoted": q, "qchar": qchar, "readonly": ro})
    # duplicate keys in one section and Unreal "+Key=" array lines are a list: one field
    # with a row per line (see _rows_field), not separate fields
    count: Dict[tuple, int] = {}
    for e in entries:
        count[(e["section"], e["key"].lower())] = count.get((e["section"], e["key"].lower()), 0) + 1
    for e in entries:
        if count[(e["section"], e["key"].lower())] > 1 or e.get("array"):
            e["multi"] = True
            if fmt in ("toml", "yaml") or (e.get("readonly") and not e.get("array")):
                e["readonly"] = True       # nested values: edit as text
    return entries


def _multi_groups(entries: List[dict]) -> "OrderedDict[tuple, List[dict]]":
    groups: "OrderedDict[tuple, List[dict]]" = OrderedDict()
    for e in entries:
        if e.get("multi"):
            groups.setdefault((e["section"], e["key"].lower()), []).append(e)
    return groups


# --------------------------------------------------------------------------- #
# JSON (structured)
# --------------------------------------------------------------------------- #
def _json_load(path: str):
    from core import text_codec
    text, _enc = text_codec.read(path)       # UTF-16 (Assetto Corsa Competizione), a BOM, old code pages
    try:
        return json.loads(text, object_pairs_hook=OrderedDict), True, text
    except ValueError:
        from core.mods_common import lenient_json
        return lenient_json(text), False, text


def _json_entries(data, path=()) -> List[dict]:
    out = []
    if isinstance(data, dict):
        for k, v in data.items():
            p = path + (k,)
            if isinstance(v, dict):
                out += _json_entries(v, p)
            elif isinstance(v, list):
                kind, cols = _list_kind(v)
                out.append({"path": list(p), "section": ".".join(path) or None, "key": k, "value": v,
                            "readonly": kind is None, "list": True, "kind": kind, "columns": cols})
            else:
                out.append({"path": list(p), "section": ".".join(path) or None, "key": k, "value": v,
                            "readonly": False})
    return out


def _scalar(x) -> bool:
    return x is None or isinstance(x, (str, int, float, bool))


def _kind_of(x) -> str:
    if isinstance(x, bool):
        return "bool"
    if isinstance(x, int):
        return "int"
    if isinstance(x, float):
        return "float"
    if isinstance(x, list):
        return "list"
    return "text"


def _list_kind(v: list):
    """("rows", None) for a list of plain values, ("records", [columns]) for a list of
    entries that each hold plain values (or plain lists), None when it's deeper than that."""
    if all(_scalar(x) and not isinstance(x, bool) for x in v):
        return "rows", None
    if v and all(isinstance(x, dict) for x in v):
        cols: "OrderedDict[str, str]" = OrderedDict()
        for item in v:
            for k, x in item.items():
                if isinstance(x, dict) or (isinstance(x, list) and not all(_scalar(y) for y in x)):
                    return None, None
                if k not in cols or (cols[k] == "text" and x is None):
                    cols[k] = _kind_of(x) if x is not None else cols.get(k, "text")
                elif x is not None and cols[k] == "text" and not isinstance(x, str):
                    cols[k] = _kind_of(x)
        return "records", [{"key": k, "label": humanize(k), "type": t} for k, t in cols.items()]
    return None, None


def _rows_from(value) -> List[str]:
    """Rows from the form: a list, or text with one entry per line (commas also split
    a single line, for older panels that sent "a, b")."""
    if isinstance(value, (list, tuple)):
        rows = ["" if x is None else str(x) for x in value]
    else:
        t = str(value or "")
        rows = t.splitlines() if "\n" in t else t.split(",")
    rows = [r.strip() for r in rows]
    for r in rows:
        if any(ch in r for ch in "\r\n"):
            raise FormError("An entry can't contain line breaks")
    return [r for r in rows if r]


def _coerce_cell(typ: str, value, label: str):
    if typ == "bool":
        return value if isinstance(value, bool) else str(value).strip().lower() in ("1", "true", "yes", "on")
    if typ == "list":
        return _rows_from(value)
    if value in (None, "") and typ in ("int", "float"):
        return None
    if typ in ("int", "float"):
        try:
            return int(str(value).strip()) if typ == "int" else float(str(value).strip())
        except ValueError:
            raise FormError("%s: “%s” isn't a %s" % (label, value, "whole number" if typ == "int" else "number"))
    return "" if value is None else str(value)


def _records_from(value, cols: List[dict], label: str) -> List[dict]:
    if not isinstance(value, (list, tuple)):
        raise FormError("%s: expected a list of entries" % label)
    out = []
    types = {c["key"]: c["type"] for c in cols}
    for item in value:
        if not isinstance(item, dict):
            raise FormError("%s: expected a list of entries" % label)
        row = OrderedDict()
        for k, x in item.items():
            if k not in types:
                continue
            v = _coerce_cell(types[k], x, "%s: %s" % (label, humanize(k)))
            if v is not None:
                row[k] = v
        if row:
            out.append(row)
    return out


# --------------------------------------------------------------------------- #
# building the form
# --------------------------------------------------------------------------- #
def form(mgr, server_id: str, file_id: str) -> dict:
    from core import config_catalog
    srv, path, fmt, label = _locate(mgr, server_id, file_id)
    if fmt == "launch":
        return _launch_form(mgr, server_id, srv)
    exists = os.path.isfile(path)
    cat = config_catalog.lookup(srv, file_id, label)
    fields, present = [], set()
    if exists:
        if fmt == "json":
            data, strict, _ = _json_load(path)
            if isinstance(data, list):          # the whole file is a list (ops.json, whitelist.json...)
                data = OrderedDict([(label or "Entries", data)])
                root = True
            else:
                root = False
            for e in _json_entries(data):
                if root:
                    e["path"] = []
                fields.append(_field(e, json.dumps(e["path"]), cat, json_mode=True))
                present.add(e["key"].lower())
        elif fmt == "lines":
            lines, _, _ = _read(path)
            fields.append({"id": json.dumps(["__lines__"]), "key": "entries", "section": None,
                           "label": label or "Entries", "type": "rows", "readonly": False, "group": None,
                           "value": [l.strip() for l in lines if not _is_comment(l)],
                           "help": "One entry per row (for example a Steam ID or player name). "
                                   "Comments in the file are kept."})
        else:
            lines, _, _ = _read(path)
            entries = scan(lines, fmt)
            from core import java_props
            if java_props.applies(srv, path):          # Minecraft reads \: \u00A7 ... as Java does
                for e in entries:
                    e["value"] = java_props.unescape(e["value"])
            groups = _multi_groups(entries)
            for e in entries:
                if e.get("multi"):
                    grp = groups.get((e["section"], e["key"].lower()))
                    if grp and grp[0] is e:
                        fields.append(_rows_field(grp, cat))
                        present.add(e["key"].lstrip("+").lower())
                    continue
                fields.append(_field(e, json.dumps([e["section"], e["key"]]), cat))
                present.add(e["key"].lower())
    # settings the game understands but the file doesn't list yet
    suggestions = []
    for key, meta in (cat or {}).items():
        if key.lower() in present or meta.get("hidden") or key.endswith("[]"):
            continue                    # (a "key[] = {...}" list is edited as text)
        section = "World settings" if fmt == "paltuple" else meta.get("section")   # one tuple, one place
        if fmt == "json":                # a JSON setting is found by its path from the top of the file
            jpath = meta.get("path") or ((section.split(".") if section else []) + [key])
            fid = json.dumps(jpath)
        else:
            fid = json.dumps([section, key])
        f = _field({"section": section, "key": key, "value": meta.get("default", ""), "readonly": False},
                   fid, cat)
        f["missing"] = True
        suggestions.append(f)
    order = []
    for meta in (cat or {}).values():
        if meta.get("group") and meta["group"] not in order:
            order.append(meta["group"])
    groups = _group(fields, order)
    return {"file": file_id, "path": _show(path, srv.get("directory") or ""), "format": fmt, "exists": exists,
            "label": label or os.path.basename(path), "groups": groups, "suggestions": suggestions,
            "running": mgr.is_running(server_id),
            "note": None if exists else "This file doesn't exist yet - the game usually writes it on its "
                                        "first start. Start the server once, stop it, then come back."}


def _rows_field(grp: List[dict], cat: Optional[dict]) -> dict:
    """Every line of a repeated key ("+Key=" in Unreal files) as one list field."""
    from core.config_catalog import meta_for
    e = grp[0]
    bare = e["key"].lstrip("+")
    meta = meta_for(cat, bare)
    ro = any(x.get("readonly") for x in grp)
    help_ = meta.get("help") or ("Each row is one line of the file." if not ro else
                                 "Tofu can't show this one as a form yet - use Edit as text.")
    return {"id": json.dumps(["__multi__", e["section"], e["key"]]), "key": bare, "section": e["section"],
            "label": meta.get("label") or humanize(bare), "help": help_, "type": "rows", "readonly": ro,
            "group": meta.get("group"), "value": [x["value"] for x in grp]}


def _field(e: dict, fid: str, cat: Optional[dict], json_mode: bool = False) -> dict:
    from core.config_catalog import meta_for
    key = e["key"]
    meta = meta_for(cat, key)
    raw = e["value"]
    if e.get("list") and e.get("kind") in ("rows", "records"):
        f = {"id": fid, "key": key, "section": e.get("section"), "label": meta.get("label") or humanize(key),
             "help": meta.get("help") or ("Each row is one entry." if e["kind"] == "rows" else
                                          "Each box is one entry. Add another copies the last one."),
             "type": e["kind"], "readonly": False, "group": meta.get("group"),
             "value": ["" if x is None else x for x in raw] if e["kind"] == "rows" else raw}
        if e["kind"] == "records":
            f["columns"] = e["columns"]
        else:
            f["item_type"] = "int" if raw and all(isinstance(x, int) for x in raw) else \
                ("float" if raw and all(isinstance(x, (int, float)) for x in raw) else "text")
        return f
    if e.get("list"):
        typ = "list"
        value = ", ".join(str(x) for x in raw) if not e.get("readonly") else json.dumps(raw)
    else:
        typ = meta.get("type") or infer_type("" if raw is None else raw)
        value = "" if raw is None else raw
        if typ == "bool" and not isinstance(raw, bool):
            value = str(raw).strip().lower() in ("1", "true", "yes", "on")
        elif typ in ("int", "float") and isinstance(raw, str) and not raw.strip():
            value = ""                  # not set yet: still a number box
        elif typ in ("int", "float") and isinstance(raw, str):
            try:
                value = int(raw) if typ == "int" else float(raw)
            except ValueError:
                typ, value = "text", raw
    secret = is_secret(key) or meta.get("type") == "password"
    f = {"id": fid, "key": key, "section": e.get("section"), "label": meta.get("label") or humanize(key),
         "help": meta.get("help"), "type": "password" if secret and typ in ("text", "int") else typ,
         "readonly": bool(e.get("readonly")), "group": meta.get("group")}
    if meta.get("bare"):
        f["bare"] = True                # written without quotes
    if f["type"] == "password":
        f["set"] = bool(str(raw or "").strip())
        f["value"] = ""
    else:
        f["value"] = value
        if not json_mode and not isinstance(raw, (list, dict)):
            f["raw"] = "" if raw is None else str(raw)   # keeps 1.000000 / True style on save
    for k in ("min", "max", "options", "default", "unit", "step"):
        if k in meta:
            f[k] = meta[k]
    if f["readonly"] and not f.get("help"):
        f["help"] = "Tofu can't show this one as a form yet - use Edit as text."
    return f


def _group(fields: List[dict], order: Optional[List[str]] = None) -> List[dict]:
    groups: "OrderedDict[str, List[dict]]" = OrderedDict()
    friendly = [f for f in fields if f.get("group")]
    order = list(order or [])
    for f in friendly:
        if f["group"] not in order:
            order.append(f["group"])
    for g in order:
        fs = [f for f in friendly if f["group"] == g]
        if fs:
            groups[g] = fs
    for f in fields:
        if f.get("group"):
            continue
        name = f.get("section") or "Other settings"
        if friendly and name == "Other settings":
            name = "More settings"
        groups.setdefault(name, []).append(f)
    return [{"name": k, "fields": v} for k, v in groups.items()]


# --------------------------------------------------------------------------- #
# saving
# --------------------------------------------------------------------------- #
def save(mgr, server_id: str, file_id: str, changes: Dict[str, object], user: str = "system",
         clear: Iterable[str] = ()) -> dict:
    """changes: {field id: new value}. Unknown ids, read-only fields and blank
    passwords are ignored, except passwords listed in clear, which are emptied.
    Returns {"saved": [keys], "restart_needed"}."""
    clear = set(clear or ())
    from core import config_catalog
    if not isinstance(changes, dict) or not changes:
        return {"saved": [], "restart_needed": False}
    if len(changes) > 500:
        raise FormError("Too many changes at once")
    flush_pending(mgr, server_id)     # older waiting changes first, so they can't land on top of this one
    srv, path, fmt, label = _locate(mgr, server_id, file_id)
    if fmt == "launch":
        return _save_launch(mgr, server_id, srv, changes, user, clear)
    current = form(mgr, server_id, file_id)
    by_id = {f["id"]: f for g in current["groups"] for f in g["fields"]}
    by_id.update({f["id"]: f for f in current["suggestions"]})
    cat = config_catalog.lookup(srv, file_id, label) or {}
    plan = []
    for fid, value in changes.items():
        f = by_id.get(fid)
        if not f or f.get("readonly"):
            continue
        if f["type"] == "password":
            if value in (None, "") and fid not in clear:
                continue   # blank = keep the current one
            value = "" if value is None else value
            typ = "text"
        else:
            typ = f["type"]
        if typ == "select":
            opts = [str(o[0] if isinstance(o, (list, tuple)) else o) for o in f.get("options") or []]
            if str(value) not in opts:
                raise FormError("%s: pick one of the listed choices" % f["label"])
            from core.config_catalog import meta_for
            base = meta_for(cat, f["key"]).get("valuetype") or "text"
            pyval, text = coerce(base, value, "")
        elif typ == "list":
            parts = [p.strip() for p in str(value or "").split(",") if p.strip()]
            pyval, text = parts, ", ".join(parts)
        elif typ == "rows":
            pyval = _rows_from(value)
            if f.get("item_type") in ("int", "float"):
                pyval = [_coerce_cell(f["item_type"], r, f["label"]) for r in pyval]
            text = None
        elif typ == "records":
            pyval, text = _records_from(value, f.get("columns") or [], f["label"]), None
        else:
            old = f.get("raw")
            if old is None:
                old = str(f.get("default", "")) if f.get("missing") else ""
            if typ == "bool" and not str(old).strip() and fmt == "paltuple":
                old = "False"           # Unreal games write True / False
            pyval, text = coerce(typ, value, old)
        if typ in ("int", "float"):
            if f.get("min") is not None and pyval < f["min"]:
                raise FormError("%s can't be below %s" % (f["label"], f["min"]))
            if f.get("max") is not None and pyval > f["max"]:
                raise FormError("%s can't be above %s" % (f["label"], f["max"]))
        if not f.get("missing") and f["type"] != "password" and _same(f, pyval):
            continue
        plan.append((f, pyval, text))
    if not plan:
        return {"saved": [], "restart_needed": False}
    if mgr.is_running(server_id) and rewritten_on_exit(path):
        # The game writes this file itself when it stops, which would undo the change -
        # keep it and apply it right before the next start instead.
        _queue(mgr, server_id, file_id, {f["id"]: changes[f["id"]] for f, _, _ in plan})
        mgr._audit("game_settings_queued", server_id, user=user, file=current["path"],
                   keys=[f["key"] for f, _, _ in plan][:50])
        return {"saved": [f["key"] for f, _, _ in plan], "restart_needed": True, "pending": True,
                "note": "The game rewrites this file when it stops, so Tofu will apply these changes "
                        "right before it next starts. Restart the server to use them."}
    existed = os.path.isfile(path)
    original = None
    if existed:
        with open(path, "rb") as fh:
            original = fh.read()
    if fmt == "json":
        _save_json(path, plan)
    else:
        from core import java_props
        if java_props.applies(srv, path):
            plan = [(f, pyval, java_props.escape(text) if isinstance(text, str) else text) for f, pyval, text in plan]
        _save_lines(path, fmt, plan, cfg_eq=_cfg_eq_style(srv, path))
    _verify(mgr, server_id, file_id, path, plan, original)
    mgr._audit("game_settings", server_id, user=user, file=current["path"], keys=[f["key"] for f, _, _ in plan][:50])
    return {"saved": [f["key"] for f, _, _ in plan], "restart_needed": mgr.is_running(server_id),
            "backup": os.path.basename(path) + ".bak"}


def _loosely_same(a, b) -> bool:
    """The same setting written differently (3 vs "3", True vs "true", 1.0 vs "1")."""
    def norm(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, (list, tuple)):
            return ",".join(norm(x) for x in v)
        t = str(v if v is not None else "").strip().strip('"').strip("'").lower()
        if t in ("true", "false"):
            return t
        try:
            fl = float(t)
            return repr(int(fl)) if fl == int(fl) else repr(fl)
        except ValueError:
            return t
    return norm(a) == norm(b)


def _verify(mgr, server_id, file_id, path, plan, original):
    """Read the file back the way the game would: every changed value must be there
    and the file must still parse. If not, put the previous version back."""
    problem = None
    try:
        after = form(mgr, server_id, file_id)
        got = {f["id"]: f for g in after["groups"] for f in g["fields"]}
        for f, pyval, _text in plan:
            if f["type"] == "password":
                continue
            g = got.get(f["id"])
            if g is None and f["type"] == "rows" and json.loads(f["id"])[:1] == ["__multi__"]:
                same_key = [x for x in got.values() if x.get("section") == f.get("section")
                            and x["key"].lstrip("+").lower() == f["key"].lower()]
                if not same_key and not pyval:
                    continue                     # every line removed
                if same_key and _loosely_same(same_key[0].get("value"), pyval[0] if len(pyval) == 1 else pyval):
                    continue                     # one line left: it reads as a plain setting now
            if g is None and after.get("format") == "dat" and f["type"] == "bool" and not pyval:
                continue                         # a switch turned off: its line is gone
            if g is None:
                problem = "%s didn't end up in the file" % f["label"]
                break
            if not _same(g, pyval) and not _loosely_same(g.get("value"), pyval):
                problem = "%s reads back as %r" % (f["label"], g.get("value"))
                break
    except Exception as e:
        problem = "the file no longer reads correctly (%s)" % e
    if problem:
        try:
            if original is not None:
                safe_write.write_bytes(path, original)
            elif os.path.isfile(path):
                os.remove(path)
        except OSError:
            pass
        raise FormError("Not saved - %s, so the file was put back as it was. Use Edit as text for this "
                        "one." % problem)


# --------------------------------------------------------------------------- #
# changes waiting for the server to stop (games that rewrite their settings on exit)
# --------------------------------------------------------------------------- #
def rewritten_on_exit(path: str) -> bool:
    """Unreal Engine servers (ARK, Palworld, Conan, Satisfactory, Mordhau ...) write
    Saved/Config/... back when they shut down."""
    p = path.replace("\\", "/").lower()
    if "/saved/config/" in p:
        return True
    # Unreal Engine 2 and 3 servers save their ini files when they shut down too: Killing Floor 2
    # (KFGame/Config/PCServer-*.ini), Chivalry (UDKGame/Config/PCServer-*.ini), Rising Storm 2
    # (ROGame/Config/ROGame*.ini), Killing Floor (System/KillingFloor.ini)
    name = p.rsplit("/", 1)[-1]
    return ("/config/pcserver-" in p or ("/rogame/config/" in p and name.startswith("rogame"))
            or p.endswith("/system/killingfloor.ini"))


def _pending_path(mgr, server_id: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", str(server_id))
    return os.path.join(str(mgr.config_path.parent), "runtime", "pending_settings", safe + ".json")


def pending(mgr, server_id: str) -> Dict[str, dict]:
    try:
        return safe_write.read_json(_pending_path(mgr, server_id))
    except OSError:
        return {}


def _queue(mgr, server_id, file_id, changes):
    p = _pending_path(mgr, server_id)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with file_lock.held(p):
        data = safe_write.read_json(p)
        data.setdefault(file_id, {}).update(changes)
        safe_write.write_text(p, json.dumps(data))


def _unqueue(mgr, server_id, file_id, keys):
    """Forget waiting changes (the value was set back to what the file already has)."""
    p = _pending_path(mgr, server_id)
    with file_lock.held(p):
        data = safe_write.read_json(p)
        for k in keys:
            (data.get(file_id) or {}).pop(k, None)
        data = {f: c for f, c in data.items() if c}
        if not data:
            try:
                os.remove(p)
            except OSError:
                pass
            return
        safe_write.write_text(p, json.dumps(data))


def _forget(mgr, server_id, done):
    """Drop the waiting changes that were just dealt with. One that was changed again meanwhile stays."""
    p = _pending_path(mgr, server_id)
    with file_lock.held(p):
        data = safe_write.read_json(p)
        for file_id, changes in done.items():
            left = {k: v for k, v in (data.get(file_id) or {}).items()
                    if k not in changes or changes[k] != v}
            if left:
                data[file_id] = left
            else:
                data.pop(file_id, None)
        if data:
            safe_write.write_text(p, json.dumps(data))
            return
        try:
            safe_write.patient(p, lambda: os.remove(p))
        except FileNotFoundError:
            pass


RAW_PREFIX = "__raw__|"        # a whole file typed in Edit as text
INI_PREFIX = "__ini__|"        # INI keys from other tools (ARK cluster rules): __ini__|section|path

_FLUSH = threading.local()


def _flushing() -> bool:
    return bool(getattr(_FLUSH, "on", False))


def queue_ini(mgr, server_id: str, path: str, section: str, values: Dict[str, str]):
    """Keep INI changes for a running game that rewrites the file when it stops."""
    _queue(mgr, server_id, "%s%s|%s" % (INI_PREFIX, section, os.path.abspath(path)), dict(values))


def flush_pending(mgr, server_id: str) -> List[str]:
    """Apply waiting changes now if the server is stopped. Called before a direct save, so an
    older waiting change can't be applied at the next start on top of a newer one."""
    if _flushing() or not pending(mgr, server_id):
        return []
    try:
        if mgr.is_running(server_id):
            return []
    except Exception:
        return []
    return apply_pending(mgr, server_id)


def _keeps(e: Exception) -> bool:
    """A failure worth trying again at the next start (the file was busy or missing), as
    opposed to a value the game will never take."""
    return isinstance(e, OSError) and not isinstance(e, FileNotFoundError)


def apply_pending(mgr, server_id: str) -> List[str]:
    """Apply queued changes (called right before the server starts, or before a direct save
    while it's stopped). Changes that couldn't be written because the file was busy stay
    queued for the next try. Returns notes."""
    data = pending(mgr, server_id)
    if not data:
        return []
    notes, keep = [], {}
    order = sorted(data, key=lambda k: 0 if k.startswith(RAW_PREFIX) else 1)   # whole files first, keys on top
    _FLUSH.on = True
    try:
        for file_id in order:
            changes = data[file_id]
            try:
                if file_id.startswith(RAW_PREFIX):
                    raw_write(mgr, server_id, file_id[len(RAW_PREFIX):], changes.get("text") or "", user="queued",
                              force=True)
                    notes.append("your text in %s" % file_id[len(RAW_PREFIX):])
                    continue
                if file_id.startswith(INI_PREFIX):
                    _sec, _, path = file_id[len(INI_PREFIX):].partition("|")
                    from core.mods_common import ini_set
                    if os.path.isfile(path):
                        safe_write.backup(path)
                    for k, v in changes.items():
                        ini_set(path, _sec, k, v)
                    notes.append("%d setting%s in %s" % (len(changes), "" if len(changes) == 1 else "s",
                                                         os.path.basename(path)))
                    continue
                if file_id == "__essentials__":           # quick fields (core/quick_settings.py)
                    from core import quick_settings
                    r = quick_settings.save(mgr, server_id, changes, user="queued")
                    for f in r.get("failed") or []:
                        notes.append("couldn't apply %s: %s" % (f["label"], f["error"]))
                else:
                    r = save(mgr, server_id, file_id, changes, user="queued",
                             clear=[k for k, v in changes.items() if v == ""])   # only a cleared password is queued blank
                if r.get("saved"):
                    notes.append("%d setting%s in %s" % (len(r["saved"]), "" if len(r["saved"]) == 1 else "s", file_id))
            except Exception as e:
                if _keeps(e):
                    keep[file_id] = changes
                    notes.append("couldn't apply waiting changes to %s yet (%s) - Tofu will try again at the "
                                 "next start" % (file_id, e))
                else:
                    notes.append("couldn't apply waiting changes to %s: %s" % (file_id, e))
    finally:
        _FLUSH.on = False
    try:
        _forget(mgr, server_id, {f: c for f, c in data.items() if f not in keep})
    except OSError as e:
        notes.append("couldn't clear the list of waiting changes (%s) - they may be put in again at the "
                     "next start" % e)
    return notes


def _same(f, pyval) -> bool:
    cur = f.get("value")
    if f["type"] in ("rows", "records"):
        return json.dumps(cur, sort_keys=True) == json.dumps(pyval, sort_keys=True)
    if f["type"] == "list":
        return [p.strip() for p in str(cur or "").split(",") if p.strip()] == pyval
    if f["type"] in ("int", "float"):
        try:
            return float(cur) == float(pyval)
        except (TypeError, ValueError):
            return False
    return cur == pyval


def _json_keys(f) -> List[str]:
    ident = json.loads(f["id"])
    if ident == []:
        return []                        # the whole file
    keys = [k for k in ident if k is not None] if isinstance(ident, list) else []
    if f.get("missing") and len(keys) == 2 and isinstance(keys[0], str) and "." in keys[0]:
        keys = keys[0].split(".") + [keys[1]]
    return keys


def _save_json(path: str, plan):
    if os.path.isfile(path):
        data, strict, text = _json_load(path)
        if not strict:
            return _save_jsonc(path, plan)      # comments and layout kept
        m = re.search(r"\n([ \t]+)\S", text)
        indent = m.group(1) if m else "  "
    else:
        data, indent = OrderedDict(), "  "
    for f, pyval, _ in plan:
        keys = _json_keys(f)
        if json.loads(f["id"]) == [] and isinstance(data, list):
            data = pyval
            continue
        if not keys or not all(isinstance(k, str) for k in keys):
            continue
        cur = data
        for k in keys[:-1]:
            if not isinstance(cur.get(k), dict):
                cur[k] = OrderedDict()
            cur = cur[k]
        cur[keys[-1]] = pyval
    enc, nl = None, "\n"
    if os.path.isfile(path):
        from core import text_codec
        old, enc = text_codec.read(path)
        nl = "\r\n" if "\r\n" in old else "\n"
        safe_write.backup(path)
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    out = json.dumps(data, indent=indent if indent != "\t" else "\t", ensure_ascii=False).replace("\n", nl)
    from core import text_codec
    safe_write.write_bytes(path, text_codec.encode(out, enc))      # the file's own encoding and line ends


# JSON with comments (JSONC): values are found by position and replaced in the text,
# so comments, blank lines and the file's own layout stay as they were.
def _jc_skip(t: str, i: int) -> int:
    n = len(t)
    while i < n:
        if t[i] in " \t\r\n,":
            i += 1
        elif t.startswith("//", i) or t[i] == "#":
            j = t.find("\n", i)
            i = n if j < 0 else j + 1
        elif t.startswith("/*", i):
            j = t.find("*/", i + 2)
            i = n if j < 0 else j + 2
        else:
            break
    return i


def _jc_string(t: str, i: int) -> Tuple[str, int]:
    q = t[i]
    j = i + 1
    while j < len(t) and t[j] != q:
        j += 2 if t[j] == "\\" else 1
    raw = t[i:j + 1]
    try:
        val = json.loads(raw if q == '"' else '"' + raw[1:-1].replace('"', '\\"') + '"')
    except ValueError:
        val = raw[1:-1]
    return val, j + 1


def _jc_map(t: str):
    """{path: (start, end)} for every value, and {path of an object: (open, close, [child paths])}."""
    spans, objs = {}, {}

    def value(i, path):
        i = _jc_skip(t, i)
        if i >= len(t):
            raise FormError("The file ends too early")
        start, c = i, t[i]
        if c in "{[":
            close = "}" if c == "{" else "]"
            i += 1
            kids, idx = [], 0
            while True:
                i = _jc_skip(t, i)
                if i >= len(t):
                    raise FormError("A { or [ is never closed")
                if t[i] == close:
                    break
                if c == "{":
                    if t[i] in "\"'":
                        key, i = _jc_string(t, i)
                    else:
                        m = re.match(r"[A-Za-z_$][\w$]*", t[i:])
                        if not m:
                            raise FormError("Can't read a setting name at character %d" % i)
                        key, i = m.group(0), i + m.end()
                    i = _jc_skip(t, i)
                    if i >= len(t) or t[i] != ":":
                        raise FormError("Missing : after %s" % key)
                    child = path + (key,)
                    i = value(i + 1, child)
                else:
                    child = path + (idx,)
                    idx += 1
                    i = value(i, child)
                kids.append(child)
            if c == "{":
                objs[path] = (start, i, kids)
            i += 1
        elif c in "\"'":
            _v, i = _jc_string(t, i)
        else:
            m = re.match(r"[^,\]}\s/#]+", t[i:])
            if not m:
                raise FormError("Can't read a value at character %d" % i)
            i += m.end()
        spans[path] = (start, i)
        return i

    value(0, ())
    return spans, objs


def _line_indent(t: str, pos: int) -> str:
    ls = t.rfind("\n", 0, pos) + 1
    return re.match(r"[ \t]*", t[ls:]).group(0)


def _jc_dump(val, indent: str, step: str, nl: str) -> str:
    out = json.dumps(val, indent=step if isinstance(val, (dict, list)) and val else None, ensure_ascii=False)
    return out.replace("\n", nl + indent)


def _save_jsonc(path: str, plan):
    from core import text_codec
    with open(path, "rb") as fh:
        t, enc = text_codec.decode(fh.read())     # saved back in the same encoding
    nl = "\r\n" if "\r\n" in t else "\n"
    m = re.search(r"\n([ \t]+)\S", t)
    step = m.group(1) if m else "  "
    for f, pyval, _ in plan:
        keys = _json_keys(f)
        if not keys and json.loads(f["id"]) != []:
            continue
        spans, objs = _jc_map(t)
        kp = tuple(keys)
        if kp in spans:
            a, b = spans[kp]
            t = t[:a] + _jc_dump(pyval, _line_indent(t, a), step, nl) + t[b:]
            continue
        # not in the file yet: add it to the nearest object that exists
        k = len(kp) - 1
        while k > 0 and kp[:k] not in objs:
            k -= 1
        if kp[:k] not in objs:
            raise FormError("Can't add %s to this file - use Edit as text" % f["label"])
        val = pyval
        for key in reversed(kp[k + 1:]):
            val = {key: val}
        o, c, kids = objs[kp[:k]]
        if kids:
            last_end = spans[kids[-1]][1]
            ind = _line_indent(t, spans[kids[-1]][0])
            ins = "," + nl + ind + json.dumps(kp[k]) + ": " + _jc_dump(val, ind, step, nl)
            t = t[:last_end] + ins + t[last_end:]
        else:
            ind = _line_indent(t, o) + step
            ins = nl + ind + json.dumps(kp[k]) + ": " + _jc_dump(val, ind, step, nl) + nl + _line_indent(t, o)
            t = t[:o + 1] + ins + t[c:]
    safe_write.backup(path)
    safe_write.write_bytes(path, text_codec.encode(t, enc))


def _quote_for(fmt: str, text: str, quoted: bool, qchar: Optional[str] = None) -> str:
    if fmt == "dat":                         # the rest of the line is the value, spaces and all
        return text.replace("\r", " ").replace("\n", " ")
    if fmt == "xmlprop":
        return text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
    if fmt == "yaml" and quoted:
        return text.replace("'", "''") if qchar == "'" else text.replace("\\", "\\\\").replace('"', '\\"')
    if quoted:
        return text.replace('"', "'") if fmt in ("paltuple", "xmlprop", "cfg", "toml", "yaml") else text
    if fmt == "yaml" and (re.search(r":\s|#|^[\s\-?&*!|>'\"%@`{\[]", text) or text.strip() != text):
        return '"%s"' % text.replace('"', '\\"')
    if fmt == "cfg" and re.search(r"[\s;]", text):
        return '"%s"' % text.replace('"', "'")
    if fmt == "xmlprop":
        return text.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;")
    return text


def _save_list_file(lines: List[str], rows: List[str]) -> List[str]:
    """One entry per line: entries change in place, comments stay where they are."""
    out, it = [], iter(rows)
    for line in lines:
        if _is_comment(line):
            out.append(line)
            continue
        nxt = next(it, None)
        if nxt is not None:
            out.append(nxt)
    out += list(it)
    return out


def _save_repeated(lines: List[str], fmt: str, sec, key: str, rows: List[str]) -> None:
    grp = [e for e in scan(lines, fmt) if e["section"] == sec and e["key"].lower() == key.lower()]
    if not grp:
        raise FormError("The file changed while you were editing - reload and try again.")
    for e, val in zip(grp, rows):
        line = lines[e["line"]]
        lines[e["line"]] = line[:e["start"]] + _quote_for(fmt, val, e["quoted"], e.get("qchar")) + line[e["end"]:]
    if len(rows) > len(grp):
        last = grp[-1]
        tmpl = lines[last["line"]]
        new = [tmpl[:last["start"]] + _quote_for(fmt, v, last["quoted"], last.get("qchar")) + tmpl[last["end"]:]
               for v in rows[len(grp):]]
        lines[last["line"] + 1:last["line"] + 1] = new
    for e in reversed(grp[len(rows):]):
        del lines[e["line"]]


# Arma-engine .cfg files (DayZ serverDZ.cfg, Arma 3 server.cfg) are "key = value;"; Source and
# GoldSrc server.cfg files are "key value". A file that already has lines keeps its own style.
_CFG_EQ_GAMES = ("223350", "233780", "33905")      # DayZ, Arma 3, Arma 2: key = value;


def _cfg_eq_style(srv: dict, path: str) -> bool:
    try:
        from core.quick_settings import game_key
        key = game_key(srv) or str(srv.get("appId") or "")
    except Exception:
        key = str(srv.get("appId") or "")
    return key in _CFG_EQ_GAMES or os.path.basename(path).lower() == "serverdz.cfg"


def _cfg_text(pyval, ftype: str) -> bool:
    """A .cfg value that has to be in quotes: words, not numbers or switches."""
    if not isinstance(pyval, str):
        return False
    if ftype in ("text", "password"):
        return True
    return not re.fullmatch(r"-?\d+(\.\d+)?|true|false", pyval.strip(), re.I)


def _save_lines(path: str, fmt: str, plan, cfg_eq: bool = False):
    if os.path.isfile(path):
        lines, nl, bom = _read(path)
    else:
        lines, nl, bom = [], "\r\n" if os.name == "nt" else "\n", None
    if fmt == "lines":
        for f, pyval, _ in plan:
            lines = _save_list_file(lines, pyval)
        _write(path, lines, nl, bom)
        return
    entries = {(e["section"], e["key"]): e for e in scan(lines, fmt)}
    edits: Dict[int, List[tuple]] = {}
    additions = []
    repeated = []
    drops: List[int] = []
    for f, pyval, text in plan:
        ident = json.loads(f["id"])
        if ident and ident[0] == "__multi__":
            repeated.append((ident[1], ident[2], pyval))
            continue
        sec, key = ident
        e = entries.get((sec, key))
        if e is None and not f.get("missing"):
            raise FormError("The file changed while you were editing - reload and try again.")
        if e is not None and fmt == "dat" and (e.get("flag") or f["type"] == "bool"):
            if pyval is False or (isinstance(pyval, str) and pyval.strip().lower() in ("false", "0", "")):
                drops.append(e["line"])          # a switch is off when its line is gone
            elif not e.get("flag"):              # "Key true" -> "Key"
                line = lines[e["line"]]
                edits.setdefault(e["line"], []).append((0, len(line), line[:len(line) - len(line.lstrip())] + key))
            continue
        if e is not None:
            if fmt == "paltuple" and not e["quoted"] and isinstance(pyval, str):
                text = text.replace(",", " ").replace(")", " ").strip()   # would break the (A=1,B=2) list
            edits.setdefault(e["line"], []).append((e["start"], e["end"],
                                                    _quote_for(fmt, text, e["quoted"], e.get("qchar"))))
        else:
            additions.append((sec, key, pyval, text, f))
    for ln, items in edits.items():
        line = lines[ln]
        for a, b, val in sorted(items, key=lambda x: -x[0]):
            line = line[:a] + val + line[b:]
        lines[ln] = line
    for ln in sorted(set(drops), reverse=True):
        del lines[ln]
    for sec, key, rows in repeated:
        _save_repeated(lines, fmt, sec, key, rows)
    for sec, key, pyval, text, f in additions:
        if fmt == "dat" and f["type"] == "bool":
            if pyval:
                _add_dat(lines, key, None)
            continue
        is_text = _cfg_text(pyval, f["type"]) if fmt == "cfg" else \
            (isinstance(pyval, str) and f["type"] in ("text", "password") and not f.get("bare"))
        _add(lines, fmt, sec, key, text, is_text, cfg_eq=cfg_eq)
    _write(path, lines, nl, bom)


def _add_dat(lines: List[str], key: str, text: Optional[str]):
    while lines and not lines[-1].strip():
        lines.pop()
    lines.append(key if text is None else "%s %s" % (key, text))


def _add(lines: List[str], fmt: str, sec, key: str, text: str, is_text: bool, cfg_eq: bool = False):
    if fmt == "dat":
        _add_dat(lines, key, text)
        return
    if fmt == "paltuple":
        for i, line in enumerate(lines):
            m = re.match(r"^\s*OptionSettings\s*=\s*\(", line)
            if m:
                close = line.rfind(")")
                val = '"%s"' % text.replace('"', "'") if is_text else text
                sep = "," if line[m.end():close].strip() else ""
                lines[i] = line[:close] + sep + "%s=%s" % (key, val) + line[close:]
                return
        if not any(l.strip() == "[/Script/Pal.PalGameWorldSettings]" for l in lines):
            lines.append("[/Script/Pal.PalGameWorldSettings]")
        lines.append('OptionSettings=(%s=%s)' % (key, '"%s"' % text if is_text else text))
        return
    if fmt == "xmlprop":
        val = _quote_for("xmlprop", text, False)
        for i in range(len(lines) - 1, -1, -1):
            if "</ServerSettings>" in lines[i]:
                ind = re.match(r"^(\s*)", lines[i - 1] if i else "").group(1) or "\t"
                lines.insert(i, '%s<property name="%s" value="%s" />' % (ind, key, val))
                return
        raise FormError("Couldn't find </ServerSettings> in the file")
    if fmt == "cfg":
        style = next((l for l in lines if re.match(r"^\s*\w+\s*=", l)), None)
        if style is None and cfg_eq and not any(re.match(r"^\s*\w+\s+\S", l) for l in lines
                                                if not l.strip().startswith("//")):
            style = "="                      # a new DayZ / Arma file
        val = '"%s"' % text.replace('"', "'") if is_text else text
        lines.append(("%s = %s;" % (key, val)) if style else ("%s %s" % (key, val)))
        return
    if fmt == "yaml":
        if sec:
            raise FormError("Add nested YAML settings with Edit as text")
        lines.append("%s: %s" % (key, _quote_for("yaml", text, False)))
        return
    val = '"%s"' % text.replace('"', "'") if (fmt == "toml" and is_text) else text
    sep = " = " if any(re.match(r"^\s*[^=\s]+ = ", l) for l in lines) else "="
    new = "%s%s%s" % (key, sep, val)
    if not sec:
        # before the first [section] (or at the end of a sectionless file)
        first = next((i for i, l in enumerate(lines) if l.strip().startswith("[") and l.strip().endswith("]")), None)
        if first is None:
            while lines and not lines[-1].strip():
                lines.pop()
            lines.append(new)
        else:
            lines.insert(first, new)
        return
    start = next((i for i, l in enumerate(lines) if l.strip().lower() == "[%s]" % sec.lower()), None)
    if start is None:
        while lines and not lines[-1].strip():
            lines.pop()
        if lines:
            lines.append("")
        lines += ["[%s]" % sec, new]
        return
    end = start + 1
    while end < len(lines) and not (lines[end].strip().startswith("[") and lines[end].strip().endswith("]")):
        end += 1
    ins = end
    while ins > start + 1 and not lines[ins - 1].strip():
        ins -= 1
    lines.insert(ins, new)


# --------------------------------------------------------------------------- #
# launch options as a form
# --------------------------------------------------------------------------- #
def _launch_rows(srv: dict):
    from core import launch_catalog
    clustered = bool(srv.get("clusterId"))
    for row in launch_catalog.options_for(srv):
        name, label, help_, typ, where = row[:5]
        ex = dict(row[5]) if len(row) > 5 else {}
        ro = clustered and ex.get("cluster")
        if ro:
            help_ = ((help_ + " ") if help_ else "") + "This map gets it from ARK Cluster Settings."
        yield name, label, help_, typ, where, ex, ro


def _launch_form(mgr, server_id: str, srv: dict) -> dict:
    from core import launch_catalog
    args = srv.get("launchArgs") or ""
    fields = []
    for name, label, help_, typ, where, ex, ro in _launch_rows(srv):
        raw = launch_catalog.read(args, where)
        f = {"id": json.dumps(["__launch__", name]), "key": name, "section": None, "label": label,
             "help": help_ or None, "type": typ, "readonly": bool(ro), "group": ex.get("group")}
        if typ == "bool":
            if raw is None and where[0] in ("flag", "subflag"):
                f["value"] = False      # a switch is only on when it's on the line
            elif raw is None:           # not on the line: the game's own default
                f["value"] = str(ex.get("default", False)).strip().lower() in ("true", "1", "yes", "on")
            else:
                f["value"] = str(raw).strip().lower() not in ("false", "0", "no", "off")
        elif typ == "password":
            f["set"], f["value"] = bool(raw), ""
        elif typ in ("int", "float") and raw not in (None, ""):
            try:
                f["value"] = int(raw) if typ == "int" else float(raw)
            except ValueError:
                f["type"], f["value"] = "text", raw
        else:
            f["value"] = "" if raw is None else raw
        for k in ("min", "max", "options", "default", "step", "unit"):
            if k == "default" and where[0] in ("flag", "subflag"):
                continue                # a switch's "default" isn't what an empty line does
            if k in ex:
                f[k] = ex[k]
        if typ == "select" and f["value"] not in ("", None) and f["value"] not in [o[0] for o in f["options"]]:
            f["options"] = list(f["options"]) + [(f["value"], "%s (current)" % f["value"])]   # keep what's there
        fields.append(f)
    order = []
    for f in fields:
        if f["group"] and f["group"] not in order:
            order.append(f["group"])
    return {"file": LAUNCH_ID, "path": "launch options", "format": "launch", "exists": True,
            "label": "Startup", "groups": _group(fields, order), "suggestions": [],
            "running": mgr.is_running(server_id),
            "note": "These are the server's launch options. Options Tofu doesn't list stay as they are; "
                    "Edit as text shows the whole line."}


def _launch_value(f: dict, value, clear) -> Tuple[bool, Optional[str]]:
    """(write it?, text) for one field. text None/"" takes the option off."""
    typ = f["type"]
    if typ == "password":
        if value in (None, "") and f["id"] not in clear:
            return False, None
        value = "" if value is None else str(value)
    if typ == "bool":
        on = value is True or str(value).strip().lower() in ("1", "true", "yes", "on")
        return True, "True" if on else None
    text = "" if value is None else str(value).strip()
    if typ in ("int", "float") and text:
        try:
            num = int(float(text)) if typ == "int" else float(text)
        except ValueError:
            raise FormError("%s needs a number" % f["label"])
        if f.get("min") is not None and num < f["min"]:
            raise FormError("%s can't be below %s" % (f["label"], f["min"]))
        if f.get("max") is not None and num > f["max"]:
            raise FormError("%s can't be above %s" % (f["label"], f["max"]))
        text = str(num)
    if typ == "select" and text:
        opts = [str(o[0] if isinstance(o, (list, tuple)) else o) for o in f.get("options") or []]
        if text not in opts:
            raise FormError("%s: pick one of the listed choices" % f["label"])
    if any(ch in text for ch in '\r\n"') or len(text) > 400:
        raise FormError("%s can't contain quotes or line breaks" % f["label"])
    return True, text


def _save_launch(mgr, server_id: str, srv: dict, changes: dict, user: str, clear) -> dict:
    from core import launch_catalog
    args = srv.get("launchArgs") or ""
    rows = {json.dumps(["__launch__", r[0]]): r for r in _launch_rows(srv)}
    current = {f["id"]: f for g in _launch_form(mgr, server_id, srv)["groups"] for f in g["fields"]}
    saved = []
    for fid, value in changes.items():
        r, f = rows.get(fid), current.get(fid)
        if not r or not f or f["readonly"]:
            continue
        name, where = r[0], r[4]
        go, text = _launch_value(f, value, clear)
        if not go:
            continue
        if where[0] == "url" and text and re.search(r"[\s?&]", text):
            raise FormError("%s can't contain spaces, ? or & (ARK reads it from the map on the launch line)"
                            % f["label"])
        ex = r[5] if len(r) > 5 else {}
        if where[0] in ("flag", "subflag"):
            text = "1" if text else None
        elif where[0] in ("arg", "sub") and f["type"] == "bool":
            text = ex.get("on", "true") if text else ex.get("off")
        elif where[0] == "url" and f["type"] == "bool":
            text = text or "False"      # off is written, so GameUserSettings.ini can't turn it back on
        new = launch_catalog.write(args, where, text)
        if new != args:
            args = new
            saved.append(name)
    if not saved:
        return {"saved": [], "restart_needed": False}
    _save_launch_args(mgr, server_id, args, user, keys=saved)
    return {"saved": saved, "restart_needed": mgr.is_running(server_id)}


def _save_launch_args(mgr, server_id: str, args: str, user: str, keys=None) -> dict:
    with mgr._lock:
        servers = mgr.load_servers()
        for s in servers:
            if s.get("id") == server_id:
                s["launchArgs"] = args
        mgr.save_servers(servers)
    mgr._audit("launch_options", server_id, user=user, keys=(keys or ["text"])[:50])
    return {"saved": True, "restart_needed": mgr.is_running(server_id)}
