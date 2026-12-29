"""Local comparisons and edits with inert build outputs in a temporary update draft."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import build, chat, fabric, gear_edits as gear, specedit, update_drafts, workflow
from mod_orchestra.execution import execution
from mod_orchestra.state import StateError, Store
from mod_orchestra.validation import InputError
from release_fixture import fake_jdk, synthetic_build


class GearEdits(unittest.TestCase):
    pid = "local_gear"

    def setUp(self):
        self.enterContext(fake_jdk())
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(base / "test.sqlite")
        self.enterContext(patch.object(workflow, "PROJECTS", base / "projects"))
        project = workflow.new_project(self.store, name="Test", mod_id=self.pid, package="local.gears",
                                       idea="items: gem, alien shield, moon sentinel shield")
        self.root = Path(project["root"])
        for name in ("ruby", "pearl"):
            specedit.add_material(self.store, self.pid, identifier=name, label=name.title(), ingredient="gem",
                                  tools=["sword", "axe"], armor=[], attack_damage_bonus=3.5)
        workflow.approve_spec(self.store, self.pid)
        workflow.generate_project(self.store, self.pid)
        self.source = "src/main/java/local/gears/"
        self.main = self.source + "ModMain.java"
        path = self.root / self.main
        text = path.read_text()
        for name, cls, value in [("alien_shield", "AlienShieldItem", "672"),
                                 ("moon_sentinel_shield", "MoonSentinelShieldItem", "MoonSentinelShieldItem.MAX_DURABILITY")]:
            start = text.index("    public static final Item " + name.upper() + " =")
            end = text.index(";", start) + 1
            text = text[:start] + (
                f'    public static final Item {name.upper()} = Registry.register(BuiltInRegistries.ITEM, id("{name}"),\n'
                f'        new {cls}(new Item.Properties().durability({value})));') + text[end:]
            shield = self.root / self.source / f"gear/{cls}.java"
            shield.write_text(f"public class {cls} extends Item {{\n"
                              "    public static final int MAX_DURABILITY = 672;\n"
                              f"    public {cls}(Item.Properties properties) {{ super(properties); }}\n"
                              "    int charge(ItemStack stack) { return stack.getMaxDamage(); }\n}\n")
        path.write_text(text)
        fabric.accept_changes(self.root, run_id="fixture", actor="controller",
                              changed=[self.main, self.source+"gear/AlienShieldItem.java", self.source+"gear/MoonSentinelShieldItem.java"])
        synthetic_build(self.store, self.pid)
        self.release = build.release_state(self.store, self.pid)

    def start(self):
        update_drafts.start(self.store, self.pid, confirmed=True, version=self.release["version"], revision=self.release["revision"])
        return update_drafts.workspace_root(self.store, self.pid)

    def preview(self, text):
        return gear.preview(self.store, self.pid, text)

    def apply(self, text, view, *ids, confirmed=True):
        return gear.apply(self.store, self.pid, text=text, revision=view["revision"], ids=list(ids), confirmed=confirmed)

    def test_single_damage_reads_source_and_isolates_same_tier(self):
        root = self.start()
        path = root / self.main
        path.write_text(path.read_text().replace("RubyTier.INSTANCE, 3,", "RubyTier.INSTANCE, 5,"))
        fabric.accept_changes(root, run_id="prior", actor="user", changed=[self.main])
        text = "Increase the damage of @ruby_sword by 2"
        view = self.preview(text)
        self.assertEqual(view["rows"][0]["before"], 9.5)
        self.assertEqual(view["rows"][0]["shared"], ["ruby_axe"])
        before = path.read_bytes()
        self.apply(text, view, "ruby_sword")
        self.assertEqual(path.read_bytes(), before.replace(b"RubyTier.INSTANCE, 5,", b"RubyTier.INSTANCE, 7,"))
        self.assertEqual(self.preview(text)["rows"][0]["before"], 11.5)
        with self.assertRaises(StateError):
            self.apply(text, view, "ruby_sword")

    def test_tier_durability_overrides_only_checked_items_and_discards(self):
        text = "Increase the durability of all tools except @pearl_sword by 20%"
        before = (self.root / self.main).read_bytes()
        self.assertFalse(self.preview(text)["draft"])
        with self.assertRaises(StateError):
            self.apply(text, self.preview(text), "ruby_sword")
        root = self.start()
        view = self.preview(text)
        self.assertFalse(view["ambiguous"])
        self.assertEqual([r["id"] for r in view["rows"]], ["pearl_axe", "ruby_axe", "ruby_sword"])
        with self.assertRaises(StateError):
            self.apply(text, view, "ruby_sword", "pearl_sword")
        self.apply(text, view, "ruby_sword", "pearl_axe")
        self.assertEqual([row["before"] for row in self.preview(text)["rows"]], [600, 500, 600])
        self.assertIn("new RubyTier(600)", (root / self.main).read_text())
        self.assertIn("new AxeItem(RubyTier.INSTANCE,", (root / self.main).read_text())
        self.apply(text, self.preview(text), "ruby_sword")
        self.assertEqual(self.preview(text)["rows"][-1]["before"], 720)
        self.assertEqual(before, (self.root / self.main).read_bytes())
        draft = update_drafts.view(self.store, self.pid, {})
        update_drafts.discard(self.store, self.pid, key=draft["key"], revision=draft["revision"], confirmed=True)
        self.assertEqual(self.preview(text)["rows"][-1]["before"], 500)
        self.assertTrue(build.release_state(self.store, self.pid)["package"]["enabled"])

    def test_shields_compare_constant_and_literal_without_changing_charge_code(self):
        root = self.start()
        self.assertTrue(self.preview("Sube la durabilidad del escudo un 10%")["ambiguous"])
        only = self.preview("Increase all shields' durability by 20%, except @alien_shield")
        self.assertEqual([row["id"] for row in only["rows"]], ["moon_sentinel_shield"])
        self.assertTrue(only["rows"][0]["rounded"])
        text = "Increase the durability of all shields by 20%, but leave their abilities unchanged."
        view = self.preview(text)
        self.assertFalse(view["ambiguous"])
        self.assertEqual([(r["before"],r["after"],r["custom"]) for r in view["rows"]], [(672,806,True)] * 2)
        source = root / self.source / "gear/MoonSentinelShieldItem.java"
        before = source.read_bytes()
        self.apply(text, view, "alien_shield", "moon_sentinel_shield")
        self.assertEqual(source.read_bytes(), before)
        self.assertEqual([row["before"] for row in self.preview(text)["rows"]], [806, 806])
        self.assertEqual((root / self.main).read_text().count(".durability(806)"), 2)
        self.assertFalse(build.release_state(self.store, self.pid)["package"]["enabled"])

    def test_targets_relative_math_and_unsupported_entries(self):
        for text, expected in [
                ("Increase @ruby_sword durability to 600", 600),
                ("Sube la durabilidad de @ruby_sword a 600", 600),
                ("Increase @ruby_sword durability by 600", 1100),
                ("Sube la durabilidad de @ruby_sword en 600", 1100)]:
            self.assertEqual(self.preview(text)["rows"][0]["after"], expected)
        self.assertFalse(self.preview("Set @ruby_sword durability by 500")["matched"])
        self.assertFalse(self.preview("Increase @sword damage by 2")["matched"])
        nodes = {"sword": {"kind": "item", "categories": ["item"]},
                 "third_shield": {"kind": "item", "categories": ["item"]}}
        original = gear.mod_map(self.store, self.pid)
        original["components"]["nodes"].update(nodes)
        original["cards"].extend({"id": key, "kind": "item", "title": key} for key in nodes)
        with patch.object(gear, "mod_map", return_value=original):
            item = self.preview("Increase @sword damage by 2")
            self.assertEqual([row["id"] for row in item["rows"]], ["sword"])
            self.assertIsNone(item["rows"][0]["after"])
            view = self.preview("Increase all swords damage by 2")
            self.assertEqual([row["id"] for row in view["rows"]], ["pearl_sword", "ruby_sword", "sword"])
            self.assertIsNone(view["rows"][-1]["after"])
            self.assertTrue(self.preview("Increase both shields durability by 20%")["ambiguous"])
            self.assertTrue(self.preview("Sube la durabilidad de ambos escudos un 20%")["ambiguous"])

    def test_custom_tier_and_second_energy_cap_are_not_overwritten(self):
        root = self.start()
        path = self.source + "gear/RubyTier.java"
        current = (root / path).read_text()
        (root / path).write_text(current.replace("    @Override public int getUses",
                                                "    private RubyTier() {}\n    @Override public int getUses"))
        other = self.source + "gear/Other.java"
        (root / other).write_text("class Other { int cap = MoonSentinelShieldItem.MAX_DURABILITY; }")
        fabric.accept_changes(root, run_id="prior", actor="user", changed=[path, other])
        for key in ("ruby_sword", "moon_sentinel_shield"):
            text = f"Increase @{key} durability by 20%"
            view = self.preview(text)
            self.assertIsNone(view["rows"][0]["after"])
            with self.assertRaises(StateError):
                self.apply(text, view, key)

    def test_pending_plans_ambiguous_names_and_unsupported_phrases(self):
        text = "Increase sword damage by 2"
        self.assertTrue(self.preview(text)["ambiguous"])
        self.assertFalse(self.preview("Increase the durability of all shields by 20% and rename them")["matched"])
        self.assertFalse(self.preview("Increase shield and potion damage by 2")["matched"])
        self.store.set_setting(self.pid, chat.PLAN_KEY, {"turn":"test"}, actor="controller")
        self.assertFalse(self.preview(text)["matched"])

    def test_requires_confirmation_fresh_chat_no_pending_operation_or_tampering(self):
        root = self.start()
        text = "Set ruby axe damage to 9"
        view = self.preview(text)
        with self.assertRaises(InputError):
            self.apply(text, view, "ruby_axe", confirmed="true")
        with execution(self.store, self.pid, "build"):
            with self.assertRaises(StateError):
                self.apply(text, view, "ruby_axe")
        with self.assertRaises(StateError):
            self.apply("Set ruby axe damage to 10", view, "ruby_axe")
        self.store.chat_add(self.pid, "user", "wait")
        with self.assertRaises(StateError):
            self.apply(text, view, "ruby_axe")
        fresh = self.preview(text)
        (root / self.main).write_text("untracked")
        with self.assertRaises(StateError):
            self.apply(text, fresh, "ruby_axe")
        self.assertEqual((root / self.main).read_text(), "untracked")

    def test_failed_manifest_write_rolls_back_batch(self):
        root = self.start()
        text = "Increase sword durability by 20%"
        view = self.preview(text)
        paths = [root / p for p in (self.main, self.source+"gear/RubyTier.java", self.source+"gear/PearlTier.java", gear._MANIFEST)]
        before = [p.read_bytes() for p in paths]
        replace = gear._replace

        def fail(root, path, data):
            if path == gear._MANIFEST:
                raise OSError("storage unavailable")
            replace(root, path, data)

        with patch.object(gear, "_replace", side_effect=fail), self.assertRaises(OSError):
            self.apply(text, view, "ruby_sword", "pearl_sword")
        self.assertEqual([p.read_bytes() for p in paths], before)
        self.assertFalse(self.store.events_of(self.pid, "GEAR_EDITED"))
