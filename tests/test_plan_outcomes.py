"""Player-facing change plans. All providers and changes use local fixtures."""
from mod_orchestra import chat
from mod_orchestra.dispatch import dispatch
from mod_orchestra.state import Store
from test_art_requests import Base
from test_chat import turn


PID = "s_mod"
JUMP = "Press jump again in midair for a second jump."
STEPS = [{"step": 2, "action": "feature", "title": "Jump input", "text": "Read key mappings."},
         {"step": 5, "action": "feature", "title": "Jump state", "text": "Handle jumps.", "after": [2]}]
PLAN = {"steps": STEPS, "result": "Double jump", "outcomes": [{"summary": JUMP, "steps": [2, 5]}]}


class PlanOutcomes(Base):
    def test_one_goal_spans_steps_and_survives_review(self):
        task = chat.send(self.store, PID, "Let me jump twice.")["task"]
        simulated = turn(task, "Ready for review.", PLAN)
        dispatch(self.store, PID, task_id=task, provider=simulated)
        self.assertEqual(len(simulated.envelopes), 1)
        self.assertIn('"outcomes"', simulated.envelopes[0].extra_instructions)
        original = chat.current_plan(Store(self.db), PID)
        self.assertEqual(original["outcomes"], [{"summary": JUMP, "details": [], "steps": [2, 5]}])
        self.assertEqual(original["steps"], STEPS)
        revised = [{"summary": JUMP, "details": ["Land to reset."], "steps": [2, 5]},
                   {"summary": "See a sparkle on landing.", "steps": [5], "details": []}]
        chat.receive(self.store, PID, "revision", {"plan": PLAN | {"outcomes": revised}, "reply": "Added sparkles."})
        review = chat.view(self.store, PID)["review"]
        self.assertEqual(review["candidate"]["outcomes"], revised)
        self.assertEqual(chat.current_plan(self.store, PID), original)
        chat.review_decision(self.store, PID, {"decision": "replace", "revision": review["revision"]})
        chosen = chat.current_plan(Store(self.db), PID)
        self.assertEqual(chosen["outcomes"], revised)
        self.assertIsNone(chosen["launched"])
        self.assertEqual(len(self.store.runs(PID)), 1)

    def test_invalid_display_metadata_falls_back_without_changing_actions(self):
        legacy = chat.coerce_plan(self.store, PID, {"result": PLAN["result"], "steps": STEPS})
        self.assertNotIn("outcomes", legacy)
        valid = PLAN["outcomes"][0]
        for bad in (False, None, "text", [None], [valid, None], *(
            [valid | change] for change in (
                {"summary": 2}, {"summary": " "}, {"summary": "x" * 241}, {"summary": "jump\x00"},
                {"details": "text"}, {"details": [None]}, {"details": [" "]}, {"details": ["x" * 161]},
                {"details": ["fact"] * 7}, {"steps": [2, 2]}, {"steps": [2, False]}, {"steps": [2]},
                {"steps": [2, 10]}, {"steps": [[2], 5]}, {"steps": []}, {"launch": True},
            )
        )):
            with self.subTest(bad=bad):
                self.assertEqual(chat.coerce_plan(self.store, PID, PLAN | {"outcomes": bad}), legacy)

    def test_cost_only_in_optional_facts_does_not_escape_clarification(self):
        chat.send(self.store, PID, "Give my shield a barrier with a 15-second cooldown.")
        plan = {"steps": [{"action": "feature", "title": "Barrier", "text": "Block hits for five seconds."}],
                "outcomes": [{"summary": "The barrier blocks hits.", "details": ["Activation spends 50 energy."],
                              "steps": [1]}]}
        chat.receive(self.store, PID, "proposal", {"plan": plan})
        self.assertIsNone(chat.current_plan(self.store, PID))
        self.assertIn("choice", self.store.chat_messages(PID)[-1]["meta"])

    def test_incomplete_outcome_is_not_announced_as_ready(self):
        plan = chat.coerce_plan(self.store, PID, PLAN)
        for turn_id, status in (("partial", "skipped"), ("complete", "done")):
            chat._say_all_done(self.store, PID, plan | {"turn": turn_id}, {"steps": [
                {"step": 2, "status": "done"}, {"step": 5, "status": status}]})
            note = self.store.chat_messages(PID)[-1]
            text = note["text"]
            self.assertEqual(note["meta"]["completion"],
                             {"done": 1, "skipped": [5], "checks": [], "model": False} if status == "skipped" else
                             {"done": 2, "skipped": [], "checks": [JUMP], "model": False})
            events = [e["payload"] for e in self.store.events(PID, 50) if e["kind"] == "PLAN_FINISHED"]
            self.assertIn({"turn": turn_id, "steps": 1 if status == "skipped" else 2}, events)
            self.assertIn("nothing has been tried in the game yet", text)
            self.assertNotIn("key mappings", text)
            if status == "skipped":
                self.assertIn("skipped step 5", text)
                self.assertNotIn(JUMP, text)
            else:
                self.assertIn(JUMP, text)
