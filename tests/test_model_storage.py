"""Exercise storage boundaries using disposable projects, real local model exports, no agents."""
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import animate, feedback, modeledit, models, model_storage
from mod_orchestra.conversation import ConversationTransaction
from mod_orchestra.execution import UnsafePath
from mod_orchestra.state import StateError, Store
from mod_orchestra.validation import InputError
from test_model_edit import Base, MOB, TASK, FakeProvider, dispatch, handoff, make_model

PID = "c_mod"


def contents(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


class Storage(Base):
    def model(self):
        # Minimal local exports for snapshot lifecycle checks.
        for _, ext in modeledit.EXPORTS:
            (self.models / f"{MOB}.{ext}").write_bytes(b"{}")

    def edit(self, store=None):
        request = modeledit.request_model_edit(store or self.store, PID, MOB, "Longer ears")
        return self.ws / modeledit.EDIT_DIR / MOB / request["edit"]

    def test_repeated_import_reuses_history_and_bad_import_leaves_no_probes(self):
        path = self.ws.parent / "outside"
        path.mkdir()
        make_model(path)
        upload = {"bbmodel": (path / f"{MOB}.bbmodel").read_bytes(), "png": (path / f"{MOB}.png").read_bytes()}
        tmp = path / "scratch"
        tmp.mkdir()
        with patch.object(tempfile, "tempdir", str(tmp)):
            modeledit.import_model(self.store, PID, MOB, upload)
            active = contents(self.models)
            history = self.ws / ".mod-orchestra/previews"
            original = contents(history)
            self.assertEqual(len(original), 4)
            for _ in range(2):
                modeledit.reinstall_from_blockbench(self.store, PID, MOB)
            bad = json.loads(upload["bbmodel"])
            bad["animations"] = []
            with self.assertRaisesRegex(InputError, "lacks animation"):
                modeledit.import_model(self.store, PID, MOB, upload | {"bbmodel": json.dumps(bad).encode()})
            self.assertEqual(list(tmp.iterdir()), [])
        self.assertFalse((self.ws / ".mod-orchestra/imports").exists())
        self.assertEqual(contents(self.models), active)
        self.assertEqual(contents(history), original)
        versions = feedback.model_gallery(self.store, PID)[0]["versions"]
        self.assertEqual(len(versions), 3)
        for row in versions:
            self.assertEqual(row["previews"], versions[0]["previews"])
            self.assertEqual(feedback.file_for_ui(self.store, PID, row["previews"][0])[0].read_bytes(), upload["png"])

    def test_replaced_and_canceled_requests_retire_only_their_private_snapshots(self):
        self.model()
        active = contents(self.models)
        first = self.edit()
        second = self.edit()
        self.assertFalse(first.exists())
        self.assertTrue(second.exists())
        modeledit.cancel_model_edit(self.store, PID, MOB)
        self.assertFalse(second.exists())
        self.assertEqual(active, contents(self.models))
        with patch.object(modeledit, "_requeue_model", side_effect=StateError("busy")), self.assertRaises(StateError):
            self.edit()
        self.assertEqual(list(second.parent.iterdir()), [])

    def test_import_rollback_preserves_live_assets_events_history_and_pending_edit(self):
        from mod_orchestra import design_assets
        self.designed()
        self.edit()
        before = contents(self.ws)
        events = self.store.events(PID)
        upload = {"bbmodel": (self.models / f"{MOB}.bbmodel").read_bytes(),
                  "png": (self.models / f"{MOB}.png").read_bytes()}
        old = design_assets._replace
        def partial(root, rel, data):
            if rel.name.endswith(".png"):
                raise PermissionError("partial copy")
            old(root, rel, data)
        def late(*args):
            model_storage.archive(*args)
            raise PermissionError("archive failed")
        for target, attr, failure in ((design_assets, "_replace", partial), (models, "archive", late)):
            with patch.object(target, attr, side_effect=failure), self.assertRaises(PermissionError):
                modeledit.import_model(self.store, PID, MOB, upload)
            self.assertEqual(contents(self.ws), before)
            self.assertEqual(self.store.events(PID), events)

    def test_manual_import_can_repair_empty_and_large_old_files_without_touching_stale_render(self):
        source = self.ws.parent / "source"
        source.mkdir()
        make_model(source)
        upload = {"bbmodel": (source / f"{MOB}.bbmodel").read_bytes(), "png": (source / f"{MOB}.png").read_bytes()}
        (self.models / f"{MOB}.bbmodel").write_bytes(b"x" * (5 * 1024 * 1024))
        (self.models / f"{MOB}.png").write_bytes(b"")
        (self.assets / f"textures/entity/{MOB}.png").write_bytes(b"")
        stale = self.models / f"{MOB}_render.png"
        stale.write_bytes(b"")
        before = contents(self.ws)
        with patch.object(models, "archive", side_effect=PermissionError), self.assertRaises(PermissionError):
            modeledit.import_model(self.store, PID, MOB, upload)
        self.assertEqual(contents(self.ws), before)
        modeledit.import_model(self.store, PID, MOB, upload)
        self.assertEqual(stale.read_bytes(), b"")
        self.assertEqual((self.models / f"{MOB}.png").read_bytes(), upload["png"])

    def test_release_follows_commit_and_preserves_retry_after_rollback(self):
        self.model()
        first = self.edit()
        with self.assertRaisesRegex(RuntimeError, "rollback"):
            with self.store.tx() as con:
                scoped = ConversationTransaction(self.store, con)
                second = self.edit(scoped)
                self.assertTrue(first.exists())
                raise RuntimeError("rollback")
        self.assertTrue(first.exists())
        self.assertFalse(second.exists())
        self.assertEqual(modeledit.pending_edit(self.store, PID, MOB)["edit"], first.name)
        with self.store.tx() as con:
            modeledit.cancel_model_edit(ConversationTransaction(self.store, con), PID, MOB)
            self.assertTrue(first.exists())
        self.assertFalse(first.exists())

    def test_unknown_or_modified_content_is_never_pruned(self):
        self.model()
        for name in ("notes.txt", "before.png"):
            folder = self.edit()
            (folder / name).write_bytes(b"custom")
            before = contents(folder)
            modeledit.cancel_model_edit(self.store, PID, MOB)
            self.assertEqual(contents(folder), before)

    def test_lost_lease_undoes_direct_installer_and_keeps_edit_for_retry(self):
        self.designed()
        edit = self.edit()
        snapshot = contents(edit)
        installs = self.store.events_of(PID, "MODEL_INSTALLED")
        self.add_horn()
        def installed():
            # Keep the failed worker log. Only its installation should disappear.
            return {k: v for k, v in contents(self.ws).items() if not k.startswith(".mod-orchestra/runs/")}
        before = installed()
        with patch.object(Store, "finish", return_value=False), self.assertRaisesRegex(StateError, "no longer assigned"):
            dispatch(self.store, PID, task_id=TASK, provider=FakeProvider(handoff()))
        self.store = Store(self.store.path)
        self.assertEqual(installed(), before)
        self.assertEqual(contents(edit), snapshot)
        self.assertEqual(modeledit.pending_edit(self.store, PID, MOB)["edit"], edit.name)
        self.assertEqual(self.store.events_of(PID, "MODEL_INSTALLED"), installs)
        self.assertFalse(self.store.events_of(PID, "MODEL_EDIT_APPLIED"))
        self.assertEqual(dispatch(self.store, PID, task_id=TASK, provider=FakeProvider(handoff()))["task_state"], "DONE")
        self.assertFalse(edit.exists())

    def test_lost_lease_reports_locked_output_after_restoring_other_files(self):
        self.designed()
        edit = self.edit()
        self.add_horn()
        manifest = self.ws / ".mod-orchestra/generation-manifest.json"
        before = contents(self.assets)
        signature = model_storage._signature

        def locked(path):
            if path == manifest:
                raise PermissionError("sharing violation")
            return signature(path)

        with patch.object(model_storage, "_signature", side_effect=locked), patch.object(Store, "finish", return_value=False):
            with self.assertRaisesRegex(StateError, "Restoration incomplete.*generation-manifest"):
                dispatch(self.store, PID, task_id=TASK, provider=FakeProvider(handoff()))
        self.assertEqual(contents(self.assets), before)
        self.assertTrue(edit.exists())
        self.assertIn("Restoration incomplete", self.store.runs(PID)[-1]["error"])

    def test_locked_edit_retries_once_only_on_the_same_unchanged_snapshot(self):
        self.model()
        unlink = Path.unlink
        for change in ("none", "extra", "modified", "replaced", "still_locked"):
            with self.subTest(change=change):
                edit = self.edit()
                locked = list(edit.iterdir())[1]
                def block(path, *args, **kwargs):
                    if path == locked:
                        raise PermissionError("sharing violation")
                    return unlink(path, *args, **kwargs)
                with patch.object(Path, "unlink", block), self.store.tx() as con:
                    modeledit.cancel_model_edit(ConversationTransaction(self.store, con), PID, MOB)
                self.assertEqual(len(contents(edit)), 4)
                self.store = Store(self.store.path)
                if change == "extra":
                    (edit / "note").write_bytes(b"mine")
                if change == "modified":
                    locked.write_bytes(b"new")
                if change == "replaced":
                    old = locked.stat()
                    other = self.ws / "replacement"
                    other.write_bytes(locked.read_bytes())
                    os.utime(other, ns=(old.st_atime_ns, old.st_mtime_ns))
                    other.replace(locked)
                left = contents(edit)
                with patch.object(Path, "unlink", block if change == "still_locked" else unlink):
                    self.edit()
                self.edit()
                if change == "none":
                    self.assertFalse(edit.exists())
                else:
                    self.assertEqual(contents(edit), left)

    def test_windows_sharing_lock_preserves_snapshot_until_a_later_edit(self):
        if os.name != "nt":
            self.skipTest("Windows locks open files")
        self.model()
        edit = self.edit()
        with list(edit.iterdir())[1].open("rb"):
            modeledit.cancel_model_edit(self.store, PID, MOB)
        self.assertTrue(edit.is_dir())
        self.edit()
        self.assertFalse(edit.exists())

    def test_animation_requests_have_independent_retry_snapshots(self):
        self.model()
        paths = []
        for _ in range(2):
            req = animate.request_animate(self.store, PID, "mob", MOB, [{"name": "walk", "what": "sway", "when": "walk"}],
                                          escalate=False)
            paths.append(self.ws / animate.latest_request(self.store, PID, req["task"])["snapshot"])
        self.assertNotEqual(paths[0], paths[1])
        self.assertTrue(all(p.exists() for p in paths))
        with self.assertRaises(InputError):
            animate.check_delivery(self.store, PID, req["task"])
        self.assertTrue(paths[1].exists())

    def test_direct_animation_failure_does_not_queue_orphan_task(self):
        self.model()
        before = self.store.tasks(PID)
        with patch.object(Path, "read_bytes", side_effect=PermissionError), self.assertRaises(PermissionError):
            animate.request_animate(self.store, PID, "mob", MOB, [{"name": "walk", "what": "sway", "when": "walk"}],
                                    escalate=False)
        self.assertEqual(self.store.tasks(PID), before)
        self.assertFalse(self.store.events_of(PID, "ANIMATE_REQUESTED"))
        self.assertFalse(contents(self.ws / ".mod-orchestra/animate"))

    def test_animation_replacement_and_plan_skip_release_only_canceled_snapshots(self):
        from mod_orchestra import chat
        self.model()
        clips = [{"name": "walk", "what": "sway", "when": "walk"}]
        tid = animate.request_animate(self.store, PID, "mob", MOB, clips, escalate=False)["task"]
        snap = self.ws / animate.latest_request(self.store, PID, tid)["snapshot"]
        with self.store.tx() as con:
            con.execute("UPDATE tasks SET state='FAILED' WHERE id=?", (tid,))
        fresh = animate.request_animate(self.store, PID, "mob", MOB, clips, escalate=False, replace_task=tid)["task"]
        self.assertFalse(snap.exists())
        active = self.ws / animate.latest_request(self.store, PID, fresh)["snapshot"]
        self.assertTrue(active.is_dir())
        plan = {"launched": {"applied": [{"step": 1, "action": "animate", "tasks": [fresh]}]}}
        progress = {"state": "active", "steps": [{"step": 1, "tasks": [{"id": fresh}], "status": "ready", "can_skip": True}]}
        with patch.object(chat, "current_plan", return_value=plan), patch.object(chat, "progress", return_value=progress):
            chat.skip_step(self.store, PID, 1)
        self.assertFalse(active.exists())

    def test_texture_only_revision_reuses_geometry_without_linking_live_files(self):
        self.model()
        sources = {p.name: p for p in self.models.iterdir()}
        old = model_storage.archive(self.ws, "one", sources)
        (self.models / f"{MOB}.png").write_bytes(b"new")
        new = model_storage.archive(self.ws, "two", sources)
        self.assertEqual(len(set(new) - set(old)), 1)
        self.assertEqual(len(contents(self.ws / ".mod-orchestra/previews")), 5)
        self.assertTrue(all((self.ws / path).read_bytes() == b"{}" for path in old))
        with self.assertRaises(StateError):
            model_storage.archive(self.ws, "..", sources)
        with self.assertRaises(UnsafePath):
            model_storage.archive(self.ws, "three", {"x.png": self.ws / ".." / "x.png"})

    def test_failed_sprite_replace_leaves_old_asset_only(self):
        folder = self.models / "sprites"
        folder.mkdir()
        (folder / "gem.png").write_bytes(b"original")
        with patch.object(Path, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            models.stage_pixels(self.ws, "sprites", {"gem": (1, 1)}, {"gem": {"palette": {"a": "#009900"}, "rows": ["a"]}})
        self.assertEqual(contents(folder), {"gem.png": b"original"})
