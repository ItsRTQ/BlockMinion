"""Creator edits are review requests. Only a fresh, explicit decision can approve the revised work."""
from unittest.mock import patch

from mod_orchestra import chat, creative, interpreter, plan_brief, workflow
from mod_orchestra.dispatch import dispatch
from mod_orchestra.state import StateError, Store
from mod_orchestra.validation import InputError

import test_art_requests
import test_interpreter
from test_chat import turn


def edit(store, pid, **values):
    form = chat.view(store, pid)["editor"]
    return {"revision": form["revision"], "fields": form["fields"] | values, "language": "en", "omit": []}


class DraftBrief(test_interpreter.Base):
    def test_unchanged_summary_excludes_a_fee_on_interpretation_and_ui_approval(self):
        pid = "i_mod"
        paid = test_interpreter.PROPOSAL | {"assumptions": ["The barrier spends 50 energy per cast."]}
        interpreter.apply_interpretation(self.store, pid, {"spec": paid}, "one")
        plan_brief.save(self.store, pid, edit(self.store, pid, exclude="Spend 50 energy per cast",
                                             criteria="No energy fee."))
        self.assertEqual(self.store.chat_messages(pid, 1)[0]["meta"]["brief_summary"], "")
        self.assertNotIn("energy", str(creative._discussion(self.store, pid)))
        repeated = interpreter.apply_interpretation(self.store, pid, {"spec": paid}, "two")
        self.assertIn("cost you excluded", repeated["questions"][0])
        with self.assertRaises(StateError):
            workflow.approve_spec(self.store, pid)
        # A restored or externally edited draft without questions still needs the same approval check.
        self.store.replace_spec(pid, self.spec() | {"questions": []}, actor="user", reason="manual edit")
        editor = chat.view(self.store, pid)["editor"]
        with self.assertRaisesRegex(StateError, "cost you excluded"):
            plan_brief.approve_draft(self.store, pid, {k: editor[k] for k in ("revision", "spec_revision")})
        with self.assertRaisesRegex(StateError, "cost you excluded"):
            workflow.approve_spec(self.store, pid, ui_revision=editor["spec_revision"])
        interpreter.answer(self.store, pid, "Remove the fee.")
        interpreter.apply_interpretation(self.store, pid, {"spec": test_interpreter.PROPOSAL}, "three")
        workflow.approve_spec(self.store, pid)
        self.assertEqual(self.store.project(pid)["spec_state"], "APPROVED")

    def test_edit_only_to_criteria_keeps_gameplay_checks_active(self):
        pid = "i_mod"
        interpreter.apply_interpretation(self.store, pid, {"spec": test_interpreter.PROPOSAL}, "one")
        plan_brief.save(self.store, pid, edit(self.store, pid, criteria="Replace vanilla XP with RPG levels."))
        revised = test_interpreter.PROPOSAL | {"assumptions": ["Replace vanilla XP with RPG levels."]}
        reply = interpreter.apply_interpretation(self.store, pid, {"spec": revised}, "two")
        self.assertIn("Minecraft XP", reply["questions"][0])

    def test_edit_revokes_prior_approval_and_requires_reinterpretation_before_reapproval(self):
        pid = "i_mod"
        interpreter.apply_interpretation(self.store, pid, {"spec": test_interpreter.PROPOSAL}, "one")
        workflow.approve_spec(self.store, pid)
        payload = edit(self.store, pid, sample="Just the ore first", criteria="Pick it up")
        old = chat.view(self.store, pid)["editor"]
        with patch("mod_orchestra.dispatch.dispatch", side_effect=AssertionError):
            plan_brief.save(self.store, pid, payload)
        reopened = Store(self.store.path)
        self.assertEqual(reopened.project(pid)["spec_state"], "DRAFT")
        self.assertTrue(reopened.project(pid)["spec_pending"])
        self.assertIsNone(chat.view(reopened, pid)["editor"])
        self.assertIn("Just the ore first", self.spec()["idea"])
        with self.assertRaises(StateError):
            workflow.approve_spec(reopened, pid)
        with self.assertRaises(StateError):
            plan_brief.save(reopened, pid, payload)
        interpreter.apply_interpretation(reopened, pid, {"spec": {"features": test_interpreter.PROPOSAL["features"][:1]}}, "two")
        latest = chat.view(reopened, pid)["editor"]
        self.assertEqual(latest["fields"], payload["fields"])
        for form in (old, latest | {"revision": old["revision"]}, latest | {"spec_revision": old["spec_revision"]}):
            with self.assertRaises(StateError):
                plan_brief.approve_draft(reopened, pid, {k: form[k] for k in ("revision", "spec_revision")})
        approval = {k: latest[k] for k in ("revision", "spec_revision")}
        with self.assertRaises(StateError):
            plan_brief.approve_draft(reopened, pid, approval | {"autopilot": True})
        plan_brief.approve_draft(reopened, pid, approval)
        self.assertEqual(reopened.project(pid)["spec_state"], "APPROVED")
        self.assertEqual(reopened.project(pid)["status"], "PLAN_READY")
        self.assertFalse(reopened.approvals(pid))
        with self.assertRaises(StateError):
            plan_brief.approve_draft(reopened, pid, approval)


