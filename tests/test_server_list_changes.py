"""Two changes to the server list at the same time both stay."""
import sys
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_engine import engine, make_env  # noqa: E402


class ServerListTests(unittest.TestCase):
    def setUp(self):
        self.m = engine(make_env([{"id": "a", "name": "Alpha"}, {"id": "b", "name": "Beta"}])).manager

    def names(self):
        return {s["id"]: s["name"] for s in self.m.load_servers()}

    def rename(self, servers, sid, name):
        for s in servers:
            if s["id"] == sid:
                s["name"] = name
                break

    def test_two_changes_both_stay(self):
        one = self.m.load_servers()
        two = self.m.load_servers()
        self.rename(one, "a", "A2")
        self.rename(two, "b", "B2")
        self.m.save_servers(one)
        self.m.save_servers(two)
        self.assertEqual(self.names(), {"a": "A2", "b": "B2"})

    def test_reading_in_between_does_not_undo_a_change(self):
        one = self.m.load_servers()
        two = self.m.load_servers()
        self.rename(one, "a", "A2")
        self.m.save_servers(one)
        self.m.get_server("a")
        self.rename(two, "b", "B2")
        self.m.save_servers(two)
        self.assertEqual(self.names(), {"a": "A2", "b": "B2"})

    def test_a_server_added_meanwhile_stays(self):
        one = self.m.load_servers()
        two = self.m.load_servers()
        one.append({"id": "c", "name": "Gamma"})
        self.m.save_servers(one)
        self.rename(two, "b", "B2")
        self.m.save_servers(two)
        self.assertEqual(self.names(), {"a": "Alpha", "b": "B2", "c": "Gamma"})

    def test_a_server_removed_meanwhile_stays_gone(self):
        one = self.m.load_servers()
        two = self.m.load_servers()
        one.remove(next(s for s in one if s["id"] == "a"))
        self.m.save_servers(one)
        self.rename(two, "b", "B2")
        self.m.save_servers(two)
        self.assertEqual(self.names(), {"b": "B2"})

    def test_the_same_list_can_be_saved_twice(self):
        one = self.m.load_servers()
        self.rename(one, "a", "A2")
        self.m.save_servers(one)
        self.rename(one, "a", "Alpha")
        self.m.save_servers(one)
        self.assertEqual(self.names(), {"a": "Alpha", "b": "Beta"})

    def test_a_missing_file_is_written_again_with_every_server(self):
        servers = self.m.load_servers()
        Path(self.m.config_path).unlink()
        self.rename(servers, "a", "A2")
        self.m.save_servers(servers)
        self.assertEqual(self.names(), {"a": "A2", "b": "Beta"})

    def test_many_at_once(self):
        self.m.save_servers([{"id": "s%d" % i, "name": "old"} for i in range(20)])
        barrier = threading.Barrier(20)

        def worker(idx):
            servers = self.m.load_servers()
            barrier.wait(10)
            self.rename(servers, "s%d" % idx, "new%d" % idx)
            self.m.save_servers(servers)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(self.names(), {"s%d" % i: "new%d" % i for i in range(20)})


if __name__ == "__main__":
    unittest.main()
