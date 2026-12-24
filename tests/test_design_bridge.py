"""Real packaged MCP, synthetic assignments and scripted text replies. No external CLI or game."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from mod_orchestra import design_bridge as bridge
from mod_orchestra.provider import RunResult, TaskEnvelope, validate_handoff
from mod_orchestra.skin import decode_png


CUBE = {"name": "crystal", "bone": "root", "from": [-1, 0, -1], "to": [1, 3, 1], "uv": [0, 0]}
PAINT = {"base": "#0033aa", "rects": [[0, 0, 4, 4, "#d4e6ff"]]}
DESIGN = {"action": "design", "base": "new", "resolution": [16, 16],
          "bones": [{"name": "root", "origin": [0, 0, 0]}], "cubes": [CUBE], "texture": PAINT}
FINISH = {"action": "finish", "review": "I checked the silhouette and blue highlights in both projections."}


def clip(name, bone="root", loop="loop"):
    keys = [{"time": t, "value": [0, v, 0]} for t, v in ((0, 0), (0.5, 8), (1, 0))]
    return {"name": name, "length": 1, "loop": loop,
            "channels": [{"bone": bone, "channel": "rotation", "keyframes": keys}]}


class Designer(unittest.TestCase):
    def setUp(self):
        self.ws = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.log = self.ws / "session.log"
        self.prompts = []

    def envelope(self, task="ITEM3D:gem", **request):
        tid = "opal:" + task
        return TaskEnvelope("opal", tid, "designer", "Opal", self.ws, "Blue and silver.",
                            design_request={"task": tid, **request})

    def run_script(self, env, *lines):
        def ask(prompt, log_path):
            self.prompts.append(prompt)
            line = lines[min(len(self.prompts) - 1, len(lines) - 1)]
            if isinstance(line, RunResult):
                return line
            return RunResult(0, .1, log_path, line if isinstance(line, str) else json.dumps(line), cost_usd=.1, turns=1)
        self.prompts.clear()
        return bridge.run_design(env, ask, self.log)


@unittest.skipUnless(bridge.available(), "Node and packaged Blockbench MCP required")
class LocalMCP(Designer):
    def verify(self, result, count=2):
        self.assertFalse(result.errors, (result.errors, self.prompts[-1][-900:] if self.prompts else "before CLI"))
        self.assertEqual(len(self.prompts), count)
        self.assertEqual(validate_handoff(result.handoff), [])
        self.assertEqual(result.handoff["evidence"]["level"], "STATIC")
        self.assertIn("silhouette_and_brightness", self.prompts[-1])
        self.assertIn("top_rendered_RGB", self.prompts[-1])
        self.assertEqual(len(result.handoff["changed_files"]), 5)
        self.assertAlmostEqual(result.cost_usd, .1 * count)
        self.assertEqual(result.turns, count)

    def test_controller_exports_model_texture_and_reviewed_preview_for_all_static_targets(self):
        for kind, folder in (("ITEM3D", "items3d"), ("BLOCK3D", "blocks3d"), ("PROJ3D", "projectiles3d")):
            with self.subTest(kind=kind):
                result = self.run_script(self.envelope(kind + ":gem"), DESIGN, FINISH)
                self.verify(result)
                root = self.ws / "models" / folder
                self.assertEqual({p.name for p in root.iterdir()},
                                 {"gem.bbmodel", "gem.geo.json", "gem.animation.json", "gem.png", "gem_render.png"})
                geo = json.loads((root / "gem.geo.json").read_bytes())["minecraft:geometry"][0]
                self.assertEqual(geo["description"]["identifier"], "geometry.gem")
                self.assertEqual(geo["bones"][0]["cubes"][0]["size"], [2, 3, 2])
                self.assertEqual(decode_png((root / "gem.png").read_bytes())[2][:4], bytes.fromhex("d4e6ffff"))
                self.assertEqual(decode_png((root / "gem_render.png").read_bytes())[:2], (256, 128))

    def test_custom_hostile_mob_named_tracks_and_repair_from_mcp_feedback(self):
        env = self.envelope("MODEL:spitter", mob={"identifier": "spitter", "behavior": "hostile"})
        proposal = DESIGN | {"clips": [clip("idle"), clip("walk"), clip("attack", loop="once")],
                             "design_notes": {"takes": ["Blue flame", "Hollow gem", "Cold ice"], "chosen": 2,
                                              "why": "A crystalline silhouette."}}
        bad = proposal | {"cubes": [CUBE | {"uv": [15, 15]}]}
        result = self.run_script(env, bad, proposal, FINISH)
        self.verify(result, 3)
        self.assertIn("UV_OUTSIDE_TEXTURE", self.prompts[1])
        self.assertIn("sampled_pose", self.prompts[2])
        self.assertEqual(result.handoff["design_notes"], proposal["design_notes"])
        clips = json.loads((self.ws / "models/spitter.animation.json").read_bytes())["animations"]
        self.assertEqual(set(clips), {f"animation.spitter.{n}" for n in ("idle", "walk", "attack")})

    def test_full_mob_design_still_requires_standard_clips(self):
        env = self.envelope("MODEL:spitter", mob={"identifier": "spitter", "behavior": "hostile"})
        result = self.run_script(env, DESIGN | {"clips": [clip("glide")]},
                                 {"action": "blocked", "reason": "Stop after rejection"})
        self.assertIn("REQUIRED_ANIMATION_MISSING", self.prompts[1])
        self.assertTrue(result.errors)
        self.assertFalse((self.ws / "models/spitter.bbmodel").exists())

    def test_armor_template_keeps_bone_bindings_and_exports_idle(self):
        env = self.envelope("ARMOR3D:opal", pieces=["helmet"])
        crest = CUBE | {"bone": "armorHead", "from": [-1, 31, -1], "to": [1, 34, 1], "uv": [48, 0]}
        proposal = {"action": "design", "base": "existing", "cubes": [crest],
                    "clips": [clip("idle", "armorHead")], "texture": PAINT}
        result = self.run_script(env, proposal, FINISH)
        self.verify(result)
        model = json.loads((self.ws / "models/opal_armor.bbmodel").read_bytes())
        self.assertEqual(model["model_type"], "Armor")
        self.assertGreater(len(model["elements"]), 8)

    def test_animate_preserves_texture_geometry_and_other_clips_after_rejected_edit(self):
        original = DESIGN | {"clips": [clip("idle"), clip("obsolete")]}
        self.verify(self.run_script(self.envelope(), original, FINISH))
        folder = self.ws / "models/items3d"
        snap = Path(".mod-orchestra/animate/item/gem/20260101-000000")
        (self.ws / snap).mkdir(parents=True)
        for ext in ("geo.json", "animation.json", "png"):
            (self.ws / snap / f"before.{ext}").write_bytes((folder / f"gem.{ext}").read_bytes())
        env = self.envelope("ANIMATE:item:gem", snapshot=snap.as_posix(), remove=["obsolete"],
                            anims=[{"name": "spark", "loop": False}])
        valid = {"action": "design", "base": "existing", "clips": [clip("spark", loop="once")],
                 "remove_clips": ["obsolete"]}
        result = self.run_script(env, valid | {"texture": PAINT}, valid | {"remove_clips": ["idle"]}, valid, FINISH)
        self.verify(result, 4)
        self.assertIn("Unexpected fields", self.prompts[1])
        self.assertIn("exact requested clips", self.prompts[2])
        self.assertNotIn(snap.as_posix(), "".join(self.prompts))
        for ext in ("geo.json", "png"):
            self.assertEqual((self.ws / snap / f"before.{ext}").read_bytes(), (folder / f"gem.{ext}").read_bytes())
        clips = json.loads((folder / "gem.animation.json").read_bytes())["animations"]
        self.assertEqual(set(clips), {"animation.gem.idle", "animation.gem.spark"})

    def test_rig_must_be_reshaped_and_reviewed(self):
        env = self.envelope("MODEL:spitter", mob={"identifier": "spitter", "behavior": "passive", "body_plan": "biped"})
        recolor = {"action": "design", "base": "existing", "texture": PAINT}
        # Give the assigned body a distinct crest instead of just changing colors.
        crest = CUBE | {"bone": "head", "from": [-1, 32, -1], "to": [1, 35, 1]}
        result = self.run_script(env, recolor, recolor | {"cubes": [crest]}, FINISH)
        self.verify(result, 3)
        self.assertIn("scaffold geometry", self.prompts[1])
        model = json.loads((self.ws / "models/spitter.bbmodel").read_bytes())
        self.assertIn("crystal", {c["name"] for c in model["elements"]})

    def test_limits_and_unapproved_file_change_never_override_a_concurrent_edit(self):
        env = self.envelope()
        original = self.run_script(env, DESIGN, FINISH)
        self.verify(original)
        file = self.ws / "models/items3d/gem.png"
        before = file.read_bytes()
        env = self.envelope("ITEM3D:gem:2")
        def ask(prompt, log_path):
            if "Validated and rendered" in prompt:
                file.write_bytes(b"concurrent edit")
                return RunResult(0, 0, log_path, json.dumps(FINISH))
            return RunResult(0, 0, log_path, json.dumps(DESIGN))
        result = bridge.run_design(env, ask, self.log)
        self.assertIn("original model changed", result.errors[0])
        self.assertEqual(file.read_bytes(), b"concurrent edit")
        self.assertNotEqual(file.read_bytes(), before)

    def test_nested_path_and_out_of_budget_data_are_rejected(self):
        bad_cube = CUBE | {"output_file": "../escape", "op": "app_status"}
        result = self.run_script(self.envelope(), DESIGN | {"cubes": [bad_cube]},
                                 DESIGN | {"resolution": [16384, 16384]},
                                 DESIGN | {"texture": {"base": "#4488ff", "rects": [[0, 0, 17, 1, "#ffffff"]]}},
                                 FINISH)
        self.assertIsNone(result.handoff)
        self.assertFalse((self.ws / "models").exists())
        self.assertIn("Unexpected fields", self.prompts[1])
        self.assertIn("1..256", self.prompts[2])
        self.assertIn("Rectangle outside", self.prompts[3])

    def test_no_review_no_writes_and_no_corruption_of_previous_delivery(self):
        first = self.run_script(self.envelope(), DESIGN, FINISH)
        self.verify(first)
        previous = {p: p.read_bytes() for p in (self.ws / "models").rglob("*") if p.is_file()}
        stopped = RunResult(124, 1, self.log, "", errors=["timed out"], killed=True, cost_usd=.2)
        revised = {"action": "design", "base": "existing", "cubes": [{"index": 0, "to": [1, 5, 1]}]}
        result = self.run_script(self.envelope("ITEM3D:gem:2"), revised, stopped)
        self.assertIn("Validated and rendered", self.prompts[-1])
        self.assertTrue(result.killed)
        self.assertEqual(result.errors, ["timed out"])
        self.assertAlmostEqual(result.cost_usd, .3)
        self.assertIsNone(result.handoff)
        self.assertEqual({p: p.read_bytes() for p in previous}, previous)

    def test_expired_assignment_blocks_promotion_after_review(self):
        env = self.envelope()
        env.check_design = Mock(side_effect=RuntimeError("Assignment changed"))
        result = self.run_script(env, DESIGN, FINISH)
        env.check_design.assert_called_once_with()
        self.assertEqual(result.errors, ["Assignment changed"])
        self.assertFalse((self.ws / "models").exists())


class Boundaries(Designer):
    def test_recolor_cannot_claim_success_for_hidden_pixels_or_change_opacity(self):
        from mod_orchestra.design_assets import _check_repaint
        from mod_orchestra.skin import encode_png
        from mod_orchestra.state import StateError
        def png(pixels):
            return encode_png(2, 1, bytes.fromhex(pixels))
        before = png("803000ff 00000000")
        _check_repaint(before, png("208000ff 00000000"))
        for invalid in ("803000ff 00ff0000", "208000ff 00ff0000", "803000ff 00ff00ff", "803000ff 00000000"):
            with self.subTest(pixels=invalid), self.assertRaises(StateError):
                _check_repaint(before, png(invalid))

    def test_feedback_limits_the_designer_to_the_requested_scope(self):
        current = {"action": "design", "base": "existing"}
        skin = {"kind": "MODEL", "scope": "skin"}
        shape = {"kind": "MODEL", "scope": "shape"}
        bridge._proposal(current | {"texture": PAINT}, skin)
        bridge._proposal(current | {"cubes": [CUBE], "texture": "keep"}, shape)
        for change in ({"clips": [clip("idle")]}, {"cubes": [CUBE]}, {"base": "new"}, {"texture": "keep"}):
            with self.assertRaises(ValueError):
                bridge._proposal(current | {"texture": PAINT} | change, skin)
        with self.assertRaises(ValueError):
            bridge._proposal(current | {"texture": PAINT}, shape)

    def test_unknown_role_wrong_project_or_missing_request_never_reaches_text_cli(self):
        for field, value in (("role", "coder"), ("task_id", "other:ITEM3D:gem"), ("task_id", "opal:MODEL:../escape"),
                             ("design_request", {}), ("task_id", "opal:ITEM3DWIRE:gem")):
            env = self.envelope()
            setattr(env, field, value)
            ask = Mock()
            self.assertTrue(bridge.run_design(env, ask, self.log).errors)
            ask.assert_not_called()

    @patch.object(bridge, "_node", return_value="node")
    def test_forged_handoff_live_tool_paths_and_premature_finish_fail_closed(self, _):
        attacks = ({"action": "finish", "review": "fake", "changed_files": ["../../tmp"]},
                   DESIGN | {"output_file": "../escape"}, {"action": "app_status"},
                   {"action": "design", "base": "new", "handoff": {"status": "DONE"}},
                   FINISH, '{"action":"design","action":"finish","review":"skipped"}')
        for attack in attacks:
            with self.subTest(attack=attack), patch.object(bridge.asyncio, "create_subprocess_exec") as spawn:
                result = self.run_script(self.envelope(), attack)
                self.assertTrue(result.errors)
                self.assertEqual(len(self.prompts), 4)
                self.assertIsNone(result.handoff)
                spawn.assert_not_called()
                self.assertFalse((self.ws / "models").exists())
