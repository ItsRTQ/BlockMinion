"""Exercise an existing nine-step coding plan without running a CLI, Gradle or Minecraft."""
import json
import os
import threading
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import activity, chat, dispatch, fabric, plan_run, provider
from mod_orchestra.conversation import ConversationTransaction
from mod_orchestra.state import StateError
from mod_orchestra.validation import InputError
import test_item3d as models


PID = "m_mod"
FEATURES = ("Refined shard", "Shard recipe", "Energy core", "Core recipe", "Alien shield",
            "Shield recipe", "Energy barrier", "Ability cooldown", "Barrier particles")


class AntigravityPlan(models.Base):
    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(Path, "home", return_value=self.db.parent))
        binary = self.db.parent / "test-double.exe"
        binary.touch(mode=0o700)
        self.enterContext(patch.dict(os.environ, {k: str(binary) for k in
                          ("CRAFTCTL_AGY_BIN", "CRAFTCTL_CLAUDE_BIN", "CRAFTCTL_GEMINI_BIN")}))
        self.enterContext(patch.object(provider, "run_logged", side_effect=AssertionError("Unexpected CLI call")))
        self.ask = self.enterContext(patch.object(provider.AntigravityCliProvider, "_text", side_effect=self.reply))
        self.store.set_global("provider", "antigravity-cli")
        self.store.set_global("role_models:antigravity-cli", {"coder": "test-coder"})
        self.propose(FEATURES, 1)

    def propose(self, features, turn):
        if chat.current_plan(self.store, PID):
            chat.discard(self.store, PID)
        self.features = features
        steps = [{"action": "feature", "title": name, "text": f"Add {name} and preserve the existing drop.",
                  "acceptance": [f"{name} is available."], "after": [i] if i else []}
                 for i, name in enumerate(features)]
        chat.receive(self.store, PID, f"{PID}:CHAT:{turn}", {"reply": "Review the features.", "plan": {"steps": steps}})

    def reply(self, envelope, prompt, log_path, model, timeout):
        index = next(i for i, name in enumerate(self.features, 1) if name in envelope.title)
        self.assertEqual(model, "test-coder")
        self.assertEqual(envelope.role, "coder")
        self.assertIn(self.features[index - 1], prompt)
        ident = f"test_recipe_{index}"
        recipe = {"type": "minecraft:crafting_shapeless", "ingredients": [{"item": "minecraft:diamond"}],
                  "result": {"id": "m_mod:moon_gem", "count": index}}
        path = f"src/main/resources/data/m_mod/recipe/{ident}.json"
        result = {"files": [{"path": path, "content": json.dumps(recipe)}],
                  "produces": [ident], "summary": f"Added {ident}"}
        return provider.RunResult(0, .1, log_path, json.dumps(result))

    def review(self, *, bounded=False):
        plan = chat.view(self.store, PID)["plan"]
        if not plan.get("launched"):
            self.assertEqual(plan["launch"]["mode"], "coding")
        self.assertTrue(plan["run"]["bounded"])
        limits = {"max_runs": plan["run"]["max_runs"], "bounded": True} if bounded else {"max_runs": 1, "max_cost_usd": 5}
        return {"automatic": True, "turn": plan["turn"], "provider": "antigravity-cli",
                "plan_revision": (plan.get("launch") or {}).get("revision"), "share_source": True,
                **limits, "run_revision": plan["run"]["revision"]}

    def prepare(self, payload, resume=False):
        with self.store.tx() as con:
            return plan_run.prepare(ConversationTransaction(self.store, con), PID, payload, resume=resume)

    def _weapons(self, standalone):
        chat.discard(self.store, PID)
        steps = [{"action": "feature", "title": "Ovis weapon base",
                  "text": "Implement ONE reusable configurable weapon base class and spec record."},
                 {"action": "feature", "title": "Ovis dagger", "after": [1],
                  "text": "Using the shared Ovis weapon base from Step 1, register m_mod:ovis_dagger."},
                 {"action": "feature", "title": "Ovis spear", "after": [1], "reuse_base": 1,
                  "text": "Register m_mod:ovis_spear."}]
        chat.receive(self.store, PID, f"{PID}:CHAT:2", {"reply": "Review the weapons.", "plan": {"steps": steps}})

        def reply(envelope, prompt, log_path, model, timeout):
            if envelope.task_id.endswith(":ovis_weapon_base"):
                files = {"OvisWeaponItem": "public class OvisWeaponItem { public OvisWeaponItem() {} }",
                         "OvisWeaponSpec": "public record OvisWeaponSpec(double damage) {}"}
            else:
                self.assertIn("Required shared base: src/main/java/com/x/m/OvisWeaponItem.java", prompt)
                self.assertIn("public record OvisWeaponSpec", prompt)
                weapon = "dagger" if envelope.task_id.endswith(":ovis_dagger") else "spear"
                name = "Ovis" + weapon.title() + "Item"
                base = "SwordItem" if standalone else "OvisWeaponItem"
                files = {name: f"public class {name} extends {base} {{}}",
                         name + "Entry": f'class {name}Entry {{ Item item = Registry.register(ITEM, id("ovis_{weapon}"), new {name}()); }}'}
                if standalone:
                    files["Preview"] = 'class Preview { void draw(){preview.put("ovis_dagger", new OvisWeaponItem());} }'
            result = {"summary": "Added the weapon files.", "files": [
                {"path": f"src/main/java/com/x/m/{name}.java", "content": "package com.x.m;\n" + code}
                for name, code in files.items()]}
            return provider.RunResult(0, .1, log_path, json.dumps(result))
        self.ask.side_effect = reply

    def test_shared_weapon_rejects_standalone_before_writes(self):
        self._weapons(standalone=True)
        with self.assertRaisesRegex(StateError, "did not use the planned shared base"):
            plan_run.run(self.store, PID, *self.prepare(self.review(bounded=True)))
        self.assertEqual(self.ask.call_count, 2)
        root = self.ws / "src/main/java/com/x/m"
        self.assertTrue((root / "OvisWeaponItem.java").is_file())
        self.assertFalse((root / "OvisDaggerItem.java").exists())
        self.assertFalse((root / "OvisDaggerItemEntry.java").exists())

    def test_first_playable_sample_includes_a_variant_even_without_outcomes(self):
        from mod_orchestra import playable_sample
        self._weapons(standalone=False)
        sample = chat.view(self.store, PID)["sample"]
        self.assertEqual(sample["options"], [{"through": 2, "summary": "Ovis dagger"}])
        with self.assertRaises(InputError):
            playable_sample.decide(self.store, PID, {"action": "split", "revision": sample["revision"], "through": 1})
        self.assertFalse(self.ask.called)

    def test_shared_weapon_governs_sample_and_remainder(self):
        from mod_orchestra import playable_sample
        from release_fixture import fake_jdk, synthetic_build
        self.enterContext(fake_jdk())
        self._weapons(standalone=False)
        sample = chat.view(self.store, PID)["sample"]
        playable_sample.decide(self.store, PID, {"action": "split", "revision": sample["revision"], "through": 2})
        plan_run.run(self.store, PID, *self.prepare(self.review(bounded=True)))
        self.assertEqual(self.ask.call_count, 2)
        synthetic_build(self.store, PID)
        sample = chat.view(self.store, PID)["sample"]
        playable_sample.decide(self.store, PID, {"action": "accept", "confirmed": True, "revision": sample["revision"]})
        rest = chat.current_plan(self.store, PID)["steps"][0]
        self.assertEqual((rest["step"], rest["base_card"]), (1, "ovis_weapon_base"))
        out = plan_run.run(self.store, PID, *self.prepare(self.review(bounded=True)))
        self.assertEqual(out["stopped_because"], "Plan complete.")
        self.assertEqual(self.ask.call_count, 3)

    def test_only_the_selected_sample_can_be_shared_with_the_coder(self):
        from mod_orchestra import playable_sample
        from release_fixture import fake_jdk, synthetic_build
        self.enterContext(fake_jdk())
        full = self.review(bounded=True)
        sample = chat.view(self.store, PID)["sample"]
        self.assertEqual(sample["options"][1], {"through": 2, "summary": "Shard recipe"})
        playable_sample.decide(self.store, PID, {"action": "split", "revision": sample["revision"], "through": 2})
        with self.assertRaises(StateError):
            self.prepare(full)
        approval = self.review(bounded=True)
        self.assertEqual(approval["max_runs"], 2)
        plan_run.run(self.store, PID, *self.prepare(approval))
        self.assertEqual(self.ask.call_count, 2)
        for call in self.ask.call_args_list:
            self.assertNotIn("Ability cooldown", call.args[1])
        with self.assertRaises(StateError):
            self.prepare(full, resume=True)
        self.assertFalse(self.store.approvals(PID))
        synthetic_build(self.store, PID)
        sample = chat.view(self.store, PID)["sample"]
        playable_sample.decide(self.store, PID, {"action": "accept", "confirmed": True, "revision": sample["revision"]})
        self.assertEqual(self.review(bounded=True)["max_runs"], 7)
        self.assertEqual(self.ask.call_count, 2)
        with self.assertRaises(StateError):
            self.prepare(full)

    def test_one_launch_runs_nine_steps_with_unknown_cost_and_no_build(self):
        approved = self.review(bounded=True)
        self.assertEqual(approved["max_runs"], 9)
        for change in ({"max_runs": 10}, {"max_runs": 8}, {"bounded": False}, {"share_source": False},
                       {"hook_side": "common"}, {"max_cost_usd": 5}):
            with self.subTest(change=change), self.assertRaises(InputError):
                self.prepare(approved | change)
        self.ask.assert_not_called()
        out = plan_run.run(self.store, PID, *self.prepare(approved))
        self.assertEqual(out["stopped_because"], "Plan complete.", out)
        self.assertEqual(len(out["runs"]), 9)
        self.assertEqual(self.ask.call_count, 9)
        self.assertTrue(out["cost_unknown"])
        self.assertIsNone(out["total_cost_usd"])
        self.assertFalse(self.store.approvals(PID))
        self.assertEqual(len(self.store.events_of(PID, "PLAN_RUN_REQUESTED")), 1)
        with self.assertRaises(StateError):
            self.prepare(approved, resume=True)

    def test_thirteenth_step_requires_another_approval(self):
        self.propose(FEATURES + ("Silver", "Gold", "Copper", "Emerald"), 2)
        first = self.review(bounded=True)
        self.assertEqual(first["max_runs"], 12)
        out = plan_run.run(self.store, PID, *self.prepare(first))
        self.assertEqual(len(out["runs"]), 12)
        self.assertIn("remaining", out["stopped_because"])
        self.assertEqual(out["task_state"], "WAITING_USER")
        retry = self.review(bounded=True)
        self.assertEqual(retry["max_runs"], 1)
        with self.assertRaises(StateError):
            self.prepare(first, resume=True)
        self.assertEqual(self.ask.call_count, 12)
        out = plan_run.run(self.store, PID, *self.prepare(retry, resume=True))
        self.assertEqual(out["stopped_because"], "Plan complete.")
        self.assertEqual(self.ask.call_count, 13)

    def test_hook_request_expires_with_source_and_cannot_be_replayed(self):
        self.ask.side_effect = lambda env, prompt, path, model, timeout: provider.RunResult(
            0, .1, path, json.dumps({"requires_hooks": "common", "reason": "Adjust partial damage."}))
        plan_run.run(self.store, PID, *self.prepare(self.review(bounded=True)))
        approval = self.review(bounded=True) | {"hook_side": "common"}
        source = self.ws / "src/main/java/com/x/m/ModMain.java"
        source.write_bytes(source.read_bytes() + b"// changed\n")
        self.assertNotIn("run", chat.view(self.store, PID)["plan"])
        with self.assertRaises(StateError):
            self.prepare(approval, resume=True)
        self.assertEqual(self.ask.call_count, 1)

    def test_stop_after_current_step_requires_fresh_remaining_approval(self):
        stop = threading.Event()
        def pause(*args):
            stop.set()
            return self.reply(*args)

        self.ask.side_effect = pause
        initial = self.review(bounded=True)
        out = plan_run.run(self.store, PID, *self.prepare(initial), stop=stop)
        self.assertIn("paused", out["stopped_because"])
        self.assertEqual(out["task_state"], "WAITING_USER")
        self.assertEqual(self.ask.call_count, 1)
        with self.assertRaises(StateError):
            self.prepare(initial, resume=True)
        self.assertEqual(self.review(bounded=True)["max_runs"], 8)

    def test_changed_later_task_pauses_without_another_call(self):
        def change(*args):
            task = chat.current_plan(self.store, PID)["launched"]["applied"][-1]["tasks"][0]
            with self.store.tx() as con:
                con.execute("UPDATE tasks SET version=version+1 WHERE id=?", (task,))
            return self.reply(*args)

        self.ask.side_effect = change
        out = plan_run.run(self.store, PID, *self.prepare(self.review(bounded=True)))
        self.assertIn("changed", out["stopped_because"])
        self.assertEqual(self.ask.call_count, 1)

    def test_nine_features_pause_for_explicit_hook_then_resume_in_order(self):
        original = chat.current_plan(self.store, PID)["steps"]
        calls = []

        def shield_reply(envelope, prompt, log_path, model, timeout):
            response = self.reply(envelope, prompt, log_path, model, timeout)
            proposal = json.loads(response.raw_output)
            if self.ask.call_count == 7:
                self.assertIsNone(envelope.hook_side)
                response.raw_output = json.dumps({"requires_hooks": "common",
                                                  "reason": "Partial damage must be intercepted before armor."})
                return response
            step = self.ask.call_count - int(self.ask.call_count > 7)
            self.assertEqual(envelope.hook_side, "common" if step == 7 else None)
            if step == 5:
                proposal["files"].append({"path": "src/main/resources/assets/m_mod/models/item/alien_shield.json",
                                          "content": '{"parent":"minecraft:item/shield"}'})
                proposal["vanilla_tags"] = {"item/enchantable/durability": ["alien_shield"]}
            if step == 7:
                proposal["files"].append({"path": "src/main/java/com/x/m/mixin/BarrierMixin.java",
                    "content": "package com.x.m.mixin;\nimport org.spongepowered.asm.mixin.Mixin;\n"
                               "@Mixin(net.minecraft.world.entity.LivingEntity.class) abstract class BarrierMixin {}"})
                proposal["mixins"] = {"common": ["BarrierMixin"]}
            response.raw_output = json.dumps(proposal)
            return response

        self.ask.side_effect = shield_reply
        first = plan_run.run(self.store, PID, *self.prepare(self.review(bounded=True)))
        self.assertEqual(self.ask.call_count, 7)
        self.assertIn("permission", first["stopped_because"])
        self.assertEqual(first["runs"][-1]["task_state"], "FAILED")
        entry = {"job": "orchestrate", "started": 0, "result": first}
        banner = activity.finished_entry(self.store, PID, entry)
        self.assertEqual((banner["state"], banner["step"]["target"]), ("waiting", {"tab": "chat"}))
        first["hook_request_run"] = "other"
        self.assertEqual(activity.finished_entry(self.store, PID, entry)["state"], "failed")
        self.assertFalse((self.res / "m_mod.blockminion.mixins.json").exists())
        run = chat.view(self.store, PID)["plan"]["run"]
        self.assertTrue(run["retry"])
        self.assertEqual(run["hook_request"]["side"], "common")
        self.assertIn("Partial damage", run["hook_request"]["reason"])
        self.assertEqual(run["max_runs"], 3)
        retry = self.review(bounded=True)
        for change in ({}, {"hook_side": "both"}, {"hook_side": "client"}):
            with self.subTest(change=change), self.assertRaises(InputError):
                self.prepare(retry | change, resume=True)
        self.assertEqual(self.ask.call_count, 7)
        out = plan_run.run(self.store, PID, *self.prepare(retry | {"hook_side": "common"}, resume=True))
        self.assertEqual(self.ask.call_count, 10)
        calls = [item["task"] for item in first["runs"][:-1] + out["runs"]]
        for i in range(1, 10):
            self.assertTrue((self.res / f"data/m_mod/recipe/test_recipe_{i}.json").is_file())
            self.assertEqual(self.store.approvals(PID), [])
        plan = chat.view(self.store, PID)["plan"]
        self.assertEqual(plan["steps"], original)
        self.assertEqual(plan["progress"]["done"], 9)
        self.assertEqual(calls, [row["tasks"][0] for row in plan["launched"]["applied"]])
        self.assertNotIn("run", plan)
        self.assertEqual(fabric.validate_generated(self.ws)["status"], "PASS")
        self.assertEqual(self.store.project(PID)["status"], "SOURCE_GENERATED_UNVERIFIED")
        tag = self.res / "data/minecraft/tags/item/enchantable/durability.json"
        self.assertIn("m_mod:alien_shield", json.loads(tag.read_text())["values"])
        config = "m_mod.blockminion.mixins.json"
        self.assertIn(config, json.loads((self.res / "fabric.mod.json").read_text())["mixins"])
        self.assertEqual(json.loads((self.res / config).read_text())["mixins"], ["BarrierMixin"])
        approvals = [e["payload"]["coding"] for e in self.store.events_of(PID, "PLAN_RUN_REQUESTED")]
        self.assertEqual([c["step"] for c in approvals if c["hook_side"]], [7])
        self.assertEqual(out["stopped_because"], "Plan complete.")

    def test_retry_old_seventh_failure_then_approve_formatted_hook_request(self):
        reason = ("**Partial absorption** requires changing damage after normal blocking.\n"
                  "\t`ALLOW_DAMAGE` can only cancel an entire hit before mitigation. "
                  "A hit that exceeds the remaining barrier must still deal its leftover damage. "
                  "The change must preserve ordinary shield behavior and apply armor only to the remaining "
                  "damage without replaying the hit.")
        calls = []

        def respond(envelope, *args):
            response = self.reply(envelope, *args)
            calls.append((envelope.task_id, envelope.hook_side))
            if len(calls) in (7, 8):
                response.raw_output = json.dumps({"requires_hooks": "common", "reason": reason})
            return response

        self.ask.side_effect = respond
        # Recreate the old validator's failure without rewriting task or plan history.
        with patch("mod_orchestra.fabric_integrations._explanation",
                   side_effect=StateError("Invalid explanation for changing Minecraft behavior.")):
            with self.assertRaisesRegex(StateError, "Invalid explanation"):
                plan_run.run(self.store, PID, *self.prepare(self.review(bounded=True)))
        self.assertEqual(chat.view(self.store, PID)["plan"]["progress"]["done"], 6)
        retry = self.review(bounded=True)
        self.assertEqual(retry["max_runs"], 3)
        plan_run.run(self.store, PID, *self.prepare(retry, resume=True))
        plan = chat.view(self.store, PID)["plan"]
        self.assertEqual(plan["progress"]["done"], 6)
        self.assertEqual(plan["run"]["hook_request"]["reason"],
                         " ".join(reason.replace("**", "").replace("`", "").split()))
        self.assertEqual(len(calls), 8)
        approval = self.review(bounded=True) | {"hook_side": "common"}
        plan_run.run(self.store, PID, *self.prepare(approval, resume=True))
        plan = chat.view(self.store, PID)["plan"]
        self.assertEqual(plan["progress"]["done"], 9)
        ids = [row["tasks"][0] for row in plan["launched"]["applied"]]
        self.assertEqual(calls, [(task, None) for task in ids[:7]] +
                         [(ids[6], None), (ids[6], "common"), (ids[7], None), (ids[8], None)])

    def test_retry_eighth_step_after_two_json_failures_keeps_prior_work_private(self):
        calls = []
        before = {}
        secret = "private-response-canary-7a12"

        def sources():
            return {p: p.read_bytes() for p in (self.ws / "src").rglob("*") if p.is_file()}

        def respond(envelope, *args):
            response = self.reply(envelope, *args)
            calls.append((envelope.task_id, envelope.hook_side))
            if len(calls) == 7:
                response.raw_output = json.dumps({"requires_hooks": "common",
                                                  "reason": "Intercept partial damage before armor."})
            elif len(calls) in (9, 10):
                if not before:
                    before.update(sources())
                response.raw_output = '{"summary":"' + secret + '",\n"files":]}'
            elif len(calls) == 11:
                response.raw_output = "\ufeff```JsOn\n" + response.raw_output + "\n```"
            return response

        self.ask.side_effect = respond
        plan_run.run(self.store, PID, *self.prepare(self.review(bounded=True)))
        approval = self.review(bounded=True) | {"hook_side": "common"}
        for expected_calls in (9, 10):
            with self.assertRaisesRegex(StateError, r"JSON: .*line 2, column \d+") as failure:
                plan_run.run(self.store, PID, *self.prepare(approval, resume=True))
            self.assertEqual(len(calls), expected_calls)
            self.assertEqual(sources(), before)
            view = chat.view(self.store, PID)
            plan = view["plan"]
            self.assertEqual(plan["progress"]["done"], 7)
            self.assertEqual(plan["progress"]["steps"][7]["error"], str(failure.exception))
            self.assertTrue(plan["run"]["retry"])
            self.assertNotIn("hook_request", plan["run"])
            self.assertEqual(plan["run"]["max_runs"], 2)
            self.assertNotIn(secret, str((view, self.store.runs(PID), self.store.events(PID, 500))))
            for log in (self.ws / ".mod-orchestra/runs").glob("*.log"):
                self.assertNotIn(secret.encode(), log.read_bytes())
            with self.assertRaises(StateError):
                self.prepare(approval, resume=True)
            approval = self.review(bounded=True)

        result = plan_run.run(self.store, PID, *self.prepare(approval, resume=True))
        self.assertEqual(result["stopped_because"], "Plan complete.")
        ids = [row["tasks"][0] for row in plan["launched"]["applied"]]
        self.assertEqual(calls, [(task, None) for task in ids[:7]] +
                         [(ids[6], "common")] + [(ids[7], None)] * 3 + [(ids[8], None)])
        self.assertEqual([run["task"] for run in result["runs"]], ids[7:])
        self.assertEqual(chat.view(self.store, PID)["plan"]["progress"]["done"], 9)

    def test_failed_reply_requires_a_fresh_explicit_retry(self):
        first = self.review()
        self.ask.side_effect = lambda envelope, prompt, log, model, timeout: provider.RunResult(0, .1, log, "oops")
        with self.assertRaisesRegex(StateError, "JSON"):
            plan_run.run(self.store, PID, *self.prepare(first))
        self.assertEqual(self.ask.call_count, 1)
        plan = chat.view(self.store, PID)["plan"]
        self.assertEqual(plan["progress"]["state"], "stopped")
        self.assertTrue(plan["run"]["retry"])
        retry = self.review()
        with self.assertRaises(StateError):
            self.prepare(first, resume=True)
        with self.assertRaises(InputError):
            self.prepare(retry | {"share_source": False}, resume=True)
        self.assertEqual(self.ask.call_count, 1)
        self.ask.side_effect = self.reply
        out = plan_run.run(self.store, PID, *self.prepare(retry, resume=True))
        self.assertEqual(out["runs"][0]["task_state"], "DONE")
        self.assertEqual(self.ask.call_count, 2)
        self.assertEqual(chat.view(self.store, PID)["plan"]["progress"]["done"], 1)
        with self.assertRaises(StateError):
            self.prepare(retry, resume=True)

    def test_changed_source_invalidates_review_without_sending_anything(self):
        payload = self.review()
        source = self.ws / "src/main/java/com/x/m/ModMain.java"
        source.write_bytes(source.read_bytes() + b"// local edit\n")
        with self.assertRaises(StateError):
            self.prepare(payload)
        self.assertFalse(chat.current_plan(self.store, PID).get("launched"))
        self.ask.assert_not_called()

    def test_provider_change_while_waiting_rejects_proposed_files(self):
        def switched(*args):
            self.store.set_global("provider", "claude-code")
            return self.reply(*args)
        self.ask.side_effect = switched
        with self.assertRaisesRegex(StateError, "provider changed"):
            plan_run.run(self.store, PID, *self.prepare(self.review()))
        self.assertEqual(self.ask.call_count, 1)
        self.assertFalse((self.res / "data/m_mod/recipe/test_recipe_1.json").exists())
        self.assertEqual(self.store.approvals(PID), [])

    def test_change_uses_restricted_cli_transport_and_metadata_log(self):
        chat.discard(self.store, PID)
        chat.receive(self.store, PID, f"{PID}:CHAT:2", {"reply": "Review", "plan": {"steps": [
            {"action": "change", "card": "moon_gem", "text": "Add a gem color constant."}]}})
        path = "src/main/java/com/x/m/GemColor.java"
        code = "package com.x.m;\nfinal class GemColor { static final int RGB = 0x123456; }\n"

        def respond(cmd, *, cwd, stdin_text, log, **kwargs):
            self.assertFalse(cwd.is_relative_to(self.ws))
            self.assertIn("--mode=plan", cmd)
            self.assertIn("--no-server", cmd)
            self.assertNotIn("--dangerously-skip-permissions", cmd)
            settings = json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text())
            self.assertEqual(settings["permissions"]["allow"], [])
            self.assertTrue({"command(*)", "mcp(*)", "read_file(*)", "write_file(*)",
                             "read_url(*)", "execute_url(*)"} <= set(settings["permissions"]["deny"]))
            prompt = json.loads(stdin_text)["message"]["content"]
            self.assertIn("Add a gem color constant", prompt)
            self.assertIn("ModMain.java", prompt)
            proposal = {"files": [{"path": path, "content": code}], "summary": "Added a color constant."}
            log.write_text(json.dumps({"event": "result", "result": {"status": "SUCCESS",
                                                                      "response": json.dumps(proposal)}}))
            return {"exit_code": 0, "duration_s": .1, "killed": False}

        with patch.object(provider.AntigravityCliProvider, "_text", provider.GeminiCliProvider._text), \
                patch.object(provider, "run_logged", side_effect=respond) as transport:
            out = plan_run.run(self.store, PID, *self.prepare(self.review()))
        transport.assert_called_once()
        self.assertEqual(out["stopped_because"], "Plan complete.")
        self.assertEqual((self.ws / path).read_text(), code)
        log = Path(self.store.runs(PID)[0]["log_path"]).read_text()
        self.assertIn(path, log)
        self.assertNotIn("0x123456", log)

    def test_no_implicit_consent_or_unreviewed_worker(self):
        payload = self.review()
        for key in ("share_source", "run_revision", "plan_revision"):
            with self.subTest(key=key), self.assertRaises((InputError, StateError)):
                self.prepare({k: v for k, v in payload.items() if k != key})
        self.assertFalse(chat.current_plan(self.store, PID).get("launched"))
        tid = f"{PID}:FEATURE:unrelated"
        self.store.add_task(PID, tid, "coder", "Unrelated feature")
        with self.assertRaises(StateError):
            dispatch.dispatch(self.store, PID, task_id=tid)
        self.ask.assert_not_called()

    def test_switch_invalidates_review_and_preserves_existing_provider_modes(self):
        payload = self.review()
        self.store.set_global("provider", "gemini-cli")
        blocked = chat.view(self.store, PID)["plan"]
        self.assertEqual(blocked["launch"]["mode"], "blocked")
        self.assertNotIn("run", blocked)
        self.store.set_global("provider", "claude-code")
        direct = chat.view(self.store, PID)["plan"]
        self.assertEqual(direct["launch"]["mode"], "direct")
        self.assertEqual(direct["run"]["max_runs"], plan_run.MAX_CALLS)
        with self.assertRaises(StateError):
            self.prepare(payload)
        self.assertFalse(chat.current_plan(self.store, PID).get("launched"))
        self.ask.assert_not_called()
