"""Static checks for explicit cross-step Java base reuse."""
import unittest

import test_item3d as models
from mod_orchestra import ask, dispatch, fabric, provider, shared_base
from mod_orchestra.state import StateError
from mod_orchestra.validation import InputError


class SharedBase(unittest.TestCase):
    base = {"action": "feature", "step": 1, "title": "Common blade"}
    variant = {"action": "feature", "step": 2, "after": [1], "reuse_base": 1}
    binding = ("OvisWeaponItem.java", "m_mod:ovis_dagger")
    standalone = 'Registry.register(ITEM, id("ovis_dagger"), new SwordItem());'

    def test_registered_id_not_an_ingredient_or_an_ambiguous_target(self):
        step = self.variant | {"text": "Using m_mod:ovis_ingot, register m_mod:ovis_dagger."}
        self.assertEqual(shared_base.contract("m_mod", [self.base, step], step), ("common_blade", "m_mod:ovis_dagger"))
        for change in ({"text": "Use m_mod:ingot and m_mod:blade."},
                       {"text": "Add a dagger crafted from m_mod:ovis_ingot."},
                       {"text": "Register m_mod:blade. Register m_mod:bow."},
                       {"reuse_base": True}, {"reuse_base": 2}):
            bad = step | change
            with self.subTest(change), self.assertRaises(InputError):
                shared_base.contract("m_mod", [self.base, bad], bad)

    def test_only_a_changed_registration_links_the_variant(self):
        valid = 'Registry.register(ITEM, id("ovis_dagger"), new OvisWeaponItem(spec));'
        shared_base.validate(self.binding, {}, {"Register.java": valid.encode()})
        shared_base.validate(self.binding, {}, {
            "ModMain.java": b'OvisWeaponItem.register(new OvisWeaponSpec("m_mod:ovis_dagger", 4));'})
        for other in (f"// {valid}\n", f"/* {valid} */", 'import mymod.OvisWeaponItem;',
                      'String hint = "new OvisWeaponItem(spec)";', 'new OvisWeaponItem(spec);',
                      'preview.put("ovis_dagger", new OvisWeaponItem(spec));',
                      'logger.info("ovis_dagger", OvisWeaponItem.register(somethingElse));',
                      valid.replace("ovis_dagger", "another_mod:ovis_dagger"),
                      valid.replace("ovis_dagger", "ovis_spear"),
                      'register(new OvisWeaponItem("ovis_dagger"));'):
            for registration in ("", self.standalone):
                with self.subTest(other=other, registration=registration), self.assertRaises(StateError):
                    shared_base.validate(self.binding, {}, {"ModMain.java": registration.encode(), "Other.java": other.encode()})
        with self.assertRaises(StateError):
            shared_base.validate(self.binding, {"Old.java": valid}, {"Old.java": (valid + "\n// updated").encode()})

    def test_ambiguous_or_missing_approved_base(self):
        source = {"A.java": "class A {}", "B.java": "class B {}", "Stats.java": "record Stats(int hits) {}"}
        for paths in (["A.java", "B.java"], ["Missing.java"], ["Stats.java"]):
            with self.subTest(paths), self.assertRaises(StateError):
                shared_base.resolve((paths, "m_mod:knife"), source)
        self.assertEqual(shared_base.resolve((["A.java", "Stats.java"], "m_mod:knife"), source),
                         ("A.java", "m_mod:knife"))


class DirectCoder(models.Base):
    def _dispatch(self, standalone, invalid=False):
        from test_dispatch import GOOD, reply
        steps = [{"action": "feature", "title": "Common blade", "text": "Create a shared Java base."},
                 {"action": "feature", "title": "Dagger", "reuse_base": 1,
                  "text": "Using m_mod:ovis_ingot, register m_mod:ovis_dagger."}]
        plan = ask.apply_plan(self.store, "m_mod", "plan", {"plan": steps})
        folder = "src/main/java/com/x/m/"
        base = folder + "SharedBlade.java"
        (self.ws / base).write_text("package com.x.m; class SharedBlade {}")
        one, two = (row["tasks"][0] for row in plan["applied"])
        first = provider.FakeProvider(reply(GOOD | {"task": one, "changed_files": [base]}))
        first.name = "claude-code"
        self.assertEqual(dispatch.dispatch(self.store, "m_mod", task_id=one, provider=first)["task_state"], "DONE")
        # A large unrelated resource exceeds the mediated packet limit but never enters this local check.
        other = "src/main/resources/assets/m_mod/lang/big.json"
        (self.ws / other).write_text(" " * (400 * 1024) + "{}")
        fabric.accept_changes(self.ws, run_id="large", actor="test", changed=[other])
        variant = folder + "Dagger.java"
        weapon = "SwordItem" if standalone else "SharedBlade"

        class Direct(provider.FakeProvider):
            name = "claude-code"

            def run(self, envelope, log_path):
                (envelope.workspace / variant).write_text(
                    'package com.x.m; class Dagger { Item dagger = Registry.register(ITEM, '
                    f'id("ovis_dagger"), new {weapon}()); }}')
                return super().run(envelope, log_path)

        handoff = GOOD | {"task": two, "changed_files": [variant]}
        if invalid:
            del handoff["changed_files"]
        direct = Direct(reply(handoff))
        outcome = dispatch.dispatch(self.store, "m_mod", task_id=two, provider=direct)
        self.assertIn("Required shared base: " + base, direct.envelopes[0].extra_instructions)
        return outcome

    def test_direct_shared_variant_ignores_unrelated_packet_size(self):
        self.assertEqual(self._dispatch(False)["task_state"], "DONE")

    def test_direct_standalone_handoff_rejected(self):
        self.assertEqual(self._dispatch(True)["task_state"], "FAILED")

    def test_invalid_done_preserves_validation_error(self):
        outcome = self._dispatch(False, invalid=True)
        self.assertEqual(outcome["task_state"], "FAILED")
        self.assertIn("changed_files", outcome["error"])
