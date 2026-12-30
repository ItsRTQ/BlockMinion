"""Parallel dispatch, including the bundled Blockbench MCP. No live provider or game."""
import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

from mod_orchestra import design_bridge, model3d, model_storage
from mod_orchestra.pair_stage import Stages
from mod_orchestra.provider import ClaudeCodeProvider, RESOURCES, TaskEnvelope
from mod_orchestra.skin import encode_png
from mod_orchestra.state import StateError


JAVA = "src/main/java/com/example/Mod.java"
LANG = "src/main/resources/assets/moon/lang/en_us.json"
ICON = "src/main/resources/assets/moon/textures/item/wand.png"
MODEL = "models/items3d/wand"
PNG = encode_png(16, 16, bytes((100, 150, 240, 255)) * 256)


def put(root, rel, data=b"test"):
    dest = root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    return dest


class PairStage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.coder = {"id": "moon:FEATURE:1"}
        self.sprites = {"id": "moon:SPRITES:1", "sprite_names": ["wand"]}
        self.model = {"id": "moon:ITEM3D:wand"}
        put(self.root, JAVA, b"class Mod {}")
        put(self.root, ICON, PNG)
        put(self.root, LANG, b"{}")
        put(self.root, "build.gradle")
        put(self.root, ".mod-orchestra/generation-manifest.json")

    def stages(self, model=False):
        return Stages(self.root, "moon", self.coder, self.model if model else self.sprites)

    def envelope(self, stages, role):
        return TaskEnvelope("moon", stages.tasks[role], role, "Test", self.root, str(self.root),
                            extra_instructions=self.root.as_posix())

    def test_separate_private_inputs_stripped_mcp_and_cleanup(self):
        for rel in ("saves/level.dat", "build/libs/old.jar", ".env", "models/sprites/wand.png",
                    ICON.replace("wand", "other"), "run/config/key.json"):
            put(self.root, rel)
        with self.stages() as stages:
            for role, expected in (("coder", {JAVA, LANG}), ("designer", {ICON})):
                original = self.envelope(stages, role)
                env = stages.envelope(original)
                self.assertEqual(original.workspace, self.root)
                self.assertNotEqual(env.workspace, self.root)
                self.assertNotIn(str(self.root), env.packet)
                self.assertNotIn(self.root.as_posix(), env.extra_instructions)
                if role == "coder":
                    self.assertIn("Return BLOCKED", env.extra_instructions)
                self.assertEqual({p.relative_to(env.workspace).as_posix()
                                  for p in env.workspace.rglob("*") if p.is_file()}, expected)
                self.assertTrue(all(not (self.root / rel).samefile(env.workspace / rel) for rel in expected))
                _, settings, mcp = ClaudeCodeProvider()._materialize(self.root, env)
                self.assertEqual(json.loads(mcp.read_text())["mcpServers"], {})
                tools = json.loads(settings.read_text())["permissions"]["allow"]
                self.assertEqual("Write" in tools, role == "coder")
                self.assertFalse(any(tool.startswith("mcp__") for tool in tools))
            paths = list(stages.workspaces.values())
            self.assertNotEqual(paths[0], paths[1])
        self.assertFalse(any(p.exists() for p in paths))

    def test_publication_uses_validated_bytes_and_rollback_receipts(self):
        new = "src/main/resources/data/moon/recipe/sword.json"
        with self.stages() as stages:
            code = stages.workspaces["coder"]
            put(code, JAVA, b"class Mod { int a; }")
            put(code, new, b"{}")
            stages.validate("coder", {"changed_files": [JAVA, new]})
            stages.validate("designer", {"changed_files": [], "pixels": {"wand": []}})
            put(code, JAVA, b"other bytes")
            self.assertEqual((self.root / JAVA).read_bytes(), b"class Mod {}")
            stages.check_current()
            connection = SimpleNamespace(after_rollback=[])
            with model_storage.installation(self.root, connection) as conflicts:
                stages.publish("coder")
                stages.publish("designer")
                model_storage.verify_installation()
            self.assertEqual((self.root / JAVA).read_bytes(), b"class Mod { int a; }")
            self.assertTrue((self.root / new).exists())
            connection.after_rollback[0]()
            self.assertFalse(conflicts)
            self.assertFalse((self.root / new).exists())
            self.assertEqual((self.root / JAVA).read_bytes(), b"class Mod {}")

    def test_source_and_manifest_changes_cancel_publication(self):
        for path in (JAVA, ICON, "build.gradle", ".mod-orchestra/generation-manifest.json", ".mod-orchestra/animation-events.json",
                     "src/main/resources/fabric.mod.json", "models/sprites/wand.png"):
            with self.subTest(path=path), self.stages() as stages:
                put(self.root, path, b"external change")
                with self.assertRaises(StateError):
                    stages.check_current()

    def test_reject_unreported_or_improper_changes(self):
        for path, data, reported in (
                (JAVA, b"changed", []), (JAVA, b"changed", [JAVA, JAVA]),
                (JAVA, b"changed", ["../" + JAVA]), (JAVA, b"@Mixin(Player.class) class Mod {}", [JAVA]),
                (JAVA, b"changed", [JAVA.upper()]), (LANG, b'{"id":1,"id":2}', [LANG]),
                ("src/main/java/com/example/client/Model3DClient.java", b"class Model3DClient {}", None),
                ("src/main/java/com/example/mixin/Test.java", b"class Test {}", None),
                ("src/main/resources/fabric.mod.json", b"{}", None), ("build.gradle", b"bad", None),
                ("src/main/resources/assets/moon/models/item/wand.json", b"{}", None),
                ("src/main/resources/data/other/recipe/test.json", b"{}", None),
                (ICON, PNG, None), (MODEL + ".bbmodel", b"{}", None)):
            with self.subTest(path=path, reported=reported), self.stages() as stages:
                put(stages.workspaces["coder"], path, data)
                with self.assertRaises(StateError):
                    stages.validate("coder", {"changed_files": reported if reported is not None else [path]})
        with self.stages() as stages:
            (stages.workspaces["coder"] / JAVA).unlink()
            with self.assertRaises(StateError):
                stages.validate("coder", {"changed_files": [JAVA]})

    def test_sprites_require_new_pixels_and_no_files(self):
        with self.stages() as stages:
            for handoff in ({"changed_files": []}, {"changed_files": [], "pixels": {"other": []}}):
                with self.assertRaises(StateError):
                    stages.validate("designer", handoff)
            put(stages.workspaces["designer"], ICON, b"modified")
            with self.assertRaises(StateError):
                stages.validate("designer", {"changed_files": [ICON], "pixels": {"wand": []}})

    def test_item3d_only_assigned_fresh_exports_and_private_blockbench(self):
        with self.stages(model=True) as stages:
            original = self.envelope(stages, "designer")
            original.extra_instructions = model3d.ITEM3D_INSTRUCTIONS.replace("<id>", "wand") + "\nKeep it blue."
            env = stages.envelope(original)
            self.assertIn("orchestra_preview_hold", original.extra_instructions)
            self.assertNotIn("orchestra_preview_hold", env.extra_instructions)
            self.assertIn("Keep it blue.", env.extra_instructions)
            self.assertIn("png_file=wand.png", env.extra_instructions)
            self.assertTrue(all(name in env.extra_instructions for name in stages.outputs))
            provider = ClaudeCodeProvider()
            _, settings, mcp = provider._materialize(self.root, env)
            self.assertTrue({"Write", "Edit"}.isdisjoint(json.loads(settings.read_text())["permissions"]["allow"]))
            servers = json.loads(mcp.read_text())["mcpServers"]
            self.assertEqual(list(servers), ["blockbench"])
            self.assertIn(str(env.workspace / model3d.DIR), servers["blockbench"]["args"])
            self.assertEqual((env.workspace / (MODEL + ".png")).read_bytes(), PNG)
            _, _, mcp = provider._materialize(self.root, original)
            self.assertIn("minecraft-orchestra", json.loads(mcp.read_text())["mcpServers"])
            geo = {"minecraft:geometry": [{"description": {"identifier": "geometry.wand",
                                                           "texture_width": 16, "texture_height": 16},
                                           "bones": [{"name": "wand", "cubes": [{"origin": [0]*3, "size": [1]*3}]}]}]}
            for ext, data in {".bbmodel": b'{"model_identifier":"wand","elements":[{}]}',
                              ".geo.json": json.dumps(geo).encode(), ".animation.json": b"{}",
                              "_render.png": PNG}.items():
                put(env.workspace, MODEL + ext, data)
            stages.validate("designer", {"changed_files": sorted(stages.outputs)})
            extra = MODEL + "_other.png"
            put(env.workspace, extra, PNG)
            with self.assertRaises(StateError):
                stages.validate("designer", {"changed_files": [extra, *stages.outputs]})
        put(self.root, MODEL + "_render_old.png", PNG)
        with self.assertRaises(StateError), self.stages(model=True):
            self.fail("unexpected reuse of an old render")

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_materialized_mcp_creates_the_validated_model_using_only_basenames(self):
        async def export(config):
            local_env = {k: os.environ[k] for k in ("SystemRoot", "SystemDrive", "TEMP", "TMP", "PATH")
                         if k in os.environ}
            proc = await asyncio.create_subprocess_exec(
                config["command"], *config["args"], cwd=env.workspace, env=local_env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, limit=1024 * 1024)
            try:
                client = design_bridge._MCP(proc, "wand")
                await client.request("initialize", {"protocolVersion": "2025-06-18"})
                await client.call("geckolib_create", modid="moon", identifier="wand", model_type="Item",
                                  texture_width=16, texture_height=16)
                bone = await client.call("edit", edit=True, operations=[
                    {"op": "add_group", "name": "grip", "origin": [0, 0, 0]}])
                await client.call("edit", edit=True, operations=[
                    {"op": "add_cube", "group_uuid": bone["changes"][0]["uuid"], "name": "wand",
                     "from": [-1, 0, -1], "to": [1, 5, 1], "uv_offset": [0, 0]}])
                await client.call("geckolib_set_texture", edit=True, png_file="wand.png")
                await client.call("geckolib_export_geometry", output_file="wand.geo.json")
                await client.call("geckolib_export_animations", output_file="wand.animation.json")
                preview = await client.call("render", views=["iso"], size=128, output_file="wand_render.png")
                self.assertTrue(preview["texture_applied"])
            finally:
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()

        with self.stages(model=True) as stages:
            env = stages.envelope(self.envelope(stages, "designer"))
            _, _, mcp = ClaudeCodeProvider()._materialize(self.root, env)
            config = json.loads(mcp.read_text())["mcpServers"]["blockbench"]
            asyncio.run(asyncio.wait_for(export(config), timeout=25))
            stages.validate("designer", {"changed_files": sorted(stages.outputs)})
            stages.check_current()
            self.assertFalse((self.root / model3d.DIR).exists())

    def test_missing_item_texture_blocks_before_dispatch(self):
        (self.root / ICON).unlink()
        with self.assertRaisesRegex(StateError, "valid installed item icon"), self.stages(model=True):
            self.fail("no model without the assigned icon")

    def test_guard_and_scan_reject_out_of_scope_paths_and_hardlinks(self):
        with self.stages() as stages:
            stage = stages.workspaces["coder"]
            tool = [sys.executable, "-I", str(RESOURCES / "hooks/pair_guard.py")]
            for path, code in ((str(stage / JAVA), 0), (str(self.root / JAVA), 2), ("../outside", 2)):
                result = subprocess.run(tool, env=dict(os.environ, CLAUDE_PROJECT_DIR=str(stage)), text=True,
                                        input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": path}}),
                                        capture_output=True, timeout=10)
                self.assertEqual(result.returncode, code, result.stderr)
            alias = JAVA.replace("Mod", "Alias")
            os.link(self.root / JAVA, stage / alias)
            with self.assertRaises(StateError):
                stages.validate("coder", {"changed_files": [alias]})
