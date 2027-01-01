"""The web panel's file editor asks before it saves a typo in a settings file."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env  # noqa: E402

CASES = (("s.json", '{"a": 1}', '{"a": 1'), ("s.xml", "<a><b/></a>", "<a><b></a>"),
         ("s.yml", "a: 1\n", "a: [1\n"), ("s.toml", "a = 1\n", "a = \n"))


class WebEditorTypoTests(unittest.TestCase):
    def setUp(self):
        self.e = engine(make_env([{"id": "a", "name": "Alpha"}]))
        self.dir = Path(self.e.manager.get_server("a")["directory"])

    def write(self, name, text, **more):
        return self.e.api.process("files.write", dict({"server_id": "a", "path": name, "text": text}, **more))

    def test_a_typo_is_asked_about_and_nothing_is_saved(self):
        for name, good, bad in CASES:
            with self.subTest(name):
                (self.dir / name).write_text(good, encoding="utf-8")
                r = self.write(name, bad)
                self.assertFalse(r.success)
                self.assertTrue(r.error.endswith("Save anyway?"), r.error)      # the page looks for these words
                self.assertEqual((self.dir / name).read_text(encoding="utf-8"), good)

    def test_save_anyway(self):
        for name, good, bad in CASES:
            with self.subTest(name):
                (self.dir / name).write_text(good, encoding="utf-8")
                r = self.write(name, bad, force=True)
                self.assertTrue(r.success)
                self.assertEqual((self.dir / name).read_text(encoding="utf-8"), bad)

    def test_a_good_edit_just_saves(self):
        (self.dir / "s.json").write_text('{"a": 1}', encoding="utf-8")
        r = self.write("s.json", '{"a": 2}')
        self.assertTrue(r.success)

    def test_a_file_in_its_own_odd_format_is_left_alone(self):
        (self.dir / "odd.json").write_text("a = 1", encoding="utf-8")
        r = self.write("odd.json", "a = 2")
        self.assertTrue(r.success)

    def test_other_files_are_not_checked(self):
        (self.dir / "motd.txt").write_text("hi", encoding="utf-8")
        r = self.write("motd.txt", '{"a"')
        self.assertTrue(r.success)

    def test_the_question_does_not_quote_the_file(self):
        (self.dir / "s.yml").write_text("password: hunter2\n", encoding="utf-8")
        r = self.write("s.yml", "password: [hunter2\n")
        self.assertFalse(r.success)
        self.assertNotIn("hunter2", r.error)
        self.assertIn("line", r.error)


if __name__ == "__main__":
    unittest.main()
