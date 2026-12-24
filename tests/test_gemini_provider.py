"""Retain historical provider logs and settings without launching unrestricted adapters."""
import json
import io
import os
from unittest.mock import Mock, patch
import tempfile
import unittest
from pathlib import Path

from mod_orchestra.provider import (GeminiCliProvider, AntigravityCliProvider, TaskEnvelope, parse_gemini_stream,
                                    design_task, live_summary, _role_prompt, planning_blocked)
from mod_orchestra.state import StateError


class TestParser(unittest.TestCase):
    def test_folds_messages_and_result(self):
        raw = "\n".join([json.dumps({"type": "init", "session_id": "s", "model": "m"}), "noise line",
                         json.dumps({"type": "message", "role": "user", "content": "ignored"}),
                         json.dumps({"type": "message", "role": "assistant", "content": "a", "delta": True}),
                         json.dumps({"type": "message", "role": "assistant", "content": [{"type": "text", "text": "b"}]}),
                         json.dumps({"type": "result", "status": "success", "stats": {"input_tokens": 1}})])
        rec = parse_gemini_stream(raw)
        self.assertEqual((rec["text"], rec["session_id"], rec["model"], rec["status"], rec["result_seen"]), ("ab", "s", "m", "success", True))
        self.assertEqual(rec["errors"], [])

    def test_partial_log_and_errors(self):
        rec = parse_gemini_stream(json.dumps({"type": "error", "message": "boom"}))
        self.assertEqual((rec["text"], rec["result_seen"], rec["errors"]), ("", False, ["boom"]))

    def test_agy_event_format_result_carries_the_answer(self):
        h = {"task": "p:CODE:x", "status": "DONE"}
        resp = "Done.\n```handoff\n" + json.dumps(h) + "\n```"
        raw = "\n".join(['{"input_tokens":1}}', json.dumps({"event": "result", "result": {"conversation_id": "c1", "status": "SUCCESS", "response": resp,
                                                                                   "num_turns": 2, "usage": {"input_tokens": 5, "output_tokens": 7}}})])
        rec = parse_gemini_stream(raw)
        self.assertEqual((rec["session_id"], rec["status"], rec["result_seen"], rec["text"]), ("c1", "success", True, resp))
        self.assertEqual(rec["stats"], {"input_tokens": 5, "output_tokens": 7, "turns": 2})
        self.assertEqual(live_summary(raw), ["■ finished: success · 2 turns · 5/7 tokens"])
        # the Claude Code result shape is untouched (its "result" is a string)
        self.assertEqual(live_summary(json.dumps({"type": "result", "subtype": "success", "num_turns": 3, "total_cost_usd": 0.5, "result": "x"})),
                         ["■ finished: success · 3 turns · $0.50"])

    def test_live_summary_shows_unknown_agy_events_and_error_looking_plain_lines(self):
        raw = "\n".join([json.dumps({"event": "tool_call", "tool_call": {"name": "bbmodel_edit"}}), json.dumps({"event": "thinking"}),
                         "Not signed in", "just chatter", json.dumps({"type": "system", "subtype": "init"})])
        lines = live_summary(raw)
        self.assertEqual(lines[0], "· tool_call name=bbmodel_edit"); self.assertEqual(lines[1], "· thinking {event}")
        self.assertEqual(lines[2], "! Not signed in"); self.assertEqual(len(lines), 3)      # chatter and Claude Code's own system events stay out

    def test_live_summary_reads_gemini_events(self):
        raw = "\n".join([json.dumps({"type": "tool_use", "tool_name": "write_file", "tool_id": "1", "parameters": {"file_path": "a.java"}}),
                         json.dumps({"type": "tool_result", "tool_id": "1", "status": "error", "error": {"message": "nope"}}),
                         json.dumps({"type": "message", "role": "assistant", "content": "hello"}),
                         json.dumps({"type": "result", "status": "success", "stats": {"input_tokens": 3, "output_tokens": 4}})])
        lines = live_summary(raw)
        self.assertEqual(lines, ["→ write_file a.java", "   ✗ nope", "… hello", "■ finished: success · 3/4 tokens"])

    def test_role_prompt_inlines_skill(self):
        text = _role_prompt("designer")
        self.assertIn("# You are the `designer` worker", text); self.assertIn("# Preloaded skill: blockbench", text)
        with self.assertRaises(Exception):
            _role_prompt("nope")


