"""Integration through the real task board and installer. CLI processes are always mocked."""
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import Mock, patch

from mod_orchestra import animate, blocks3d, design_bridge, model3d, models, provider, workflow
from mod_orchestra.dispatch import design_request, design_revision, dispatch, dispatch_with_retry, orchestrate, provider_for
from mod_orchestra.state import StateError, Store
from test_design_bridge import DESIGN, FINISH, clip


class DesignDispatch(unittest.TestCase):
    pid = "opal"
    mob = "opal:MODEL:moon_beast"

    def setUp(self):
        self.home = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(Path, "home", return_value=self.home))
        projects = self.home / "projects"
        projects.mkdir()
        self.enterContext(patch.object(workflow, "PROJECTS", projects))
        self.store = Store(self.home / "s.sqlite")
        self.ws = Path(workflow.new_project(self.store, name="Opal", mod_id=self.pid, package="org.example.opal",
            idea="items: moon gem; blocks: moon ore; hostile mobs: moon beast")["root"])
        workflow.plan_project(self.store, self.pid)
        workflow.approve_spec(self.store, self.pid)
        workflow.generate_project(self.store, self.pid)
        self.cli = self.home / "test-double.exe"
        self.cli.touch()
        self.cli.chmod(0o700)
        self.enterContext(patch.dict(os.environ, {name: str(self.cli) for name in
            ("CRAFTCTL_GEMINI_BIN", "CRAFTCTL_AGY_BIN", "CRAFTCTL_CLAUDE_BIN")}))
        self.runner = self.enterContext(patch.object(provider, "run_logged"))
        self.choose("gemini-cli")

    def choose(self, name):
        self.store.set_global("provider", name)
        self.store.set_global("model:" + name, "global-model")
        self.store.set_global("role_models:" + name, {"designer": "artist-" + name})
        self.chosen = name

    def script(self, *responses, exit_code=0):
        self.prompts = []
        self.dirs = []

        def reply(cmd, *, cwd, log, env, timeout, stdin_text, max_output_bytes):
            self.assertTrue(0 < timeout <= provider.DESIGN_CALL_TIMEOUT)
            self.assertEqual(max_output_bytes, provider.TEXT_LIMIT)
            self.assertEqual(cmd[0], str(self.cli))
            self.assertEqual(cmd[cmd.index("--model") + 1], "artist-" + self.chosen)
            self.assertFalse({"--yolo", "--tools", "--mcp-config", "--resume"} & set(cmd))
            self.assertFalse(cwd.is_relative_to(self.ws))
            self.assertNotIn(cwd, self.dirs)
            self.dirs.append(cwd)
            self.assertEqual(log.parent, cwd)
            self.assertNotIn(str(self.ws), stdin_text)
            self.assertNotIn("supersecret", stdin_text)
            self.assertNotIn("GEMINI_CLI_YOLO", env)
            response = responses[len(self.prompts)]
            answer = response if isinstance(response, str) else json.dumps(response)
            if self.chosen == "gemini-cli":
                self.assertEqual(cmd[cmd.index("--approval-mode") + 1], "plan")
                settings = json.loads(Path(env["GEMINI_CLI_SYSTEM_SETTINGS_PATH"]).read_text())
                self.assertEqual(settings["tools"]["core"], ["__no_tools__"])
                self.assertFalse(settings["admin"]["mcp"]["enabled"])
                prompt = stdin_text
                data = {"type": "result", "status": "success", "response": answer}
            else:
                self.assertIn("--mode=plan", cmd)
                self.assertIn("--no-server", cmd)
                settings = json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text())
                self.assertIn("mcp(*)", settings["permissions"]["deny"])
                prompt = json.loads(stdin_text)["message"]["content"]
                data = {"event": "result", "result": {"status": "SUCCESS", "response": answer}}
            self.prompts.append(prompt)
            log.write_text(json.dumps(data), encoding="utf8")
            return {"exit_code": exit_code, "duration_s": .1, "killed": False}

        self.runner.side_effect = reply

    def run_design(self, tid, proposal):
        self.script(proposal, FINISH)
        result = dispatch_with_retry(self.store, self.pid, task_id=tid)
        self.assertEqual(result["task_state"], "DONE",
                         (result.get("error"), self.prompts[-1][-600:] if self.prompts else "no request"))
        self.assertEqual(len(self.prompts), 2)
        self.assertIn("silhouette_and_brightness", self.prompts[-1])
        self.assertFalse(any(d.exists() for d in self.dirs))
        self.assertEqual(result["provider"], self.chosen)
        self.assertTrue(result["cost_unknown"])
        self.assertIsNone(result["cost_usd"])
        self.assertEqual(result["handoff"]["evidence"]["level"], "STATIC")
        self.assertEqual(json.loads(Path(result["log"]).read_text())["calls"], 2)
        return result

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_both_clis_review_validated_assets_and_use_the_normal_installer(self):
        tid = blocks3d.request_block3d(self.store, self.pid, "moon_ore", "Blue veins token=supersecret")["task"]
        result = self.run_design(tid, DESIGN)
        self.assertIn("Blue veins", self.prompts[0])
        self.assertTrue(result["handoff"]["block3d"]["installed"])
        self.assertTrue((self.ws / "models/blocks3d/moon_ore_render.png").is_file())
        self.choose("antigravity-cli")
        result = self.run_design(self.mob, DESIGN | {"clips": [clip("idle"), clip("walk"), clip("attack", loop="once")]})
        self.assertTrue(result["handoff"]["model"]["installed"])
        self.assertTrue((self.ws / "models/moon_beast.bbmodel").is_file())
        self.assertEqual(self.store.project(self.pid)["status"], "SOURCE_GENERATED_UNVERIFIED")
        self.assertEqual(len(self.store.runs(self.pid)), 2)

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_animation_on_existing_block_preserves_shape_and_texture(self):
        tid = blocks3d.request_block3d(self.store, self.pid, "moon_ore")["task"]
        self.run_design(tid, DESIGN)
        self.choose("antigravity-cli")
        texture = self.ws / "models/blocks3d/moon_ore.png"
        original = texture.read_bytes()
        tid = animate.request_animate(self.store, self.pid, "block", "moon_ore",
            [{"name": "idle", "what": "gently sway"}], escalate=False)["task"]
        result = self.run_design(tid, {"action": "design", "base": "existing", "clips": [clip("idle")]})
        self.assertIn("gently sway", self.prompts[0])
        self.assertIn("existing_scene", self.prompts[0])
        self.assertNotIn(".mod-orchestra/animate", self.prompts[0])
        self.assertEqual(texture.read_bytes(), original)
        self.assertTrue(result["handoff"]["animate"]["installed"])

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_late_completion_failure_preserves_animation_checkpoint_for_retry(self):
        tid = blocks3d.request_block3d(self.store, self.pid, "moon_ore")["task"]
        self.run_design(tid, DESIGN)
        tid = animate.request_animate(self.store, self.pid, "block", "moon_ore",
            [{"name": "idle", "what": "gently sway"}], escalate=False)["task"]
        snap = self.ws / animate.latest_request(self.store, self.pid, tid)["snapshot"]
        original = {p.name: p.read_bytes() for p in snap.iterdir()}
        action = {"action": "design", "base": "existing", "clips": [clip("idle")]}
        self.script(action, FINISH)
        with patch.object(Store, "finish", return_value=False), self.assertRaisesRegex(StateError, "no longer assigned"):
            dispatch_with_retry(self.store, self.pid, task_id=tid)
        self.assertFalse(self.store.events_of(self.pid, "ANIMATE_APPLIED"))
        self.assertEqual({p.name: p.read_bytes() for p in snap.iterdir()}, original)
        self.store.requeue(tid, "retry after late failure")
        self.run_design(tid, action)
        self.assertFalse(snap.exists())

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_rejected_install_restores_the_original_and_can_be_requeued(self):
        tid = blocks3d.request_block3d(self.store, self.pid, "moon_ore")["task"]
        self.run_design(tid, DESIGN)
        directory = self.ws / "models/blocks3d"
        before = {f.name: f.read_bytes() for f in directory.iterdir()}
        tid = blocks3d.request_block3d(self.store, self.pid, "moon_ore", "Change the color")["task"]
        self.script({"action": "design", "base": "existing", "texture": {"base": "#560099", "rects": []}}, FINISH)
        with patch.object(blocks3d, "install_block3d", side_effect=StateError("synthetic rejection")) as install:
            result = dispatch_with_retry(self.store, self.pid, task_id=tid)
        install.assert_called_once()
        self.assertIn("synthetic rejection", result["error"])
        self.assertEqual(result["task_state"], "FAILED")
        self.assertEqual(len(self.prompts), 2)
        self.assertEqual({f.name: f.read_bytes() for f in directory.iterdir()}, before)
        self.assertEqual(self.store.requeue(tid, "Reviewed the failure")["state"], "READY")

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_late_failure_restores_sources_index_manifest_and_preview_history(self):
        from mod_orchestra import fabric
        tid = blocks3d.request_block3d(self.store, self.pid, "moon_ore")["task"]
        self.script(DESIGN, FINISH)
        manifest = ".mod-orchestra/generation-manifest.json"
        index = "src/main/resources/assets/opal/model3d/index.json"
        def files():
            return {p.relative_to(self.ws).as_posix(): p.read_bytes() for p in self.ws.rglob("*")
                    if p.is_file() and not p.is_relative_to(self.ws / ".mod-orchestra/runs")}
        original = files()
        accept = fabric.accept_changes
        def reject_after_accept(*args, **kwargs):
            accept(*args, **kwargs)
            interim = files()
            self.assertNotEqual(interim[manifest], original[manifest])
            self.assertIn(index, interim)
            self.assertTrue(any(k.endswith(".java") and v != original.get(k) for k, v in interim.items()))
            self.assertTrue(any(k.startswith(".mod-orchestra/previews/") for k in interim))
            self.assertIn("models/blocks3d/moon_ore.bbmodel", interim)
            raise StateError("late manifest failure")
        with patch.object(fabric, "accept_changes", side_effect=reject_after_accept) as install:
            result = dispatch_with_retry(self.store, self.pid, task_id=tid)
        install.assert_called_once()
        self.assertEqual(result["task_state"], "FAILED")
        self.assertIn("late manifest failure", result["error"])
        self.assertEqual(files(), original)
        self.assertFalse((self.ws / ".mod-orchestra/previews" / result["run"]).exists())
        self.assertEqual(self.store.lease_info(tid)["state"], "FAILED")

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_first_item_failure_after_wiring_restores_the_inventory_icon(self):
        tid = model3d.request_item3d(self.store, self.pid, "moon_gem")["task"]
        self.script(DESIGN, FINISH)
        icon = self.ws / "src/main/resources/assets/opal/models/item/moon_gem.json"
        backup = self.ws / ".mod-orchestra/items3d/moon_gem.icon-model.json"
        before = icon.read_bytes()
        self.assertFalse(backup.exists())

        def fail_after_wire(*args):
            self.assertNotEqual(icon.read_bytes(), before)
            self.assertEqual(backup.read_bytes(), before)
            raise StateError("synthetic failure after wiring")

        with patch.object(model3d, "hold_previews", side_effect=fail_after_wire) as preview:
            result = dispatch_with_retry(self.store, self.pid, task_id=tid)
        preview.assert_called_once()
        self.assertEqual(result["task_state"], "FAILED")
        self.assertIn("synthetic failure after wiring", result["error"])
        self.assertEqual(icon.read_bytes(), before)
        self.assertFalse(backup.exists())
        self.assertNotIn("moon_gem", model3d.items3d(self.ws, self.pid))

    def test_linked_icon_backup_directory_rejected_before_any_cli_call(self):
        tid = model3d.request_item3d(self.store, self.pid, "moon_gem")["task"]
        directory = self.ws / ".mod-orchestra/items3d"
        real_stat = Path.lstat

        def linked(path):
            if path == directory:
                return Mock(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return real_stat(path)

        with patch.object(Path, "lstat", linked), patch.object(design_bridge, "available", return_value=True):
            with self.assertRaisesRegex(StateError, "Unsafe link"):
                dispatch_with_retry(self.store, self.pid, task_id=tid)
        self.runner.assert_not_called()
        self.assertEqual(self.store.lease_info(tid)["state"], "FAILED")
        self.assertFalse(directory.exists())

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_animation_request_survives_more_than_500_unrelated_events(self):
        tid = blocks3d.request_block3d(self.store, self.pid, "moon_ore")["task"]
        self.run_design(tid, DESIGN)
        self.runner.reset_mock()
        tid = animate.request_animate(self.store, self.pid, "block", "moon_ore",
            [{"name": "idle", "what": "sway slowly"}], escalate=False)["task"]
        original = animate.latest_request(self.store, self.pid, tid)
        with self.store.tx() as con:
            for n in range(501):
                self.store.event(con, self.pid, "controller", "UNRELATED", {"n": n})
        self.assertFalse(any(e["kind"] == "ANIMATE_REQUESTED" for e in self.store.events(self.pid, 500)))
        self.assertEqual(animate.latest_request(self.store, self.pid, tid), original)
        self.assertEqual(design_request(self.store, self.pid, tid)["snapshot"], original["snapshot"])
        self.runner.assert_not_called()

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_stale_animation_checkpoint_fails_before_any_cli_call(self):
        tid = blocks3d.request_block3d(self.store, self.pid, "moon_ore")["task"]
        self.run_design(tid, DESIGN)
        self.runner.reset_mock()
        tid = animate.request_animate(self.store, self.pid, "block", "moon_ore",
            [{"name": "idle", "what": "sway slowly"}], escalate=False)["task"]
        snapshot = self.ws / animate.latest_request(self.store, self.pid, tid)["snapshot"]
        (snapshot / "before.geo.json").write_text("{}", encoding="utf8")
        result = dispatch_with_retry(self.store, self.pid, task_id=tid)
        self.assertEqual(result["task_state"], "FAILED")
        self.assertIn("changed after this request", result["error"])
        self.runner.assert_not_called()

    def test_no_auto_selection_or_invented_design_request(self):
        self.store.add_task(self.pid, "opal:BLOCK3D:moon_ore", "designer", "Invented")
        with self.assertRaisesRegex(StateError, "no matching request"):
            dispatch(self.store, self.pid, task_id="opal:BLOCK3D:moon_ore")
        with self.assertRaisesRegex(StateError, "Confirm the specific"):
            dispatch(self.store, self.pid)
        result = orchestrate(self.store, self.pid)
        self.assertIn("Confirm", result["stopped_because"])
        self.assertEqual(self.store.runs(self.pid), [])
        self.runner.assert_not_called()

    def test_feedback_replaces_the_confirmed_brief_without_a_charge(self):
        selected = provider_for(self.store)
        selected.confirmed_design_revision = design_revision(self.store, self.pid, self.mob)
        self.store.add_event(self.pid, "user", "MODEL_FEEDBACK",
                             {"task": self.mob, "mob": "moon_beast", "scope": "skin", "text": "Add golden spots"})
        self.assertEqual(design_request(self.store, self.pid, self.mob)["scope"], "skin")
        with self.assertRaisesRegex(StateError, "request changed"):
            dispatch(self.store, self.pid, task_id=self.mob, provider=selected)
        self.assertEqual(self.store.runs(self.pid), [])
        self.runner.assert_not_called()

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_changed_brief_during_review_blocks_promotion(self):
        tid = blocks3d.request_block3d(self.store, self.pid, "moon_ore")["task"]
        selected = provider_for(self.store)
        selected.confirmed_design_revision = design_revision(self.store, self.pid, tid)
        self.script(DESIGN, FINISH)
        respond = self.runner.side_effect
        def change(*args, **kwargs):
            result = respond(*args, **kwargs)
            if len(self.prompts) == 2:
                with self.store.tx() as con:
                    con.execute("UPDATE task_instructions SET text=? WHERE task_id=?", ("different request", tid))
            return result
        self.runner.side_effect = change
        with patch("mod_orchestra.design_assets.promote_assets") as promote:
            out = dispatch(self.store, self.pid, task_id=tid, provider=selected)
        self.assertEqual(out["task_state"], "FAILED")
        self.assertIn("changed", out["error"])
        self.assertEqual(len(self.prompts), 2)
        promote.assert_not_called()

    def test_collision_fails_before_lease(self):
        self.store.add_task(self.pid, self.mob + "_render", "designer", "Conflicting asset")
        with self.assertRaisesRegex(StateError, "share a filename"):
            design_request(self.store, self.pid, self.mob)
        self.assertEqual(self.store.lease_info(self.mob)["state"], "READY")
        self.runner.assert_not_called()

    def test_missing_runtime_or_node_preserves_the_selected_task(self):
        with patch.object(design_bridge, "available", return_value=False), self.assertRaisesRegex(StateError, "Node"):
            dispatch(self.store, self.pid, task_id=self.mob)
        self.cli.unlink()
        with patch.object(design_bridge, "available", return_value=True), self.assertRaisesRegex(StateError, "CLI"):
            dispatch(self.store, self.pid, task_id=self.mob)
        self.assertFalse(self.store.runs(self.pid))
        self.assertEqual(self.store.lease_info(self.mob)["state"], "READY")
        self.runner.assert_not_called()

    def test_failed_call_never_restarts_or_switches_to_another_provider(self):
        selected = provider_for(self.store)
        selected.confirmed_design_revision = design_revision(self.store, self.pid, self.mob)
        self.script(DESIGN, exit_code=9)
        with patch.object(design_bridge, "_node", return_value="unreachable-node"):
            result = dispatch_with_retry(self.store, self.pid, task_id=self.mob, provider=selected)
        self.assertEqual(result["task_state"], "FAILED", result)
        self.assertEqual(len(self.prompts), 1)
        self.assertTrue(result["cost_unknown"])
        self.assertEqual(self.store.get_global("provider"), "gemini-cli")
        self.assertFalse((self.ws / "models/moon_beast.bbmodel").exists())
        self.assertEqual(self.store.lease_info(self.mob)["state"], "FAILED")
        fresh = design_revision(self.store, self.pid, self.mob)
        self.assertNotEqual(fresh, selected.confirmed_design_revision)
        self.store.requeue(self.mob, "reviewed failure")
        self.assertEqual(fresh, design_revision(self.store, self.pid, self.mob))
        with self.assertRaisesRegex(StateError, "request changed"):
            dispatch(self.store, self.pid, task_id=self.mob, provider=selected)
        self.assertEqual(len(self.prompts), 1)

    def test_empty_cli_result_is_not_a_paid_proposal_revision(self):
        self.choose("antigravity-cli")
        self.script("  ")
        with patch.object(design_bridge, "_node", return_value="unreachable-node"):
            result = dispatch_with_retry(self.store, self.pid, task_id=self.mob)
        self.assertEqual(result["task_state"], "FAILED")
        self.assertIn("could not complete", result["error"])
        self.assertEqual(self.runner.call_count, 1)

    def test_claude_keeps_role_tools_and_does_not_enter_the_text_bridge(self):
        self.choose("claude-code")
        self.store.add_task(self.pid, "opal:CODE", "coder", "Synthetic work")
        for role, tid in (("designer", self.mob), ("coder", "opal:CODE")):
            def reply(cmd, *, cwd, log, **kwargs):
                self.assertEqual(cwd, self.ws)
                self.assertEqual(cmd[cmd.index("--agent") + 1], role)
                self.assertEqual(cmd[cmd.index("--model") + 1], "artist-claude-code" if role == "designer" else "global-model")
                servers = json.loads(Path(cmd[cmd.index("--mcp-config") + 1]).read_text())["mcpServers"]
                self.assertIn("minecraft-orchestra", servers)
                self.assertEqual("blockbench" in servers, role == "designer")
                if role == "designer":
                    self.assertEqual(Path(servers["blockbench"]["args"][0]), models.SAFE_SERVER)
                tools = set(cmd[cmd.index("--tools") + 1].split(","))
                self.assertTrue({"Write", "Edit"} <= tools)
                self.assertFalse({"Bash", "PowerShell", "Task", "Agent"} & tools)
                self.assertEqual("mcp__blockbench__*" in tools, role == "designer")
                self.assertIn("--strict-mcp-config", cmd)
                handoff = {"task": tid, "status": "WAITING_USER", "scope": "review", "changed_files": [],
                           "checks_run": [], "evidence": {"level": "NONE"}, "risks": [], "unknowns": [],
                           "needs_user": ["Confirm color?"], "next_agent": "none"}
                fence = chr(96) * 3
                text = fence + "handoff\n" + json.dumps(handoff) + "\n" + fence
                log.parent.mkdir(parents=True, exist_ok=True)
                log.write_text(json.dumps({"type": "result", "result": text, "total_cost_usd": .1}), encoding="utf8")
                return {"exit_code": 0, "duration_s": .1, "killed": False}

            self.runner.side_effect = reply
            with patch.object(design_bridge, "run_design") as bridge:
                out = dispatch(self.store, self.pid, task_id=tid)
            bridge.assert_not_called()
            self.assertEqual(out["provider"], "claude-code")
            self.assertEqual(out["task_state"], "WAITING_USER")
            self.assertEqual(out["cost_usd"], .1)

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_selective_recolor_preserves_other_pixels_and_all_non_texture_assets(self):
        from mod_orchestra.design_assets import skin_revision
        from mod_orchestra.feedback import give_model_feedback
        from mod_orchestra.skin import decode_png
        self.choose("antigravity-cli")
        self.run_design(self.mob, DESIGN | {"clips": [clip("idle"), clip("walk"), clip("attack", loop="once")]})
        base = self.ws / "models"
        dest = self.ws / "src/main/resources/assets/opal"
        source = base / "moon_beast.png"
        installed = dest / "textures/entity/moon_beast.png"
        protected = [base / "moon_beast.geo.json", base / "moon_beast.animation.json",
                     dest / "geo/entity/moon_beast.geo.json", dest / "animations/entity/moon_beast.animation.json"]
        original = [p.read_bytes() for p in protected]
        before = decode_png(source.read_bytes())[2]
        revision = skin_revision(self.ws, "moon_beast")
        give_model_feedback(self.store, self.pid, "moon_beast", "Only green skin, preserve armor",
                            scope="skin", skin_revision=revision)
        paint = {"base": "existing", "recolor": [{"box": [2, 2, 4, 2], "colors": {"#d4e6ff": "#55aa55"}}]}
        result = self.run_design(self.mob, {"action": "design", "base": "existing", "texture": paint})
        self.assertIn("texture_map", self.prompts[0])
        self.assertTrue(result["handoff"]["texture_only"])
        self.assertEqual(result["handoff"]["model"]["installed"], [installed.relative_to(self.ws).as_posix()])
        self.assertEqual(original, [p.read_bytes() for p in protected])
        after = decode_png(source.read_bytes())[2]
        expected = bytearray(before)
        for y in (2, 3):
            for x in (2, 3):
                i = 4 * (16*y + x)
                expected[i:i+4] = bytes.fromhex("55aa55ff")
        self.assertEqual(after, expected)
        self.assertEqual(installed.read_bytes(), source.read_bytes())
        self.assertNotEqual(skin_revision(self.ws, "moon_beast"), revision)
        self.assertTrue((base / "moon_beast_render.png").is_file())
        self.assertFalse(self.store.approvals(self.pid))
        give_model_feedback(self.store, self.pid, "moon_beast", "Stale request", scope="skin", skin_revision=revision)
        self.runner.reset_mock()
        self.assertEqual(dispatch(self.store, self.pid, task_id=self.mob)["task_state"], "FAILED")
        self.runner.assert_not_called()
        self.assertEqual(installed.read_bytes(), source.read_bytes())

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_skin_recolor_preserves_custom_missing_and_empty_clips(self):
        from mod_orchestra.design_assets import skin_revision
        from mod_orchestra.feedback import give_model_feedback
        from mod_orchestra.skin import decode_png
        from mod_orchestra.validation import InputError

        self.choose("antigravity-cli")
        self.run_design(self.mob, DESIGN | {"clips": [clip("idle"), clip("walk"), clip("attack", loop="once")]})
        root = self.ws / "models"
        assets = self.ws / "src/main/resources/assets/opal"
        model = root / "moon_beast.bbmodel"
        animation = root / "moon_beast.animation.json"
        installed = assets / "animations/entity/moon_beast.animation.json"
        png = root / "moon_beast.png"
        protected = (animation, installed, root / "moon_beast.geo.json", assets / "geo/entity/moon_beast.geo.json")
        original_model, original_export = model.read_bytes(), animation.read_bytes()
        # Model a legacy release whose embedded and exported animations agree.
        for x, names in enumerate((("idle", "walk"), ("hover", "glide"), ())):
            with self.subTest(clips=names):
                scene, exported = json.loads(original_model), json.loads(original_export)
                scene["animations"] = scene["animations"][:len(names)]
                tracks = {}
                for entry, suffix in zip(scene["animations"], names):
                    name = "animation.moon_beast." + suffix
                    tracks[name] = exported["animations"][entry["name"]]
                    entry["name"] = name
                exported["animations"] = tracks
                model.write_bytes(json.dumps(scene).encode())
                animation.write_bytes(json.dumps(exported).encode())
                installed.write_bytes(animation.read_bytes())
                with self.assertRaisesRegex(InputError, "animation.json lacks"):
                    models.validate_model_files(self.ws, "moon_beast", "hostile")
                before = [f.read_bytes() for f in protected]
                expected = bytearray(decode_png(png.read_bytes())[2])
                expected[4*x:4*x+4] = bytes.fromhex("55aa55ff")
                give_model_feedback(self.store, self.pid, "moon_beast", "Recolor only the exposed skin green",
                                    scope="skin", skin_revision=skin_revision(self.ws, "moon_beast"))
                self.run_design(self.mob, {"action": "design", "base": "existing",
                                           "texture": {"base": "existing", "rects": [[x, 0, 1, 1, "#55aa55"]]}})
                self.assertNotIn('"required_clips"', self.prompts[0])
                self.assertNotIn("Mob idle and walk loop", self.prompts[0])
                self.assertNotIn("Create an original, purposeful silhouette", self.prompts[0])
                self.assertEqual([f.read_bytes() for f in protected], before)
                current = json.loads(model.read_bytes())
                for data in (current, scene):
                    data.pop("textures")
                self.assertEqual(current, scene)
                self.assertEqual(decode_png(png.read_bytes())[2], expected)
                self.assertEqual(png.read_bytes(), (assets / "textures/entity/moon_beast.png").read_bytes())

    @unittest.skipUnless(design_bridge.available(), "Node and bundled Blockbench MCP required")
    def test_skin_rejects_changed_animation_and_missing_export(self):
        from mod_orchestra.design_assets import skin_revision
        from mod_orchestra.feedback import give_model_feedback

        self.run_design(self.mob, DESIGN | {"clips": [clip("idle"), clip("walk"), clip("attack", loop="once")]})
        base = self.ws / "models"
        original = {p: p.read_bytes() for p in base.glob("moon_beast*") if p.is_file()}
        give_model_feedback(self.store, self.pid, "moon_beast", "Green skin only", scope="skin",
                            skin_revision=skin_revision(self.ws, "moon_beast"))
        compile_candidate = design_bridge._compile

        async def change_export(node, pid, baseline, root, obj, info, deadline):
            review = await compile_candidate(node, pid, baseline, root, obj, info, deadline)
            path = root / "moon_beast.animation.json"
            export = json.loads(path.read_bytes())
            export["animations"].pop("animation.moon_beast.walk")
            path.write_bytes(json.dumps(export).encode())
            return review

        self.script({"action": "design", "base": "existing",
                     "texture": {"base": "existing", "rects": [[0, 0, 1, 1, "#55aa55"]]}},
                    {"action": "blocked", "reason": "Stop after rejection"})
        with patch.object(design_bridge, "_compile", change_export):
            self.assertEqual(dispatch(self.store, self.pid, task_id=self.mob)["task_state"], "FAILED")
        self.assertIn("Proposal rejected", self.prompts[1])
        self.assertIn("animation", self.prompts[1].split("Proposal rejected")[-1])
        self.assertEqual(original, {p: p.read_bytes() for p in original})
        (base / "moon_beast.animation.json").unlink()
        with self.assertRaises(StateError):
            skin_revision(self.ws, "moon_beast")

    def test_returning_to_claude_accepts_coder_sources_but_still_requires_build_approval(self):
        from mod_orchestra import build, fabric
        from release_fixture import fake_jdk
        for name in ("claude-code", "gemini-cli", "antigravity-cli", "claude-code"):
            self.choose(name)
            self.assertEqual(provider_for(self.store).name, name)
        tid = "opal:CODE"
        self.store.add_task(self.pid, tid, "coder", "Add an opal color constant and document it in ModMain")
        source = "src/main/java/org/example/opal/OpalColor.java"
        main = "src/main/java/org/example/opal/ModMain.java"
        java = "package org.example.opal;\nfinal class OpalColor { static final int RGB = 0x0033AA; }\n"
        self.assertFalse((self.ws / source).exists())
        original = (self.ws / main).read_text(encoding="utf8")
        edited = original + "// The shared opal color is defined in OpalColor.RGB.\n"

        def reply(cmd, *, cwd, log, **kwargs):
            self.assertEqual(cwd, self.ws)
            self.assertEqual(cmd[cmd.index("--agent") + 1], "coder")
            self.assertTrue({"Write", "Edit"} <= set(cmd[cmd.index("--tools") + 1].split(",")))
            (cwd / source).write_text(java, encoding="utf8")
            (cwd / main).write_text(edited, encoding="utf8")
            handoff = {"task": tid, "status": "DONE", "scope": "Add an opal color constant and document it in ModMain",
                       "changed_files": [source, main], "checks_run": [], "evidence": {"level": "STATIC", "pointer": source},
                       "risks": [], "unknowns": [], "needs_user": [], "next_agent": "none"}
            fence = chr(96) * 3
            text = fence + "handoff\n" + json.dumps(handoff) + "\n" + fence
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text(json.dumps({"type": "result", "result": text, "total_cost_usd": .1}), encoding="utf8")
            return {"exit_code": 0, "duration_s": .1, "killed": False}

        self.runner.side_effect = reply
        with fake_jdk(), patch.object(build, "run_logged") as gradle, patch.object(design_bridge, "run_design") as bridge:
            out = dispatch(self.store, self.pid, task_id=tid)
            self.assertEqual((out["provider"], out["task_state"]), ("claude-code", "DONE"))
            self.assertCountEqual(out["handoff"]["accepted_changes"]["accepted"], [source, main])
            self.assertEqual((self.ws / source).read_text(encoding="utf8"), java)
            self.assertEqual((self.ws / main).read_text(encoding="utf8"), edited)
            revision = json.loads((self.ws / ".mod-orchestra/generation-manifest.json").read_bytes())["revisions"][-1]
            self.assertEqual((revision["run"], revision["actor"]), (out["run"], "agent:coder"))
            self.assertEqual(set(revision["files"]), {source, main})
            self.assertEqual(fabric.validate_generated(self.ws)["status"], "PASS")
            self.assertEqual(self.store.project(self.pid)["status"], "SOURCE_GENERATED_UNVERIFIED")
            self.assertFalse(self.store.approvals(self.pid))
            pending = build.request_build(self.store, self.pid)
            with self.assertRaisesRegex(StateError, "specifically approved build"):
                build.build_project(self.store, self.pid, pending["id"])
            self.assertEqual(self.store.approvals(self.pid)[0]["state"], "PENDING")
            self.assertNotIn("BUILD_PASS", {e["level"] for e in self.store.evidence(self.pid)})
            gradle.assert_not_called()
            bridge.assert_not_called()
            self.runner.assert_called_once()
