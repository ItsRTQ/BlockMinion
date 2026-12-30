"""Only known, exclusive recipe files may be removed from a generated mod."""
import json
from pathlib import Path

from mod_orchestra import chat, fabric, made, modmap, removal, removal_apply
from mod_orchestra.conversation import ConversationTransaction
import test_item3d as models


def seed_recipe(store, pid, *, name="lunar_ink", shared=False, provider="antigravity-cli", unlock_name=None, fields=None):
    """Model an accepted, completed coder run without making a provider call."""
    root = Path(store.project(pid)["root"])
    feature = modmap.request_feature(store, pid, title="Add " + name.replace("_", " ") + " recipe",
                                     description="Make glow ink sacs", acceptance=["Recipe works"])
    tid = feature["task"]
    lease = store.claim(tid, "coder")
    run = store.create_run(pid, tid, "coder", provider)["id"]
    data = f"src/main/resources/data/{pid}"
    recipe = f"{data}/recipe/{name}.json"
    unlock = f"{data}/advancement/recipes/{unlock_name or ('shared' if shared else name)}.json"
    for path in [recipe, unlock]:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
    trigger = {"trigger": "minecraft:inventory_changed", "conditions": {"items": [{"items": ["minecraft:ink_sac"]}]}}
    advancement = {"parent": "minecraft:recipes/root", "criteria": {"has_ink": trigger}, "rewards": {"recipes": []}}
    if shared:
        advancement["rewards"]["recipes"].append("minecraft:black_dye")
        (root / unlock).write_bytes(json.dumps(advancement).encode())
        fabric.accept_changes(root, run_id="earlier", actor="user", changed=[unlock])
    advancement["rewards"]["recipes"].append(f"{pid}:{name}")
    (root / unlock).write_bytes(json.dumps(advancement).encode())
    recipe_json = {"type": "minecraft:crafting_shapeless", "ingredients": [{"item": "minecraft:ink_sac"}],
                   "result": {"id": "minecraft:glow_ink_sac", "count": 2}}
    (root / recipe).write_bytes(json.dumps(recipe_json | (fields or {})).encode())
    accepted = fabric.accept_changes(root, run_id=run, actor="agent:coder", changed=[recipe, unlock])
    handoff = {"changed_files": [recipe, unlock], "card": {"produces": [name]}, "accepted_changes": accepted}
    if not store.finish(tid, "coder", lease["version"], [{"kind": "WORKER_HANDOFF", "value": "run:" + run}]):
        raise AssertionError("Fixture lease expired")
    store.finish_run(run, state="DONE", exit_code=0, duration_s=1, log_path=None, handoff=handoff)
    return modmap.apply_card_handoff(store, pid, tid, handoff, run)["id"]


PID = "m_mod"


