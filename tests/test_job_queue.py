import json
import threading
import unittest
from unittest.mock import Mock, patch

from mod_orchestra.activity import snapshot
from mod_orchestra.job_queue import JobQueue, GIB, available_memory
from mod_orchestra.state import StateError


class TestQueue(unittest.TestCase):
    def setUp(self):
        self.store = Mock()
        self.store.runs.return_value = []
        self.store.projects.return_value = [{'id': p} for p in 'abcd']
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

    def test_save_errors_and_invalid_preferences_leave_limit_unchanged(self):
        for value in [True, None, "2", 2.0, 0, 4]:
            with self.assertRaises(ValueError):
                self.jobs.configure(value)
            self.store.get_global.return_value = value
            self.assertEqual(JobQueue(self.store).limit, 1)
        self.store.set_global.assert_not_called()
        self.store.set_global.side_effect = OSError()
        with self.assertRaises(OSError):
            self.jobs.configure(2)
        self.assertEqual(self.jobs.limit, 1)

    def test_cancelled_waiter_cannot_run_or_release_its_replacement(self):
        self.memory = 0
        stale = self.submit("a")
        self.jobs.cancel("a", stale["id"])
        current = self.jobs.submit("a", "dispatch", lambda: {"task_state": "DONE"})
        self.assertNotEqual(stale["id"], current["id"])
        with self.assertRaises(StateError):
            self.jobs.cancel("a", stale["id"])
        self.assertTrue(self.jobs.busy("a"))
        self.memory = 8 * GIB
        self.drain()
        self.assertFalse(self.started["a"].is_set())
        self.assertEqual(self.jobs.status("a")["id"], current["id"])
        self.assertEqual([e["id"] for e in self.jobs.activity()[1]], [current["id"]])
        self.jobs.forget("a")
        self.assertIsNone(self.jobs.status("a"))
        self.assertEqual(self.jobs.activity()[1], [])

    def test_queue_reasons_id_and_elapsed_exclude_waiting(self):
        self.submit("a")
        second = self.submit("b")
        self.assertIsNone(second["started_at"])
        self.assertEqual((second["reason_code"], second["position"]), ("slot", 1))
        third = self.submit("c")
        live = snapshot(self.store, *self.jobs.activity())["projects"]
        self.assertTrue(live["a"]["running"])
        self.assertEqual(live["b"]["id"], second["id"])
        self.assertFalse(live["b"]["running"])
        self.assertTrue(live["c"]["queued"])
        self.assertEqual((live["c"]["reason_code"], live["c"]["position"]), ("fifo", 2))
        self.assertEqual(live["c"]["elapsed_s"], 0)
        self.jobs.cancel("b", second["id"])
        self.assertEqual(self.jobs.status("c")["position"], 1)
        self.finish["a"].set()
        self.assertTrue(self.started["c"].wait(2))
        running = self.jobs.status("c")
        self.assertEqual(running["id"], third["id"])
        self.assertIsNotNone(running["started_at"])
        self.assertIsNone(running["reason"])
        self.assertFalse(running["queued"])

    def test_active_bounded_stop_is_distinct_from_cancel_and_hides_internal_controls(self):
        self.submit("a")
        stop = threading.Event()
        queued = self.jobs.submit("b", "orchestrate", lambda: self.finish["b"].wait(5),
                                  stop=stop, run_revision="reviewed")
        with self.assertRaises(StateError):
            self.jobs.stop("b", "reviewed")
        with self.assertRaises(StateError):
            self.jobs.forget("b")
        self.jobs.configure(2)
        with self.jobs.changed:
            self.assertTrue(self.jobs.changed.wait_for(lambda: "b" in self.jobs.active, 2))
        with self.assertRaises(StateError):
            self.jobs.stop("b", "changed")
        with self.assertRaises(StateError):
            self.jobs.cancel("b", queued["id"])
        self.assertFalse(stop.is_set())
        self.assertTrue(self.jobs.stop("b", "reviewed")["stop_requested"])
        self.assertTrue(stop.is_set())
        status = self.jobs.status("b")
        self.assertTrue(status["stop_requested"])
        self.assertEqual(status["run_revision"], "reviewed")
        json.dumps([status, self.jobs.activity()])
        self.drain()
        with self.assertRaises(StateError):
            self.jobs.stop("b", "reviewed")

    def test_cannot_defer_synchronous_builds_or_replay_after_shutdown(self):
        self.submit("a")
        with self.assertRaises(StateError):
            self.jobs.submit("c", "build", self.started["c"].set, synchronous=True)
        self.assertFalse(self.jobs.busy("c"))
        self.assertTrue(self.submit("b")["queued"])
        self.jobs.close()
        self.assertIsNone(self.jobs.status("b"))
        with self.assertRaises(StateError):
            self.submit("d")
        self.drain()
        self.assertFalse(any(self.started[p].is_set() for p in "bcd"))

    def test_sync_results_and_async_errors_are_redacted_and_release_capacity(self):
        secret = "secret=example1234"
        result = self.jobs.submit("a", "build", lambda: {"message": secret}, synchronous=True)
        self.assertNotIn(secret, result["message"])
        with self.assertRaises(ValueError):
            self.jobs.submit("a", "build", Mock(side_effect=ValueError(secret)), synchronous=True)
        self.jobs.submit("b", "run-client", Mock(side_effect=ValueError(secret)))
        self.drain()
        self.assertEqual(self.jobs.status("b")["reason"], "CLIENT_FAILED")
        self.assertNotIn(secret, json.dumps([self.jobs.status("b"), self.jobs.activity()]))
        self.assertNotIn(secret, str(self.store.add_event.call_args_list))

    def test_probe_failure_allows_one_project_and_releases_next(self):
        self.jobs.probe = Mock(side_effect=OSError("memory unavailable"))
        self.jobs.configure(3)
        self.assertTrue(self.submit("a")["started"])
        self.assertEqual(self.submit("b")["reason_code"], "unknown")
        self.finish["a"].set()
        self.assertTrue(self.started["b"].wait(2))

    def test_linux_probe_uses_available_not_free_or_swap(self):
        with patch("sys.platform", "linux"), patch("pathlib.Path.read_text", return_value=(
                "MemFree: 1 kB\nMemAvailable: 512 kB\nSwapFree: 1024 kB\n")):
            self.assertEqual(available_memory(), 512 * 1024)
