"""Every setting of every game, saved and read back.

For each game Tofu knows a settings file for, a fresh fake server gets an empty file, then every
setting the form offers is added one at a time with a real value. The file must still be readable
by the game's own format, every value must read back the same with the same kind of box, and a
second edit of all of them at once must hold too. The same goes for every Startup (launch) option:
set each one, read it back, check nothing else on the line moved, then clear them all.
These run on fake servers in temporary folders only.
"""
import configparser
import json
import os
import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_engine import make_env, engine  # noqa: E402

# server fields a game needs before its settings file has a place
SPEC = {
    "vintage-story": {"type": "vintage-story"},
    "minecraft": {"type": "minecraft", "executable": "server.jar"},
    "factorio": {"executable": "bin/x64/factorio.exe", "appId": ""},
    "bedrock": {"executable": "bedrock_server.exe", "appId": ""},
    "source": None,
    "380870": {"appId": "380870", "launchArgs": "-cachedir=zcache -servername tofu"},
    "2465200": {"appId": "2465200", "launchArgs": "-userdatapath sotf"},
    "1829350": {"appId": "1829350", "launchArgs": "-persistentDataPath vr"},
    "343050": {"appId": "343050", "launchArgs": "-persistent_storage_root store -cluster C1"},
    "1963720": {"appId": "1963720", "launchArgs": "-datapath ck"},
    "105600": {"appId": "105600", "launchArgs": "-config serverconfig.txt"},
    "1110390": {"appId": "1110390", "launchArgs": "+InternetServer/Tofu"},
    "2857200": {"appId": "2857200", "launchArgs": "-WorldSaveName=W1"},
}
SEED = {"json": "{}\n", "ini": "", "paltuple": "[/Script/Pal.PalGameWorldSettings]\nOptionSettings=()\n",
        "xmlprop": '<?xml version="1.0"?>\n<ServerSettings>\n</ServerSettings>\n', "properties": "",
        "cfg": "", "yaml": "", "dat": ""}
LAUNCH_BASE = {"2430930": "TheIsland_WP?listen -server -log", "376030": "TheIsland?listen -server -log",
               "minecraft": "-Xmx4G -jar server.jar nogui", "factorio": "--start-server saves/a.zip",
               "258550": "-batchmode", "896660": "-nographics -batchmode"}
NO_SPACES = ("SessionName", "MultiHomeAddress", "AltSaveDirectoryName")   # ARK reads these from the map


def pick(f, step=0):
    """A real value that differs from what the box shows now."""
    t, d = f["type"], f.get("value")
    if t == "bool":
        return not bool(d)
    if t == "select":
        opts = [str(o[0] if isinstance(o, (list, tuple)) else o) for o in f.get("options") or []]
        opts = [o for o in opts if o != ""]
        alt = [o for o in opts if o != str(d)]
        return (alt or opts or [""])[0]
    if t in ("int", "float"):
        lo, hi = f.get("min"), f.get("max")
        cand = [3, 7, 2, 1, 0] if t == "int" else [2.5, 1.5, 0.5, 3.0]
        for v in cand:
            if (lo is None or v >= lo) and (hi is None or v <= hi) and str(v) != str(d):
                return v
        return lo if lo is not None else 1
    if t == "password":
        return "pw123"
    if t == "text":
        return "Tofu Test %s %d" % (f["key"][:3], step)
    return None


def parse_check(path, fmt):
    txt = open(path, encoding="utf-8-sig").read()
    if fmt == "json":
        json.loads(txt)
    elif fmt == "xmlprop":
        ET.fromstring(txt.encode())
    elif fmt == "ini":
        p = configparser.RawConfigParser(strict=False, allow_no_value=True)
        p.optionxform = str
        p.read_string(txt if txt.lstrip().startswith("[") else "[__top__]\n" + txt)
    return txt


def _flat(form):
    return {f["id"]: f for g in form["groups"] for f in g["fields"]}