class InspectRecipe(models.Base):
    def review(self, card):
        with self.store.tx() as con:
            changes = con.total_changes
            result = removal.inspect(ConversationTransaction(self.store, con), PID, card)
            self.assertEqual(changes, con.total_changes)
        if result["blocker"]:
            self.assertFalse(result["delete"] or result["edits"] or result["revision"])
        return result

    def test_both_providers_have_the_same_review_and_preserve_ingredients(self):
        for provider, name in [("antigravity-cli", "ink"), ("claude-code", "lunar_ink")]:
            card = seed_recipe(self.store, PID, name=name, provider=provider)
            result = self.review(card)
            self.assertFalse(result["blocker"])
            self.assertEqual(result["keep"], ["minecraft:ink_sac"])
            self.assertEqual(result["recipe"], name)
            self.assertEqual(len(result["delete"]), 2)
            self.assertEqual(self.review(card), result)
        self.assertFalse(self.review("add_ink_recipe")["blocker"])

    def test_shared_reward_restores_only_the_preexisting_unlock(self):
        result = self.review(seed_recipe(self.store, PID, shared=True))
        self.assertFalse(result["blocker"])
        self.assertEqual(len(result["delete"]), 1)
        path, text = next(iter(result["edits"].items()))
        self.assertEqual(json.loads(text)["rewards"]["recipes"], ["minecraft:black_dye"])
        self.assertIn("m_mod:lunar_ink", (self.ws / path).read_text())

    def test_stale_untracked_and_unverified_changes(self):
        card = seed_recipe(self.store, PID)
        review = self.review(card)
        extra = self.res / "new.json"
        extra.write_text("{}")
        self.assertEqual(self.review(card)["blocker"], "changed")
        extra.unlink()
        rel = review["delete"][0]
        (self.ws / rel).write_text("{}")
        self.assertEqual(self.review(card)["blocker"], "changed")
        fabric.accept_changes(self.ws, run_id="later", actor="user", changed=[rel])
        self.assertEqual(self.review(card)["blocker"], "ownership")

    def test_independent_unlock_id_and_escaped_reference(self):
        card = seed_recipe(self.store, PID, unlock_name="ink_unlock")
        parent = self.res / "data/m_mod/advancement/child.json"
        rel = parent.relative_to(self.ws).as_posix()
        for text in ['{"parent":"m_mod:recipes/ink_unlock"}', r'{"recipes":["m_mod:lunar_\u0069nk"]}']:
            parent.write_text(text)
            fabric.accept_changes(self.ws, run_id="child", actor="user", changed=[rel])
            self.assertEqual(self.review(card)["blocker"], "dependency")

    def test_map_relationship_prevents_deletion_even_without_code_reference(self):
        card = seed_recipe(self.store, PID)
        modmap.create_feature_card(self.store, PID, title="Ink quest", description="Unlock the recipe",
                                   acceptance=[], derived_from=[card])
        self.assertEqual(self.review(card)["blocker"], "dependency")

    def test_collision_with_declared_art_keeps_the_existing_catalog_entry(self):
        card = seed_recipe(self.store, PID)
        made.record_art(self.store, PID, card, [{"id": "lunar_ink", "path": "models/lunar_ink.png"}])
        self.assertEqual(self.review(card)["blocker"], "world")
        self.assertEqual(made.entries(self.store, PID)["lunar_ink"]["path"], "models/lunar_ink.png")

    def test_other_card_cannot_claim_the_same_recipe_file(self):
        card = seed_recipe(self.store, PID)
        other = modmap.create_feature_card(self.store, PID, title="A quest", description="A quest", acceptance=[])
        path = self.review(card)["delete"][-1]
        modmap.update_card(self.store, PID, other["id"], by="user", files=[path])
        self.assertEqual(self.review(card)["blocker"], "ownership")

    def test_world_state_and_untrusted_file_claims_block_review(self):
        self.assertEqual(self.review("moon_gem")["blocker"], "world")
        card = seed_recipe(self.store, PID)
        self.store.add_event(PID, "controller", "COMPONENTS_REPORTED",
                             {"schema": 1, "components": {card: {"state_version": 1}}})
        self.assertEqual(self.review(card)["blocker"], "world")
        modmap.update_card(self.store, PID, card, by="user", files=["src/main/resources/data/m_mod/recipe/../other.json"])
        self.assertTrue(self.review(card)["blocker"])

    def test_latest_component_fields_and_recreated_id_match_the_map(self):
        card = seed_recipe(self.store, PID)
        def report(key, actor="controller", schema=1, **fields):
            self.store.add_event(PID, actor, "COMPONENTS_REPORTED", {"schema": schema, "components": {key: fields}})

        report("lunar_ink", trigger="Old recipe")
        report("moon_gem", uses=["lunar_ink"])
        report("moon_gem", effect="Keep earlier uses")
        self.assertEqual(self.review(card)["blocker"], "dependency")
        report("moon_gem", uses=[])
        report("moon_gem", actor="coder", uses=["lunar_ink"])
        report("moon_gem", schema=42, uses=["lunar_ink"])
        report("inactive", uses=["lunar_ink"])
        self.assertFalse(self.review(card)["blocker"])
        nodes = modmap.mod_map(self.store, PID)["components"]["nodes"]
        self.assertEqual(nodes["moon_gem"]["reported"], {"effect": "Keep earlier uses", "uses": []})
        self.assertEqual(nodes["lunar_ink"]["reported"]["trigger"], "Old recipe")
        plan = {"turn": "m_mod:CHAT:1", "steps": [{"action": "remove", "card": card}]}
        self.store.set_global("provider", "claude-code")
        self.store.set_setting(PID, chat.PLAN_KEY, plan)
        revision = chat.removal_review(self.store, PID, plan)["revision"]
        removal_apply.execute(self.store, PID, {"turn": plan["turn"], "revision": revision})
        new = seed_recipe(self.store, PID)
        self.assertNotIn("reported", modmap.mod_map(self.store, PID)["components"]["nodes"]["lunar_ink"])
        self.assertFalse(self.review(new)["blocker"])

    def test_spec_behavior_is_not_a_standalone_recipe(self):
        card = seed_recipe(self.store, PID)
        spec = self.store.project(PID)["spec"]
        spec["behaviors"] = [{"title": "Add lunar ink recipe", "description": "Craft ink from shared ingredients.",
                              "acceptance": ["Craft it"]}]
        with self.store.tx() as con:
            con.execute("UPDATE projects SET spec_json=? WHERE id=?", (json.dumps(spec), PID))
        self.assertEqual(self.review(card)["blocker"], "ownership")

    def test_ingredient_alternatives_are_validated_before_preview(self):
        ink = {"item": "minecraft:ink_sac"}
        valid = seed_recipe(self.store, PID, fields={"ingredients": [[ink, {"tag": "minecraft:planks"}]]})
        self.assertEqual(self.review(valid)["keep"], ["#minecraft:planks", "minecraft:ink_sac"])
        shaped = {"type": "minecraft:crafting_shaped", "pattern": ["K"], "key": {"K": ink}}
        invalid = [{"ingredients": values} for values in ([], [None], [{"item": None}], [{"tag": ""}],
                                                          [[ink, {"item": 42}]], [[]], [[[ink]]], [ink | {"tag": "x:y"}])]
        invalid += [shaped | {"pattern": ["Q"]}, shaped | {"pattern": ["KK", "K"]}, shaped | {"key": {"K": None}}]
        for index, fields in enumerate(invalid):
            with self.subTest(fields=fields):
                card = seed_recipe(self.store, PID, name=f"bad_{index}", fields=fields)
                self.assertEqual(self.review(card)["blocker"], "unsupported")
