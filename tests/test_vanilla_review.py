"""The planning reference selects local notes without consulting another worker."""
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import chat, provider, vanilla_review, workflow
from mod_orchestra.dispatch import build_envelope, dispatch
from mod_orchestra.state import Store
from test_art_requests import Base as Generated
from test_interpreter import Base as Draft


class DraftNotes(Draft):
    def test_experience_costs_in_a_spanish_draft(self):
        pid = workflow.start_from_idea(self.store, "Quiero reemplazar la experiencia de Minecraft")["id"]
        task = next(t for t in self.store.tasks(pid) if t["id"] == pid + ":SPEC")
        envelope = build_envelope(self.store, pid, task)
        extra = envelope.extra_instructions
        self.assertIn("Use WAITING_USER", provider._handoff_instructions(envelope))
        self.assertIn("anvil and enchanting table", extra)
        self.assertIn("grindstone", extra)
        self.assertNotIn("ItemCooldowns", extra)
        self.assertEqual(self.store.runs(pid), [])


class CoordinatorNotes(Generated):
    def test_review_uses_pending_plan_topics_without_repeating_plan_text(self):
        pid = "s_mod"
        raw = {"result": "Moon equipment", "steps": [
            {"action": "feature", "title": "Alien Shield", "text": "Keep special details private."}]}
        chat.receive(self.store, pid, "original", {"plan": raw})
        self.store.chat_add(pid, "user", "Review this plan for conflicts.")
        notes = vanilla_review.instructions(self.store, pid, draft=False)
        self.assertIn("ItemCooldowns", notes)
        self.assertNotIn("special details", notes)
        plan = chat.current_plan(self.store, pid)
        self.store.set_setting(pid, chat.PLAN_KEY, plan | {"launched": ["test"]})
        self.assertEqual(vanilla_review.instructions(self.store, pid, draft=False), "")

    def test_antigravity_proposal_only_then_both_then_explicit_selection(self):
        pid = "s_mod"
        binary = self.db.parent / "test-double.exe"
        binary.touch(mode=0o700)
        self.enterContext(patch.object(Path, "home", return_value=self.db.parent))
        self.enterContext(patch.object(provider, "run_logged", side_effect=AssertionError("No real CLI")))
        agy = provider.AntigravityCliProvider(binary=str(binary))
        initial = {"result": "Moon gear", "steps": [
            {"action": "feature", "title": "Moon gear", "text": "Add a shield."}]}
        chat.receive(self.store, pid, "original", {"plan": initial})

        def reply(envelope, prompt, log_path, model, timeout):
            self.assertIn("ItemCooldowns", prompt)
            self.assertIn("top-level choice", prompt)
            self.assertIn("no tools or project files", prompt)
            plan = {"result": "Add an energy barrier.", "steps": initial["steps"] + [
                {"action": "feature", "title": "Energy barrier", "after": [1],
                 "text": "The barrier costs 50 energy and has a 15-second cooldown."}]}
            handoff = {"task": envelope.task_id, "status": "DONE", "reply": "Plan ready.", "plan": plan,
                       "scope": "planning", "changed_files": [], "checks_run": [], "needs_user": [],
                       "evidence": {"level": "NONE"}, "risks": [], "unknowns": [], "next_agent": "none"}
            return provider.RunResult(0, .1, log_path, "```handoff\n" + json.dumps(handoff) + "\n```")

        worker = self.enterContext(patch.object(agy, "_text", side_effect=reply))
        def send(text):
            tid = chat.send(self.store, pid, text)["task"]
            result = dispatch(self.store, pid, task_id=tid, provider=agy)
            self.assertEqual(result["task_state"], "DONE", result)
            return chat.view(Store(self.db), pid)

        first = send("Give my Alien Shield an energy barrier.")
        self.assertIsNone(first["review"]["candidate"])
        choice = first["messages"][-1]["meta"]["choice"]
        self.assertTrue(choice["both"])
        self.assertEqual(worker.call_count, 1)
        second = send(choice["a"] + " + " + choice["b"])
        self.assertEqual(second["plan"]["result"], "Moon gear")
        self.assertEqual(len(second["review"]["candidate"]["steps"]), 2)
        chat.review_decision(self.store, pid, {"decision": "replace", "revision": second["review"]["revision"]})
        self.assertIsNone(chat.current_plan(self.store, pid)["launched"])
        self.assertEqual(worker.call_count, 2)
        self.assertEqual(len(self.store.runs(pid)), 2)

    def test_choice_context_and_topic_change(self):
        pid = "s_mod"
        tid = chat.send(self.store, pid, "Protect me with @alien_shield. Private phrase.")["task"]
        task = next(t for t in self.store.tasks(pid) if t["id"] == tid)
        envelope = build_envelope(self.store, pid, task)
        extra = envelope.extra_instructions
        contract = provider._handoff_instructions(envelope)
        self.assertIn("Use DONE", contract)
        self.assertIn("top-level choice", contract)
        coder = replace(envelope, role="coder", task_id=pid + ":FEATURE:1")
        self.assertEqual(provider._handoff_instructions(coder), provider.HANDOFF_INSTRUCTIONS)
        self.assertIn("ItemCooldowns", extra)
        self.assertIn("UseBlockCallback", extra)
        self.store.chat_add(pid, "coordinator", "Which?", meta={"choice": {"a": "One", "b": "Two"}})
        self.store.chat_add(pid, "user", "A")
        notes = vanilla_review.instructions(self.store, pid, draft=False)
        self.assertIn("ALLOW_DAMAGE", notes)
        self.assertNotIn("Private phrase", notes)
        self.store.chat_add(pid, "coordinator", "Done.")
        self.store.chat_add(pid, "user", "Make the gem green.")
        self.assertEqual(vanilla_review.instructions(self.store, pid, draft=False), "")
        self.assertEqual(self.store.runs(pid), [])