class TestRestrictedDispatch(unittest.TestCase):
    def test_detector_requires_this_cli_and_respects_overrides(self):
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            cli = folder / "custom.exe"
            cli.touch()
            cli.chmod(0o700)
            for adapter, wrong in ((GeminiCliProvider, "agy"), (AntigravityCliProvider, "gemini")):
                other = folder / (wrong + ".exe")
                other.touch()
                other.chmod(0o700)
                with self.subTest(provider=adapter.name), patch("mod_orchestra.provider.shutil.which", return_value=str(cli)) as which:
                    for override in (folder, folder / "absent.exe", other, cli):
                        with patch.dict(os.environ, {adapter.binary_env: str(override)}):
                            self.assertEqual(adapter().available(), override == cli)
                    which.assert_not_called()
                    with patch.dict(os.environ, {adapter.binary_env: "vendor-command"}):
                        self.assertTrue(adapter().available())
                    which.assert_called_once_with("vendor-command")

    def test_only_the_assigned_3d_task_shapes_are_eligible(self):
        for suffix in ("MODEL:wolf", "ITEM3D:sword:2", "BLOCK3D:desk", "PROJ3D:orb:10", "ARMOR3D:gem",
                       "ANIMATE:mob:wolf", "ANIMATE:item:sword:3", "ANIMATE:projectile:orb", "ANIMATE:block:desk"):
            self.assertTrue(design_task("test", "test:" + suffix, "designer"), suffix)
            self.assertFalse(design_task("test", "test:" + suffix, "coder"))
            self.assertFalse(design_task("test", "other:" + suffix, "designer"))
        for suffix in ("MODEL:Bad", "MODEL:bad:2", "ITEM3D:bad:0", "ITEM3D:bad:1", "BLOCK3D:xx:2:3", "ITEM3D:../escape",
                       "ITEM3DWIRE:sword", "ITEM3DANIM:orb", "PROJ3DWIRE:orb", "ANIMATE:player:orb", "ART:x", "SPRITES:1"):
            self.assertFalse(design_task("test", "test:" + suffix, "designer"), suffix)

    def test_text_stream_with_tool_or_duplicate_result_is_rejected(self):
        result = {"type": "result", "status": "success", "response": "ok"}
        for event in ({"event": "tool_call"}, {"type": "tool_use"}, {"type": "tool_result"}, result):
            raw = json.dumps(event) + "\n" + json.dumps(result)
            self.assertTrue(parse_gemini_stream(raw)["errors"])

    def test_broker_stops_oversized_responses_before_any_partial_answer_is_accepted(self):
        from mod_orchestra import broker
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "reply"
            for size in (1024, 1025):
                process = Mock(pid=7, stdout=io.BytesIO(b"x" * size), stdin=io.BytesIO())
                process.wait.return_value = 0
                with patch.object(broker.subprocess, "Popen", return_value=process), patch.object(broker, "_kill_tree") as stop:
                    result = broker.run_logged(["mock"], cwd=Path(td), log=log, max_output_bytes=1024, stdin_text="prompt")
                self.assertLessEqual(log.stat().st_size, 1024)
                self.assertEqual(result["output_limit"], size > 1024)
                self.assertEqual(stop.call_count, int(size > 1024))
                if size == 1024:
                    self.assertEqual(log.read_bytes(), b"x" * size)

    def test_no_adapter_or_legacy_mode_can_bypass_the_controller(self):
        with tempfile.TemporaryDirectory() as td, patch("mod_orchestra.provider.run_logged") as run:
            workspace = Path(td)
            for adapter in (GeminiCliProvider, AntigravityCliProvider):
                for role in ("interpreter", "coordinator", "designer", "coder"):
                    for approval in (None, "yolo"):
                        with self.subTest(adapter=adapter.name, role=role, approval=approval):
                            p = adapter(binary="fake", approval_mode=approval)
                            task = TaskEnvelope("project", "task", role, "title", workspace, "packet")
                            with self.assertRaisesRegex(StateError, "only plan"):
                                p.run(task, workspace / "log")
                            self.assertEqual(list(workspace.iterdir()), [])
            run.assert_not_called()

    def test_restricted_runtime_leaves_draft_ready_and_preference_unchanged(self):
        from mod_orchestra import workflow
        from mod_orchestra.state import Store
        from mod_orchestra.dispatch import dispatch
        with tempfile.TemporaryDirectory() as td, patch.object(workflow, "PROJECTS", Path(td)):
            store = Store(Path(td) / "state.sqlite")
            p = workflow.start_from_idea(store, "four RPG classes")
            for adapter in (GeminiCliProvider, AntigravityCliProvider):
                store.set_global("provider", adapter.name)
                with patch.object(adapter, "run") as run, patch("mod_orchestra.provider.planning_blocked",
                        return_value={adapter.name: "cannot restrict"}), self.assertRaisesRegex(StateError, "cannot restrict"):
                    dispatch(store, p["id"])
                run.assert_not_called()
                self.assertEqual(store.get_global("provider"), adapter.name)
                self.assertEqual(store.runs(p["id"]), [])
                self.assertEqual(store.lease_info(p["id"] + ":SPEC")["state"], "READY")
                self.assertEqual(store.chat_messages(p["id"])[0]["text"], "four RPG classes")

    def test_legacy_mode_does_not_enable_tools_or_expose_the_workspace(self):
        with tempfile.TemporaryDirectory() as td, patch.object(Path, "home", return_value=Path(td)):
            workspace = Path(td) / "project"
            workspace.mkdir()
            binary = Path(td) / "mock.exe"
            binary.touch()
            binary.chmod(0o700)
            for adapter in (GeminiCliProvider, AntigravityCliProvider):
                for role, suffix in (("interpreter", "SPEC"), ("coordinator", "CHAT:1"), ("planner", "ASK:1")):
                    task = TaskEnvelope("project", "project:" + suffix, role, "title", workspace,
                                        f"Workspace: {workspace}\nIdea about a gemstone. token=Secret1234")
                    def fake(cmd, *, cwd, log, timeout, env, stdin_text, max_output_bytes):
                        self.assertEqual(max_output_bytes, 1024 * 1024)
                        self.assertNotEqual(cwd, workspace)
                        self.assertFalse((cwd / ".agents").exists())
                        self.assertFalse((cwd / ".gemini").exists())
                        self.assertNotIn(str(workspace), stdin_text)
                        self.assertNotIn("Secret1234", stdin_text)
                        self.assertNotIn("gemstone", " ".join(cmd))
                        self.assertIn("gemstone", stdin_text)
                        self.assertFalse({"yolo", "--skip-trust", "--dangerously-skip-permissions"} & set(cmd))
                        handoff = {"task": task.task_id, "status": "WAITING_USER", "questions": ["Choose?"],
                                   "scope": "plan", "changed_files": [], "checks_run": [], "evidence": {"level": "NONE"},
                                   "risks": [], "unknowns": [], "needs_user": [], "next_agent": "none"}
                        response = "```handoff\n" + json.dumps(handoff) + "\n```"
                        if adapter is GeminiCliProvider:
                            self.assertEqual(cmd[cmd.index("--approval-mode") + 1], "plan")
                            config = json.loads(Path(env["GEMINI_CLI_SYSTEM_SETTINGS_PATH"]).read_text())
                            self.assertFalse(config["hooksConfig"]["enabled"])
                            for feature in ("mcp", "skills", "extensions"):
                                self.assertFalse(config["admin"][feature]["enabled"])
                            self.assertEqual(config["tools"]["core"], ["__no_tools__"])
                            self.assertIn("run_shell_command", config["tools"]["exclude"])
                            result = {"type": "result", "status": "success", "response": response}
                        else:
                            self.assertIn("--mode=plan", cmd)
                            self.assertIn("--disable-slash-commands", cmd)
                            self.assertIn("--no-server", cmd)
                            self.assertEqual(json.loads(stdin_text)["event"], "user")
                            config = json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text())
                            self.assertTrue({"command(*)", "write_file(*)", "read_file(*)", "mcp(*)",
                                             "read_url(*)", "execute_url(*)"} <= set(config["permissions"]["deny"]))
                            result = {"event": "result", "result": {"status": "SUCCESS", "response": response}}
                        log.write_text(json.dumps(result))
                        return {"exit_code": 0, "duration_s": 0.1, "killed": False}
                    with self.subTest(adapter=adapter.name, role=role), patch("mod_orchestra.provider.run_logged", side_effect=fake) as run:
                        result = adapter(binary=str(binary), approval_mode="yolo").run(task, Path(td) / "reply.log")
                        self.assertEqual(result.errors, [])
                        self.assertFalse(run.call_args.kwargs["cwd"].exists())
                        self.assertEqual(list(workspace.iterdir()), [])

    def test_legacy_flags_cannot_enable_an_implementation_role(self):
        with tempfile.TemporaryDirectory() as td, patch("mod_orchestra.provider.run_logged") as run:
            for adapter in (GeminiCliProvider, AntigravityCliProvider):
                task = TaskEnvelope("p", "p:SPEC", "coder", "title", Path(td), "packet")
                with self.assertRaisesRegex(StateError, "only plan"):
                    adapter(binary="fake", approval_mode="yolo").run(task, Path(td) / "reply.log")
            run.assert_not_called()

    def test_unsafe_global_configuration_blocks_agy_without_reading_secrets(self):
        with tempfile.TemporaryDirectory() as td, patch.object(Path, "home", return_value=Path(td)):
            cfg = Path(td) / ".gemini" / "config"
            cfg.mkdir(parents=True)
            with patch.object(Path, "read_text", side_effect=AssertionError("never read user files")):
                for name in ("hooks.json", "mcp_config.json"):
                    f = cfg / name
                    f.write_bytes(b"")
                    self.assertFalse(planning_blocked())
                    f.write_bytes(b"configuration")
                    self.assertIn("antigravity-cli", planning_blocked())
                    f.unlink()
                (cfg / "plugins" / "example").mkdir(parents=True)
                self.assertIn("antigravity-cli", planning_blocked())

    def test_model_is_opt_in_and_runtime_specific(self):
        with patch.dict(os.environ, {"CRAFTCTL_GEMINI_MODEL": "gemini-only", "CRAFTCTL_AGY_MODEL": "agy only"}):
            self.assertEqual(AntigravityCliProvider().model, "agy only")
            self.assertEqual(GeminiCliProvider().model, "gemini-only")


