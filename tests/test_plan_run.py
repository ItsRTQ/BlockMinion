"""User-started batches use the real controller with local, scripted worker handoffs."""
from unittest.mock import patch

from mod_orchestra import ask, chat, dispatch, feedback, modeledit, plan_run, playable_sample
from mod_orchestra.conversation import ConversationTransaction
from mod_orchestra.provider import FakeProvider
from mod_orchestra.state import StateError, Store
from mod_orchestra.validation import InputError

import test_item3d as models
from test_art_requests import handoff

PID = "m_mod"


def changes(n):
    return [{"action": "change", "card": "moon_gem", "text": f"gem detail {i}"} for i in range(n)]


class PlanRun(models.Base):
    def setUp(self):
        super().setUp()
        self.provider = FakeProvider("")
        self.enterContext(patch.object(dispatch, "provider_from_env", lambda: self.provider))
        self.cost = 0.10
        self.status = "DONE"
        self.provider.run = self.worker

    def worker(self, envelope, log):
        task = envelope.task_id
        if ":PROJ3D:" in task:
            models.Projectile.deliver_p(self)
            self.provider.reply = models.handoff(task)
        else:
            self.provider.reply = handoff(task, card=False, status=self.status)
        result = FakeProvider.run(self.provider, envelope, log)
        result.cost_usd = self.cost
        return result

    def propose(self, steps):
        chat.receive(self.store, PID, "m_mod:CHAT:1", {"reply": "Review this", "plan": {"steps": steps}})

    def review(self):
        plan = chat.view(self.store, PID)["plan"]
        return {"turn": plan["turn"], "automatic": True, "provider": "fake",
                "plan_revision": (plan.get("launch") or {}).get("revision"),
                "run_revision": plan["run"]["revision"], "max_runs": plan["run"]["max_runs"], "max_cost_usd": 5}

    def prepare(self, payload, resume=False):
        with self.store.tx() as con:
            return plan_run.prepare(ConversationTransaction(self.store, con), PID, payload, resume=resume)

    def execute(self, payload, resume=False):
        return plan_run.run(self.store, PID, *self.prepare(payload, resume))

    def sample(self):
        return chat.view(self.store, PID)["sample"]

    def choose(self, action, **fields):
        return playable_sample.decide(self.store, PID, {"action": action, "revision": self.sample()["revision"], **fields})

    def test_free_text_sample_preference_follows_creator_and_selected_plan(self):
        first = ("Add five Ovis weapons. I want to test the Ovis Dagger first as a playable sample "
                 "before implementing the remaining weapons.")
        self.store.chat_add(PID, "user", first)
        chat.receive(self.store, PID, "question", {"reply": "Which material?"})
        self.store.chat_add(PID, "user", "Use Ovis Ingots.")
        self.propose(changes(6))
        self.store = Store(self.db)
        self.assertTrue(self.sample()["recommended"])
        self.assertTrue(self.sample()["sample_first"])
        self.choose("split", through=2)
        self.choose("restore")
        self.assertTrue(self.sample()["recommended"])

        def revise(text, decision="replace"):
            self.store.chat_add(PID, "user", text)
            chat.receive(self.store, PID, "updated", {"reply": "Try a sample first",
                         "plan": {"steps": changes(6), "sample_first": True}})
            review = chat.view(self.store, PID)["review"]
            chat.review_decision(self.store, PID, {"decision": decision, "revision": review["revision"]})

        revise("Make it blue.")
        self.assertTrue(self.sample()["recommended"])
        revise("Skip the sample.", "keep")
        self.assertTrue(self.sample()["recommended"])
        revise("I don't want to test the dagger first.")
        self.assertFalse(self.sample()["recommended"])
        revise("Quiero probar la daga primero.")
        self.assertTrue(self.sample()["recommended"])
        revise("Sin muestra jugable, por favor.")
        self.assertFalse(self.sample()["recommended"])
        self.assertIsNone(chat.current_plan(self.store, PID)["launched"])
        self.assertEqual(self.provider.envelopes, [])

    def test_legacy_sample_request_is_bound_to_original_proposal(self):
        self.store.chat_add(PID, "user", "Primero quiero probar el escudo.")
        self.propose(changes(3))
        legacy = chat.current_plan(self.store, PID)
        self.assertTrue(legacy.pop("sample_first"))
        self.store.set_setting(PID, chat.PLAN_KEY, legacy)
        self.store.chat_add(PID, "user", "Skip the sample.")
        self.assertTrue(self.sample()["recommended"])
        self.choose("split", through=1)
        self.choose("restore")
        self.assertTrue(self.sample()["recommended"])
        chat.discard(self.store, PID)
        self.store.chat_add(PID, "user", "Change the sword.")
        chat.receive(self.store, PID, "new", {"reply": "Try a sample first",
                     "plan": {"steps": changes(3), "sample_first": True}})
        self.assertFalse(self.sample()["recommended"])

    def test_declined_sample_does_not_get_promoted_even_for_long_plan(self):
        self.store.chat_add(PID, "user", "Do not create a playable sample first.")
        self.propose(changes(9))
        self.assertFalse(self.sample()["recommended"])
        self.assertTrue(self.sample()["options"])

    def test_sample_preference_ignores_questions_and_unrelated_testing(self):
        for text, expected in (
            ("Can we start with a sample?", True),
            ("Dame una pequeña muestra de las armas.", True),
            ("What is a playable sample?", None),
            ("¿Qué es una muestra jugable?", None),
            ("Test the first-person camera.", None),
            ("I want a playable sample. Actually, skip the sample.", False),
            ("No quiero probar la daga primero.", False),
        ):
            with self.subTest(text=text):
                self.assertIs(playable_sample._intent([{"role": "user", "text": text, "meta": {}}]), expected)

    def test_sample_only_queues_reviewed_work_then_requires_a_current_build_and_a_fresh_launch(self):
        from release_fixture import fake_jdk, synthetic_build
        self.enterContext(fake_jdk())
        steps = changes(9)
        for i, s in enumerate(steps, 1):
            s.update(step=i * 10, after=[(i - 1) * 10] if i > 1 else [])
        chat.receive(self.store, PID, "m_mod:CHAT:1", {"reply": "Try the gem first", "plan": {
            "steps": steps, "outcomes": [
                {"summary": "First experiment", "steps": [10, 20]},
                {"summary": "Full set", "steps": [30, 40, 50, 60, 70, 80, 90]}]}})
        full = self.review()
        sample = self.sample()
        self.assertTrue(sample["recommended"])
        self.assertEqual(sample["options"], [{"through": 2, "summary": "First experiment"}])
        for bad in [1, 3, 9, True, 2.0]:
            with self.assertRaises(InputError):
                self.choose("split", through=bad)
        self.choose("split", through=2)
        self.assertEqual(self.sample()["remaining"], ["Full set"])
        with self.assertRaises(StateError):
            self.prepare(full)
        launch = self.review()
        self.assertEqual(self.sample()["phase"], "selected")
        out = self.execute(launch)
        self.assertEqual(len(out["runs"]), 2)
        self.assertEqual(len([t for t in self.store.tasks(PID) if ":CHANGE:" in t["id"]]), 2)
        self.store = Store(self.db)
        self.assertEqual(self.sample()["phase"], "build")
        self.assertIsNone(chat.receive(self.store, PID, "m_mod:CHAT:2", {
            "reply": "start over", "plan": {"steps": changes(3)}})["plan"])
        with self.assertRaises(StateError):
            self.choose("accept", confirmed=True)
        synthetic_build(self.store, PID)
        self.assertEqual(self.sample()["phase"], "ready")
        with self.assertRaises(InputError):
            self.choose("accept", confirmed=1)
        stale = {"action": "accept", "confirmed": True, "revision": self.sample()["revision"]}
        synthetic_build(self.store, PID)
        with self.assertRaises(StateError):
            playable_sample.decide(self.store, PID, stale)
        self.choose("accept", confirmed=True)
        rest = chat.current_plan(self.store, PID)
        self.assertIsNone(rest["launched"])
        self.assertEqual(len(self.provider.envelopes), 2)
        self.assertEqual([s["text"] for s in rest["steps"]], [s["text"] for s in changes(9)[2:]])
        self.assertEqual(rest["steps"][0]["after"], [])
        self.assertEqual(rest["steps"][1]["after"], [1])
        self.assertEqual(rest["outcomes"][0]["steps"], list(range(1, 8)))
        with self.assertRaises(StateError):
            self.prepare(launch)
        with self.assertRaises(StateError):
            playable_sample.decide(self.store, PID, stale)
        self.assertEqual(len(self.execute(self.review())["runs"]), 7)
        self.assertEqual(len(self.provider.envelopes), 9)

    def test_sample_restore_and_stop_never_queue_held_steps(self):
        self.propose(changes(3))
        selection = {"action": "split", "revision": self.sample()["revision"], "through": 1}
        playable_sample.decide(self.store, PID, selection)
        with self.assertRaises(StateError):
            chat.discard(self.store, PID)
        self.assertIsNone(chat.view(self.store, PID)["editor"])
        self.choose("restore")
        with self.assertRaises(StateError):
            playable_sample.decide(self.store, PID, selection)
        self.assertEqual(len(chat.current_plan(self.store, PID)["steps"]), 3)
        self.choose("split", through=1)
        self.execute(self.review())
        self.choose("stop", confirmed=True)
        self.assertIsNone(self.sample())
        self.assertEqual(len(self.provider.envelopes), 1)
        self.assertEqual(len(chat.current_plan(self.store, PID)["steps"]), 1)
        self.assertNotIn("sample_hold", chat.current_plan(self.store, PID))
        self.propose(changes(2))
        self.assertIsNone(chat.current_plan(self.store, PID)["launched"])

    def test_sample_with_a_skipped_step_cannot_expand(self):
        self.propose(changes(3))
        self.choose("split", through=2)
        self.cost = None
        self.execute(self.review())
        self.assertEqual(self.sample()["phase"], "running")
        with self.assertRaises(StateError):
            self.choose("accept", confirmed=True)
        plan = chat.view(self.store, PID)["plan"]
        chat.skip_step(self.store, PID, 2, revision=plan["skip_revision"])
        self.assertEqual(self.sample()["phase"], "incomplete")
        with self.assertRaises(StateError):
            self.choose("accept", confirmed=True)
        self.choose("stop", confirmed=True)
        self.assertIsNone(self.sample())

    def test_sample_never_splits_research_from_the_work_that_uses_it(self):
        self.propose([{"action": "research", "text": "Investigate moon colors"}, *changes(1),
                      changes(1)[0] | {"references": [1]}, *changes(1)])
        self.assertEqual([o["through"] for o in self.sample()["options"]], [3])
        self.choose("split", through=3)
        self.assertEqual(chat.current_plan(self.store, PID)["steps"][2]["references"], [1])

    def test_nine_steps_including_3d_and_its_new_coder_follow_up_run_in_order(self):
        self.store.add_task(PID, "m_mod:A", "coder", "unrelated work")
        self.store.add_event(PID, "controller", "ART_REQUESTED", {"task": "m_mod:ART:acid_spit", "card": "acid_spit",
            "assets": [{"id": "acid_glob", "kind": "projectile", "path": models.Projectile.SPRITE, "size": [16, 16],
                        "for": ["moon_beast"], "what": "a glob of acid the beast spits"}]})
        self.propose([{"action": "make_3d", "kind": "projectile", "target": "acid_glob", "text": "spiky"}] + changes(8))
        payload = self.review()
        self.assertEqual(self.provider.envelopes, [])
        out = self.execute(payload)
        self.assertEqual(out["stopped_because"], "Plan complete.", out)
        plan = chat.view(self.store, PID)["plan"]
        self.assertEqual((plan["progress"]["done"], plan["progress"]["total"]), (9, 9))
        ids = [t for step in plan["launched"]["applied"] for t in step["tasks"]]
        self.assertEqual(len(ids), 10)
        self.assertIn(":PROJ3D:", ids[0])
        self.assertIn(":PROJ3DWIRE:", ids[1])
        self.assertEqual([e.task_id for e in self.provider.envelopes], ids)
        self.assertNotIn("m_mod:A", ids)
        self.assertNotIn("run", plan)
        self.assertEqual(self.store.approvals(PID), [])
        self.assertFalse(any("press start" in m["text"].lower() for m in self.store.chat_messages(PID)))

    def test_run_limit_and_resume_are_one_use(self):
        self.propose(changes(13))
        launch = self.review()
        result = self.execute(launch)
        self.assertEqual(len(result["runs"]), 12)
        self.assertIn("limit", result["stopped_because"])
        with self.assertRaises(StateError):
            self.prepare(launch)
        resume = self.review()
        approved = self.prepare(resume, resume=True)
        with self.assertRaises(StateError):
            self.prepare(resume, resume=True)
        self.assertEqual(len(plan_run.run(self.store, PID, *approved)["runs"]), 1)

    def test_queued_launch_expires_before_dispatch_and_requires_fresh_resume(self):
        self.propose(changes(2))
        approved = self.prepare(self.review())
        with patch.object(plan_run, "time") as clock:
            clock.monotonic.return_value = plan_run.MAX_SECONDS
            result = plan_run.run(self.store, PID, *approved, consent_started=0)
        self.assertIn("time limit", result["stopped_because"])
        self.assertEqual(result["runs"], [])
        self.assertEqual(self.provider.envelopes, [])
        self.assertEqual(len(self.execute(self.review(), resume=True)["runs"]), 2)

    def test_queued_resume_uses_only_its_remaining_time(self):
        self.propose(changes(3))
        self.cost = 0.5
        self.execute(self.review() | {"max_cost_usd": 0.5})
        approved = self.prepare(self.review(), resume=True)
        with patch.object(plan_run, "time") as clock:
            consent = 100
            clock.monotonic.return_value = consent + plan_run.MAX_SECONDS - 1

            def slow_step(envelope, log):
                clock.monotonic.return_value += 2
                return self.worker(envelope, log)

            self.provider.run = slow_step
            result = plan_run.run(self.store, PID, *approved, consent_started=consent)
        self.assertEqual(len(result["runs"]), 1)
        self.assertEqual(len(self.provider.envelopes), 2)
        self.assertEqual(result["elapsed_s"], 2)
        self.assertIn("time limit", result["stopped_because"])

    def test_exact_decimal_cost_boundary_does_not_authorize_an_eleventh_call(self):
        self.propose(changes(11))
        result = self.execute(self.review() | {"max_cost_usd": 1})
        self.assertEqual(len(self.provider.envelopes), 10)
        self.assertEqual(result["total_cost_usd"], 1.0)
        self.assertIn("limit", result["stopped_because"])
        self.assertEqual(len(self.execute(self.review(), resume=True)["runs"]), 1)

    def test_other_connection_adding_a_task_during_outcome_does_not_authorize_it(self):
        self.propose(changes(2))
        other, apply = Store(self.db), dispatch.apply_outcome
        def concurrent(*args):
            if len(self.provider.envelopes) == 1:
                other.add_task(PID, "m_mod:OTHER", "coder", "not in this plan")
            return apply(*args)
        with patch.object(dispatch, "apply_outcome", side_effect=concurrent):
            result = self.execute(self.review())
        self.assertEqual(result["stopped_because"], "Plan complete.")
        self.assertEqual(len(self.provider.envelopes), 2)
        self.assertTrue(all(":CHANGE:" in e.task_id for e in self.provider.envelopes))
        self.assertEqual(next(t["state"] for t in other.tasks(PID) if t["id"] == "m_mod:OTHER"), "READY")

    def test_clarification_or_replacement_cannot_orphan_a_paused_plan(self):
        from test_creative_scope import CHOICE, provider
        self.propose(changes(2))
        self.cost = None
        self.execute(self.review())
        old = self.review()
        saved = chat.current_plan(self.store, PID)
        task = chat.send(self.store, PID, "What if I add powers?")["task"]
        worker = provider(task, choice=CHOICE, status="DONE", reply="Consider these options.")
        result = dispatch.dispatch(self.store, PID, task_id=task, provider=worker)
        self.assertEqual(result["task_state"], "DONE", result)
        self.assertEqual(self.store.chat_messages(PID)[-1]["meta"]["choice"], CHOICE)
        self.assertEqual(chat.current_plan(self.store, PID), saved)
        with self.assertRaises(StateError):
            self.prepare(old, resume=True)
        for proposal in (None, "invalid", {"steps": changes(3)}):
            response = chat.receive(self.store, PID, "m_mod:CHAT:3", {"plan": proposal, "reply": "Proposal"})
            self.assertIsNone(response["plan"])
            self.assertEqual(chat.current_plan(self.store, PID), saved)
        self.assertIn("still open", response["reply"])
        self.cost = 0.1
        self.assertEqual(self.execute(self.review(), resume=True)["stopped_because"], "Plan complete.")
        self.propose(changes(1))
        self.assertIsNone(chat.current_plan(self.store, PID)["launched"])

    def test_explaining_new_options_after_a_completed_plan_keeps_the_cards(self):
        from test_creative_scope import provider
        self.propose(changes(1))
        self.assertEqual(self.execute(self.review())["stopped_because"], "Plan complete.")
        saved = chat.current_plan(self.store, PID)
        self.assertTrue(saved["launched"])

        def turn(text, **fields):
            task = chat.send(self.store, PID, text)["task"]
            worker = provider(task, status="DONE", **fields)
            dispatch.dispatch(self.store, PID, task_id=task, provider=worker)
            self.assertEqual(chat.current_plan(self.store, PID), saved)
            return self.store.chat_messages(PID)[-1]

        plan = {"steps": [{"action": "feature", "title": "Energy barrier", "text": "Use a cooldown."}]}
        initial = turn("Give my Alien Shield an energy barrier", plan=plan)
        question = initial["meta"]["choice"]["question"]
        explanation = "A cooldown is a wait between uses."
        reply = turn("What does a cooldown mean?", reply=explanation)
        self.assertIn(explanation, reply["text"])
        self.assertEqual(reply["meta"]["choice"]["question"], question)
        premature = turn("How does that work?", plan=plan)
        self.assertEqual(premature["meta"]["choice"]["question"], question)

    def model_step(self):
        helper = self.ws / "models"
        helper.mkdir(exist_ok=True)
        for ext in ("bbmodel", "geo.json", "animation.json", "png"):
            (helper / f"moon_beast.{ext}").write_bytes(b"{}")
        return {"action": "modify_model", "target": "moon_beast", "text": "Add a tail", "scope": "shape"}

    def pause_before_edit(self):
        self.propose(changes(1) + [self.model_step()])
        self.cost = None
        self.execute(self.review())
        self.assertEqual(len(self.provider.envelopes), 1)
        self.assertEqual(self.model_task()["state"], "READY")
        return self.review()

    def model_task(self):
        return next(t for t in self.store.tasks(PID) if t["id"] == "m_mod:MODEL:moon_beast")

    def assert_stale(self, old):
        view = chat.view(self.store, PID)["plan"]
        self.assertNotIn("run", view)
        row = view["progress"]["steps"][1]
        self.assertTrue(row["stale_edit"] and row["can_skip"])
        self.assertIsNone(row["retry"])
        self.assertIn("Skip this step", row["error"])
        with self.assertRaises(StateError):
            self.execute(old, resume=True)
        self.assertEqual(len(self.provider.envelopes), 1)
        return view

    def test_feedback_replacing_the_same_ready_model_cannot_run_or_be_cancelled_by_plan(self):
        old = self.pause_before_edit()
        before = self.model_task()
        feedback.give_model_feedback(self.store, PID, "moon_beast", "Different creature")
        self.assertEqual(self.model_task(), before)
        view = self.assert_stale(old)
        chat.skip_step(self.store, PID, 2, revision=view["skip_revision"])
        self.assertEqual(self.model_task(), before)
        self.assertEqual(modeledit.latest_model_event(self.store, PID, "moon_beast")["kind"], "MODEL_FEEDBACK")
        self.assertNotIn("run", chat.view(self.store, PID)["plan"])
        self.store.add_task(PID, "m_mod:OTHER", "coder", "unrelated follow-up")
        self.assertEqual(chat.adopt_follow_ups(self.store, PID, before["id"], ["m_mod:OTHER"]), [])

    def test_skip_own_direct_edit_retires_placeholder_and_allows_a_fresh_request(self):
        self.pause_before_edit()
        plan = chat.view(self.store, PID)["plan"]
        chat.skip_step(self.store, PID, 2, revision=plan["skip_revision"])
        self.assertEqual(self.model_task()["state"], "CANCELLED")
        self.assertIsNone(modeledit.pending_edit(self.store, PID, "moon_beast"))
        self.propose([self.model_step()])
        self.assertIn("run", chat.view(self.store, PID)["plan"])
        modeledit.request_model_edit(self.store, PID, "moon_beast", "New request in Features")
        self.assertEqual(self.model_task()["state"], "READY")
        self.assertEqual(modeledit.pending_edit(self.store, PID, "moon_beast")["text"], "New request in Features")

    def test_skip_own_mediated_edit_restores_prior_completion_and_allows_reediting(self):
        self.store.set_global("provider", "gemini-cli")
        with self.store.tx() as con:
            con.execute("UPDATE tasks SET state='DONE' WHERE id='m_mod:MODEL:moon_beast'")
        step = self.model_step() | {"scope": "skin", "text": "Tint the exposed skin"}
        with patch("mod_orchestra.design_assets.skin_revision", return_value="same"):
            self.propose([step])
            access = chat.view(self.store, PID)["plan"]["launch"]
            self.assertEqual(access["mode"], "mediated")
            chat.launch(self.store, PID, revision=access["revision"])
            self.assertEqual(self.model_task()["state"], "READY")
            view = chat.view(self.store, PID)["plan"]
            chat.skip_step(self.store, PID, 1, revision=view["skip_revision"])
            self.assertEqual(self.model_task()["state"], "DONE")
            self.assertFalse(feedback.feedback_context(self.store, PID, "moon_beast"))
            self.propose([step])
            self.assertEqual(chat.view(self.store, PID)["plan"]["launch"]["mode"], "mediated")

    def test_cancel_and_new_edit_invalidate_old_review_even_without_a_task_version_change(self):
        old = self.pause_before_edit()
        before = self.model_task()
        modeledit.cancel_model_edit(self.store, PID, "moon_beast")
        self.assert_stale(old)
        replacement = modeledit.request_model_edit(self.store, PID, "moon_beast", "Add wings")
        self.assertEqual(self.model_task(), before)
        view = self.assert_stale(old)
        chat.skip_step(self.store, PID, 2, revision=view["skip_revision"])
        self.assertEqual(modeledit.pending_edit(self.store, PID, "moon_beast")["edit"], replacement["edit"])

    def test_skip_cancelled_assignment_then_launch_new_plan(self):
        old = self.pause_before_edit()
        modeledit.cancel_model_edit(self.store, PID, "moon_beast")
        view = self.assert_stale(old)
        chat.skip_step(self.store, PID, 2, revision=view["skip_revision"])
        self.propose([self.model_step() | {"text": "Give it wings"}])
        self.prepare(self.review())
        self.assertEqual(modeledit.pending_edit(self.store, PID, "moon_beast")["text"], "Give it wings")

    def test_missing_snapshot_after_resume_consent_stops_before_the_provider(self):
        old = self.pause_before_edit()
        approved = self.prepare(old, resume=True)
        pending = modeledit.pending_edit(self.store, PID, "moon_beast")
        (self.ws / modeledit.EDIT_DIR / "moon_beast" / pending["edit"] / "before.png").unlink()
        result = plan_run.run(self.store, PID, *approved)
        self.assertIn("Skip this step", result["stopped_because"])
        self.assert_stale(old)
        with self.assertRaisesRegex(StateError, "snapshot"):
            dispatch.build_envelope(self.store, PID, self.model_task())

    def test_completed_assignment_stays_done_when_features_reuses_the_model_task(self):
        old = self.pause_before_edit()
        model = self.model_task()
        worker = "agent:designer"
        lease = self.store.claim(model["id"], worker)
        self.store.add_event(PID, "controller", "MODEL_INSTALLED", {"mob": "moon_beast"})
        self.assertTrue(self.store.finish(model["id"], worker, lease["version"], [{"kind": "STATIC", "value": "model"}]))
        chat.note_progress(self.store, PID, model["id"])
        feedback.give_model_feedback(self.store, PID, "moon_beast", "New work after completion")
        self.assertEqual(self.model_task()["state"], "READY")
        self.store.add_task(PID, "m_mod:OTHER", "coder", "new request, unrelated to old approval")
        self.assertEqual(chat.adopt_follow_ups(self.store, PID, model["id"], ["m_mod:OTHER"]), [])
        view = chat.view(self.store, PID)["plan"]
        self.assertEqual(view["progress"]["state"], "done")
        self.assertNotIn("run", view)
        with self.assertRaises(StateError):
            self.execute(old, resume=True)
        self.propose(changes(1))
        self.assertIsNone(chat.current_plan(self.store, PID)["launched"])

    def test_edit_is_still_an_edit_beyond_the_activity_window(self):
        self.pause_before_edit()
        old = modeledit.pending_edit(self.store, PID, "moon_beast")
        with self.store.tx() as con:
            for n in range(501):
                self.store.event(con, PID, "controller", "UNRELATED", {"n": n})
        self.assertEqual(modeledit.pending_edit(self.store, PID, "moon_beast"), old)
        self.assertIn("run", chat.view(self.store, PID)["plan"])
        brief = dispatch.build_envelope(self.store, PID, self.model_task()).extra_instructions
        self.assertIn("MODIFY an existing model", brief)
        self.assertIn("Add a tail", brief)

    def test_reject_duplicate_or_pending_model_edit_before_creating_any_tasks(self):
        step = self.model_step()
        prior = self.store.tasks(PID)
        args = changes(1) + [step, step | {"text": "Tint skin", "scope": "skin"}]
        self.propose(args)
        self.assertEqual(chat.view(self.store, PID)["plan"]["launch"]["mode"], "blocked")
        with self.assertRaisesRegex(InputError, "separate plans"):
            chat.launch(self.store, PID)
        with self.assertRaisesRegex(InputError, "separate plans"):
            ask.apply_plan(self.store, PID, "m_mod:ASK:1", {"plan": args})
        self.assertEqual(self.store.tasks(PID), prior)
        self.assertEqual(self.store.events_of(PID, "MODEL_EDIT_REQUESTED"), [])
        # An initial MODEL placeholder is available. A second plan cannot take over its active assignment.
        chat.discard(self.store, PID)
        self.propose([step])
        self.assertEqual(chat.launch(self.store, PID)["first"], "m_mod:MODEL:moon_beast")
        with self.assertRaisesRegex(InputError, "pending design"):
            ask.apply_plan(self.store, PID, "m_mod:ASK:2", {"plan": args[:2]})
        self.assertEqual(len(self.store.events_of(PID, "MODEL_EDIT_REQUESTED")), 1)
        self.assertFalse(any(":CHANGE:" in t["id"] for t in self.store.tasks(PID)))

    def test_invalid_research_reference_list_never_runs_a_partial_request(self):
        initial = self.store.tasks(PID)
        for refs in ([1, "x"], [True], ["1"], "1", [1, 1, 1, 1], [1, 1, 1, "x"]):
            if chat.current_plan(self.store, PID):
                chat.discard(self.store, PID)
            steps = [{"action": "research", "text": "Gem colors"}, changes(1)[0] | {"references": refs}]
            with self.subTest(refs=refs):
                self.propose(steps)
                with self.assertRaisesRegex(InputError, "references"):
                    chat.launch(self.store, PID)
                with self.assertRaisesRegex(InputError, "references"):
                    ask.apply_plan(self.store, PID, "m_mod:ASK:1", {"plan": steps})
                self.assertEqual(self.store.tasks(PID), initial)

    def test_pause_on_cost_unknown_threshold_and_failure(self):
        self.propose(changes(5))
        self.cost = None
        result = self.execute(self.review())
        self.assertTrue(result["cost_unknown"])
        self.assertEqual(len(result["runs"]), 1)
        self.cost = 0.5
        result = self.execute(self.review() | {"max_cost_usd": 0.5}, resume=True)
        self.assertEqual(len(result["runs"]), 1)
        self.assertEqual(result["total_cost_usd"], 0.5)
        self.status = "WAITING_USER"
        result = self.execute(self.review(), resume=True)
        self.assertEqual(len(result["runs"]), 1)
        self.assertIn("review", result["stopped_because"])
        self.assertNotIn("run", chat.view(self.store, PID)["plan"])

    def test_budget_and_provider_must_match_the_review(self):
        self.propose(changes(2))
        payload = self.review()
        for change in ({"max_runs": 100}, {"max_cost_usd": True}, {"max_cost_usd": float("nan")}, {"automatic": 1}):
            with self.assertRaises(InputError):
                self.prepare(payload | change)
        for name in ("antigravity-cli", "gemini-cli"):
            with patch.object(self.provider, "name", name), self.assertRaises(StateError):
                self.prepare(payload | {"provider": name})
        self.assertIsNone(chat.current_plan(self.store, PID)["launched"])
        self.assertEqual(self.provider.envelopes, [])

    def test_plan_and_provider_rechecked_between_calls(self):
        self.propose(changes(3))
        def switch(envelope, log):
            self.store.set_global("provider", "antigravity-cli")
            return self.worker(envelope, log)
        self.provider.run = switch
        result = self.execute(self.review())
        self.assertEqual(len(result["runs"]), 1)
        self.assertIn("changed", result["stopped_because"])
        self.store.set_global("provider", "fake")
        approved = self.prepare(self.review(), resume=True)
        with self.assertRaises(StateError):
            chat.discard(self.store, PID)
        self.store.add_event(PID, "user", "BACKUP_RESTORED", {})
        self.assertEqual(plan_run.run(self.store, PID, *approved)["runs"], [])

    def test_switching_drafts_invalidates_both_review_and_running_job(self):
        self.propose(changes(3))
        review = self.review()
        with self.store.tx() as con:
            con.execute("INSERT INTO project_settings(project_id,key,value_json) VALUES(?,?,?)",
                        (PID, "update_draft", '{"key":"new_draft"}'))
        with self.assertRaises(StateError):
            self.prepare(review)
        approved = self.prepare(self.review())
        with self.store.tx() as con:
            con.execute("DELETE FROM project_settings WHERE project_id=? AND key='update_draft'", (PID,))
        self.assertEqual(plan_run.run(self.store, PID, *approved)["runs"], [])
        self.assertEqual(self.provider.envelopes, [])

    def test_skip_stops_at_the_next_step_until_resume_and_rejects_stale_clicks(self):
        self.propose(changes(4))
        self.cost = None
        self.execute(self.review())
        revision = chat.view(self.store, PID)["plan"]["skip_revision"]
        chat.skip_step(self.store, PID, 2, revision=revision)
        with self.assertRaises(StateError):
            chat.skip_step(self.store, PID, 3, revision=revision)
        self.assertEqual(len(self.provider.envelopes), 1)
        self.cost = 0.1
        self.assertEqual(len(self.execute(self.review(), resume=True)["runs"]), 2)

    def test_partial_plan_creation_rolls_back(self):
        self.propose(changes(1) + [{"action": "change", "card": "moon_gem", "text": ""}])
        before = self.store.tasks(PID)
        with self.assertRaises(StateError):
            self.prepare(self.review())
        self.assertEqual(self.store.tasks(PID), before)
        self.assertIsNone(chat.current_plan(self.store, PID)["launched"])

    def test_invalid_order_and_oversize_are_rejected_before_creating_any_task(self):
        before = self.store.tasks(PID)
        for invalid in ({"step": 1}, {"step": False}, {"after": [2]}, {"after": [1, 1]}, {"after": ["1"]},
                        {"after": [9]}, {"after": 1}):
            steps = changes(2)
            steps[1].update(invalid)
            with self.subTest(invalid=invalid), self.assertRaises(InputError):
                chat.coerce_plan(self.store, PID, {"steps": steps})
            with self.assertRaises(InputError):
                ask.apply_plan(self.store, PID, "m_mod:ASK:1", {"plan": steps})
        steps = changes(ask.MAX_STEPS + 1)
        self.propose(steps)
        self.assertIsNone(chat.current_plan(self.store, PID))
        self.assertIn("Split it", self.store.chat_messages(PID)[-1]["text"])
        with self.assertRaises(InputError):
            ask.apply_plan(self.store, PID, "m_mod:ASK:1", {"plan": steps})
        self.assertEqual(self.store.tasks(PID), before)
