"""A producer's handoff cannot extend its edit scope to unrelated content."""
from mod_orchestra import made
from mod_orchestra.modmap import apply_card_handoff, create_feature_card, mod_map
from test_modmap import Base


class FeatureOwnership(Base):
    def test_forged_outputs_are_filtered_before_registration_and_component_reports(self):
        for title in ("First ability", "Other ability"):
            create_feature_card(self.store, "ovis", title=title, description="Charge", acceptance=[])
        made.record_produces(self.store, "ovis", "other_ability", ["old_bolt"])
        made.record_produces(self.store, "ovis", "first_ability", ["my_bolt"])
        foreign = ["ovisium_helmet", "ovisium", "cyborg_alien", "other_ability", "old_bolt", "raw_ovis"]
        report = {"card": {"produces": [*foreign, "new_bolt", "my_bolt", "my_bolt", "Bad Id", 5]},
                  "components": {cid: {"state_version": 99} for cid in [*foreign, "new_bolt", "my_bolt"]}}
        result = apply_card_handoff(self.store, "ovis", "ovis:FEATURE:first_ability", report, "run1")
        self.assertEqual(result["produces"], ["new_bolt", "my_bolt"])
        entries = made.entries(self.store, "ovis")
        self.assertEqual({k: e["card"] for k, e in entries.items()},
                         {"old_bolt": "other_ability", "my_bolt": "first_ability", "new_bolt": "first_ability"})
        nodes = mod_map(self.store, "ovis")["components"]["nodes"]
        for cid in foreign:
            self.assertNotIn("reported", nodes[cid])
        for cid in ("new_bolt", "my_bolt"):
            self.assertEqual(nodes[cid]["reported"]["state_version"], 99)

    def test_declaring_and_enriching_art_cannot_reparent_an_output(self):
        made.record_produces(self.store, "ovis", "first", ["ion_bolt"])
        made.record_produces(self.store, "ovis", "other", ["ion_bolt"])
        made.record_art(self.store, "ovis", "first", [{"id": "ion_bolt", "kind": "projectile", "path": "original.png"}])
        made.record_art(self.store, "ovis", "other", [{"id": "ion_bolt", "kind": "item", "path": "other.png"}])
        bolt = made.entries(self.store, "ovis")["ion_bolt"]
        self.assertEqual((bolt["card"], bolt["kind"], bolt["path"]), ("first", "projectile", "original.png"))
