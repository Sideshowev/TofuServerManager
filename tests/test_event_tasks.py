"""Round 141: tasks that run when something happens (a player joins, the server starts...)."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core import schedules  # noqa: E402
from core.event_watch import EventTasks, PlayerWatch  # noqa: E402
from core import schedule_runner  # noqa: E402


def st(sid, names=None, count=None, running=True):
    d = {"id": sid, "name": "Rag", "isRunning": running}
    if names is not None:
        d["players"] = [{"name": n} for n in names]
    d["playerCount"] = len(names) if names is not None and count is None else (count or 0)
    return d


class ValidateTests(unittest.TestCase):
    def test_an_event_task_is_checked_and_described(self):
        c = schedules.validate("message", {"mode": "event", "event": "player_joined", "text": "Welcome {player}!",
                                           "delay_minutes": "1"})
        self.assertEqual((c["mode"], c["event"], c["delay_minutes"], c["times"]), ("event", "player_joined", 1, []))
        self.assertEqual(schedules.describe(c), "When a player joins, 1 min later")
        self.assertIsNone(schedules.next_run(dict(c, kind="message"), 0, 1000))
        self.assertFalse(schedules.due(c, 0, 1e9))
        with self.assertRaisesRegex(schedules.ScheduleError, "Pick when"):
            schedules.validate("backup", {"mode": "event", "event": "moon_rises"})

    def test_pairs_that_would_loop_or_fight_the_owner_are_refused(self):
        for kind, event in (("stop", "started"), ("restart", "started"), ("start", "stopped"), ("update", "started")):
            with self.assertRaises(schedules.ScheduleError):
                schedules.validate(kind, {"mode": "event", "event": event})
        schedules.validate("backup", {"mode": "event", "event": "server_empty"})
        schedules.validate("start", {"mode": "event", "event": "crashed"})

    def test_event_tasks_never_run_on_the_clock(self):
        with tempfile.TemporaryDirectory() as d:
            schedules.save(d, "a", {"kind": "backup", "mode": "event", "event": "server_empty"})
            state = schedules.load_state(d)
            runs = {}
            todo, _ = schedules.due_tasks(state, runs, 1e10)
            self.assertEqual(todo, [])
            self.assertEqual(runs, {})
            self.assertEqual([k for k, _ in schedules.event_tasks(state, "a", "server_empty")], ["backup"])
            self.assertEqual(schedules.event_tasks(state, "a", "started"), [])

    def test_names_put_into_commands_cannot_add_more_commands(self):
        self.assertEqual(schedules.fill("whitelist add {player}", {"player": "Bob; stop\nquit"}),
                         "whitelist add Bob stopquit")
        self.assertEqual(schedules.fill("Hi {player} on {server} {other}", {"player": "[TF] Ann", "server": "Rag"}),
                         "Hi [TF] Ann on Rag {other}")


class PlayerWatchTests(unittest.TestCase):
    def test_joins_leaves_first_and_empty(self):
        w = PlayerWatch()
        self.assertEqual(w.step([st("a", ["Ann"])]), [])          # first look only learns
        ev = w.step([st("a", ["Ann", "Bob"])])
        self.assertEqual([(e, i.get("player")) for e, _, i in ev], [("player_joined", "Bob")])
        ev = w.step([st("a", [])])
        self.assertEqual([(e, i.get("player")) for e, _, i in ev],
                         [("player_left", "Ann"), ("player_left", "Bob"), ("server_empty", None)])
        ev = w.step([st("a", ["Cid"])])
        self.assertEqual([e for e, _, _ in ev], ["player_joined", "first_player"])
        self.assertEqual(ev[1][2]["player"], "Cid")

    def test_a_stopped_server_is_forgotten_not_left(self):
        w = PlayerWatch()
        w.step([st("a", ["Ann"])])
        self.assertEqual(w.step([st("a", running=False)]), [])
        self.assertEqual(w.step([st("a", ["Ann"])]), [])          # back up: a first look again

    def test_games_with_only_a_count_still_get_first_and_empty(self):
        w = PlayerWatch()
        w.step([st("a", count=0)])
        self.assertEqual([e for e, _, _ in w.step([st("a", count=3)])], ["first_player"])
        self.assertEqual([e for e, _, _ in w.step([st("a", count=0)])], ["server_empty"])


class EventTasksTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.ran = []
        self.now = [1000.0]
        self.waited = []
        self.et = EventTasks(lambda: schedules.load_state(self.d), lambda sid, cfg: self.ran.append((sid, cfg)),
                             log=lambda *a: None, wait=lambda s: self.waited.append(s) or False,
                             spawn=lambda fn: fn(), clock=lambda: self.now[0])

    def test_a_welcome_message_names_the_player_and_runs_once_a_minute_per_player(self):
        schedules.save(self.d, "a", {"kind": "message", "mode": "event", "event": "player_joined",
                                     "text": "Welcome {player} to {server}!"})
        self.assertEqual(self.et.on_event("player_joined", "a", {"name": "Rag", "player": "Ann"}), 1)
        self.assertEqual(self.et.on_event("player_joined", "a", {"name": "Rag", "player": "Ann"}), 0)
        self.assertEqual(self.et.on_event("player_joined", "a", {"name": "Rag", "player": "Bob"}), 1)
        self.now[0] += 61
        self.assertEqual(self.et.on_event("player_joined", "a", {"name": "Rag", "player": "Ann"}), 1)
        self.assertEqual(self.ran[0][1]["vars"], {"server": "Rag", "player": "Ann"})
        self.assertEqual(self.et.on_event("player_joined", "b", {"name": "X", "player": "Ann"}), 0)

    def test_the_delay_is_waited_and_switched_off_tasks_never_run(self):
        schedules.save(self.d, "a", {"kind": "backup", "mode": "event", "event": "server_empty",
                                     "delay_minutes": 5})
        schedules.save(self.d, "a", {"kind": "command", "mode": "event", "event": "server_empty",
                                     "commands": ["saveworld"], "enabled": False})
        self.et.on_event("server_empty", "a", {"name": "Rag"})
        self.assertEqual(self.waited, [300.0])
        self.assertEqual([c["kind"] for _, c in self.ran], ["backup"])

    def test_the_runner_fills_in_messages_and_commands(self):
        class Mgr:
            def __init__(s):
                s.said, s.sent = [], []

            def get_server(s, sid):
                return {"name": "Rag"}

            def is_running(s, sid):
                return True

            def broadcast(s, sid, text):
                s.said.append(text)
                return True

            def send_console_command(s, sid, c, user=None):
                s.sent.append(c)

            def player_count(s, sid):
                return 0
        m = Mgr()
        schedule_runner.run_task(m, None, "a", {"kind": "message", "text": "Welcome {player}!",
                                                "vars": {"player": "Ann"}}, log=lambda *a: None)
        schedule_runner.run_task(m, None, "a", {"kind": "command", "commands": ["whitelist add {player}"],
                                                "vars": {"player": "Ann"}}, log=lambda *a: None)
        self.assertEqual((m.said, m.sent), (["Welcome Ann!"], ["whitelist add Ann"]))


if __name__ == "__main__":
    unittest.main()