class ChangeBrief(test_art_requests.Base):
    pid = "s_mod"

    def setUp(self):
        super().setUp()
        self.plan = {"result": "Slower acid and purple clouds.", "outcomes": [
            {"summary": "Slower acid.", "steps": [1]}, {"summary": "Purple clouds.", "steps": [1, 2]}],
            "steps": [{"action": "change", "card": "acid_spit", "text": "Slow the acid."},
                      {"action": "change", "card": "acid_spit", "text": "Make the clouds purple.", "after": [1]}]}
        chat.receive(self.store, self.pid, "first", {"plan": self.plan})
        self.payload = edit(self.store, self.pid, criteria="Jump clear", sample="One mob") | {"omit": [1]}

    def test_save_reopen_review_and_approval_are_local_and_old_plan_never_runs(self):
        first = chat.view(self.store, self.pid)["plan"]
        tasks = self.store.tasks(self.pid)
        with patch("mod_orchestra.dispatch.dispatch", side_effect=AssertionError):
            plan_brief.save(self.store, self.pid, self.payload)
        self.store = Store(self.db)
        view = chat.view(self.store, self.pid)
        self.assertEqual(self.store.tasks(self.pid), tasks)
        self.assertTrue(view["review"]["unsent"])
        self.assertEqual(view["review"]["brief"]["summary"], "Slower acid.")
        self.assertEqual(view["review"]["brief"]["omitted"], ["Purple clouds."])
        self.assertNotIn("launch", view["plan"])
        with self.assertRaises(StateError):
            chat.launch(self.store, self.pid, expected_turn="first", revision=first["launch"]["revision"])
        with self.assertRaises(StateError):
            chat.discard(self.store, self.pid, revision=first["discard_revision"])
        with self.assertRaises(StateError):
            chat.review_decision(self.store, self.pid, {"revision": view["review"]["revision"], "decision": "replace"})
        task = chat.send(self.store, self.pid, "Use my saved edits.")["task"]
        prompt = self.store.task_instructions(task)
        self.assertIn("Jump clear", prompt)
        self.assertIn("Remove deferred outcomes", prompt)
        revised = {"result": "Slower acid.", "steps": self.plan["steps"][:1]}
        dispatch(self.store, self.pid, task_id=task, provider=turn(task, "Done.", revised))
        review = chat.view(self.store, self.pid)["review"]
        self.assertFalse(review["unsent"])
        decision = {"revision": review["revision"], "decision": "replace"}
        chat.review_decision(self.store, self.pid, decision)
        view = chat.view(Store(self.db), self.pid)
        self.assertEqual(view["plan"]["creator_brief"]["criteria"], "Jump clear")
        self.assertEqual(len(view["plan"]["steps"]), 1)
        self.assertIsNone(view["plan"]["launched"])
        self.assertEqual(view["editor"]["fields"]["sample"], "One mob")
        self.assertFalse(self.store.approvals(self.pid))
        with self.assertRaises(StateError):
            chat.review_decision(self.store, self.pid, decision)
        self.assertTrue(chat.launch(self.store, self.pid, expected_turn=task)["first"])
        self.assertIsNone(chat.view(self.store, self.pid)["editor"])

    def test_deferred_steps_cannot_be_approved_by_relabeling_and_can_be_discarded(self):
        plan_brief.save(self.store, self.pid, self.payload)
        chat.receive(self.store, self.pid, "second", {"plan": self.plan | {"outcomes": [], "result": "Slower."}})
        review = chat.view(self.store, self.pid)["review"]
        self.assertEqual(review["conflict"], "omitted")
        with self.assertRaises(StateError):
            chat.review_decision(self.store, self.pid, {"revision": review["revision"], "decision": "replace"})
        chat.review_decision(self.store, self.pid, {"revision": review["revision"], "decision": "keep"})
        self.assertEqual(len(chat.current_plan(self.store, self.pid)["steps"]), 2)
        self.assertIsNone(chat.view(self.store, self.pid)["review"])

    def test_plain_reply_clears_unsent_and_withholds_a_previous_revision(self):
        plan_brief.save(self.store, self.pid, self.payload)
        for index in range(2):
            if index:
                chat.receive(self.store, self.pid, "candidate", {"plan": {"steps": self.plan["steps"][:1]}})
                before = chat.view(self.store, self.pid)["review"]
                self.assertTrue(before["candidate"])
            task = chat.send(self.store, self.pid, "Revise this")["task"]
            dispatch(self.store, self.pid, task_id=task, provider=turn(task, "I need more detail.", None))
            review = chat.view(self.store, self.pid)["review"]
            self.assertFalse(review["unsent"])
            self.assertIsNone(review["candidate"])
            with self.assertRaises(StateError):
                chat.review_decision(self.store, self.pid, {"revision": review["revision"], "decision": "replace"})

    def test_entirely_shared_outcome_cannot_disappear_only_in_the_summary(self):
        plan_brief.save(self.store, self.pid, self.payload | {"omit": [0]})
        reduced = self.plan | {"outcomes": self.plan["outcomes"][1:], "result": "Purple clouds."}
        chat.receive(self.store, self.pid, "second", {"plan": reduced})
        review = chat.view(self.store, self.pid)["review"]
        self.assertEqual(review["conflict"], "omitted")
        with self.assertRaises(StateError):
            chat.review_decision(self.store, self.pid, {"revision": review["revision"], "decision": "replace"})
        revised = [{"action": "change", "card": "acid_spit", "text": "Recolor clouds. Keep speed unchanged."}]
        chat.receive(self.store, self.pid, "third", {"plan": {"steps": revised}})
        review = chat.view(self.store, self.pid)["review"]
        self.assertIsNone(review["conflict"])
        chat.review_decision(self.store, self.pid, {"revision": review["revision"], "decision": "replace"})

    def test_payload_validation_and_stale_tab(self):
        for invalid in ({"omit": [0, 1]}, {"omit": [True]}, {"omit": [-1]}, {"omit": [1, 1]},
                        {"approve": True}, {"fields": self.payload["fields"] | {"steps": []}},
                        {"fields": self.payload["fields"] | {"criteria": "x" * 1201}}):
            with self.assertRaises(InputError):
                plan_brief.save(self.store, self.pid, self.payload | invalid)
        self.store.chat_add(self.pid, "user", "Another tab spoke")
        with self.assertRaises(StateError):
            plan_brief.save(self.store, self.pid, self.payload)
        plan_brief.save(self.store, self.pid, edit(self.store, self.pid, criteria="Another test"))
        self.store.add_event(self.pid, "user", "BACKUP_RESTORED", {})
        with self.assertRaises(StateError):
            chat.send(self.store, self.pid, "Wrong workspace")
        self.assertEqual(chat.view(self.store, self.pid)["review"]["conflict"], "workspace")

    def test_prefilled_summary_is_not_opt_in_and_excluded_cost_cannot_be_reapproved(self):
        text = "The barrier spends 50 energy per cast."
        plan = {"result": text, "steps": [{"action": "feature", "title": "Barrier", "text": text}]}
        self.store.set_setting(self.pid, chat.PLAN_KEY, chat.coerce_plan(self.store, self.pid, plan)
                               | {"turn": "charge", "launched": None})
        plan_brief.save(self.store, self.pid, edit(self.store, self.pid, exclude="Spend 50 energy per cast"))
        task = chat.send(self.store, self.pid, "Revise it.")["task"]
        self.assertNotIn("50 energy", str(creative._discussion(self.store, self.pid)))
        dispatch(self.store, self.pid, task_id=task, provider=turn(task, "Updated.", plan))
        review = chat.view(self.store, self.pid)["review"]
        self.assertEqual(review["conflict"], "excluded")
        with self.assertRaises(StateError):
            chat.review_decision(self.store, self.pid, {"revision": review["revision"], "decision": "replace"})
        self.assertTrue(creative.excluded_cost("Gasta 50 de energía", plan))
        self.assertFalse(creative.excluded_cost("Spend 20 energy per cast", plan))
        self.assertFalse(creative.excluded_cost("Energy cost", {"result": "No energy cost."}))

    def test_equal_instructions_on_different_cards_are_distinct(self):
        plan = {"steps": [{"action": "change", "card": card, "text": "Make it purple."}
                          for card in ("acid_spit", "gem")],
                "outcomes": [{"summary": "Purple acid.", "steps": [1]}, {"summary": "Purple gem.", "steps": [2]}]}
        original = chat.coerce_plan(self.store, self.pid, plan)
        self.assertFalse(original["problems"])
        self.store.set_setting(self.pid, chat.PLAN_KEY, original | {"turn": "color", "launched": None})
        plan_brief.save(self.store, self.pid, edit(self.store, self.pid) | {"omit": [0]})
        chat.receive(self.store, self.pid, "revised", {"plan": {"steps": plan["steps"][1:]}})
        review = chat.view(self.store, self.pid)["review"]
        self.assertIsNone(review["conflict"])
        chat.review_decision(self.store, self.pid, {"revision": review["revision"], "decision": "replace"})
        self.assertEqual(chat.current_plan(self.store, self.pid)["steps"][0]["card"], "gem")

    def test_discarded_local_edits_are_absent_from_future_provider_context(self):
        marker = "Private-change-75BL"
        plan_brief.save(self.store, self.pid, edit(self.store, self.pid, summary=marker, criteria=marker))
        self.assertNotIn(marker, str(self.store.chat_messages(self.pid)))
        self.assertNotIn(marker, str(creative._discussion(self.store, self.pid)))
        review = chat.view(self.store, self.pid)["review"]
        chat.review_decision(self.store, self.pid, {"revision": review["revision"], "decision": "keep"})
        task = chat.send(self.store, self.pid, "What is next?")["task"]
        self.assertNotIn(marker, self.store.task_instructions(task))
        self.assertNotIn(marker, str(creative._discussion(self.store, self.pid)))

    def test_exclusions_and_checks_do_not_authorize_new_costs(self):
        payload = edit(self.store, self.pid, summary="Give my shield a barrier with cooldown.",
                       exclude="spend 50 energy each cast", criteria="Watch the energy meter.")
        plan_brief.save(self.store, self.pid, payload | {"language": "es"})
        task = chat.send(self.store, self.pid, "Go ahead")["task"]
        requests = creative._discussion(self.store, self.pid)[0]
        self.assertEqual(requests, [payload["fields"]["summary"] + "\nGo ahead"])
        proposed = {"steps": [{"action": "feature", "title": "Barrier",
                               "text": "Each cast spends 50 energy after a cooldown."}]}
        dispatch(self.store, self.pid, task_id=task, provider=turn(task, "Proposal.", proposed))
        view = chat.view(self.store, self.pid)
        self.assertIn("choice", view["messages"][-1]["meta"])
        self.assertFalse(view["review"]["candidate"])
        self.assertNotIn("launch", view["plan"])
