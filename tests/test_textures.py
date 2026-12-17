"""Tinted silhouettes, armor layers, feature textures and user uploads."""
import base64
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import workflow
from mod_orchestra.content import set_texture
from mod_orchestra.specedit import add_material, add_food
from mod_orchestra.state import Store, StateError
from mod_orchestra.textures import ITEM_MASKS, armor_layer_png, material_colors, tinted_item_png
from mod_orchestra.validation import InputError


def original_sprite(seed: int = 1, block: bool = False) -> bytes:
    """A 16x16 sprite with its own irregular shape and five colours: nothing like the stock masks (what the creative gates ask for)."""
    from mod_orchestra import skin
    px = bytearray(16 * 16 * 4)
    palette = [(40, 20, 20), (150, 30, 25), (210, 70, 40), (230, 200, 150), (90, 80, 70)]
    for y in range(16):
        for x in range(16):
            inside = block or ((x * 7 + y * 3 + seed) % 5 != 0 and 1 <= x <= 13 and 2 <= y <= 14 and (x + 2 * y + seed) % 11 < 9 and abs(x - 7) + abs(y - 8) < 9 + seed % 3)
            if inside:
                c = palette[(x * 3 + y * 5 + seed) % 5]
                px[(y * 16 + x) * 4:(y * 16 + x) * 4 + 4] = bytes(c) + b"\xff"
    return skin.encode_png(16, 16, bytes(px))


def png_size(raw: bytes):
    return struct.unpack(">II", raw[16:24])


class Masks(unittest.TestCase):
    def test_masks_are_16x16_and_render(self):
        for name, mask in ITEM_MASKS.items():
            self.assertEqual(len(mask), 16, name); self.assertTrue(all(len(r) == 16 for r in mask), name)
            self.assertEqual(png_size(tinted_item_png(name, (200, 20, 40), (255, 120, 130))), (16, 16))

    def test_colours_stable_and_overridable(self):
        a, b = material_colors("ruby"), material_colors("ruby")
        self.assertEqual(a, b); self.assertNotEqual(material_colors("ruby")[0], material_colors("opal")[0])
        self.assertEqual(material_colors("x", "#C8102E")[0], (200, 16, 46))

    def test_armor_layers_cover_the_right_regions(self):
        l1 = armor_layer_png(1, (10, 20, 200), (80, 90, 255), ("helmet", "chestplate", "boots"))
        l2 = armor_layer_png(2, (10, 20, 200), (80, 90, 255), ("leggings",))
        self.assertEqual(png_size(l1), (64, 32)); self.assertEqual(png_size(l2), (64, 32))
        self.assertNotEqual(l1, l2)


class Generated(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name); self.store = Store(base / "state.sqlite")
        p = patch.object(workflow, "PROJECTS", base / "projects"); p.start(); self.addCleanup(p.stop)
        (base / "projects").mkdir()
        proj = workflow.new_project(self.store, name="T", mod_id="t_mod", package="com.x.t", idea="items: gem; blocks: ore; mobs: fox")
        add_material(self.store, "t_mod", identifier="gemsteel", label="Gemsteel", ingredient="gem", tools=["sword"], armor=["helmet", "leggings"], color="#C8102E")
        add_food(self.store, "t_mod", identifier="gem_pie", label="Gem Pie")
        workflow.plan_project(self.store, "t_mod"); workflow.approve_spec(self.store, "t_mod"); workflow.generate_project(self.store, "t_mod")
        self.assets = Path(proj["root"]) / "src/main/resources/assets/t_mod"

    def test_generated_textures_are_tinted_not_noise(self):
        sword = (self.assets / "textures/item/gemsteel_sword.png").read_bytes()
        self.assertEqual(sword, tinted_item_png("sword", *material_colors("t_mod/gemsteel", "#C8102E")))
        self.assertEqual(png_size((self.assets / "textures/models/armor/gemsteel_layer_1.png").read_bytes()), (64, 32))
        self.assertEqual(png_size((self.assets / "textures/item/gem.png").read_bytes()), (16, 16))
        self.assertEqual((self.assets / "textures/block/ore.png").read_bytes(), tinted_item_png("block", *material_colors("t_mod/ore")))

    def test_upload_replaces_texture_as_revision(self):
        from mod_orchestra.fabric import validate_generated
        root = Path(self.store.project("t_mod")["root"])
        good = base64.b64encode(tinted_item_png("gem", (1, 2, 3), (4, 5, 6))).decode()
        out = set_texture(self.store, "t_mod", kind="item", identifier="gem", png_base64=good)
        self.assertTrue(out["file"].endswith("textures/item/gem.png")); self.assertEqual(validate_generated(root)["status"], "PASS")
        with self.assertRaisesRegex(InputError, "16x16"):
            set_texture(self.store, "t_mod", kind="item", identifier="gem", png_base64=base64.b64encode(armor_layer_png(1, (1, 1, 1), (2, 2, 2), ("helmet",))).decode())
        with self.assertRaisesRegex(InputError, "Not a PNG"):
            set_texture(self.store, "t_mod", kind="item", identifier="gem", png_base64=base64.b64encode(b"hello").decode())
        with self.assertRaisesRegex(InputError, "Unknown identifier"):
            set_texture(self.store, "t_mod", kind="item", identifier="nope", png_base64=good)
        layer = base64.b64encode(armor_layer_png(2, (9, 9, 9), (8, 8, 8), ("leggings",))).decode()
        out = set_texture(self.store, "t_mod", kind="armor_layer_2", identifier="gemsteel", png_base64=layer)
        self.assertTrue(out["file"].endswith("gemsteel_layer_2.png"))


