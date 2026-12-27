"""Scoped coding proposals use disposable project files, never CLI processes."""
import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from mod_orchestra import code_bridge as bridge
from mod_orchestra.fabric import accept_changes
from mod_orchestra.provider import RunResult, TaskEnvelope
from mod_orchestra.state import StateError

MAIN = "src/main/java/com/example/ovis/ModMain.java"
MODEL = "src/main/resources/assets/ovis/models/item/shard.json"
ICON = "src/main/resources/assets/ovis/textures/item/shard.png"
TAG_KEY = "item/enchantable/durability"
TAG = "src/main/resources/data/minecraft/tags/" + TAG_KEY + ".json"
DESCRIPTOR = "src/main/resources/fabric.mod.json"
CONFIG = "src/main/resources/ovis.blockminion.mixins.json"
MIXIN = "src/main/java/com/example/ovis/mixin/BarrierMixin.java"
JAVA = """package com.example.ovis.mixin;
import org.spongepowered.asm.mixin.Mixin;
import net.minecraft.world.entity.LivingEntity;
@Mixin(LivingEntity.class)
public abstract class BarrierMixin {}
"""
CLASS = "package com.example.ovis;\npublic class ModMain { }"
CHANGE = CLASS.replace("{ }", "{ int marker; }")


class CodingBridge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.main = self.root / MAIN
        self.main.parent.mkdir(parents=True)
        self.main.write_bytes(CLASS.encode())
        self.spec = SimpleNamespace(mod_id="ovis", package="com.example.ovis")
        self.log = self.root / ".mod-orchestra/runs/42.log"
        self.manifest = self.root / ".mod-orchestra/generation-manifest.json"
        self.manifest.parent.mkdir()
        self.manifest.write_text(json.dumps({"files": {MAIN: hashlib.sha256(CLASS.encode()).hexdigest()}}))
        self.revision = bridge.revision(self.root, self.spec)
        self.envelope = TaskEnvelope("ovis", "ovis:FEATURE:shard", "coder", "Add shard", self.root,
                                     "private packet", "Add a new shard.")
        self.check = Mock()
        self.payload = {"summary": "Created shard", "produces": ["shard"],
                        "files": [{"path": MAIN, "content": CHANGE}, {"path": MODEL, "content": '{"parent":"item/generated"}'}]}

    def submit(self, callback=None, *, raw=None):
        def ask(prompt):
            self.assertIn("Add a new shard", prompt)
            self.assertIn("public class ModMain", prompt)
            self.assertNotIn("private packet", prompt)
            self.assertNotIn("excluded", prompt)
            self.assertTrue(self.check.called)
            if callback:
                callback()
            return RunResult(0, 0.3, self.log, json.dumps(self.payload) if raw is None else raw)
        return bridge.run_code(self.envelope, self.spec, self.revision, self.check, ask, self.log)

    def test_scoped_delivery_and_rollback_including_manifest(self):
        (self.root / "build.gradle").write_text("excluded")
        (self.main.parent / "Private.java").write_text("excluded")
        self.payload["sprites"] = {"shard": {"palette": {"G": "#112233"}, "rows": ["G." * 8] * 16}}
        result, undo = self.submit()
        self.assertEqual(self.check.call_count, 2)
        self.assertFalse(result.raw_output)
        self.assertNotIn("marker", self.log.read_text())
        self.assertEqual(result.handoff["card"]["produces"], ["shard"])
        self.assertEqual(result.handoff["changed_files"], sorted([MAIN, MODEL, ICON]))
        self.assertEqual(result.handoff["evidence"]["level"], "STATIC")
        self.assertTrue((self.root / ICON).read_bytes().startswith(b"\x89PNG"))
        self.assertEqual(self.main.read_text(), CHANGE)
        accept_changes(self.root, run_id="42", actor="coder", changed=result.handoff["changed_files"])
        self.assertNotEqual(bridge.revision(self.root, self.spec), self.revision)
        undo()
        self.assertEqual(self.main.read_text(), CLASS)
        self.assertFalse((self.root / ICON).exists())
        self.assertFalse((self.root / MODEL).exists())
        self.assertEqual(bridge.revision(self.root, self.spec), self.revision)

    def test_proposal_out_of_scope_or_incomplete_writes_nothing(self):
        for path in ["build.gradle", MAIN.swapcase(), MAIN, MAIN.replace("ModMain", "CON"),
                     MODEL.replace("/ovis/", "/other/"), MODEL.replace("shard", "../shard"),
                     "src/main/resources/fabric.mod.json", MODEL + ":ads", self.main.as_posix()]:
            with self.subTest(path=path), self.assertRaises(StateError):
                self.payload["files"][1]["path"] = path
                self.submit()
        self.assertEqual(self.main.read_text(), CLASS)

    def test_continuation_requires_exact_accepted_changes(self):
        result, delivery = self.submit()
        accept_changes(self.root, run_id="42", actor="agent:coder", changed=result.handoff["changed_files"])
        self.assertEqual(delivery.verified_revision(), bridge.revision(self.root, self.spec))
        other = self.main.parent / "Added.java"
        other.write_text("package com.example.ovis; class Added {}")
        accept_changes(self.root, run_id="other", actor="agent:coder",
                       changed=[other.relative_to(self.root).as_posix()])
        with self.assertRaisesRegex(StateError, "differs"):
            delivery.verified_revision()

    def test_concurrent_edit_hashed_in_our_run_is_not_approved_source(self):
        result, delivery = self.submit()
        self.main.write_text(CLASS + " // extra")
        accept_changes(self.root, run_id="42", actor="agent:coder", changed=result.handoff["changed_files"])
        with self.assertRaisesRegex(StateError, "differs"):
            delivery.verified_revision()
        delivery.rollback()
        self.assertEqual(self.main.read_text(), CLASS + " // extra")
        self.assertFalse((self.root / MODEL).exists())

    def test_stale_source_or_revoked_consent_discards_result(self):
        self.check.side_effect = [None, StateError("revoked")]
        with self.assertRaisesRegex(StateError, "revoked"):
            self.submit()
        self.check.side_effect = None
        with self.assertRaises(StateError):
            self.submit(lambda: self.main.write_text("user edit"))
        self.assertEqual(self.main.read_text(), "user edit")
        self.assertFalse((self.root / MODEL).exists())

    def test_untracked_collision_rolls_back_prior_writes(self):
        model = self.root / MODEL
        model.parent.mkdir(parents=True)
        model.write_text("local file")
        with self.assertRaises(StateError):
            self.submit()
        self.assertEqual(self.main.read_text(), CLASS)
        self.assertEqual(model.read_text(), "local file")

    def test_non_json_numbers_and_duplicate_keys_are_rejected(self):
        for malformed in ('{"n":NaN}', '{"n":Infinity}', '{"n":-Infinity}', '{"k":3,"k":4}'):
            with self.subTest(content=malformed), self.assertRaises(StateError):
                self.payload["files"][1]["content"] = malformed
                self.submit()
        self.assertEqual(self.main.read_text(), CLASS)
        self.assertFalse((self.root / MODEL).exists())

    def test_outer_wrapper_only_preserves_escaped_java_and_resource_bytes(self):
        java = CHANGE + '\r\n// "quoted" \\path ``` \u2603\n'
        resource = ' \n{"text":"quoted \\"name\\""}\t'
        self.payload["files"][0]["content"] = java
        self.payload["files"][1]["content"] = resource
        body = json.dumps(self.payload)
        for i, raw in enumerate([" \ufeff\n" + body + "\t", "```\n" + body + "\n```",
                                 "```json" + body + "```", "```" + body + "```",
                                 "\ufeff ``` JsOn \r\n\ufeff" + body + "\r\n```  "]):
            with self.subTest(i=i):
                self.log = self.log.with_name(f"{i}.log")
                _, undo = self.submit(raw=raw)
                self.assertEqual(self.main.read_bytes(), java.encode())
                self.assertEqual((self.root / MODEL).read_bytes(), resource.encode())
                undo()

    def test_invalid_outer_json_reports_category_without_echoing_worker_text(self):
        valid = json.dumps(self.payload)
        sentinel = "private_input_sentinel"
        for raw, category in (
            (valid + "\n" + valid, "unexpected trailing data at line 2, column 1"),
            (sentinel + valid, "syntax error at line 1, column 1"),
            ("```json\n" + valid + "\n```\n```\n" + valid + "\n```", "unexpected trailing data"),
            ("```json\n" + valid, "syntax error"),
            ("```" + " " * 100000 + "invalid```", "syntax error"),
            ("```java\n" + valid + "\n```", "syntax error"),
            ('{"private_input_sentinel":1,"private_input_sentinel":2}', "duplicate key"),
            ('{"private_input_sentinel":1e500}', "non-finite number"),
            (r'{"private_input_sentinel":"\z"}', "invalid escape"),
            (r'{"private_input_sentinel":"\ud800"}', "invalid Unicode"),
            ('{"private_input_sentinel":"\ud800"}', "invalid Unicode"),
            ('{"private_input_sentinel":"\n"}', "unescaped control character"),
            ("[" * 140 + "0" + "]" * 140, "excessive nesting"),
        ):
            with self.subTest(category=category), self.assertRaises(StateError) as err:
                self.submit(raw=raw)
            message = str(err.exception)
            self.assertIn("Antigravity proposal JSON: " + category, message)
            self.assertNotIn(sentinel, message)
            self.assertNotIn(MAIN, message)
        self.assertFalse(self.log.exists())
        self.assertEqual(self.main.read_text(), CLASS)
        self.assertFalse((self.root / MODEL).exists())

    def test_resource_errors_are_ordinal_and_never_unwrapped(self):
        for text in ('```json\n{}\n```', '\ufeff{}', '{"private_input_sentinel":1e900}',
                     r'{"private_input_sentinel":"\ud800"}', '{"private_input_sentinel":\n}'):
            self.payload["files"][1]["content"] = text
            with self.assertRaises(StateError) as err:
                self.submit()
            self.assertIn("Proposed resource (file 2) JSON:", str(err.exception))
            self.assertNotIn("private_input_sentinel", str(err.exception))
            self.assertNotIn(MODEL, str(err.exception))
        self.assertEqual(self.main.read_text(), CLASS)
        self.assertFalse((self.root / MODEL).exists())
        self.assertFalse(self.log.exists())

    def test_malformed_local_metadata_is_distinct_and_stops_before_sending(self):
        descriptor = self.track(DESCRIPTOR, {"id": "ovis"})
        descriptor.write_text('{"private_input_sentinel":\n}')
        accept_changes(self.root, run_id="earlier", actor="coder", changed=[DESCRIPTOR])
        with self.assertRaises(StateError) as err:
            self.submit()
        self.assertEqual(str(err.exception), "Local Fabric metadata JSON: syntax error at line 2, column 1.")
        self.manifest.write_text('{"private_input_sentinel":\n}')
        with self.assertRaises(StateError) as err:
            self.submit()
        self.assertEqual(str(err.exception), "Local manifest JSON: syntax error at line 2, column 1.")
        self.check.assert_not_called()

    def test_projected_source_must_fit_next_review(self):
        for limit, value in (("_MAX_SOURCE", len(CLASS)), ("_MAX_FILES", 1)):
            with self.subTest(limit=limit), patch.object(bridge, limit, value):
                self.assertEqual(bridge.revision(self.root, self.spec), self.revision)
                with self.assertRaisesRegex(StateError, "would exceed"):
                    self.submit()
                self.assertEqual(self.main.read_text(), CLASS)
                self.assertFalse((self.root / MODEL).exists())

    def test_link_or_secret_stops_before_call(self):
        self.main.write_text('String password = "1234567";')
        accept_changes(self.root, run_id="1", actor="coder", changed=[MAIN])
        with self.assertRaises(StateError):
            self.submit()
        self.check.assert_not_called()
        self.main.write_bytes(CLASS.encode())
        os.link(self.main, self.root / "alias")
        with self.assertRaises(StateError):
            self.submit()
        self.check.assert_not_called()

    def track(self, path, document):
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(document))
        accept_changes(self.root, run_id="earlier", actor="coder", changed=[path])
        self.revision = bridge.revision(self.root, self.spec)
        return target

    def test_vanilla_tag_additive_local_and_rollback(self):
        initial = {"replace": False, "values": ["ovis:excluded", {"id": "ovis:another", "required": False}]}
        tag = self.track(TAG, initial)
        original = tag.read_bytes()
        self.payload["vanilla_tags"] = {TAG_KEY: ["shard", "shard"]}
        result, undo = self.submit()
        self.assertEqual(result.handoff["changed_files"], sorted([MAIN, MODEL, TAG]))
        self.assertEqual(json.loads(tag.read_bytes()), {"replace": False, "values": initial["values"] + ["ovis:shard"]})
        accept_changes(self.root, run_id="42", actor="coder", changed=result.handoff["changed_files"])
        self.assertNotEqual(bridge.revision(self.root, self.spec), self.revision)
        undo()
        self.assertEqual(tag.read_bytes(), original)
        self.assertEqual(bridge.revision(self.root, self.spec), self.revision)

    def test_tag_only_for_previously_supplied_item(self):
        self.track(MODEL, {"parent": "item/generated"})
        self.payload.update(files=[], produces=[], vanilla_tags={TAG_KEY: ["shard"]})
        result, undo = self.submit()
        self.assertEqual(result.handoff["changed_files"], [TAG])
        self.assertEqual(json.loads((self.root / TAG).read_text()), {"replace": False, "values": ["ovis:shard"]})
        undo()
        self.assertFalse((self.root / TAG).exists())

    def test_vanilla_tag_keeps_existing_optional_member_unchanged(self):
        tag = self.track(TAG, {"values": [{"id": "ovis:shard", "required": False}]})
        original = tag.read_bytes()
        self.payload["vanilla_tags"] = {TAG_KEY: ["shard"]}
        result, _ = self.submit()
        self.assertNotIn(TAG, result.handoff["changed_files"])
        self.assertEqual(tag.read_bytes(), original)

    def test_vanilla_tag_cannot_use_linked_file(self):
        tag = self.track(TAG, {"values": []})
        self.payload["vanilla_tags"] = {TAG_KEY: ["shard"]}
        os.link(tag, self.root / "tag_alias.json")
        with self.assertRaises(StateError):
            self.submit()
        self.check.assert_not_called()

    def test_reserved_vanilla_mod_namespace_cannot_bypass_integration_rules(self):
        self.spec.mod_id = "minecraft"
        with self.assertRaises(bridge.CodingSourceError):
            bridge.revision(self.root, self.spec)

    def test_no_arbitrary_vanilla_writes_or_foreign_ids(self):
        self.payload["produces"].append("absent")
        invalid = [{TAG_KEY: [entry]} for entry in ("#minecraft:axes", "other:id", "absent", 1, "../")]
        for tags in invalid + [{"../item/axes": ["shard"]}, {"unknown": ["shard"]}, {TAG_KEY: {"replace": True}}]:
            with self.subTest(tags=tags), self.assertRaises(StateError):
                self.payload["vanilla_tags"] = tags
                self.submit()
        self.payload["vanilla_tags"] = {TAG_KEY: ["shard"]}
        self.payload["files"].append({"path": TAG, "content": "{}"})
        with self.assertRaises(StateError):
            self.submit()
        self.assertEqual(self.main.read_text(), CLASS)

    def test_vanilla_tag_requires_tracked_current_additive_file(self):
        self.payload["vanilla_tags"] = {TAG_KEY: ["shard"]}
        tag = self.root / TAG
        tag.parent.mkdir(parents=True)
        tag.write_text("external")
        with self.assertRaises(StateError):
            self.submit()
        self.assertEqual(tag.read_text(), "external")
        self.track(TAG, {"replace": True, "values": []})
        with self.assertRaises(StateError):
            self.submit()
        self.track(TAG, {"values": ["ovis:excluded"]})
        with self.assertRaisesRegex(StateError, "changed"):
            self.submit(lambda: tag.write_text("user edit"))
        self.assertEqual(tag.read_text(), "user edit")
        self.assertEqual(self.main.read_text(), CLASS)

    def setup_hook(self):
        descriptor = self.track(DESCRIPTOR, {"id": "ovis", "schemaVersion": 1,
            "entrypoints": {"main": ["com.example.ovis.ModMain"]}, "depends": {"excluded": "*"}})
        self.envelope.hook_side = "common"
        self.payload.update(mixins={"common": ["BarrierMixin"]}, files=[{"path": MIXIN, "content": JAVA}])
        return descriptor

    def test_register_mixin_and_tag_together_and_undo(self):
        descriptor = self.setup_hook()
        before = descriptor.read_bytes()
        self.payload["files"].append({"path": MODEL, "content": '{"parent":"item/generated"}'})
        self.payload["vanilla_tags"] = {TAG_KEY: ["shard"]}
        result, undo = self.submit()
        tracked = sorted([CONFIG, DESCRIPTOR, MIXIN, MODEL, TAG])
        self.assertEqual(result.handoff["changed_files"], tracked)
        self.assertEqual(json.loads(descriptor.read_bytes()),
                         {**json.loads(before), "mixins": ["ovis.blockminion.mixins.json"]})
        config = json.loads((self.root / CONFIG).read_bytes())
        self.assertEqual(config["mixins"], ["BarrierMixin"])
        self.assertEqual(config["client"], [])
        self.assertEqual(config["package"], "com.example.ovis.mixin")
        self.assertNotIn("plugin", config)
        self.assertNotIn("refmap", config)
        accept_changes(self.root, run_id="42", actor="coder", changed=tracked)
        undo()
        self.assertEqual(descriptor.read_bytes(), before)
        self.assertEqual(bridge.revision(self.root, self.spec), self.revision)
        for path in (CONFIG, MIXIN, MODEL, TAG):
            self.assertFalse((self.root / path).exists())

    def test_hook_registration_and_edits_require_matching_step_consent(self):
        self.setup_hook()
        for side in (None, "client", "not-a-side"):
            with self.subTest(side=side), self.assertRaises(StateError):
                self.envelope.hook_side = side
                self.submit()
        self.assertFalse((self.root / MIXIN).exists())
        self.envelope.hook_side = "common"
        first, _ = self.submit()
        accept_changes(self.root, run_id="42", actor="coder", changed=first.handoff["changed_files"])
        self.revision = bridge.revision(self.root, self.spec)
        self.log = self.log.with_name("43.log")
        del self.payload["mixins"]
        self.payload["files"][0]["content"] = JAVA + "// changed\n"
        for side in (None, "client"):
            with self.subTest(side=side), self.assertRaises(StateError):
                self.envelope.hook_side = side
                self.submit()
        self.assertEqual((self.root / MIXIN).read_text(), JAVA)
        self.envelope.hook_side = "both"
        self.payload["mixins"] = {"client": ["BarrierMixin"]}
        with self.assertRaises(StateError):
            self.submit()
        self.payload["mixins"] = {"client": ["DisplayMixin"]}
        self.payload["files"].append({"path": MIXIN.replace("Barrier", "Display"),
                                      "content": JAVA.replace("Barrier", "Display")})
        result, _ = self.submit()
        self.assertNotIn(DESCRIPTOR, result.handoff["changed_files"])
        config = json.loads((self.root / CONFIG).read_bytes())
        self.assertEqual(config["mixins"], ["BarrierMixin"])
        self.assertEqual(config["client"], ["DisplayMixin"])

    def test_unsafe_mixin_classes_config_or_implicit_registration_rejected(self):
        self.setup_hook()
        for fields in ({"mixins": {"common": ["../BarrierMixin"]}},
                       {"mixins": {"common": ["BarrierMixin", "BarrierMixin"]}},
                       {"mixins": {"plugin": ["BarrierMixin"]}}, {"mixins": {}},
                       {"files": []}, {"files": [{"path": CONFIG, "content": "{}"}]},
                       {"files": [{"path": MIXIN, "content": JAVA.replace("@Mixin", "// @Mixin")}]},
                       {"files": [{"path": MIXIN, "content": JAVA.replace("BarrierMixin", "WrongMixin")}]}):
            with self.subTest(fields=fields), self.assertRaises(StateError):
                with patch.dict(self.payload, fields):
                    self.submit()
        self.assertFalse((self.root / CONFIG).exists())
        self.assertFalse((self.root / MIXIN).exists())

    def test_unrelated_mixin_registration_protected_and_preserved(self):
        self.setup_hook()
        old = self.track("src/main/resources/other.mixins.json", {
            "package": "com.example.ovis", "mixins": ["ModMain"], "refmap": "excluded"})
        descriptor = self.track(DESCRIPTOR, {"id": "ovis", "mixins": ["other.mixins.json"]})
        initial = old.read_bytes()
        with patch.dict(self.payload, {"files": [{"path": MAIN, "content": CHANGE}], "mixins": {}}):
            with self.assertRaises(StateError):
                self.submit()
        self.assertEqual(self.main.read_text(), CLASS)
        self.submit()
        self.assertEqual(json.loads(descriptor.read_bytes())["mixins"], ["other.mixins.json", Path(CONFIG).name])
        self.assertEqual(old.read_bytes(), initial)

    def test_mixin_annotation_must_target_the_named_top_level_class(self):
        self.setup_hook()
        for code in (JAVA.replace("public abstract", "class Helper {} public abstract"),
                     JAVA.replace("@Mixin", "class Helper { @Mixin") + "}",
                     JAVA.replace("@Mixin", "/* @Mixin").replace("class)", "class) */")):
            with self.subTest(code=code), self.assertRaisesRegex(StateError, "top-level class"):
                self.payload["files"][0]["content"] = code
                self.submit()
        self.assertFalse((self.root / MIXIN).exists())
        self.assertFalse((self.root / CONFIG).exists())

    def test_stale_or_untracked_hook_metadata_cannot_be_replaced(self):
        descriptor = self.setup_hook()
        config = self.root / CONFIG
        config.write_text("existing file")
        with self.assertRaises(StateError):
            self.submit()
        self.assertFalse((self.root / MIXIN).exists())
        self.assertEqual(config.read_text(), "existing file")
        self.check.assert_not_called()
        config.unlink()
        with self.assertRaisesRegex(StateError, "changed"):
            self.submit(lambda: descriptor.write_text("manual change"))
        self.assertEqual(descriptor.read_text(), "manual change")
        self.assertFalse((self.root / MIXIN).exists())

    def test_hook_request_explains_review_without_writing(self):
        for side in ("common", "client", "both"):
            self.payload = {"requires_hooks": side}
            with self.subTest(side=side), self.assertRaisesRegex(StateError, "Retry step") as error:
                self.submit()
            self.assertNotIsInstance(error.exception, bridge.fabric_integrations.HookReview)
        self.payload.update(summary="bad", files=[{"path": MAIN, "content": CHANGE}])
        with self.assertRaises(StateError):
            self.submit()
        self.assertEqual(self.main.read_text(), CLASS)
        self.assertFalse(self.log.exists())

    def test_minimal_route_guidance_and_bounded_justifications(self):
        prompt = bridge._prompt(self.envelope, self.spec, {})
        for rule in ("UseItemCallback", "HudRenderCallback", "ALLOW_DAMAGE", "AFTER_DAMAGE", "before armor"):
            self.assertIn(rule, prompt)
        common = "Ordinary events can cancel a hit but cannot absorb only part of it."
        client = "The shield blocks the view unless its built-in rendering changes."
        for side, reason in (("common", common), ("client", client),
                             ("both", {"common": common, "client": client})):
            self.payload = {"requires_hooks": side, "reason": reason}
            with self.assertRaises(bridge.fabric_integrations.HookReview) as pause:
                self.submit()
            self.assertEqual(pause.exception.request, {"side": side,
                "reason": common + " " + client if side == "both" else reason})
        self.assertEqual(self.main.read_text(), CLASS)
        self.assertFalse(self.log.exists())

    def test_formatted_explanations_keep_complete_text_and_identifiers(self):
        order = "Shield -> barrier -> armor depends on damage > 12 or damage < 12."
        for side, reason, expected in (
            ("common", order, order),
            ("client", "  **Render**\r\n\t`ALLOW_DAMAGE` *here*\u00a0_only_. ", "Render ALLOW_DAMAGE here only."),
            ("common", "A" * 1200, "A" * 1200),
            ("both", {"common": "A" * 600, "client": "B" * 600}, "A" * 600 + " " + "B" * 600),
        ):
            self.payload = {"requires_hooks": side, "reason": reason}
            with self.assertRaises(bridge.fabric_integrations.HookReview) as pause:
                self.submit()
            self.assertEqual(pause.exception.request["reason"], expected)

    def test_hook_reason_validation_and_stale_request(self):
        for side, reason in (("invalid", "why"), ("common", None), ("client", "A" * 1201),
                             ("common", "line\x00break"), ("client", "bidi\u202e"), ("client", "ok\x0b"),
                             ("common", "https://example.org"), ("client", "[see](url)"), ("client", "www.example.org"),
                             ("common", "  **\t\n`"), ("common", "..."), ("common", "<b>fake</b>"), ("client", "[redacted]"),
                             ("common", "<IMG src=x>"), ("common", "<!--comment-->"), ("client", "</button>"),
                             ("both", {"common": "A" * 601, "client": "Other"}),
                             ("both", "one"), ("both", {"common": "**Same**\nidea", "client": "same `idea`"})):
            self.payload = {"requires_hooks": side, "reason": reason}
            with self.subTest(side=side, reason=reason), self.assertRaises(StateError) as error:
                self.submit()
            self.assertNotIsInstance(error.exception, bridge.fabric_integrations.HookReview)
        self.payload = {"requires_hooks": "common", "reason": "Change how hits are handled."}
        with self.assertRaisesRegex(StateError, "changed"):
            self.submit(lambda: self.main.write_text("manual edit"))
        self.assertEqual(self.main.read_text(), "manual edit")

    def test_client_import_in_common_hook_rejected(self):
        self.setup_hook()
        self.payload["files"][0]["content"] = JAVA.replace("net.minecraft.world.entity.LivingEntity",
                                                          "net.minecraft.client.LivingEntity")
        with self.assertRaisesRegex(StateError, "client-only"):
            self.submit()
        self.assertFalse((self.root / MIXIN).exists())

    def test_unverifiable_mixin_configuration_fails_before_sending(self):
        self.track("src/main/resources/other.mixins.json", {
            "package": "com.example.ovis", "mixins": [], "plugin": "other.Plugin"})
        with self.assertRaisesRegex(StateError, "independently managed"):
            self.track(DESCRIPTOR, {"id": "ovis", "mixins": ["other.mixins.json"]})
        with self.assertRaises(StateError):
            self.submit()
        self.check.assert_not_called()
