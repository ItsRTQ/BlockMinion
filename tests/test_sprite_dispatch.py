"""End-to-end sprite dispatch with a real local store and offline Designer replies."""
import base64
import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import models, workflow
from mod_orchestra.content import latest_contact_sheet, set_texture
from mod_orchestra.dispatch import dispatch
from mod_orchestra.fabric import validate_generated
from mod_orchestra.pixelpaint import inspect_sprite
from mod_orchestra.provider import FakeProvider
from mod_orchestra.skin import decode_png
from mod_orchestra.state import StateError, Store


FIRST = {"palette": dict(a="#111111", b="#222222", c="#333333", d="#444444"),
         "rows": [".abcd..........."] * 16,
         "layers": [{"name": "glow"}],
         "ops": [{"op": "pixel", "layer": "glow", "points": [[1, 0]], "color": "d"}]}
EDIT = {"base": "current", "ops": [{"op": "pixel", "layer": "glow", "points": [[1, 0]], "color": "."}]}


def designer(task, grid, **fields):
    reply = {"task": task, "status": "DONE", "scope": "icons", "changed_files": [], "checks_run": [],
             "evidence": {"level": "STATIC"}, "risks": [], "unknowns": [], "needs_user": [], "next_agent": "none",
             **fields}
    if grid is not None:
        reply["pixels"] = {"gem": grid}
    return FakeProvider("```handoff\n" + json.dumps(reply) + "\n```")


class SpriteProject(unittest.TestCase):
    idea = "items: gem"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.store = Store(root / "s.sqlite")
        with patch.object(workflow, "PROJECTS", root):
            p = workflow.new_project(self.store, name="Gems", mod_id="gems", package="com.x.gems", idea=self.idea)
            self.ws = Path(p["root"])
            workflow.plan_project(self.store, "gems")
            workflow.approve_spec(self.store, "gems")
            workflow.generate_project(self.store, "gems")
        self.task = "gems:SPRITES:1"
        self.icon = self.ws / "src/main/resources/assets/gems/textures/item/gem.png"
        self.stage = self.ws / "models/sprites/gem.png"

    def send(self, provider):
        return dispatch(self.store, "gems", task_id=self.task, provider=provider)


class LegacyBatch(SpriteProject):
    idea = "items: gem; blocks: ore"

    def test_one_reported_stage_does_not_authorize_a_leftover_sibling(self):
        from test_textures import original_sprite
        block = self.ws / "src/main/resources/assets/gems/textures/block/ore.png"
        previous = block.read_bytes()
        self.stage.parent.mkdir(parents=True, exist_ok=True)
        self.stage.write_bytes(original_sprite(1))
        leftover = self.stage.with_name("ore.png")
        leftover.write_bytes(original_sprite(2, block=True))
        result = self.send(designer(self.task, None, changed_files=["models/sprites/gem.png"]))
        self.assertEqual(result["task_state"], "DONE", result)
        delivery = result["handoff"]["sprites"]
        self.assertEqual(delivery["installed"], [self.icon.relative_to(self.ws).as_posix()])
        self.assertIn("staged PNG predates", delivery["rejected"]["ore"])
        self.assertEqual(self.icon.read_bytes(), self.stage.read_bytes())
        self.assertEqual(block.read_bytes(), previous)
        self.assertEqual(leftover.read_bytes(), original_sprite(2, block=True))


