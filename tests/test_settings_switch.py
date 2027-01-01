"""Round 142: settings that change on a schedule (double rates every weekend...)."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_engine import engine, make_env  # noqa: E402
from core import schedules, schedule_runner, settings_switch  # noqa: E402


def ark():
    tmp = make_env([])
    inst = tmp / "ASA"
    cfg = inst / "ShooterGame" / "Saved" / "Config" / "WindowsServer"
    cfg.mkdir(parents=True)
    eng = engine(tmp)
    m = eng.manager
    made = m.setup_ark_cluster(str(inst), "Bao", ["The Island", "Ragnarok"], settings={"adminPassword": "a"})
    gus = cfg / "GameUserSettings.ini"
    gus.write_text("[ServerSettings]\nXPMultiplier=1.5\nHarvestAmountMultiplier=2.0\n")
    return eng, m, [x["id"] for x in made], gus, tmp


class SwitchTests(unittest.TestCase):
    def test_values_are_checked_against_the_servers_own_settings(self):
        _, m, ids, _, _ = ark()
        self.assertEqual(settings_switch.check(m, ids[0], {"XPMultiplier": "3", "xp multiplier": 4}),
                         {"XPMultiplier": "4"})
        self.assertEqual(settings_switch.check(m, ids[0], {"ServerPVE": "yes"}), {"ServerPVE": "True"})
        with self.assertRaisesRegex(ValueError, "isn't a setting"):
            settings_switch.check(m, ids[0], {"AdminPassword": "x"})
        with self.assertRaisesRegex(ValueError, "number"):
            settings_switch.check(m, ids[0], {"XPMultiplier": "lots"})
        with self.assertRaisesRegex(ValueError, "at least one"):
            settings_switch.check(m, ids[0], {})
        self.assertEqual(settings_switch.parse_lines("XPMultiplier = 2\n# note\n\nTamingSpeedMultiplier=3"),
                         {"XPMultiplier": "2", "TamingSpeedMultiplier": "3"})
        with self.assertRaisesRegex(ValueError, "name = value"):
            settings_switch.parse_lines("XPMultiplier 2")

    def test_passwords_are_never_switchable_on_other_games(self):
        tmp = make_env([{"id": "vs", "name": "VS", "type": "vintage-story"}])
        m = engine(tmp).manager
        d = Path(m.get_server("vs")["directory"]) / "Data"
        d.mkdir()
        (d / "serverconfig.json").write_text('{"ServerName": "A", "MaxClients": 16, "Password": "x"}')
        keys = [f["key"] for f in settings_switch.fields(m, "vs")]
        self.assertIn("MaxClients", keys)
        self.assertNotIn("Password", keys)
        r = settings_switch.apply(m, "vs", {"MaxClients": "40"})
        self.assertEqual(r["saved"], 1)
        self.assertEqual(json.loads((d / "serverconfig.json").read_text())["MaxClients"], 40)

    def test_weekend_boost_doubles_rates_and_puts_todays_back(self):
        _, m, ids, _, _ = ark()
        on, off = settings_switch.weekend_boost(m, ids[0], factor=2)
        self.assertEqual((on["days"], on["times"], off["days"], off["times"]), ([4], ["18:00"], [0], ["06:00"]))
        self.assertEqual(on["values"]["XPMultiplier"], "3")
        self.assertEqual(on["values"]["HarvestAmountMultiplier"], "4")
        self.assertEqual(on["values"]["MatingIntervalMultiplier"], "0.5")      # lower = faster breeding
        self.assertEqual(off["values"]["XPMultiplier"], "1.5")
        self.assertEqual(off["values"]["TamingSpeedMultiplier"], "1")
        self.assertTrue(on["restart"] and off["restart"])
        with self.assertRaisesRegex(ValueError, "more than 1"):
            settings_switch.weekend_boost(m, ids[0], factor=0.5)

    def test_the_task_writes_the_settings_and_restarts_every_running_map(self):
        _, m, ids, gus, _ = ark()
        running = set(ids)
        warned, restarted = [], []
        m.is_running = lambda sid: sid in running
        m.warn_players = lambda sids, action, minutes: warned.append((list(sids), list(minutes)))
        m.restart_server = lambda sid, user=None: restarted.append(sid)
        cfg = schedules.validate("settings", {"mode": "daily", "times": ["18:00"], "values": {"XPMultiplier": "3"},
                                              "restart": True, "warn_minutes": "5, 1"})
        r = schedule_runner.run_task(m, None, ids[0], dict(cfg, kind="settings"), log=lambda *a: None)
        self.assertTrue(r["ran"])
        self.assertEqual(sorted(restarted), sorted(ids))
        self.assertEqual(warned[0][1], [5, 1])
        running.clear()
        from core import config_forms
        config_forms.apply_pending(m, ids[0])
        self.assertIn("XPMultiplier=3.0", gus.read_text())

    def test_without_restart_it_waits_for_the_next_start(self):
        _, m, ids, gus, _ = ark()
        m.is_running = lambda sid: False
        restarted = []
        m.restart_server = lambda sid, user=None: restarted.append(sid)
        r = schedule_runner.run_task(m, None, ids[0], {"kind": "settings", "values": {"XPMultiplier": "5"},
                                                       "restart": False}, log=lambda *a: None)
        self.assertIn("next start", r["note"])
        self.assertEqual(restarted, [])
        self.assertIn("XPMultiplier=5.0", gus.read_text())

    def test_described_in_plain_words_and_run_before_a_restart_at_the_same_time(self):
        cfg = schedules.validate("settings", {"mode": "daily", "times": ["04:00"], "values": {"XPMultiplier": "2"},
                                              "restart": False})
        self.assertEqual(schedules.what(dict(cfg, kind="settings")), "Set XPMultiplier 2 (used at the next restart)")
        state = {"schedules": {"a": {"restart": {"enabled": True, "mode": "daily", "times": ["04:00"]},
                                     "t-1": dict(cfg, kind="settings")}}}
        import time
        lt = time.localtime()
        now = time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 4, 1, 0, 0, 0, -1))
        todo, _ = schedules.due_tasks(state, {}, now)
        self.assertEqual([x[2]["kind"] for x in todo], ["settings", "restart"])


class ApiTests(unittest.TestCase):
    def test_the_api_takes_lines_checks_them_and_adds_a_weekend_boost(self):
        eng, m, ids, _, _ = ark()
        api = eng.api
        r = api.process("schedules.set", {"server_id": ids[0], "kind": "settings", "new": True,
                                          "config": {"mode": "daily", "times": ["18:00"],
                                                     "values": "XPMultiplier = 2\nTamingSpeedMultiplier = 3"}})
        self.assertTrue(r.success, r.error)
        self.assertEqual(r.data["task"]["values"], {"XPMultiplier": "2", "TamingSpeedMultiplier": "3"})
        bad = api.process("schedules.set", {"server_id": ids[0], "kind": "settings", "new": True,
                                            "config": {"mode": "daily", "times": ["18:00"],
                                                       "values": "NoSuchThing = 2"}})
        self.assertFalse(bad.success)
        self.assertIn("isn't a setting", bad.error)
        r = api.process("schedules.weekend_boost", {"server_id": ids[0], "factor": 3})
        self.assertTrue(r.success, r.error)
        labels = [t.get("label") for t in schedules.tasks(api._state_path().parent, ids[0])]
        self.assertIn("Weekend boost x3", labels)
        self.assertIn("Back to normal rates", labels)
        sw = api.process("schedules.switchable", {"server_id": ids[0]})
        self.assertIn("XPMultiplier", [f["key"] for f in sw.data["fields"]])


if __name__ == "__main__":
    unittest.main()
