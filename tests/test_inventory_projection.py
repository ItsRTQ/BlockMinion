from mod_orchestra import content, made, modmap
from test_art_requests import Base


class InventoryProjection(Base):
    def test_tracked_registrations_route_to_items_without_adopting_or_mutating(self):
        ids = ["alien_shield", "moon_sentinel_shield", "alien_energy_core", "refined_alien_shard", "ovis_block"]
        made.record_produces(self.store, "s_mod", "acid_spit", ids + ["unresolved"])
        original = made.entries(self.store, "s_mod")
        spec = self.store.project("s_mod")["spec"]
        source = self.ws / "src/main/java/More.java"
        source.write_text("\n".join(
            f'Registry.register(BuiltInRegistries.ITEM, id("{key}"), value);' for key in ids + ["untracked"])
            + '\nRegistry.register(BuiltInRegistries.BLOCK, id("ovis_block"), block);'
            + '\nRegistry.register(BuiltInRegistries.ITEM, id("foreign:unresolved"), value);')
        modmap.create_feature_card(self.store, "s_mod", title="Double Jump", description="Jump again.",
                                   acceptance=[], status="generated")
        rows = [row for row in content.list_features(self.store, "s_mod") if row.get("made")]
        self.assertCountEqual([row["identifier"] for row in rows], ids)
        for row in rows:
            self.assertEqual(row["kind"], "block" if row["identifier"] == "ovis_block" else "item")
            self.assertFalse(row["can3d"])
        other = made.view(self.store, "s_mod")["entries"]
        self.assertCountEqual([row["id"] for row in other], ["unresolved", "double_jump"])
        self.assertEqual(made.entries(self.store, "s_mod"), original)
        self.assertEqual(self.store.project("s_mod")["spec"], spec)
