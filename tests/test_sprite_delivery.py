"""Controller-only sprite deliveries, using the generated texture fixture shared with manual restores."""
import string
import unittest
from pathlib import Path
from unittest.mock import patch

import test_textures
from mod_orchestra import models, pixelpaint, skin, spritepaint
from mod_orchestra.fabric import validate_generated
from mod_orchestra.state import StateError
from mod_orchestra.validation import InputError

PALETTE = {"a": "#103050", "b": "#305070", "c": "#5090b0", "d": "#80b0f0"}
ROWS = [".abcd..........."] * 16
GEM = {"palette": PALETTE, "layers": [{"name": "base", "rows": ROWS}, {"name": "shine"}]}
BLOCK = {"palette": PALETTE, "rows": ["abcd" * 4] * 16}


class SpriteDelivery(unittest.TestCase):
    def setUp(self):
        test_textures.Generated.setUp(self)
        self.root = Path(self.store.project("t_mod")["root"])
        self.stage = self.root / "models/sprites"
        self.gem = self.assets / "textures/item/gem.png"
        self.block = self.assets / "textures/block/ore.png"

    def deliver(self, run, pixels, *, names=("gem",), armor=()):
        return models.install_sprites(self.store, "t_mod", "t_mod:SPRITES:1", list(names),
                                      run_id=run, actor="agent:designer", armor_materials=armor, pixels=pixels)

    def test_layered_edit_uses_installed_pixels_and_only_accepted_icons_in_preview(self):
        first = self.deliver("first", {"gem": GEM, "ore": BLOCK}, names=("gem", "ore"))
        self.assertEqual(self.block.read_bytes(), (self.stage / "ore.png").read_bytes())
        self.assertEqual(skin.decode_png((self.root / first["contact_sheet"]).read_bytes())[:2], (256, 128))
        before = pixelpaint.decode_icon(self.gem.read_bytes())
        (self.stage / "gem.png").write_bytes(b"stale")
        edit = {"base": "current", "palette": {"x": "#abcdef"},
                "ops": [{"op": "pixel", "points": [[2, 1]], "layer": "shine", "color": "x"}]}
        out = self.deliver("second", {"gem": edit})
        new = self.gem.read_bytes()
        self.assertEqual(pixelpaint.inspect_sprite(new)["layers"][1]["rows"][1][2], "x")
        self.assertEqual(pixelpaint.decode_icon(new), before[:72] + bytes.fromhex("abcdefff") + before[76:])
        w, h, rgba = skin.decode_png((self.root / out["contact_sheet"]).read_bytes())
        self.assertEqual((w, h), (128, 128))
        self.assertEqual(rgba[(8 * w + 16) * 4:(8 * w + 24) * 4], bytes.fromhex("abcdefff") * 8)
        recolor = {"base": "current", "palette": {"x": "#54aaff"}}
        same = self.deliver("third", {"gem": recolor})
        self.assertEqual(pixelpaint.decode_icon(self.gem.read_bytes())[72:76], bytes.fromhex("54aaffff"))
        self.assertEqual(self.deliver("fourth", {"gem": recolor})["contact_sheet"], same["contact_sheet"])
        self.assertEqual(validate_generated(self.root)["status"], "PASS")

    def test_mixed_grids_worn_armor_and_legacy_symbols(self):
        symbols = string.ascii_letters + string.digits + "@!"
        colors = {key: f"#{i:06x}" for i, key in enumerate(symbols)}
        gem = {"palette": colors, "rows": ["@!ab............"] * 16}
        armor = {"palette": PALETTE, "rows": [".abc" * 16] * 32}
        pixels = {"gem": gem, "gemsteel_layer_1": armor, "gemsteel_layer_2": armor}
        out = self.deliver("mixed", pixels, armor=("gemsteel",))
        self.assertEqual(len(out["installed"]), 3)
        self.assertEqual(pixelpaint.decode_icon(self.gem.read_bytes())[:4], bytes.fromhex("00003eff"))
        self.assertEqual(skin.decode_png((self.stage / "gemsteel_layer_1.png").read_bytes())[:2], (64, 32))
        self.assertEqual(skin.decode_png((self.root / out["contact_sheet"]).read_bytes())[:2], (128, 128))
        separate = self.deliver("worn", {k: v for k, v in pixels.items() if k != "gem"},
                                names=(), armor=("gemsteel",))
        self.assertIsNone(separate["contact_sheet"])

    def test_invalid_batch_or_failed_preview_cannot_replace_last_accepted_work(self):
        first = self.deliver("first", {"gem": GEM})
        manifest = self.root / ".mod-orchestra/generation-manifest.json"
        originals = {path: path.read_bytes() for path in (
            self.gem, self.block, manifest, self.stage / "gem.png", self.stage / "contact_sheet.png",
            self.root / first["contact_sheet"])}
        change = {"base": "current", "palette": {"d": "#77ffaa"}}
        for invalid in ({"ore": GEM}, {"ore": {"palette": PALETTE, "rows": ["a" * 16] * 16}},
                        {"ore": BLOCK, "extra": GEM}, {"ore": BLOCK | {"id": "../gem"}}):
            with self.assertRaises(InputError):
                self.deliver("bad", {"gem": change, **invalid}, names=("gem", "ore"))
        with patch.object(models, "archive", side_effect=PermissionError("locked")), self.assertRaises(PermissionError):
            self.deliver("fail", {"gem": change, "ore": BLOCK}, names=("gem", "ore"))
        self.assertFalse((self.stage / "ore.png").exists())
        self.assertEqual({path: path.read_bytes() for path in originals}, originals)
        self.assertEqual(len(self.store.events_of("t_mod", "SPRITES_INSTALLED")), 1)

    def test_current_rejects_invalid_or_oversized_png_and_unscoped_names(self):
        for raw, error in ((b"bad", InputError), (b"x" * (65536 + 1), StateError)):
            self.gem.write_bytes(raw)
            with self.assertRaises(error):
                self.deliver("bad", {"gem": {"base": "current", "palette": {"d": "#88aa55"}}})
            self.assertEqual(self.gem.read_bytes(), raw)
        for name in ("../other", "contact_sheet", "aux"):
            with self.assertRaises(InputError):
                spritepaint.icon_asset(self.root, "t_mod", name, False)

    def test_old_uploads_are_still_excluded_from_first_design(self):
        with self.store.tx() as con:
            for kind, name in (("item", "gem"), ("armor_layer_1", "gemsteel")):
                self.store.event(con, "t_mod", "user", "TEXTURE_UPLOADED", {"kind": kind, "identifier": name})
            for i in range(1002):
                self.store.event(con, "t_mod", "controller", "UNRELATED", {"i": i})
        with patch.object(self.store, "tasks", return_value=[]), patch.object(models, "request_sprites") as request:
            models.ensure_initial_sprites(self.store, "t_mod")
        self.assertNotIn("gem", request.call_args.args[2])
        self.assertIn("ore", request.call_args.args[2])
        self.assertNotIn("gemsteel", request.call_args.kwargs["armor_materials"])

    def test_change_between_render_and_publication_is_preserved(self):
        self.deliver("first", {"gem": GEM})
        original = (self.stage / "gem.png").read_bytes()
        other = test_textures.original_sprite(3)
        generate = spritepaint._contact_sheet

        def concurrent_edit(icons):
            self.gem.write_bytes(other)
            return generate(icons)

        with patch.object(spritepaint, "_contact_sheet", concurrent_edit), self.assertRaisesRegex(InputError, "changed"):
            self.deliver("second", {"gem": {"base": "current", "palette": {"d": "#ffccee"}}})
        self.assertEqual(self.gem.read_bytes(), other)
        self.assertEqual((self.stage / "gem.png").read_bytes(), original)

    def test_legacy_agent_cannot_overwrite_newer_texture_but_manual_restore_can(self):
        import os
        self.stage.mkdir(parents=True, exist_ok=True)
        raw = test_textures.original_sprite(2)
        staged = self.stage / "gem.png"
        staged.write_bytes(raw)
        os.utime(staged, (100, 100))
        before = self.gem.read_bytes()
        with self.assertRaisesRegex(InputError, "predates"):
            models.install_sprites(self.store, "t_mod", "t_mod:SPRITES:1", ["gem"], run_id="old",
                                   actor="agent:designer", staged_since=90)
        self.assertEqual(self.gem.read_bytes(), before)
        self.deliver("manual", None)
        self.assertEqual(self.gem.read_bytes(), raw)

    def test_oversized_or_colliding_selection_rejected_before_scheduling(self):
        from mod_orchestra.spec import Feature, read_spec

        spec = read_spec(self.store.project("t_mod")["spec"])
        spec.features.append(Feature("item", "gemsteel_layer_1", "Collision"))
        original = self.store.tasks("t_mod")
        with patch.object(models, "read_spec", return_value=spec):
            with self.assertRaisesRegex(InputError, "reserved for worn armor"):
                models.request_sprites(self.store, "t_mod", ["gemsteel_layer_1"])
            with self.assertRaisesRegex(InputError, "smaller batches"):
                models.request_sprites(self.store, "t_mod", ["gem"] * 257)
        self.assertEqual(self.store.tasks("t_mod"), original)
        self.assertTrue(models.request_sprites(self.store, "t_mod", ["gem"])["task"])
