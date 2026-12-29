"""Display classifications follow the source while user decisions stay live."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from mod_orchestra import made


class DisplayRegistry(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.source = self.root / "src" / "Items.java"
        self.source.parent.mkdir()
        self.source.write_text('Registry.register(BuiltInRegistries.ITEM, ResourceLocation.parse("moon:core"), item);')
        self.store = Mock()
        self.project = {"root": str(self.root), "spec": {"mod_id": "moon"}}
        self.store.project.return_value = self.project
        self.entry = {"id": "core", "kind": "content"}
        self.store.get_setting.return_value = {"backfilled": True, "entries": {"core": self.entry}}
        cards = patch("mod_orchestra.modmap.custom_cards", return_value={})
        cards.start()
        self.addCleanup(cards.stop)
        self.addCleanup(made._display_registries.cache_clear)

    def test_reuses_source_parse_but_not_tracking_decisions_or_adoption_scan(self):
        with patch.object(made, "inventory", wraps=made.inventory) as scan:
            self.assertEqual(made.view(self.store, "draft")["items"], {"core": "item"})
            self.assertEqual(made.view(self.store, "draft")["items"], {"core": "item"})
            self.assertEqual(scan.call_count, 1)
            self.entry["kind"] = "effect"
            self.assertEqual(made.view(self.store, "draft")["entries"], [self.entry])
            self.assertEqual(made.inventory(self.root, "moon")[0]["id"], "core")
            self.assertEqual(scan.call_count, 2)

    def test_source_edit_deletion_and_namespace_invalidate_display(self):
        self.assertEqual(made.view(self.store, "draft")["items"], {"core": "item"})
        self.project["spec"].clear()
        self.assertEqual(made.view(self.store, "draft")["items"], {})
        self.assertEqual(made.view(self.store, "moon")["items"], {"core": "item"})
        self.source.write_text(self.source.read_text().replace(".ITEM", ".BLOCK"))
        self.assertEqual(made.view(self.store, "moon")["items"], {"core": "block"})
        self.source.unlink()
        self.assertEqual(made.view(self.store, "moon")["items"], {})
