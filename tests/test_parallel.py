"""Pair integration with disposable generated mods, real SQLite and scripted providers."""
import json
import threading
from unittest import skipUnless
from unittest.mock import patch

from mod_orchestra import activity, design_bridge, dispatch, fabric, model3d, model_storage, modmap, parallel
from mod_orchestra.job_queue import JobQueue
from mod_orchestra.provider import AgentProvider, RunResult
from mod_orchestra.state import StateError
from test_design_bridge import DESIGN, FINISH
from test_sprite_dispatch import FIRST, SpriteProject, designer


JAVA = "src/main/java/com/x/gems/Jump.java"


class Workers(AgentProvider):
    name = "fake"

    def __init__(self, during=None):
        self.barrier = threading.Barrier(2, timeout=10)
        self.workspaces = {}
        self.during = during

    def run(self, envelope, log):
        self.workspaces[envelope.role] = envelope.workspace
        self.barrier.wait()
        if self.during:
            self.during(envelope)
        tid = envelope.task_id
        if envelope.role == "coder":
            path = envelope.workspace / JAVA
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("package com.x.gems; final class Jump {}")
            return designer(tid, None, changed_files=[JAVA], scope="jump").run(envelope, log)
        if ":ITEM3D:" in tid:
            envelope.design_request = {"task": tid}
            replies = iter([DESIGN, FINISH])

            def respond(prompt, path):
                return RunResult(0, .1, path, json.dumps(next(replies)), cost_usd=0.0)
            return design_bridge.run_design(envelope, respond, log)
        return designer(tid, FIRST).run(envelope, log)