class SpriteDispatch(SpriteProject):
    def redesign(self):
        provider = designer(self.task, FIRST)
        result = self.send(provider)
        self.assertEqual(result["task_state"], "DONE", result.get("error"))
        self.assertNotIn("Installed sprite snapshots", provider.envelopes[0].extra_instructions)
        self.task = models.request_sprites(self.store, "gems", ["gem"], "Clear the top highlight")["task"]
        self.store.update_project("gems", status="GAME_VERIFIED")
        with self.store.tx() as con:
            con.execute("UPDATE tasks SET state='DONE' WHERE id IN ('gems:BUILD','gems:GAME')")

    def snapshot(self):
        paths = [self.icon, self.stage, self.stage.parent / "contact_sheet.png",
                 self.ws / ".mod-orchestra/generation-manifest.json"]
        paths.extend((self.ws / ".mod-orchestra/previews").rglob("*.png"))
        return ({path: path.read_bytes() if path.exists() else None for path in paths},
                self.store.project("gems")["status"], self.store.events_of("gems", "SPRITES_INSTALLED"),
                {t["id"]: t["state"] for t in self.store.tasks("gems") if t["id"].endswith((":BUILD", ":GAME"))})

    def test_revise_installed_pixels_after_long_history_and_reopen_build(self):
        self.redesign()
        old = latest_contact_sheet(self.store, "gems")
        before = decode_png(self.icon.read_bytes())[2]
        self.stage.write_bytes(b"stale working copy")
        with self.store.tx() as con:
            for _ in range(501):
                self.store.event(con, "gems", "controller", "UNRELATED", {})
        provider = designer(self.task, EDIT)
        result = self.send(provider)
        self.assertEqual(result["task_state"], "DONE", result.get("error"))
        self.assertIn('"name":"glow"', provider.envelopes[0].extra_instructions)
        self.assertEqual(self.stage.read_bytes(), self.icon.read_bytes())
        self.assertEqual(inspect_sprite(self.icon.read_bytes())["source"], "embedded")
        after = decode_png(self.icon.read_bytes())[2]
        self.assertEqual(after, before[:4] + bytes.fromhex("111111ff") + before[8:])
        self.assertNotEqual(latest_contact_sheet(self.store, "gems"), old)
        self.assertTrue((self.ws / old).is_file())
        self.assertEqual(validate_generated(self.ws)["status"], "PASS")
        self.assertEqual(self.store.project("gems")["status"], "SOURCE_GENERATED_UNVERIFIED")
        self.assertFalse(any(t["state"] == "DONE" for t in self.store.tasks("gems")
                             if t["id"] in ("gems:BUILD", "gems:GAME")))

    def test_publication_and_final_run_save_failures_restore_assets_and_evidence(self):
        self.redesign()
        expected = self.snapshot()
        with patch.object(models, "archive", side_effect=OSError("preview unavailable")):
            result = self.send(designer(self.task, EDIT))
        self.assertEqual(result["task_state"], "FAILED")
        self.assertIn("preview unavailable", result["error"])
        self.assertEqual(self.snapshot(), expected)
        self.store.requeue(self.task, "try again")
        with self.store.tx() as con:
            con.execute("""CREATE TRIGGER fail_sprite_save BEFORE UPDATE ON runs WHEN NEW.state='DONE'
                           BEGIN SELECT RAISE(ABORT, 'failed run save'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "failed run save"):
            self.send(designer(self.task, EDIT))
        self.assertEqual(self.snapshot(), expected)

    def test_another_edit_during_dispatch_is_preserved(self):
        self.redesign()
        provider = designer(self.task, EDIT)
        run = provider.run

        def during_run(envelope, path):
            self.icon.write_bytes(b"another artist's new version")
            return run(envelope, path)

        with patch.object(provider, "run", during_run), self.assertRaisesRegex(StateError, "artwork changed"):
            self.send(provider)
        self.assertEqual(self.icon.read_bytes(), b"another artist's new version")
        self.assertEqual(len(self.store.events_of("gems", "SPRITES_INSTALLED")), 1)

    def test_released_lease_or_switched_workspace_cannot_publish(self):
        expected = self.snapshot()
        provider = designer(self.task, FIRST)
        run = provider.run

        def lose_lease(envelope, path):
            self.store.force_release(self.task, "different lease")
            self.store.claim(self.task, "agent:designer")
            return run(envelope, path)

        with patch.object(provider, "run", lose_lease), self.assertRaisesRegex(StateError, "assignment"):
            self.send(provider)
        self.assertEqual(self.snapshot(), expected)
        self.assertEqual(self.store.lease_info(self.task)["state"], "LEASED")
        self.store.force_release(self.task, "new session")

        def switch_workspace(envelope, path):
            with self.store.tx() as con:
                con.execute("UPDATE projects SET root=? WHERE id='gems'", (str(self.ws / "other"),))
            return run(envelope, path)

        with patch.object(provider, "run", switch_workspace), self.assertRaisesRegex(StateError, "workspace"):
            self.send(provider)
        self.assertEqual(self.snapshot(), expected)

    def test_reported_files_cannot_approve_unrelated_edits(self):
        extra = self.ws / "src/main/resources/assets/gems/lang/en_us.json"
        extra.write_bytes(b"{}")
        rel = extra.relative_to(self.ws).as_posix()
        result = self.send(designer(self.task, FIRST, changed_files=[rel]))
        self.assertEqual(result["task_state"], "DONE", result.get("error"))
        self.assertNotIn(rel, result["handoff"]["changed_files"])
        self.assertIn(rel, {issue["path"] for issue in validate_generated(self.ws)["issues"]})

    def test_oversize_legacy_request_is_stopped_before_provider(self):
        self.store.add_event("gems", "controller", "SPRITES_REQUESTED",
                             {"task": self.task, "items": ["gem"] * 257, "armor": [], "initial": True})
        provider = designer(self.task, FIRST)
        result = self.send(provider)
        self.assertEqual(result["task_state"], "CANCELLED")
        self.assertIn("256", result["error"])
        self.assertFalse(provider.envelopes)
        self.assertFalse(self.stage.exists())

    def test_newer_upload_cancels_initial_paint_without_calling_designer(self):
        set_texture(self.store, "gems", kind="item", identifier="gem",
                    png_base64=base64.b64encode(self.icon.read_bytes()).decode())
        with self.store.tx() as con:
            for _ in range(501):
                self.store.event(con, "gems", "controller", "UNRELATED", {})
        expected = self.snapshot()
        provider = designer(self.task, FIRST)
        result = self.send(provider)
        self.assertEqual(result["task_state"], "CANCELLED")
        self.assertIn("remaining icons", result["error"])
        self.assertEqual(result["cost_usd"], 0)
        self.assertFalse(provider.envelopes)
        self.assertEqual(self.snapshot(), expected)
        self.assertEqual(self.store.lease_info(self.task)["state"], "CANCELLED")

    def test_superseded_initial_batch_never_replaces_newer_install(self):
        initial = self.task
        self.task = models.request_sprites(self.store, "gems", ["gem"], "Use dark colors")["task"]
        self.assertEqual(self.send(designer(self.task, FIRST))["task_state"], "DONE")
        self.task = initial
        provider = designer(initial, FIRST)
        expected = self.snapshot()
        self.assertEqual(self.send(provider)["task_state"], "CANCELLED")
        self.assertFalse(provider.envelopes)
        self.assertEqual(self.snapshot(), expected)

    def test_unrelated_changes_are_allowed_but_later_upload_during_run_is_preserved(self):
        self.store.add_event("gems", "user", "TEXTURE_UPLOADED", {"file": "unrelated.png"})
        self.redesign()
        provider = designer(self.task, EDIT)
        run = provider.run

        def during_run(envelope, path):
            set_texture(self.store, "gems", kind="item", identifier="gem",
                        png_base64=base64.b64encode(self.icon.read_bytes()).decode())
            return run(envelope, path)

        before = self.icon.read_bytes()
        with patch.object(provider, "run", during_run):
            result = self.send(provider)
        self.assertEqual(result["task_state"], "CANCELLED")
        self.assertEqual(self.icon.read_bytes(), before)
        self.assertEqual(len(self.store.events_of("gems", "SPRITES_INSTALLED")), 1)

    def test_old_stage_cannot_replace_a_newer_icon_or_leak_into_a_retry(self):
        self.redesign()
        previous = self.stage.read_bytes()
        self.stage.write_bytes(previous)
        os.utime(self.stage, (1, 1))
        expected = self.snapshot()
        for reported in ([], ["models/sprites/gem.png"]):
            with self.subTest(reported=reported):
                result = self.send(designer(self.task, None, changed_files=reported))
                self.assertEqual(result["task_state"], "FAILED", result)
                self.assertIn("staged PNG predates", result["error"])
                self.assertEqual(self.snapshot(), expected)
                self.store.requeue(self.task, "retry after a missing delivery")

    def test_failed_run_file_cannot_be_reused_on_a_later_attempt(self):
        self.redesign()
        provider = designer(self.task, None, status="FAILED", changed_files=["models/sprites/gem.png"])
        run = provider.run

        def failed_run(envelope, path):
            self.stage.write_bytes(self.icon.read_bytes())
            return run(envelope, path)

        with patch.object(provider, "run", failed_run):
            self.assertEqual(self.send(provider)["task_state"], "FAILED")
        self.store.requeue(self.task, "retry without painting")
        expected = self.snapshot()
        result = self.send(designer(self.task, None, changed_files=["models/sprites/gem.png"]))
        self.assertEqual(result["task_state"], "FAILED", result)
        self.assertIn("staged PNG predates", result["error"])
        self.assertEqual(self.snapshot(), expected)

    def test_reviewed_providers_cannot_receive_sprite_tasks(self):
        for name in ("antigravity-cli", "gemini-cli"):
            provider = designer(self.task, FIRST)
            provider.name = name
            with self.assertRaisesRegex(StateError, "reviewed"):
                self.send(provider)
            self.assertFalse(provider.envelopes)
        self.assertFalse(self.store.runs("gems"))