if __name__ == "__main__":
    unittest.main()


class Sprites(Generated):
    def test_designer_redesign_uses_scoped_aliased_interpreter_over_stdio(self):
        import json
        import os
        import subprocess
        import sys
        from mod_orchestra.dispatch import dispatch
        from mod_orchestra.models import request_sprites
        from mod_orchestra.provider import AntigravityCliProvider, FakeProvider
        from mod_orchestra.skin import decode_png

        root = Path(self.store.project("t_mod")["root"])
        folder = root / "models/sprites"
        folder.mkdir(parents=True)
        (folder / "gem.png").write_bytes(original_sprite(1))
        task = request_sprites(self.store, "t_mod", ["gem", "ore"], notes="brighter")["task"]
        # Both staging and the final installation must still find this request.
        with self.store.tx() as con:
            for _ in range(501):
                self.store.event(con, "t_mod", "controller", "OTHER_ACTIVITY", {})
        (root / "mod_orchestra.py").write_text("raise AssertionError('workspace import')")
        asset = self.assets / "textures/item/gem.png"
        original = asset.read_bytes()
        values = {"palette": dict(a="#102030", b="#305070", c="#809090", d="#c0d0ff"),
                  "sprites": [{"id": "gem", "rows": [".abcd..........."] * 16},
                              {"id": "ore", "rows": ["dcba" * 4] * 16}]}
        messages = [{"id": 1, "method": "tools/list"}, {"id": 2, "method": "tools/call",
                     "params": {"name": "orchestra_paint_sprites", "arguments": values}}]
        fake = FakeProvider("")
        original_run = fake.run

        def run(envelope, log_path):
            self.assertIn("REDESIGN", envelope.extra_instructions)
            self.assertIn("orchestra_paint_sprites", envelope.extra_instructions)
            cfg = AntigravityCliProvider()._settings(envelope, None)["mcpServers"]["minecraft-orchestra"]
            self.assertEqual(cfg["command"], sys.executable)
            proc = subprocess.run([cfg["command"], *cfg["args"]], cwd=root, timeout=30, capture_output=True,
                                  text=True, env={**os.environ, **cfg["env"], "CRAFTCTL_HOME": self.tmp.name},
                                  input="".join(json.dumps(m) + "\n" for m in messages))
            self.assertEqual(proc.returncode, 0, proc.stderr)
            listing, response = [json.loads(line)["result"] for line in proc.stdout.splitlines()]
            self.assertIn("orchestra_paint_sprites", {t["name"] for t in listing["tools"]})
            self.assertFalse(response.get("isError"), response)
            out = json.loads(response["content"][0]["text"])
            self.assertEqual(out["checked"], ["gem", "ore"])
            self.assertEqual(decode_png((root / out["preview"]).read_bytes())[:2], (256, 128))
            w, h, rgba = decode_png((folder / "gem.png").read_bytes())
            self.assertEqual((w, h, rgba[:8]), (16, 16, bytes.fromhex("00000000102030ff")))
            self.assertEqual(asset.read_bytes(), original)
            self.assertFalse((folder / "paint.py").exists())
            handoff = {"task": task, "status": "DONE", "scope": "icons", "changed_files": out["changed_files"],
                       "checks_run": [{"command": "orchestra_paint_sprites", "exit_code": 0}], "evidence": {"level": "STATIC", "pointer": out["preview"]},
                       "risks": [], "unknowns": [], "needs_user": [], "next_agent": "none"}
            fake.reply = "```handoff\n" + json.dumps(handoff) + "\n```"
            return original_run(envelope, log_path)

        fake.run = run
        result = dispatch(self.store, "t_mod", task_id=task, provider=fake)
        self.assertEqual(result["task_state"], "DONE", result)
        self.assertEqual(asset.read_bytes(), (folder / "gem.png").read_bytes())

    def test_sprite_corrections_keep_run_preview_and_roll_back_failed_publication(self):
        import os
        from mod_orchestra.models import request_sprites
        from mod_orchestra.skin import decode_png
        from mod_orchestra.spritepaint import paint

        task = request_sprites(self.store, "t_mod", ["gem", "gem_pie", "ore"])["task"]
        lease = self.store.claim(task, "agent:designer")
        run = self.store.create_run("t_mod", task, "designer", "fake")
        scope = ("t_mod", task, run["id"], lease["version"])
        palette = dict(a="#ffff00", b="#123456", c="#766666", d="#111111")
        gem = {"id": "gem", "rows": [".abcd..........."] * 16}
        ore = {"id": "ore", "rows": ["abcd" * 4] * 16}
        folder = Path(self.store.project("t_mod")["root"]) / "models/sprites"
        paint(self.store, scope, palette, [gem])
        with self.assertRaisesRegex(InputError, "same pixels"):
            paint(self.store, scope, palette, [gem | {"id": "gem_pie"}])
        paint(self.store, scope, palette, [ore])
        correction = gem | {"rows": ["...abcd........."] * 16}
        with patch("mod_orchestra.spritepaint.os.link", side_effect=OSError("no hard links")):
            result = paint(self.store, scope, palette, [correction])
        self.assertEqual(result["checked"], ["gem", "ore"])
        sheet = folder / "contact_sheet.png"
        w, h, rgba = decode_png(sheet.read_bytes())
        self.assertEqual((w, h), (256, 128))
        self.assertEqual(rgba[8*4:8*4+4], bytes(4))
        self.assertEqual(rgba[24*4:24*4+4], bytes.fromhex("ffff00ff"))
        self.assertEqual(rgba[128*4:128*4+4], bytes.fromhex("ffff00ff"))
        saved = {p.name: p.read_bytes() for p in folder.iterdir()}
        replace = os.replace

        def locked(source, target):
            if target == folder / "ore.png":
                raise PermissionError("locked by viewer")
            replace(source, target)

        with patch("mod_orchestra.spritepaint.os.replace", side_effect=locked):
            for first in (gem, gem | {"id": "gem_pie"}):
                with self.assertRaisesRegex(PermissionError, "locked"):
                    paint(self.store, scope, palette, [first, ore])
                self.assertEqual({p.name: p.read_bytes() for p in folder.iterdir()}, saved)
        self.assertEqual(len(self.store.events_of("t_mod", "SPRITES_STAGED")), 3)
        oversized = bytes(64 * 1024 + 1)
        (folder / "ore.png").write_bytes(oversized)
        with self.assertRaisesRegex(InputError, "backup limit"):
            paint(self.store, scope, palette, [gem, ore])
        self.assertEqual((folder / "ore.png").read_bytes(), oversized)
        self.assertEqual((folder / "gem.png").read_bytes(), saved["gem.png"])
        (folder / "ore.png").write_bytes(b"untrusted replacement")
        with self.assertRaisesRegex(InputError, "ore changed"):
            paint(self.store, scope, palette, [gem])
        self.assertEqual(sheet.read_bytes(), saved[sheet.name])

    def test_paint_rejects_invalid_batches_and_stale_leases_without_touching_previous_files(self):
        import os
        from mod_orchestra.mcp import handle
        from mod_orchestra.models import request_sprites
        from mod_orchestra.spritepaint import paint
        folder = Path(self.store.project("t_mod")["root"]) / "models/sprites"
        folder.mkdir(parents=True)
        icon = folder / "gem.png"
        icon.write_bytes(original_sprite(1))
        (folder / "paint.py").write_text("raise AssertionError('stale script')")
        task = request_sprites(self.store, "t_mod", ["gem", "gem_pie", "ore"], notes="new")["task"]
        lease = self.store.claim(task, "agent:designer")
        run = self.store.create_run("t_mod", task, "designer", "fake")
        scope = ("t_mod", task, run["id"], lease["version"])
        palette = dict(a="#ffff00", b="#123456", c="#766666", d="#111111")
        good = {"id": "gem", "rows": [".abcd..........."] * 16}
        msg = {"id": 1, "method": "tools/call", "params": {"name": "orchestra_paint_sprites",
                                                           "arguments": {"palette": palette, "sprites": [good]}}}
        self.assertTrue(handle(self.store, msg)["result"]["isError"])
        for change, why in [({"id": "../gem"}, "requested"), ({"id": "gemsteel_sword"}, "requested"),
                            ({"id": "ore"}, "opaque"), ({"rows": ["abcd" * 4] * 16}, "transparent"),
                            ({"rows": ["x" * 16] * 16}, "row 1 column 1"), ({"rows": ["..."] * 16}, "row 1"),
                            ({"rows": [".a" * 8] * 16}, "colours"), ({"rows": []}, "16 rows")]:
            with self.assertRaisesRegex(InputError, why):
                paint(self.store, scope, palette, [good | change])
        for batch, why in [([good, good], "once"), ([good, good | {"id": "gem_pie"}], "same pixels"),
                           ([good] * 65, "64")]:
            with self.assertRaisesRegex(InputError, why):
                paint(self.store, scope, palette, batch)
        with self.assertRaisesRegex(InputError, "RRGGBB"):
            paint(self.store, scope, palette | {"a": "#xyz"}, [good])
        with self.assertRaises(StateError):
            paint(self.store, (*scope[:2], "wrong", scope[3]), palette, [good])
        sheet = folder / "contact_sheet.png"
        os.link(icon, sheet)
        with self.assertRaisesRegex(InputError, "Unsafe"):
            paint(self.store, scope, palette, [good])
        sheet.unlink()
        self.store.force_release(task, "cancel")
        self.store.claim(task, "agent:designer")
        with self.assertRaises(StateError):
            paint(self.store, scope, palette, [good])
        self.assertEqual(icon.read_bytes(), original_sprite(1))
        self.assertFalse(sheet.exists())

    def test_request_validate_install(self):
        from mod_orchestra.models import request_sprites, install_sprites
        from mod_orchestra.dispatch import dispatch
        from mod_orchestra.provider import FakeProvider
        import json
        out = request_sprites(self.store, "t_mod", ["gem", "gemsteel_sword", "gem_pie", "ore"], notes="deep red")
        self.assertEqual(out["task"], "t_mod:SPRITES:2")                       # SPRITES:1 is the first design of every icon, planned at generation; self.assertIn("gemsteel_sword", self.store.task_instructions("t_mod:SPRITES:2"))
        with self.assertRaisesRegex(InputError, "Unknown identifiers"):
            request_sprites(self.store, "t_mod", ["dragon"])
        ws = Path(self.store.project("t_mod")["root"]); sp = ws / "models" / "sprites"; sp.mkdir(parents=True)
        (sp / "gem.png").write_bytes(original_sprite(1))                                          # valid: a shape of its own
        (sp / "gemsteel_sword.png").write_bytes(armor_layer_png(1, (1, 1, 1), (2, 2, 2), ("helmet",)))  # 64x32 -> rejected
        (sp / "gem_pie.png").write_bytes(tinted_item_png("block", (5, 5, 5), (6, 6, 6)))         # opaque item -> rejected
        (sp / "ore.png").write_bytes(original_sprite(2, block=True))                              # opaque block -> ok
        (sp / "contact_sheet.png").write_bytes(tinted_item_png("gem", (1, 1, 1), (2, 2, 2)))
        h = {"task": "t_mod:SPRITES:2", "status": "DONE", "scope": "s", "changed_files": ["models/sprites/gem.png"], "checks_run": [], "evidence": {"level": "STATIC", "pointer": "models/sprites"}, "risks": [], "unknowns": [], "needs_user": [], "next_agent": "none"}
        res = dispatch(self.store, "t_mod", task_id="t_mod:SPRITES:2", provider=FakeProvider("```handoff\n" + json.dumps(h) + "\n```"))
        self.assertEqual(res["task_state"], "DONE", res.get("error"))
        sp_out = res["handoff"]["sprites"]
        self.assertEqual(sorted(sp_out["installed"]), ["src/main/resources/assets/t_mod/textures/block/ore.png", "src/main/resources/assets/t_mod/textures/item/gem.png"])
        self.assertIn("gemsteel_sword", sp_out["rejected"]); self.assertIn("gem_pie", sp_out["rejected"])
        self.assertTrue(sp_out["contact_sheet"].endswith("sprites_contact_sheet.png"))
        from mod_orchestra.content import latest_contact_sheet
        self.assertEqual(latest_contact_sheet(self.store, "t_mod"), sp_out["contact_sheet"])
        from mod_orchestra.fabric import validate_generated
        self.assertEqual(validate_generated(ws)["status"], "PASS")