class Parallel(SpriteProject):
    def setUp(self):
        super().setUp()
        self.code = modmap.request_feature(self.store, "gems", title="Double jump",
                                           description="Jump again midair", acceptance=["jump twice"])["task"]
        self.original = self.icon.read_bytes()
        self.manifest = self.ws / ".mod-orchestra/generation-manifest.json"
        self.before = self.manifest.read_bytes()
        self.stop = threading.Event()

    def pair(self, during=None, guard=lambda local, publishing=False: None):
        tasks = {t["id"]: t for t in self.store.tasks("gems")}
        provider = Workers(during)
        results = parallel.run_pair(self.store, "gems", tasks[self.code], tasks[self.task], provider,
                                    guard=guard, stop=self.stop)
        self.assertEqual(set(provider.workspaces), {"coder", "designer"}, results)
        self.assertEqual(len(set(provider.workspaces.values())), 2)
        for path in provider.workspaces.values():
            self.assertNotEqual(path, self.ws)
            self.assertFalse(path.exists())
        self.assertFalse(any(t["lease_owner"] for t in self.store.tasks("gems")))
        self.assertEqual([r["state"] for r in self.store.runs("gems")], [r["task_state"] for r in results])
        return results

    def unchanged(self, results):
        self.assertEqual([r["task_state"] for r in results], ["FAILED", "FAILED"], results)
        self.assertEqual(self.manifest.read_bytes(), self.before)
        self.assertEqual(self.icon.read_bytes(), self.original)
        self.assertFalse((self.ws / JAVA).exists())

    def test_overlapping_workers_publish_distinct_files_with_separate_evidence(self):
        def inspect(env):
            active = [r for r in self.store.runs("gems") if r["state"] == "RUNNING"]
            self.assertEqual({r["role"] for r in active}, {"coder", "designer"})
            self.assertFalse((self.ws / JAVA).exists())
            self.assertEqual(self.icon.read_bytes(), self.original)
        results = self.pair(inspect)
        self.assertEqual([r["task_state"] for r in results], ["DONE", "DONE"], results)
        self.assertNotEqual(self.icon.read_bytes(), self.original)
        self.assertTrue((self.ws / JAVA).is_file())
        self.assertEqual(results[0]["handoff"]["changed_files"], [JAVA])
        self.assertEqual(results[1]["handoff"]["changed_files"], [self.icon.relative_to(self.ws).as_posix()])
        self.assertEqual(fabric.validate_generated(self.ws)["status"], "PASS")
        self.assertEqual(len({r["log"] for r in results}), 2)

    def test_autopilot_uses_a_real_second_slot_and_reports_both_workers(self):
        queue = JobQueue(self.store, probe=lambda: 8 * 1024 ** 3)
        self.addCleanup(queue.close)
        queue.configure(2)

        def inspect(env):
            live, _ = queue.activity()
            self.assertTrue(activity.running_now(self.store, live)["gems"]["paired"])
            self.assertTrue(queue.status("gems")["pair_reserved"])
            with queue.extra_slot("gems") as granted:
                self.assertFalse(granted)
        workers = Workers(inspect)

        def run():
            return dispatch.orchestrate(self.store, "gems", max_runs=2, provider=workers,
                                        extra_slot=lambda: queue.extra_slot("gems"))

        with patch.object(dispatch, "provider_from_env", return_value=workers):
            result = queue.submit("gems", "orchestrate", run, synchronous=True)
        self.assertEqual([r["task_state"] for r in result["runs"]], ["DONE", "DONE"], result)
        self.assertFalse(queue.busy("gems"))
        self.assertFalse(queue.status("gems")["pair_reserved"])
        self.assertEqual(fabric.validate_generated(self.ws)["status"], "PASS")

    @skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_real_blockbench_export_alongside_java(self):
        self.task = model3d.request_item3d(self.store, "gems", "gem", "")["task"]
        results = self.pair()
        self.assertEqual([r["task_state"] for r in results], ["DONE", "DONE"], results)
        self.assertTrue((self.ws / JAVA).is_file())
        self.assertEqual(model3d.validate_item3d(self.ws, "gem")["cubes"], 1)
        self.assertEqual(fabric.validate_generated(self.ws)["status"], "PASS")

    def test_worker_error_preserves_valid_sibling(self):
        def fail(env):
            if env.role == "designer":
                raise RuntimeError("simulated interruption")
        results = self.pair(fail)
        self.assertEqual([r["task_state"] for r in results], ["DONE", "FAILED"], results)
        self.assertEqual(self.icon.read_bytes(), self.original)
        self.assertTrue((self.ws / JAVA).exists())
        self.assertEqual(fabric.validate_generated(self.ws)["status"], "PASS")

    def test_undeclared_write_to_same_asset_blocks_both(self):
        def conflict(env):
            if env.role == "coder":
                path = env.workspace / self.icon.relative_to(self.ws)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"conflict")
        self.unchanged(self.pair(conflict))

    def test_question_preserved_without_accepting_partial_work(self):
        worker = Workers.run
        def ask(workers, env, log):
            result = worker(workers, env, log)
            if env.role == "coder":
                result.handoff.update(status="WAITING_USER", needs_user=["Which key?"])
            return result

        with patch.object(Workers, "run", ask):
            results = self.pair()
        self.assertEqual([r["task_state"] for r in results], ["WAITING_USER", "DONE"], results)
        self.assertEqual(self.store.runs("gems")[0]["handoff"]["changed_files"], [])
        self.assertFalse((self.ws / JAVA).exists())
        self.assertNotEqual(self.icon.read_bytes(), self.original)
        dispatch.answer_task(self.store, self.code, "Space")
        self.assertIn("Which key?", self.store.task_instructions(self.code))
        self.assertEqual(self.store.lease_info(self.code)["state"], "READY")
        self.assertEqual(self.store.lease_info(self.task)["state"], "DONE")

    def test_late_external_edit_to_derived_target_rolls_back_code(self):
        apply = dispatch.apply_outcome
        def external_save(store, pid, task, *args):
            result = apply(store, pid, task, *args)
            if task["role"] == "coder":
                self.icon.write_bytes(b"preserve my new icon")
            return result

        with patch.object(dispatch, "apply_outcome", external_save):
            results = self.pair()
        self.assertEqual([r["task_state"] for r in results], ["FAILED", "FAILED"], results)
        self.assertEqual(self.icon.read_bytes(), b"preserve my new icon")
        self.assertEqual(self.manifest.read_bytes(), self.before)
        self.assertFalse((self.ws / JAVA).exists())

    def test_stop_discards_both_and_releases_leases(self):
        self.unchanged(self.pair(lambda env: self.stop.set()))

    def test_conflicting_animation_contract_stops_publication(self):
        worker = Workers.run
        def claim(workers, env, log):
            result = worker(workers, env, log)
            if env.role == "coder":
                result.handoff["geo_items"] = ["gem"]
            return result
        with patch.object(Workers, "run", claim):
            results = self.pair()
        self.unchanged(results)
        self.assertIn("same assets", results[0]["error"])

    def test_external_edit_during_run_survives(self):
        file = self.ws / "build.gradle"
        def change(env):
            if env.role == "coder":
                file.write_text("// preserve")
        self.unchanged(self.pair(change))
        self.assertEqual(file.read_text(), "// preserve")

    def test_release_during_work_cannot_overwrite_new_assignment(self):
        def release(env):
            if env.role == "coder":
                self.store.force_release(self.code, "changed my mind")
        self.unchanged(self.pair(release))
        self.assertEqual(self.store.lease_info(self.code)["state"], "READY")

    def test_late_verification_error_restores_manifest_java_and_pixels(self):
        original = model_storage.verify_installation
        contract = self.ws / ".mod-orchestra/animation-events.json"
        worker = Workers.run
        def declare(workers, env, log):
            result = worker(workers, env, log)
            if env.role == "coder":
                result.handoff["geo_items"] = ["new_staff"]
            return result

        def fail():
            original()
            if (self.ws / JAVA).exists() and self.icon.read_bytes() != self.original:
                self.assertTrue(contract.exists())
                raise StateError("simulated verification error")
        with patch.object(model_storage, "verify_installation", fail), patch.object(Workers, "run", declare):
            results = self.pair()
        self.unchanged(results)
        self.assertFalse(contract.exists())
        self.assertIn("simulated verification error", results[0]["error"])

    def test_revoked_permission_before_claim_creates_no_runs(self):
        def stale(local, publishing=False):
            raise StateError("stale approval")
        with self.assertRaisesRegex(StateError, "stale approval"):
            self.pair(guard=stale)
        self.assertEqual(self.store.runs("gems"), [])
