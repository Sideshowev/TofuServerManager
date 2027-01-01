"""A file that is in use for a moment doesn't run tasks twice or leave servers off after Windows restarts."""

import sys
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import tofusm_agent  # noqa: E402
from core import safe_write, shutdown_guard  # noqa: E402
from test_engine import engine, make_env  # noqa: E402


def held(name, times):
    """The file with this name is in use the first ``times`` times it is read."""
    real, count = Path.read_text, [0]

    def read_text(path, *a, **k):
        if path.name == name and count[0] < times:
            count[0] += 1
            raise PermissionError(13, "in use")
        return real(path, *a, **k)
    return mock.patch.object(Path, "read_text", read_text)


class BusyAtTheWrongMomentTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}])).manager
        self.runs = Path(self.m.config_path).parent / "runtime" / "schedule_runs.json"
        self.runs.parent.mkdir(parents=True, exist_ok=True)
        now = time.time()
        midnight = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        task = {
            "enabled": True,
            "mode": "daily",
            "times": [datetime.fromtimestamp(max(now - 60, midnight)).strftime("%H:%M")],
            "since": now - 90000,
        }
        self.state = {"schedules": {"a": {"restart": task}}, "last_runs": {}}
        for target, value in (
            ("SCHEDULE_RUNS_PATH", self.runs),
            ("load_agent_state", lambda: self.state),
            ("agent_log", lambda text: None),
        ):
            p = mock.patch.object(tofusm_agent, target, value)
            p.start()
            self.addCleanup(p.stop)
        self.agent = mock.Mock(mgr=self.m)

    def look(self):
        self.agent._run_server_tasks.reset_mock()
        tofusm_agent.TofuSMAgent._check_schedules(self.agent)
        for t in threading.enumerate():
            if t.name.startswith("sched-"):
                t.join(5)
        return self.agent._run_server_tasks.call_count

    def test_a_task_that_just_ran_does_not_run_again(self):
        self.assertEqual(self.look(), 1)
        self.assertEqual(self.look(), 0)
        with held("schedule_runs.json", 1):
            self.assertEqual(self.look(), 0)

    def test_nothing_runs_while_the_history_cannot_be_read(self):
        self.assertEqual(self.look(), 1)
        before = self.runs.read_bytes()
        with held("schedule_runs.json", 99), mock.patch.object(safe_write, "WAITS", ()):
            self.assertEqual(self.look(), 0)
        self.assertEqual(self.runs.read_bytes(), before)

    def test_a_damaged_history_does_not_stop_the_tasks(self):
        self.runs.write_text("{half", encoding="utf-8")
        self.assertEqual(self.look(), 1)

    def test_servers_come_back_when_the_list_is_in_use_at_start_up(self):
        shutdown_guard.remember(self.m, ["a"])
        with held("shutdown.json", 1):
            self.assertEqual(shutdown_guard.take(self.m), ["a"])
        self.assertEqual(shutdown_guard.take(self.m), [])


if __name__ == "__main__":
    unittest.main()