class ArmorLayers(Generated):
    def test_retint_and_designer_layers(self):
        from mod_orchestra.content import retint_armor
        from mod_orchestra.models import request_sprites, install_sprites
        ws = Path(self.store.project("t_mod")["root"]); armor = ws / "src/main/resources/assets/t_mod/textures/models/armor"
        before = (armor / "gemsteel_layer_1.png").read_bytes()
        icon_before = (ws / "src/main/resources/assets/t_mod/textures/item/gemsteel_sword.png").read_bytes()
        out = retint_armor(self.store, "t_mod", "gemsteel", color="#2244ff")
        self.assertEqual(out["files"], ["src/main/resources/assets/t_mod/textures/models/armor/gemsteel_layer_1.png", "src/main/resources/assets/t_mod/textures/models/armor/gemsteel_layer_2.png"])
        self.assertNotEqual(before, (armor / "gemsteel_layer_1.png").read_bytes())
        self.assertEqual(icon_before, (ws / "src/main/resources/assets/t_mod/textures/item/gemsteel_sword.png").read_bytes(), "icons are never touched by retint")
        self.assertEqual(self.store.project("t_mod")["spec"]["materials"][0]["color"], "#2244ff")
        with self.assertRaisesRegex(InputError, "Unknown material"):
            retint_armor(self.store, "t_mod", "mithril")
        out = request_sprites(self.store, "t_mod", [], armor_materials=["gemsteel"])
        self.assertIn("Worn-armor layers", self.store.task_instructions(out["task"]))
        sp = ws / "models" / "sprites"; sp.mkdir(parents=True, exist_ok=True)
        (sp / "gemsteel_layer_1.png").write_bytes(armor_layer_png(1, (9, 9, 9), (8, 8, 8), ("helmet",)))
        (sp / "gemsteel_layer_2.png").write_bytes(tinted_item_png("block", (1, 1, 1), (2, 2, 2)))  # wrong size
        res = install_sprites(self.store, "t_mod", out["task"], [], run_id="r1", actor="agent:designer", armor_materials=["gemsteel"])
        self.assertEqual(res["installed"], ["src/main/resources/assets/t_mod/textures/models/armor/gemsteel_layer_1.png"])
        self.assertIn("16x16, need 64x32", res["rejected"]["gemsteel_layer_2"])
        from mod_orchestra.content import restore_designer_sprites
        (sp / "gem.png").write_bytes(original_sprite(3))
        out = restore_designer_sprites(self.store, "t_mod")
        self.assertIn("src/main/resources/assets/t_mod/textures/item/gem.png", out["installed"])
        self.assertIn("src/main/resources/assets/t_mod/textures/models/armor/gemsteel_layer_1.png", out["installed"])


