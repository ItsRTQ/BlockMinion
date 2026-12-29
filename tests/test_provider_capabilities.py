"""Local preflight reports why work cannot start, without consulting a CLI or changing a plan."""
import os
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import chat, code_bridge, dispatch, plan_run, provider
from mod_orchestra.conversation import ConversationTransaction
from mod_orchestra.state import StateError
import test_item3d as models


PID = "m_mod"


class CapabilityTest(models.Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(Path, "home", return_value=self.db.parent))
        self.available = self.enterContext(patch.object(provider.AntigravityCliProvider, "available", return_value=True))
        self.enterContext(patch.object(provider, "run_logged", side_effect=AssertionError("Unexpected provider call")))
        self.store.set_global("provider", "antigravity-cli")
        self.propose([{"action": "feature", "title": "Barrier", "text": "Protect against attacks."}])

    def propose(self, steps):
        if chat.current_plan(self.store, PID):
            chat.discard(self.store, PID)
        chat.receive(self.store, PID, PID + ":CHAT:1", {"reply": "Review", "plan": {"steps": steps}})

    def view(self):
        return chat.view(self.store, PID)["plan"]

    def payload(self):
        view = self.view()
        review = view["run"]
        return {"automatic": True, "turn": view["turn"], "provider": review["provider"],
                "share_source": True, "max_runs": review["max_runs"], "max_cost_usd": 5,
                "run_revision": review["revision"], "plan_revision": view["launch"]["revision"]}

    def assert_blocked(self, reason):
        view = self.view()
        self.assertNotIn("run", view)
        self.assertEqual(view["launch"]["mode"], "blocked")
        self.assertEqual(view["launch"]["reason"], reason)

    def test_unregistered_runtime_cannot_inherit_direct_execution(self):
        self.assertEqual(provider.capabilities_for("codex").execution, "none")
        with self.assertRaises(StateError):
            dispatch.provider_by_name("codex")
        with self.assertRaises(StateError):
            provider.require_provider_task("codex", PID, PID + ":FEATURE:shield", "coder", reviewed_code=True)
        unknown = provider.FakeProvider("")
        unknown.name = "codex"
        with patch.object(dispatch, "provider_for", return_value=unknown):
            self.assert_blocked("unsupported")

    def test_runtime_alias_resolves_to_the_same_ui_policy(self):
        with patch.dict(os.environ, {"CRAFTCTL_PROVIDER": "agy"}):
            name = dispatch.provider_name_for(None)
            self.assertEqual(name, dispatch.provider_for(None).name)
            self.assertEqual(provider.capabilities_for(name).coding, "reviewed")

    def test_blocked_revision_cannot_start_a_design_after_restrictions_clear(self):
        self.propose([{"action": "make_3d", "kind": "item", "target": "moon_sword", "text": "A curved hilt"}])
        with patch("mod_orchestra.conversation.planning_blocked", return_value={"antigravity-cli": "Blocked"}):
            blocked = self.view()["launch"]
        self.assertEqual(blocked["mode"], "blocked")
        current = self.view()["launch"]
        self.assertEqual(current["mode"], "mediated")
        self.assertNotEqual(current["revision"], blocked["revision"])
        with self.assertRaisesRegex(StateError, "Review it again"):
            chat.launch(self.store, PID, revision=blocked["revision"])
        self.assertFalse(chat.current_plan(self.store, PID).get("launched"))

    def test_only_reviewed_coding_uses_the_source_check_once_per_view(self):
        with patch.object(code_bridge, "revision", wraps=code_bridge.revision) as check:
            self.assertEqual(self.view()["launch"]["mode"], "coding")
            self.store.set_global("provider", "gemini-cli")
            self.assert_blocked("unsupported")
            self.store.set_global("provider", "claude-code")
            self.assertEqual(self.view()["launch"]["mode"], "direct")
            self.store.set_global("provider", "antigravity-cli")
            self.propose([{"action": "feature", "text": "Add an item"},
                          {"action": "modify_model", "target": "moon_beast", "text": "Recolor the skin"}])
            self.assert_blocked("mixed")
        check.assert_called_once()

    def test_preflight_problems_are_actionable_and_do_not_launch(self):
        before = self.store.tasks(PID)
        payload = self.payload()
        self.available.return_value = False
        self.assert_blocked("unavailable")
        with self.assertRaises(StateError), self.store.tx() as connection:
            plan_run.prepare(ConversationTransaction(self.store, connection), PID, payload, resume=False)
        self.available.return_value = True
        with patch.object(code_bridge, "_MAX_SOURCE", 1):
            self.assert_blocked("source_limit")
        with patch.object(code_bridge, "revision", side_effect=StateError("sensitive local path")):
            self.assert_blocked("source_unsafe")
        path = self.ws / "src/main/java/com/x/m/ModMain.java"
        path.write_bytes(path.read_bytes() + b"// unapproved")
        self.assert_blocked("source_changed")
        self.assertEqual(self.store.tasks(PID), before)
        self.assertFalse(chat.current_plan(self.store, PID).get("launched"))

    def test_paused_plan_shows_resume_problem_before_another_call(self):
        payload = self.payload()
        with self.store.tx() as connection:
            plan_run.prepare(ConversationTransaction(self.store, connection), PID, payload, resume=False)
        self.available.return_value = False
        paused = self.view()
        self.assertNotIn("run", paused)
        self.assertEqual(paused["resume_blocked"], "unavailable")
        self.available.return_value = True
        with patch.object(code_bridge, "_MAX_SOURCE", 1):
            self.assertEqual(self.view()["resume_blocked"], "source_limit")
        self.assertTrue(self.view()["run"]["coding"])
        self.assertEqual(self.store.runs(PID), [])

    def test_hooks_require_current_explicit_scoped_approval(self):
        payload = self.payload()
        self.assertTrue(self.view()["run"]["fabric_hooks"])
        self.assertEqual(self.view()["run"]["step"], 1)
        for side in ("", "any", "server", True, 1, None, ["common"]):
            with self.subTest(side=side), self.assertRaises(ValueError), self.store.tx() as connection:
                plan_run.prepare(ConversationTransaction(self.store, connection), PID,
                                 payload | {"hook_side": side}, resume=False)
        self.store.add_event(PID, "user", "BACKUP_RESTORED", {"backup": "same-source"})
        with self.assertRaises(StateError), self.store.tx() as connection:
            plan_run.prepare(ConversationTransaction(self.store, connection), PID,
                             payload | {"hook_side": "both"}, resume=False)
        self.store.set_global("provider", "claude-code")
        direct = self.payload()
        with self.assertRaises(ValueError), self.store.tx() as connection:
            plan_run.prepare(ConversationTransaction(self.store, connection), PID,
                             direct | {"hook_side": "client"}, resume=False)
        self.assertFalse(chat.current_plan(self.store, PID).get("launched"))
        self.assertFalse(self.store.events_of(PID, "PLAN_RUN_REQUESTED"))
