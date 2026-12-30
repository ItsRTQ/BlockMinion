"""The scheduler uses real plan approvals and tasks. No CLI, build or game launch."""
from contextlib import nullcontext
from threading import Barrier, Event
from unittest import skipUnless
from unittest.mock import patch

from mod_orchestra import chat, design_bridge, dispatch, fabric, model3d, models, modmap, pairing, parallel, plan_run
from mod_orchestra.conversation import ConversationTransaction
from mod_orchestra.state import StateError
from mod_orchestra.provider import FakeProvider

import test_item3d
import test_parallel
import test_plan_run

PID = "m_mod"
ART = {"action": "make_3d", "kind": "item", "target": "moon_sword", "text": "A silver blade"}
CODE = {"action": "feature", "title": "Double jump", "text": "Jump twice", "acceptance": ["Jump again in midair"]}


class Scheduling(test_item3d.Base):
    propose = test_plan_run.PlanRun.propose
    review = test_plan_run.PlanRun.review
    prepare = test_plan_run.PlanRun.prepare

    def setUp(self):
        super().setUp()
        self.store.set_global("minion_limit", 2)
        self.provider = FakeProvider("")
        self.enterContext(patch.object(dispatch, "provider_from_env", lambda: self.provider))
        self.paired = self.enterContext(patch.object(parallel, "run_pair", side_effect=self.work))
        self.serial = self.enterContext(patch.object(plan_run, "dispatch", side_effect=self.single))
        self.slot = lambda: nullcontext(True)
        self.costs = [0.20, 0.30]

    def single(self, store, pid, *, task_id, provider, **kwargs):
        role = next(t["role"] for t in store.tasks(pid) if t["id"] == task_id)
        lease = store.claim(task_id, "test")
        self.assertTrue(store.finish(task_id, "test", lease["version"], [{"kind": "test", "value": "stub"}]))
        store.refresh_ready(pid)
        return dict(task=task_id, role=role, task_state="DONE", cost_usd=0.1, cost_unknown=False, plan_follow_ups=[])

    def work(self, store, pid, coder, designer, provider, *, guard, stop=None):
        guard(store)
        self.assertEqual([coder["role"], designer["role"]], ["coder", "designer"])
        return [self.single(store, pid, task_id=t["id"], provider=provider)
                | dict(cost_usd=cost, cost_unknown=cost is None)
                for t, cost in zip((coder, designer), self.costs)]

    def execute(self, steps, *, threshold=5, stop=None):
        self.propose(steps)
        args = self.prepare(self.review() | {"max_cost_usd": threshold})
        return plan_run.run(self.store, PID, *args, extra_slot=self.slot, stop=stop)

    def test_group_barriers_and_explicit_edges(self):
        steps = [dict(CODE, step=2), dict(ART, step=5), dict(CODE, step=7, after=[2]), dict(CODE, step=9)]
        pairs = pairing.candidates(steps)
        self.assertEqual(pairs, [[2, 5]])
        self.assertEqual([s["after"] for s in chat.in_order(steps, pairs)], [[], [], [2, 5], [7]])
        self.assertFalse(pairing.candidates([CODE, dict(ART, after=[1])]))
        self.assertFalse(pairing.candidates([ART, dict(CODE, reuse_base=1)]))

    def test_pair_and_serial_successor_are_both_counted(self):
        out = self.execute([ART, CODE, *test_plan_run.changes(1)])
        self.assertEqual([r["role"] for r in out["runs"]], ["coder", "designer", "coder"])
        self.assertEqual(out["total_cost_usd"], 0.60)
        self.assertEqual(out["stopped_because"], "Plan complete.")
        self.paired.assert_called_once()

    def test_exhausted_threshold_pauses_before_successor(self):
        out = self.execute([CODE, ART, *test_plan_run.changes(1)], threshold=0.50)
        self.assertEqual(len(out["runs"]), 2)
        self.assertIn("limit", out["stopped_because"])
        self.serial.assert_not_called()

    def test_unknown_price_is_counted_and_stops_plan(self):
        self.costs[0] = None
        out = self.execute([CODE, ART, *test_plan_run.changes(1)])
        self.assertEqual(len(out["runs"]), 2)
        self.assertIsNone(out["total_cost_usd"])
        self.assertTrue(out["cost_unknown"])
        self.serial.assert_not_called()

    def test_failed_designer_does_not_repeat_either_worker(self):
        def fail(*args, **kwargs):
            results = self.work(*args, **kwargs)
            results[1]["task_state"] = "FAILED"
            return results
        self.paired.side_effect = fail
        out = self.execute([ART, CODE, *test_plan_run.changes(1)])
        self.assertIn("Step 1 needs review", out["stopped_because"])
        self.assertEqual(len(out["runs"]), 2)
        self.serial.assert_not_called()

    def test_stop_prevents_serial_fallback(self):
        stop = Event()
        stop.set()
        out = self.execute([CODE, ART], stop=stop)
        self.assertIn("paused", out["stopped_because"])
        self.assertFalse(out["runs"])
        self.paired.assert_not_called()
        self.serial.assert_not_called()

    def test_one_slot_remaining_keeps_plan_order(self):
        with patch.object(plan_run, "MAX_CALLS", 1):
            out = self.execute([ART, CODE])
        self.assertEqual([r["role"] for r in out["runs"]], ["designer"])
        self.paired.assert_not_called()

    def test_unavailable_capacity_falls_back_in_order(self):
        self.slot = lambda: nullcontext(False)
        out = self.execute([ART, CODE])
        self.assertEqual([r["role"] for r in out["runs"]], ["designer", "coder"])
        self.paired.assert_not_called()

    def test_stale_minion_limit_invalidates_review(self):
        self.propose([CODE, ART])
        review = self.review()
        self.store.set_global("minion_limit", 1)
        with self.assertRaises(StateError):
            self.prepare(review)
        self.execute_from_current()
        self.paired.assert_not_called()

    def execute_from_current(self):
        return plan_run.run(self.store, PID, *self.prepare(self.review()), extra_slot=self.slot)

    def test_indirect_dependency_stays_serial_at_store_level(self):
        self.propose([dict(CODE, derived_from=["moon_gem"]), ART])
        plan = self.prepare(self.review())[0]
        self.assertFalse(plan["launched"].get("pairs"))
        self.assertEqual(chat.progress(self.store, PID, plan)["steps"][1]["waiting_for"], [1])

    def test_known_unsupported_scope_and_ambiguous_tasks_use_serial_dispatch(self):
        self.task()
        art = self.tasks("ITEM3D")[0]
        for i, request in enumerate(("Register a new wand", "Add a new item", "Change the texture",
                                     "Update the model", "Add Fabric hooks", "Usa un mixin", "Cambiar textura")):
            with self.subTest(request=request):
                task = modmap.request_feature(self.store, PID, title=f"Spell {i}", description=request,
                                              acceptance=["Consumes mana"])["task"]
                coder = next(t for t in self.tasks("FEATURE") if t["id"] == task)
                self.assertFalse(pairing.independent(self.store, PID, coder, art))
        for request, expected in [("Make it better", False), ("Increase health and change the texture", False),
                                  ("Increase health", True)]:
            with self.subTest(request=request):
                task = modmap.request_change(self.store, PID, "moon_beast", request)["task"]
                coder = next(t for t in self.tasks("CHANGE") if t["id"] == task)
                self.assertEqual(pairing.independent(self.store, PID, coder, art), expected)

    def test_redesign_and_change_to_same_target_stay_serial(self):
        self.execute([{"action": "change", "card": "moon_sword", "text": "Sharpen it"}, ART])
        self.paired.assert_not_called()
        self.execute([CODE, ART])
        self.paired.assert_not_called()

    def test_autopilot_can_paint_during_independent_coding(self):
        modmap.request_feature(self.store, PID, title="Dash", description="Dash quickly", acceptance=["Dash"])
        models.request_sprites(self.store, PID, ["moon_gem"])
        out = dispatch.orchestrate(self.store, PID, max_runs=2, provider=self.provider, extra_slot=self.slot)
        self.assertEqual(len(out["runs"]), 2)
        self.assertEqual(out["total_cost_usd"], 0.50)
        self.paired.assert_called_once()

    def test_autopilot_does_not_borrow_reviewed_steps(self):
        self.propose([CODE, ART])
        self.prepare(self.review())
        first = dispatch.pick_task(self.store, PID, None)
        self.assertIsNone(pairing.autonomous_pair(self.store, PID, first))

    def test_autopilot_expiry_and_lower_limit_only_affect_new_calls(self):
        modmap.request_feature(self.store, PID, title="Dash", description="Dash quickly", acceptance=["Dash"])
        models.request_sprites(self.store, PID, ["moon_gem"])
        with patch.object(dispatch, "time") as clock:
            clock.monotonic.return_value = 1

            def finish(*args, guard, **kwargs):
                results = self.work(*args, guard=guard, **kwargs)
                self.store.set_global("minion_limit", 1)
                clock.monotonic.return_value = 5
                guard(self.store, publishing=True)
                return results

            self.paired.side_effect = finish
            out = dispatch.orchestrate(self.store, PID, max_seconds=4, provider=self.provider, extra_slot=self.slot)
        self.assertEqual(len(out["runs"]), 2)
        self.assertIn("max_seconds", out["stopped_because"])

    def test_guard_detects_provider_change_before_publication(self):
        def changed(store, pid, *args, guard, **kwargs):
            store.set_global("provider", "antigravity-cli")
            guard(store)
            self.fail("stale provider accepted")
        self.paired.side_effect = changed
        out = self.execute([CODE, ART])
        self.assertIn("provider", out["stopped_because"])
        self.assertFalse(out["runs"])
        self.serial.assert_not_called()


@skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
class LaunchedPair(test_parallel.SpriteProject):
    def setUp(self):
        super().setUp()
        self.store.set_global("minion_limit", 2)
        self.workers = test_parallel.Workers()
        self.provider = FakeProvider("")
        self.provider.run = self.workers.run
        self.enterContext(patch.object(dispatch, "provider_from_env", lambda: self.provider))
        self.steps = [CODE, dict(ART, target="gem", text="Give it a crystalline shape")]

    def execute(self, resume=False):
        if not resume:
            chat.receive(self.store, "gems", "gems:CHAT:1", {"reply": "Ready", "plan": {"steps": self.steps}})
        plan = chat.view(self.store, "gems")["plan"]
        payload = {"turn": plan["turn"], "automatic": True, "provider": "fake",
                   "plan_revision": (plan.get("launch") or {}).get("revision"),
                   "run_revision": plan["run"]["revision"], "max_runs": plan["run"]["max_runs"],
                   "max_cost_usd": 5}
        with self.store.tx() as connection:
            local = ConversationTransaction(self.store, connection)
            args = plan_run.prepare(local, "gems", payload, resume=resume)
        self.assertEqual(args[0]["launched"].get("pairs"), [[1, 2]])
        return plan_run.run(self.store, "gems", *args, extra_slot=lambda: nullcontext(True))

    def assert_completion_order(self):
        messages = self.store.chat_messages("gems")
        notes = [(m.get("meta") or {}).get("plan_note") for m in messages]
        self.assertEqual([n for n in notes if n], ["done:1", "done:2", "all"])
        self.assertEqual(messages[-1]["meta"]["plan_state"], "all_done")

    def test_automatic_plan_overlaps_code_and_local_blockbench(self):
        out = self.execute()
        self.assertEqual([r["task_state"] for r in out["runs"]], ["DONE", "DONE"], out)
        self.assertEqual(out["stopped_because"], "Plan complete.")
        self.assert_completion_order()
        self.assertEqual(model3d.validate_item3d(self.ws, "gem")["cubes"], 1)
        self.assertTrue((self.ws / test_parallel.JAVA).exists())
        self.assertEqual(fabric.validate_generated(self.ws)["status"], "PASS")

    def test_lower_limit_keeps_inflight_work(self):
        self.steps.reverse()  # designer first, even though publication starts with code
        def lower(envelope):
            if envelope.role == "coder":
                self.store.set_global("minion_limit", 1)
        self.workers.during = lower
        out = self.execute()
        self.assertEqual([r["task_state"] for r in out["runs"]], ["DONE", "DONE"], out)
        self.assertEqual(out["stopped_because"], "Plan complete.")
        self.assert_completion_order()

    def test_elapsed_deadline_publishes_both_but_does_not_start_next_step(self):
        self.steps.append({"action": "change", "card": "gem", "text": "Adjust the gem"})
        with patch.object(plan_run, "time") as clock:
            clock.monotonic.return_value = 1

            def advance(envelope):
                clock.monotonic.return_value = 1 + plan_run.MAX_SECONDS

            self.workers.during = advance
            out = self.execute()
        self.assertEqual([r["task_state"] for r in out["runs"]], ["DONE", "DONE"], out)
        self.assertIn("limit", out["stopped_because"])

    def test_manual_retry_and_resume_do_not_repeat_installed_art(self):
        def reject_code(envelope):
            if envelope.role == "coder":
                raise RuntimeError("simulated coder interruption")
        self.workers.during = reject_code
        out = self.execute()
        self.assertEqual([r["task_state"] for r in out["runs"]], ["FAILED", "DONE"], out)
        self.assertEqual(model3d.validate_item3d(self.ws, "gem")["cubes"], 1)
        self.assertFalse((self.ws / test_parallel.JAVA).exists())
        self.store.requeue(out["runs"][0]["task"], "Explicit creator retry")
        self.workers.during = None
        self.workers.barrier = Barrier(1)
        resumed = self.execute(resume=True)
        self.assertEqual([r["role"] for r in resumed["runs"]], ["coder"])
        self.assertEqual(resumed["stopped_because"], "Plan complete.")
        self.assertEqual(len(self.store.events_of("gems", "ITEM3D_INSTALLED")), 1)
        self.assertTrue((self.ws / test_parallel.JAVA).exists())
        self.assertEqual(fabric.validate_generated(self.ws)["status"], "PASS")