class MatchIcon(Generated):
    def test_palette_from_png_and_retint_match_icon(self):
        from mod_orchestra.textures import palette_from_png
        from mod_orchestra.content import retint_armor
        ws = Path(self.store.project("t_mod")["root"]); icon = ws / "src/main/resources/assets/t_mod/textures/item/gemsteel_chestplate.png"
        icon.write_bytes(tinted_item_png("ingot", (40, 160, 60), (150, 240, 160)))  # "designer" green icon
        pal = palette_from_png(icon.read_bytes())
        self.assertIsNotNone(pal); base, acc = pal
        self.assertGreater(base[1], base[0]); self.assertGreater(sum(acc), sum(base))
        out = retint_armor(self.store, "t_mod", "gemsteel", match_icon=True)
        self.assertEqual(out["from_icon"], "gemsteel_chestplate.png")
        layer = (ws / "src/main/resources/assets/t_mod/textures/models/armor/gemsteel_layer_1.png").read_bytes()
        self.assertEqual(layer, armor_layer_png(1, base, acc, ("helmet", "leggings")))


class ArmorDesign(Generated):
    def test_theme_request_render_gate_and_install(self):
        from mod_orchestra.specedit import set_theme
        from mod_orchestra.models import request_armor_design, install_armor_design, theme_block, TEMPLATE_DIR
        from mod_orchestra.dispatch import dispatch
        from mod_orchestra.provider import FakeProvider
        import json
        self.assertTrue((TEMPLATE_DIR / "player_armor.bbmodel").is_file())
        set_theme(self.store, "t_mod", "Egyptian royal: gold #e3b341 with lapis #2b4fa3")
        self.assertIn("gold #e3b341", theme_block(self.store, "t_mod"))
        with self.assertRaisesRegex(InputError, "not a material with armor"):
            request_armor_design(self.store, "t_mod", "nope")
        out = request_armor_design(self.store, "t_mod", "gemsteel", notes="pharaoh style")
        self.assertEqual(out["task"], "t_mod:ARMOR:gemsteel")
        ws = Path(self.store.project("t_mod")["root"])
        self.assertTrue((ws / "models" / "gemsteel_armor.bbmodel").is_file(), "template copied for the designer")
        self.assertIn("pharaoh style", self.store.task_instructions("t_mod:ARMOR:gemsteel"))
        fake = FakeProvider("```handoff\n" + json.dumps({"task": "t_mod:ARMOR:gemsteel", "status": "DONE", "scope": "s", "changed_files": [], "checks_run": [], "evidence": {"level": "STATIC", "pointer": "m"}, "risks": [], "unknowns": [], "needs_user": [], "next_agent": "none"}) + "\n```")
        # no render -> rejected
        sp = ws / "models" / "sprites"; sp.mkdir(parents=True, exist_ok=True)
        (sp / "gemsteel_layer_1.png").write_bytes(armor_layer_png(1, (9, 9, 9), (8, 8, 8), ("helmet",)))
        (sp / "gemsteel_layer_2.png").write_bytes(armor_layer_png(2, (9, 9, 9), (8, 8, 8), ("leggings",)))
        res = dispatch(self.store, "t_mod", task_id="t_mod:ARMOR:gemsteel", provider=fake)
        self.assertEqual(res["task_state"], "FAILED"); self.assertIn("look at it worn", res["error"])
        self.assertIn("gold #e3b341", fake.envelopes[0].extra_instructions)
        # with render -> installed + previews
        (ws / "models" / "gemsteel_armor_layer1.png").write_bytes(tinted_item_png("gem", (1, 1, 1), (2, 2, 2)))
        self.store.requeue("t_mod:ARMOR:gemsteel", "retry")
        res = dispatch(self.store, "t_mod", task_id="t_mod:ARMOR:gemsteel", provider=fake)
        self.assertEqual(res["task_state"], "DONE", res.get("error"))
        self.assertEqual(len(res["handoff"]["armor"]["installed"]), 2); self.assertEqual(len(res["handoff"]["armor"]["previews"]), 1)
        from mod_orchestra.content import list_features
        helmet = next(f for f in list_features(self.store, "t_mod") if f["identifier"] == "gemsteel_helmet")
        self.assertEqual(len(helmet["armor_previews"]), 1)
        # second round keeps earlier notes
        out2 = request_armor_design(self.store, "t_mod", "gemsteel", notes="more gold")
        self.assertEqual(out2["task"], "t_mod:ARMOR:gemsteel:2"); self.assertIn("pharaoh style", self.store.task_instructions(out2["task"]))