class EverySettingsFileRoundTripTests(unittest.TestCase):
    def test_every_file_setting_of_every_game_saves_and_reads_back(self):
        from core import config_forms as cf, config_catalog as cc
        problems, checked = [], 0
        for key, files in cf.KNOWN_FILES.items():
            spec = SPEC.get(key, {"appId": key})
            if spec is None or not files:
                continue
            for idx, (label, _tmpl, fmt) in enumerate(files):
                if not cc.CATALOG.get((key, label)):
                    continue
                where = "%s / %s" % (key, label)
                m = engine(make_env([dict({"id": "a", "name": "S"}, **spec)])).manager
                fid = "known:%d" % idx
                _, path, _, _ = cf._locate(m, "a", fid)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as fh:
                    fh.write(SEED[fmt])
                want = {}
                for s in cf.form(m, "a", fid)["suggestions"]:
                    v = pick(s)
                    if v is None:
                        continue
                    try:
                        cf.save(m, "a", fid, {s["id"]: v})
                        want[s["key"].lower()] = (v, s["type"])
                    except Exception as e:      # noqa: BLE001 - every failure is reported by name
                        problems.append("%s: adding %s failed: %s" % (where, s["key"], e))
                for rnd in (1, 2):
                    try:
                        parse_check(path, fmt)
                    except Exception as e:      # noqa: BLE001
                        problems.append("%s: file no longer reads after save %d: %s" % (where, rnd, e))
                    now = cf.form(m, "a", fid)
                    got = {f["key"].lower(): f for f in _flat(now).values()}
                    offered = {s["key"].lower() for s in now["suggestions"]}
                    for k, (v, t) in want.items():
                        g = got.get(k)
                        if g is None and fmt == "dat" and v is False and k in offered:
                            continue            # an Unturned switch that's off is a missing line, offered again
                        if g is None:
                            problems.append("%s: %s isn't in the form after saving" % (where, k))
                        elif t != "password" and not cf._loosely_same(g.get("value"), v):
                            problems.append("%s: %s reads back %r, saved %r" % (where, k, g.get("value"), v))
                        elif t not in ("password", "select") and g["type"] != t:
                            problems.append("%s: %s became a %s box, was %s" % (where, k, g["type"], t))
                    if rnd == 2:
                        break
                    # change all of them again at once (the "already in the file" path)
                    changes = {}
                    for f in got.values():
                        if f.get("readonly") or f["key"].lower() not in want:
                            continue
                        v = pick(f, step=1)
                        if v is not None:
                            changes[f["id"]] = v
                            want[f["key"].lower()] = (v, want[f["key"].lower()][1])
                    try:
                        cf.save(m, "a", fid, changes)
                    except Exception as e:      # noqa: BLE001
                        problems.append("%s: editing them all again failed: %s" % (where, e))
                checked += len(want)
        self.assertEqual(problems, [])
        self.assertGreater(checked, 1000)       # the catalogs really were walked


class EveryLaunchOptionRoundTripTests(unittest.TestCase):
    def test_every_startup_option_of_every_game_sets_reads_back_and_clears(self):
        from core import config_forms as cf
        data = json.load(open(Path(cf.__file__).parent / "catalog_data" / "launch.json"))["launch"]
        games = {k: {"appId": k} for k in data}
        games.update({"2430930": {"appId": "2430930"}, "376030": {"appId": "376030"},
                      "factorio": {"executable": "bin/x64/factorio.exe"},
                      "minecraft": {"type": "minecraft", "executable": "server.jar"}})
        problems, checked = [], 0

        def flat(m):
            return _flat(cf.form(m, "a", "launch:"))

        for key, spec in games.items():
            base = LAUNCH_BASE.get(key, "-log")
            m = engine(make_env([dict({"id": "a", "name": "S", "launchArgs": base}, **spec)])).manager
            fields = flat(m)
            if not fields:
                continue
            for fid in list(fields):
                f = fields[fid]
                if f.get("readonly"):
                    continue
                v = pick(f)
                if v is None:
                    continue
                if isinstance(v, str) and f["key"] in NO_SPACES:
                    v = v.replace(" ", "_")
                owned = f.get("value") not in ("", None, False)
                try:
                    cf.save(m, "a", "launch:", {fid: v})
                except Exception as e:          # noqa: BLE001
                    problems.append("%s: setting %s failed: %s" % (key, f["key"], e))
                    continue
                after = m.get_server("a")["launchArgs"]
                now = flat(m)
                g = now.get(fid)
                if f["type"] == "password":
                    if not g.get("set") or "pw123" not in after:
                        problems.append("%s: password %s didn't go on the line: %r" % (key, f["key"], after))
                elif not cf._loosely_same(g.get("value"), v):
                    problems.append("%s: %s reads back %r, saved %r (line %r)" % (key, f["key"], g.get("value"), v, after))
                if not owned:
                    for tok in base.split():
                        if tok not in after.split() and not any(tok.split("?")[0] in x for x in after.split()):
                            problems.append("%s: setting %s dropped %r from the line" % (key, f["key"], tok))
                for k, x in fields.items():
                    if k != fid and x["type"] != "password" and not cf._loosely_same(now[k].get("value"), x.get("value")):
                        problems.append("%s: setting %s also changed %s" % (key, f["key"], x["key"]))
                fields, base = now, after
                checked += 1
            clears = {fid: (False if f["type"] == "bool" else "") for fid, f in fields.items() if not f.get("readonly")}
            cf.save(m, "a", "launch:", clears, clear=list(clears))
            left = m.get_server("a")["launchArgs"]
            for f in flat(m).values():
                if f["type"] == "password" and f.get("set"):
                    problems.append("%s: password %s still on the line after clearing" % (key, f["key"]))
                elif f["type"] != "bool" and f.get("value") not in ("", None) and not f.get("readonly"):
                    problems.append("%s: %s still %r after clearing (line %r)" % (key, f["key"], f.get("value"), left))
        self.assertEqual(problems, [])
        self.assertGreater(checked, 300)

    def test_a_switch_that_is_not_on_the_line_shows_off(self):
        """A plain switch like -log is only on when it's written; the research's "default on" can't show it ticked."""
        from core import config_forms as cf
        m = engine(make_env([{"id": "a", "name": "S", "appId": "443030", "launchArgs": "-MaxPlayers=4"}])).manager
        f = {x["key"]: x for x in _flat(cf.form(m, "a", "launch:")).values()}
        self.assertIs(f["log"]["value"], False)
        self.assertNotIn("default", f["log"])
        cf.save(m, "a", "launch:", {f["log"]["id"]: True})
        self.assertIn("-log", m.get_server("a")["launchArgs"].split())


