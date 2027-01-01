"""Round 145: settings templates - save one server's gameplay settings, use them on others."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env  # noqa: E402
from core import settings_templates as T  # noqa: E402


def vs_pair():
    tmp = make_env([{"id": "vs1", "name": "Main VS", "type": "vintage-story"},
                    {"id": "vs2", "name": "Test VS", "type": "vintage-story"}])
    m = engine(tmp).manager
    files = {}
    for sid, data in (("vs1", {"ServerName": "Main", "MaxClients": 32, "Password": "hunter2", "Port": 42420,
                               "WelcomeMessage": "hi", "PassTimeWhenEmpty": True}),
                      ("vs2", {"ServerName": "Test", "MaxClients": 8, "Password": "", "Port": 42421})):
        d = Path(m.get_server(sid)["directory"]) / "Data"
        d.mkdir(parents=True)
        (d / "serverconfig.json").write_text(json.dumps(data))
        files[sid] = d / "serverconfig.json"
    return m, files


def ark():
    tmp = make_env([])
    inst = tmp / "ASA"
    cfg = inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer"
    cfg.mkdir(parents=True)
    m = engine(tmp).manager
    made = m.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok"], settings={"adminPassword": "a"})
    (cfg / "GameUserSettings.ini").write_text("[ServerSettings]\nXPMultiplier=3\nHarvestAmountMultiplier=2.0\n")
    return m, [x["id"] for x in made], cfg / "GameUserSettings.ini"


class TemplateTests(unittest.TestCase):
    def test_a_template_never_holds_names_passwords_ports_or_messages(self):
        m, _ = vs_pair()
        t = T.save_from(m, "vs1", "Big server")
        self.assertIn("MaxClients", t["values"])
        for bad in ("ServerName", "Password", "Port", "WelcomeMessage"):
            self.assertNotIn(bad, t["values"])
        raw = T._path(m).read_text()
        self.assertNotIn("hunter2", raw)
        self.assertEqual(t["from"], "Main VS")

    def test_preview_then_apply_changes_only_gameplay_settings(self):
        m, files = vs_pair()
        t = T.save_from(m, "vs1", "Big server")
        p = T.preview(m, t["id"], "vs2")
        self.assertIn("MaxClients", [c["key"] for c in p["changes"]])
        r = T.apply(m, t["id"], ["vs2"], user="tester")
        self.assertNotIn("error", r["vs2"])
        data = json.loads(files["vs2"].read_text())
        self.assertEqual(data["MaxClients"], 32)
        self.assertEqual(data["ServerName"], "Test")      # its own name and port stay
        self.assertEqual(data["Port"], 42421)
        again = T.apply(m, t["id"], ["vs2"])
        self.assertIn("already matches", again["vs2"]["text"])

    def test_a_template_is_refused_on_another_game(self):
        m, _ = vs_pair()
        t = T.save_from(m, "vs1", "Big server")
        m2, ids, _ = ark()
        rows = T._load(m)
        T._save(m2, rows)                        # same template, now on the ARK PC
        with self.assertRaisesRegex(T.TemplateError, "another game"):
            T.preview(m2, t["id"], ids[0])
        self.assertIn("error", T.apply(m2, t["id"], [ids[0]])[ids[0]])

    def test_ark_templates_move_between_maps(self):
        m, ids, gus = ark()
        t = T.save_from(m, ids[0], "3x rates")
        self.assertEqual(t["game"], "ark")
        self.assertEqual(t["values"].get("XPMultiplier"), "3")
        self.assertEqual([x["id"] for x in T.for_server(m, ids[1])], [t["id"]])

    def test_same_name_replaces_and_delete_removes(self):
        m, _ = vs_pair()
        a = T.save_from(m, "vs1", "Big")
        b = T.save_from(m, "vs2", "big")
        self.assertEqual(a["id"], b["id"])
        self.assertEqual(len(T.listing(m)), 1)
        self.assertEqual(T.delete(m, a["id"]), "big")
        self.assertEqual(T.listing(m), [])
        with self.assertRaisesRegex(T.TemplateError, "gone"):
            T.get(m, a["id"])
        with self.assertRaisesRegex(T.TemplateError, "name"):
            T.save_from(m, "vs1", "  <b> ")

    def test_share_and_add_a_template_round_trip(self):
        m, _ = vs_pair()
        t = T.save_from(m, "vs1", "Big server", note="for weekends")
        text = T.export_text(m, t["id"])
        self.assertEqual(json.loads(text)["kind"], T.KIND)
        T.delete(m, t["id"])
        back = T.import_text(m, text)
        self.assertEqual((back["name"], back["values"], back["from"]), ("Big server", t["values"], "imported"))

    def test_shared_files_are_checked_and_cleaned(self):
        m, _ = vs_pair()
        with self.assertRaisesRegex(T.TemplateError, "isn't a Tofu"):
            T.import_text(m, "not json")
        with self.assertRaisesRegex(T.TemplateError, "isn't a Tofu"):
            T.import_text(m, json.dumps({"values": {"MaxClients": "9"}, "game": "vintage-story"}))
        with self.assertRaisesRegex(T.TemplateError, "which game"):
            T.import_text(m, json.dumps({"kind": T.KIND, "game": "../x", "values": {"MaxClients": "9"}}))
        with self.assertRaisesRegex(T.TemplateError, "no settings"):
            T.import_text(m, json.dumps({"kind": T.KIND, "game": "vintage-story", "values": {"Password": "x"}}))
        t = T.import_text(m, json.dumps({"kind": T.KIND, "game": "vintage-story", "name": "<x>Shared",
                                         "values": {"MaxClients": "9", "AdminPassword": "x", "ServerPort": "1",
                                                    "Bad\nKey": "1", "Long": "y" * 500, "Multi": "a\nb"}}))
        self.assertEqual(t["values"], {"MaxClients": "9"})
        self.assertTrue(T.listing(m))
        with self.assertRaisesRegex(T.TemplateError, "too big"):
            T.import_text(m, "x" * 200_001)

    def test_api_actions_and_who_may_use_them(self):
        from core.api_layer import ApiLayer, ApiError, READ_ONLY
        from core import web_auth
        m, files = vs_pair()
        layer = ApiLayer(m)

        def call(a, params):
            r = layer.process(a, params)
            if not r.success:
                raise ApiError(r.error_code or "x", r.error)
            return r.data
        api = type("A", (), {"handle": staticmethod(call)})
        t = api.handle("templates.save", {"server_id": "vs1", "name": "Big"})["template"]
        self.assertEqual([x["id"] for x in api.handle("templates.list", {"server_id": "vs2"})["templates"]], [t["id"]])
        self.assertTrue(api.handle("templates.preview", {"template_id": t["id"], "server_id": "vs2"})["changes"])
        r = api.handle("templates.apply", {"template_id": t["id"], "server_ids": ["vs2"]})
        self.assertIn("Test VS", r["text"])
        self.assertEqual(json.loads(files["vs2"].read_text())["MaxClients"], 32)
        text = api.handle("templates.export", {"template_id": t["id"]})["text"]
        api.handle("templates.delete", {"template_id": t["id"]})
        self.assertEqual(api.handle("templates.import", {"text": text})["template"]["name"], "Big")
        with self.assertRaises(ApiError):
            api.handle("templates.apply", {"template_id": t["id"], "server_ids": []})
        with self.assertRaises(ApiError):
            api.handle("templates.preview", {"template_id": "nope", "server_id": "vs2"})
        self.assertIn("templates.list", READ_ONLY)
        self.assertNotIn("templates.apply", READ_ONLY)
        for a in ("templates.save", "templates.apply", "templates.import", "templates.delete"):
            self.assertTrue(web_auth.ROLE_PERMS["admin"] & {a} or a in web_auth.MANAGE, a)
            self.assertNotIn(a, web_auth.OPERATE)


if __name__ == "__main__":
    unittest.main()
