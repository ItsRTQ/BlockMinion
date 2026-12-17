import threading
import unittest
from unittest.mock import Mock, patch

from mod_orchestra.job_queue import JobQueue, GIB
from mod_orchestra.state import StateError


class TestQueue(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.store.runs.return_value = []
        self.memory = 16 * GIB
        self.jobs = JobQueue(self.store, lambda: self.memory, retry_seconds=.05)
        self.started = {p: threading.Event() for p in "abcd"}
        self.finish = {p: threading.Event() for p in "abcd"}
        self.addCleanup(self.drain)

    def drain(self):
        self.memory = 16 * GIB
        for event in self.finish.values():
            event.set()
        with self.jobs.changed:
            self.assertTrue(self.jobs.changed.wait_for(lambda: not self.jobs.active and not self.jobs.waiting, 3))

    def submit(self, pid):
        def run():
            self.started[pid].set()
            self.finish[pid].wait(5)
        return self.jobs.submit(pid, "dispatch", run)

    def test_fifo_and_live_limits(self):
        self.assertTrue(self.submit("a")["started"])
        for p in "bcd":
            self.assertTrue(self.submit(p)["queued"])
        for p in "ab":
            with self.assertRaises(StateError):
                self.submit(p)
        self.jobs.configure(2)
        self.assertTrue(self.started["b"].wait(2))
        self.assertFalse(self.started["c"].is_set())
        self.jobs.configure(3)
        self.assertTrue(self.started["c"].wait(2))
        self.jobs.configure(1)
        self.finish["b"].set()
        self.finish["a"].set()
        with self.jobs.changed:
            self.assertTrue(self.jobs.changed.wait_for(lambda: self.jobs.active == {"c"}, 2))
        self.assertFalse(self.started["d"].is_set())
        self.finish["c"].set()
        self.assertTrue(self.started["d"].wait(2))

    def test_memory_retry_unknown_cancel_and_sync(self):
        self.jobs.configure(3)
        self.memory = 3 * GIB
        first = self.submit("a")
        self.assertIn("memory", first["reason"])
        self.assertEqual(self.jobs.status("a")["elapsed_s"], 0)
        with self.assertRaises(StateError):
            self.jobs.submit("c", "build", lambda: 1, synchronous=True)
        self.memory = 4 * GIB
        self.assertTrue(self.started["a"].wait(2))
        with self.assertRaises(StateError):
            self.jobs.cancel("a", first["id"])
        second = self.submit("b")
        self.assertIn("memory", second["reason"])
        self.jobs.cancel("b", second["id"])
        self.memory = None
        self.assertIn("unknown", self.submit("c")["reason"])
        self.finish["a"].set()
        self.assertTrue(self.started["c"].wait(2))
        self.assertFalse(self.started["b"].is_set())

    def test_worker_and_start_failures_release_slots(self):
        with patch("threading.Thread.start", side_effect=RuntimeError("cannot start")), self.assertRaises(StateError):
            self.submit("a")
        self.store.add_event.side_effect = OSError()
        self.store.runs.side_effect = OSError()
        self.jobs.submit("a", "dispatch", Mock(side_effect=ValueError("worker failed")))
        self.submit("b")
        self.assertTrue(self.started["b"].wait(2))
        self.assertEqual(self.jobs.status("a")["error"], "worker failed")