class Round130SettingsFixesTests(unittest.TestCase):
    """The fixes the round trip found, one by one."""

    def _m(self, srv):
        return engine(make_env([dict({"id": "a", "name": "S"}, **srv)])).manager

    def _file(self, m, label, seed):
        from core import config_forms as cf
        fid = next(f["id"] for f in cf.files(m, "a") if f["label"] == label)
        _, path, _, _ = cf._locate(m, "a", fid)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_text(seed)
        return fid, path

    def test_palworld_added_settings_land_inside_option_settings(self):
        from core import config_forms as cf
        m = self._m({"appId": "2394010"})
        fid, path = self._file(m, "World settings", SEED["paltuple"])
        sug = {s["key"]: s for s in cf.form(m, "a", fid)["suggestions"]}
        cf.save(m, "a", fid, {sug["ExpRate"]["id"]: 2.5, sug["bIsPvP"]["id"]: True,
                              sug["CrossplayPlatforms"]["id"]: "(Steam,Xbox)"})
        txt = Path(path).read_text()
        self.assertIn("OptionSettings=(", txt)
        self.assertIn("ExpRate=2.5", txt)
        self.assertIn("bIsPvP=True", txt)
        self.assertIn("CrossplayPlatforms=(Steam,Xbox)", txt)     # a tuple, not a quoted string
        self.assertNotIn('"(Steam', txt)
        got = {f["key"]: f["value"] for f in _flat(cf.form(m, "a", fid)).values()}
        self.assertEqual(got["ExpRate"], 2.5)

    def test_json_settings_without_a_path_add_at_the_right_place(self):
        from core import config_forms as cf
        m = self._m({"type": "vintage-story"})
        fid, path = self._file(m, "Server settings", "{}\n")
        form = cf.form(m, "a", fid)
        s = next(s for s in form["suggestions"] if s["key"] == "MaxClients")
        self.assertEqual(json.loads(s["id"])[-1], "MaxClients")
        self.assertNotIn(None, json.loads(s["id"]))
        cf.save(m, "a", fid, {s["id"]: 7})
        self.assertEqual(json.loads(Path(path).read_text())["MaxClients"], 7)

    def test_a_number_with_no_default_stays_a_number_box(self):
        from core import config_forms as cf
        m = self._m({"type": "vintage-story"})
        fid, path = self._file(m, "Server settings", '{"ChatRateLimitMs": ""}\n')
        f = {x["key"]: x for x in _flat(cf.form(m, "a", fid)).values()}
        self.assertEqual(f["ChatRateLimitMs"]["type"], "int")

    def test_dayz_new_file_uses_its_own_style(self):
        from core import config_forms as cf
        m = self._m({"appId": "223350"})
        fid, path = self._file(m, "Server settings", "")
        sug = {s["key"]: s for s in cf.form(m, "a", fid)["suggestions"]}
        self.assertFalse([k for k in sug if k.endswith("[]")])          # lists aren't offered as text
        cf.save(m, "a", fid, {sug["hostname"]["id"]: "My Server", sug["maxPlayers"]["id"]: 40})
        bool_key = next(k for k, s in sug.items() if s["type"] == "bool")
        cf.save(m, "a", fid, {sug[bool_key]["id"]: True})
        txt = Path(path).read_text()
        self.assertIn('hostname = "My Server";', txt)
        self.assertIn("maxPlayers = 40;", txt)
        self.assertIn("%s = true;" % bool_key, txt)

    def test_arma_reforger_lists_are_not_text_boxes(self):
        from core import config_catalog as cc
        cat = cc.CATALOG[("1874900", "Server settings")]
        for k in ("admins", "mods"):
            if k in cat:
                self.assertTrue(cat[k].get("hidden"), k)

    def test_port_filter_keeps_words_that_only_contain_port(self):
        from core.config_catalog import is_port_key
        for k in ("Port", "queryPort", "RCONPort", "game_ports", "steamQueryPort"):
            self.assertTrue(is_port_key(k), k)
        for k in ("supportedPlatforms", "TeleportBoundItems", "StructuralSupportLimit", "BridgeSupports",
                  "disableCrashReporter", "GameWorldDayTimePortion"):
            self.assertFalse(is_port_key(k), k)


if __name__ == "__main__":
    unittest.main()