class TestSelection(unittest.TestCase):
    def test_provider_by_name(self):
        from mod_orchestra.dispatch import provider_by_name
        self.assertEqual(provider_by_name("gemini-cli").name, "gemini-cli"); self.assertEqual(provider_by_name("gemini").name, "gemini-cli")
        self.assertEqual(provider_by_name(None).name, "claude-code"); self.assertEqual(provider_by_name("fake").name, "fake")
        self.assertEqual(provider_by_name("agy").name, "antigravity-cli"); self.assertEqual(provider_by_name("antigravity-cli").name, "antigravity-cli")
        with self.assertRaises(Exception):
            provider_by_name("codex")


if __name__ == "__main__":
    unittest.main()


class TestRuntimeSetting(unittest.TestCase):
    """The runtime saved from the UI wins over CRAFTCTL_PROVIDER, which wins over the default."""

    def setUp(self):
        from mod_orchestra.state import Store
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name) / "s.sqlite")
        self.addCleanup(lambda: os.environ.pop("CRAFTCTL_PROVIDER", None))

    def test_precedence(self):
        from mod_orchestra.dispatch import provider_name_for, provider_for
        os.environ.pop("CRAFTCTL_PROVIDER", None)
        self.assertEqual(provider_name_for(self.store), "claude-code")
        os.environ["CRAFTCTL_PROVIDER"] = "gemini-cli"
        self.assertEqual(provider_name_for(self.store), "gemini-cli")
        self.store.set_global("provider", "claude-code")
        self.assertEqual(provider_name_for(self.store), "claude-code"); self.assertEqual(provider_for(self.store).name, "claude-code")
        self.store.set_global("provider", None)
        self.assertEqual(provider_name_for(self.store), "gemini-cli")
        self.assertEqual(provider_name_for(None), "gemini-cli")

    def test_saved_model_is_per_runtime_and_applied_by_provider_for(self):
        from mod_orchestra.dispatch import provider_for
        self.store.set_global("provider", "antigravity-cli"); self.store.set_global("model:antigravity-cli", "Gemini 3.1 Pro (High)")
        self.store.set_global("model:gemini-cli", "gemini-other")
        self.assertEqual(provider_for(self.store).model, "Gemini 3.1 Pro (High)")
        self.store.set_global("provider", "gemini-cli"); self.assertEqual(provider_for(self.store).model, "gemini-other")
        self.store.set_global("provider", "claude-code"); self.assertFalse(hasattr(provider_for(self.store), "model") and provider_for(self.store).model == "gemini-other")

    def test_global_settings_roundtrip(self):
        self.assertIsNone(self.store.get_global("provider"))
        self.store.set_global("provider", "gemini-cli"); self.assertEqual(self.store.get_global("provider"), "gemini-cli")
        self.store.set_global("provider", None); self.assertIsNone(self.store.get_global("provider"))
