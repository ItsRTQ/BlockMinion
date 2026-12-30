"""The Coordinator may name one card. Only its reviewed local operation can run."""
from unittest.mock import patch

from mod_orchestra import chat, dispatch, execution, plan_run, playable_sample, provider, removal, removal_apply
from mod_orchestra.state import StateError
from mod_orchestra.validation import InputError
from test_chat import turn
from test_item3d import Base
from test_removal_inspect import seed_recipe


PID = "m_mod"


class RemovalChat(Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch("mod_orchestra.provider.run_logged", side_effect=AssertionError("Unexpected CLI")))
        self.store.set_global("provider", "antigravity-cli")
        self.card = seed_recipe(self.store, PID, shared=True)
        self.step = {"action": "remove", "card": self.card}

    def propose(self):
        task = chat.send(self.store, PID, "Remove the Lunar Ink recipe.")["task"]
        self.assertIn('"action":"remove"', self.store.task_instructions(task))
        result = dispatch.dispatch(self.store, PID, task_id=task,
                                   provider=turn(task, "Review Lunar Ink.", {"steps": [self.step]}))
        self.assertEqual(result["task_state"], "DONE")
        return chat.view(self.store, PID)["plan"]

    def test_review_lists_only_paths_and_blocks_every_generic_launch(self):
        plan = self.propose()
        review = plan["removal"]
        self.assertFalse(review["blocker"])
        self.assertNotIn("edits", review)
        self.assertNotIn("hashes", review)
        self.assertEqual(review["edit"], ["src/main/resources/data/m_mod/advancement/recipes/shared.json"])
        self.assertEqual(review["delete"], ["src/main/resources/data/m_mod/recipe/lunar_ink.json"])
        self.assertFalse({"launch", "run", "progress"}.intersection(plan))
        with self.assertRaises(StateError):
            chat.launch(self.store, PID)
        for resume in (False, True):
            with self.assertRaises(StateError):
                plan_run.prepare(self.store, PID, {"automatic": True, "max_runs": 1, "bounded": True,
                                 "provider": review["provider"], "turn": plan["turn"],
                                 "run_revision": review["revision"]}, resume=resume)
        with self.assertRaises(StateError):
            playable_sample.decide(self.store, PID, {"action": "split", "through": 1, "revision": review["revision"]})

    def test_switch_to_claude_requires_a_fresh_review_without_rerunning_the_coordinator(self):
        plan = self.propose()
        old = {"turn": plan["turn"], "revision": plan["removal"]["revision"]}
        self.store.set_global("provider", "claude-code")
        with self.assertRaises(StateError):
            removal_apply.execute(self.store, PID, old)
        review = chat.view(self.store, PID)["plan"]["removal"]
        self.assertEqual(review["provider"], "claude-code")
        self.assertNotEqual(old["revision"], review["revision"])
        removed = removal_apply.execute(self.store, PID, dict(old, revision=review["revision"]))
        self.assertEqual(removed["removed"], "lunar_ink")
        self.assertIsNone(chat.view(self.store, PID)["plan"])
        self.assertEqual(self.store.chat_messages(PID)[-1]["meta"]["removal"], "lunar_ink")

    def test_later_messages_invalidate_approval_and_pending_chat_blocks_launch(self):
        plan = self.propose()
        payload = {"turn": plan["turn"], "revision": plan["removal"]["revision"]}
        self.store.chat_add(PID, "system", "Later message")
        with self.assertRaises(StateError):
            removal_apply.execute(self.store, PID, payload)
        chat.send(self.store, PID, "Keep Lunar Ink instead.")
        review = chat.view(self.store, PID)["plan"]["removal"]
        self.assertEqual(review["blocker"], "busy")
        self.assertIsNone(review["revision"])

    def test_local_removal_requires_both_coding_and_explicit_adapter_support(self):
        plan = self.propose()
        old = {"turn": plan["turn"], "revision": plan["removal"]["revision"]}
        future = {
            "future-direct": provider.ProviderCapabilities(execution="direct", coding="direct"),
            "future-reviewed": provider.ProviderCapabilities(execution="reviewed", coding="reviewed"),
            "no-coder": provider.ProviderCapabilities(execution="reviewed", local_removal=True),
        }
        adapter = provider.AgentProvider()
        with patch.dict(provider.PROVIDER_CAPABILITIES, future), patch.object(dispatch, "provider_for", return_value=adapter):
            for name in ("gemini-cli", "unknown", *future):
                with self.subTest(name=name):
                    adapter.name = name
                    review = chat.view(self.store, PID)["plan"]["removal"]
                    self.assertEqual(review["blocker"], "provider")
                    self.assertIsNone(review["revision"])
                    with self.assertRaises(StateError):
                        removal_apply.execute(self.store, PID, old)

    def test_mixed_actions_and_provider_file_lists_are_rejected(self):
        for steps in ([self.step, {"action": "feature", "title": "Gem"}],
                      [dict(self.step, files=["src/main/resources/file.json"])],
                      [dict(self.step, card=None)]):
            with self.assertRaises(InputError):
                chat.coerce_plan(self.store, PID, {"steps": steps})

    def test_reconciliation_invalidates_the_original_review_when_files_match_again(self):
        plan = self.propose()
        old = {"turn": plan["turn"], "revision": plan["removal"]["revision"]}
        impact = removal.inspect(self.store, PID, self.card)
        journal, _ = removal_apply._prepare(self.ws, impact, old["revision"])
        lock = execution.Execution(self.store, PID, "remove")
        lock.lock.update(owner=0, removal=journal)
        with self.store.tx() as con:
            lock._save(con)
        target = self.ws / impact["delete"][0]
        original = target.read_bytes()
        target.unlink()
        execution.reconcile_execution(self.store, PID, confirmed_stopped=True)
        self.assertEqual(target.read_bytes(), original)
        fresh = chat.view(self.store, PID)["plan"]["removal"]["revision"]
        self.assertNotEqual(fresh, old["revision"])
        for _ in range(2):
            with self.assertRaises(StateError):
                removal_apply.execute(self.store, PID, old)
        self.assertEqual(removal_apply.execute(self.store, PID, dict(old, revision=fresh))["removed"], "lunar_ink")

    def test_automatic_rollback_requires_a_fresh_removal_review(self):
        plan = self.propose()
        old = {"turn": plan["turn"], "revision": plan["removal"]["revision"]}
        with patch("mod_orchestra.modmap.retire_recipe", side_effect=StateError("catalog failed")):
            with self.assertRaisesRegex(StateError, "catalog failed"):
                removal_apply.execute(self.store, PID, old)
        self.assertEqual(self.store.events_of(PID, "REMOVAL_ROLLED_BACK")[-1]["payload"], {})
        with self.assertRaises(StateError):
            removal_apply.execute(self.store, PID, old)
        self.assertTrue(chat.view(self.store, PID)["plan"]["removal"]["revision"])
