"""Component relationships behind chat, using only generated temporary projects."""
from pathlib import Path

from mod_orchestra import chat, workflow
from mod_orchestra.ask import apply_plan, project_context
from mod_orchestra.composition import addressable_cards
from mod_orchestra.dispatch import dispatch
from mod_orchestra.modmap import create_feature_card, mod_map, request_change, request_feature
from mod_orchestra.provider import FakeProvider
from mod_orchestra.state import Store
from mod_orchestra.validation import InputError
from test_modmap import Base, handoff


class Composition(Base):
    def setUp(self):
        super().setUp()
        workflow.plan_project(self.store, "ovis")
        workflow.approve_spec(self.store, "ovis")
        workflow.generate_project(self.store, "ovis")

    def test_individual_chat_target_and_shared_defaults(self):
        graph = mod_map(self.store, "ovis")
        self.assertNotIn("ovisium_sword", {c["id"] for c in graph["cards"]})
        self.assertIn("ovisium_helmet", addressable_cards(graph))
        index = graph["components"]
        self.assertEqual(index["groups"]["sword"], ["ovisium_sword"])
        sword = index["nodes"]["ovisium_sword"]
        self.assertEqual(sword["parent"], "ovisium")
        self.assertEqual(sword["generator_defaults"]["individual"]["damage_modifier"], 3)
        self.assertEqual(sword["generator_defaults"]["shared"]["durability"], 500)
        self.assertIn(("ovis_ingot", "crafts", "ovisium_sword"),
                      {(e["from"], e["kind"], e["to"]) for e in index["links"]})
        self.assertIn("ovisium_sword", project_context(self.store, "ovis"))
        result = chat.send(self.store, "ovis", "Rebalance @ovisium_sword")
        brief = self.store.task_instructions(result["task"])
        self.assertIn("Preserve sibling defaults", brief)
        self.assertIn("original generator defaults", brief)
        plan = chat.coerce_plan(self.store, "ovis", {"steps": [
            {"action": "change", "card": "ovisium_sword", "text": "Reduce damage by 1"}]})
        self.assertFalse(plan["problems"])
        change = request_change(self.store, "ovis", "ovisium_sword", "Reduce damage by 1")
        brief = self.store.task_instructions(change["task"])
        self.assertIn("OvisiumTier.java", brief)
        self.assertIn("ModMain.java", brief)
        self.assertNotIn("ovisium_helmet", brief)
        with self.assertRaisesRegex(InputError, "already exists"):
            create_feature_card(self.store, "ovis", title="Ovisium Sword", description="Other", acceptance=[])

    def test_dynamic_components_survive_reopen_and_cannot_retarget_siblings(self):
        task = request_feature(self.store, "ovis", title="Phase shielding",
                               description="Spend charge on parry.", acceptance=["Blocks one hit"],
                               derived_from=["ovisium_sword"])["task"]
        before = mod_map(self.store, "ovis")
        self.assertIn({"from": "ovisium", "to": "phase_shielding", "kind": "uses"}, before["edges"])
        self.assertIn({"from": "ovisium_sword", "to": "phase_shielding", "kind": "uses"},
                      before["components"]["links"])
        response = handoff(task, card={"produces": ["ion_skiff", "nova_skiff"]}, components={
            "phase_shielding": {"categories": ["defense", "energy"], "trigger": "parry", "effect": "block",
                                "exit": "charge spent", "state_version": 2, "uses": ["ovis_ingot"]},
            "ion_skiff": {"categories": ["energy", "vehicle"], "state_version": True, "uses": ["unknown"]},
            "nova_skiff": {"categories": ["bad\nlabel"]},
            "ovisium_helmet": {"state_version": 99},
            "nonexistent": {"categories": ["armor"]}})
        result = dispatch(self.store, "ovis", task_id=task, provider=FakeProvider(response))
        self.assertEqual(result["task_state"], "DONE")
        index = mod_map(self.store, "ovis")["components"]
        self.assertEqual(index["schema"], 1)
        self.assertNotEqual(index["revision"], before["components"]["revision"])
        self.assertEqual(index["groups"]["energy"], ["ion_skiff", "phase_shielding"])
        self.assertEqual(index["family_hints"]["skiff"], ["ion_skiff", "nova_skiff"])
        self.assertNotIn("skiff", index["groups"])
        self.assertIn({"from": "ovis_ingot", "to": "phase_shielding", "kind": "uses"}, index["links"])
        self.assertEqual(index["nodes"]["phase_shielding"]["reported"]["state_version"], 2)
        self.assertEqual(index["nodes"]["ion_skiff"]["reported"], {"categories": ["energy", "vehicle"]})
        self.assertNotIn("reported", index["nodes"]["ovisium_helmet"])
        self.assertNotIn("reported", index["nodes"]["nova_skiff"])
        self.assertNotIn("nonexistent", index["nodes"])
        reopened = Store(Path(self.tmp.name) / "state.sqlite")
        self.assertEqual(mod_map(reopened, "ovis")["components"], index)
        self.assertIn("charge spent", project_context(reopened, "ovis"))

    def test_chat_plans_can_build_on_one_specific_piece(self):
        step = {"action": "feature", "title": "Moon phase guard", "text": "Block a hit at night.",
                "derived_from": ["ovisium_helmet"], "acceptance": ["Hit blocked at night"]}
        plan = chat.coerce_plan(self.store, "ovis", {"steps": [step]})
        self.assertFalse(plan["problems"])
        for invalid in ["ovisium", ["fake"], [{}], ["__tab"]]:
            bad = chat.coerce_plan(self.store, "ovis", {"steps": [dict(step, derived_from=invalid)]})
            self.assertTrue(bad["problems"])
        out = apply_plan(self.store, "ovis", "ovis:CHAT:1", {"plan": plan["steps"]})
        self.assertFalse(out["skipped"])
        self.assertIn("Builds on: ovisium_helmet", self.store.task_instructions(out["first"]))
        self.assertIn({"from": "ovisium_helmet", "to": "moon_phase_guard", "kind": "uses"},
                      mod_map(self.store, "ovis")["components"]["links"])

    def test_block_variants_are_addressable_without_duplicating_visual_cards(self):
        from mod_orchestra.spec import read_spec
        from mod_orchestra.modmap import derived_cards
        from mod_orchestra.composition import component_index
        project = self.store.project("ovis")
        project["spec"]["ores"] = [{"block": "ovis_ore", "biomes": ["overworld"]}]
        next(f for f in project["spec"]["features"] if f["identifier"] == "ovis_ore")["variants"] = ["stairs"]
        cards, edges = derived_cards(project["spec"], None, fold=False)
        index = component_index(self.store, "ovis", project, cards, edges)
        self.assertIn("ovis_ore_stairs", read_spec(project["spec"]).local_ids())
        self.assertNotIn("ovis_ore_stairs", cards)
        self.assertEqual(index["nodes"]["ovis_ore_stairs"]["parent"], "ovis_ore")
        self.assertIn("ovis_ore", index["groups"]["ore"])
        self.assertIn({"from": "biome:overworld", "to": "ovis_ore", "kind": "generation_target"}, index["links"])
