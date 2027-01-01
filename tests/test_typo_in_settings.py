"""A typo in a settings file is pointed out before it is saved, in every format Tofu knows."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from core import config_forms  # noqa: E402
from test_engine import engine, make_env  # noqa: E402

XML = ('<?xml version="1.0" encoding="utf-8"?>\n<ServerSettings>\n'
       '  <property name="ServerName" value="x"/>\n</ServerSettings>\n')
TOML = 'a = 1\n[b]\nc = "x"\n'


class TypoInSettingsTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Zed", "appId": "294420"}])).manager
        self.dir = Path(self.m.get_server("a")["directory"])
        (self.dir / "serverconfig.xml").write_text(XML, encoding="utf-8")
        (self.dir / "server.toml").write_text(TOML, encoding="utf-8")

    def save(self, name, text, force=False):
        files = config_forms.files(self.m, "a", include_all=True)
        f = next(x for x in files if name in (str(x.get("id")) + " " + str(x.get("path"))))
        return config_forms.raw_write(self.m, "a", f["id"], text, force=force)

    def read(self, name):
        return (self.dir / name).read_text(encoding="utf-8")

    def test_a_typo_in_xml(self):
        bad = XML.replace('value="x"/>', 'value="x"')
        with self.assertRaises(config_forms.FormError) as c:
            self.save("serverconfig.xml", bad)
        self.assertIn("valid XML", str(c.exception))
        self.assertTrue(str(c.exception).endswith("Save anyway?"))
        self.assertEqual(self.read("serverconfig.xml"), XML)

    def test_a_typo_in_toml(self):
        bad = TOML.replace("[b]", "[b")
        with self.assertRaises(config_forms.FormError) as c:
            self.save("server.toml", bad)
        self.assertIn("valid TOML", str(c.exception))
        self.assertTrue(str(c.exception).endswith("Save anyway?"))
        self.assertEqual(self.read("server.toml"), TOML)

    def test_good_files_are_saved(self):
        new = XML.replace('"x"', '"y"')
        self.save("serverconfig.xml", new)
        self.assertEqual(self.read("serverconfig.xml"), new)
        new_toml = TOML.replace('"x"', '"y"')
        self.save("server.toml", new_toml)
        self.assertEqual(self.read("server.toml"), new_toml)

    def test_save_anyway_still_works(self):
        bad = XML.replace('value="x"/>', 'value="x"')
        self.save("serverconfig.xml", bad, force=True)
        self.assertEqual(self.read("serverconfig.xml"), bad)

    def test_a_mark_at_the_start_is_no_typo(self):
        for fmt, text in (
            ("xmlprop", XML),
            ("toml", TOML),
            ("json", '{"a": 1}'),
            ("yaml", "a: 1\n"),
            ("ini", "[x\n"),
        ):
            with self.subTest(fmt):
                config_forms._check_syntax(fmt, "\ufeff" + text)


if __name__ == "__main__":
    unittest.main()
