"""Isolated updates, using inert build outputs and no external processes."""
import tempfile
import unittest
import zipfile
import json
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import backups, build, config, update_drafts, workflow
from mod_orchestra.evidence import record_evidence
from mod_orchestra.execution import execution
from mod_orchestra.state import StateError, Store
from release_fixture import fake_jdk, synthetic_build


class UpdateDrafts(unittest.TestCase):
    pid = "pearl"

    def setUp(self):
        self.java = self.enterContext(fake_jdk())
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(base / "test.sqlite")
        self.enterContext(patch.object(workflow, "PROJECTS", base / "projects"))
        self.enterContext(patch.object(backups, "BACKUPS", base / "backups"))
        project = workflow.new_project(self.store, name="Pearl", mod_id=self.pid, package="local.pearl", idea="items: gem")
        self.root = Path(project["root"])
        workflow.approve_spec(self.store, self.pid)
        workflow.generate_project(self.store, self.pid)
        synthetic_build(self.store, self.pid)
        self.release = build.release_state(self.store, self.pid)
        self.selection = {k: self.release[k] for k in ("version", "revision")}

    def start(self):
        return update_drafts.start(self.store, self.pid, confirmed=True, **self.selection)

    def current(self):
        view = update_drafts.view(self.store, self.pid, {})
        return {k: view[k] for k in ("key", "revision")}

    def blocked_discard(self):
        self.start()
        root = Path(self.store.project(self.pid)["root"])
        with patch.object(update_drafts, "_remove", side_effect=PermissionError("sharing violation")):
            result = update_drafts.discard(self.store, self.pid, **self.current(), confirmed=True)
        self.assertTrue(result["cleanup_pending"])
        return root

    def interrupted_copy(self):
        copy = update_drafts._copy

        def stop(source, target, *args):
            copy(source, target, *args)
            self.partial = target
            raise KeyboardInterrupt

        with patch.object(update_drafts, "_copy", stop), self.assertRaises(KeyboardInterrupt):
            self.start()
        return self.partial

    def test_unpublished_copies_are_reconciled_once_after_restart(self):
        original = (self.root / "gradle.properties").read_bytes()
        first = self.interrupted_copy()
        second = self.interrupted_copy()
        (second / "gradle.properties").write_text("changed")
        self.assertIsNone(self.store.get_setting(self.pid, "update_draft"))
        update_drafts.retry_cleanup(Store(self.store.path))
        self.assertFalse(first.parent.exists())
        self.assertEqual((second / "gradle.properties").read_text(), "changed")
        self.assertTrue((second / "gradlew").exists())
        self.assertEqual((self.root / "gradle.properties").read_bytes(), original)
        self.assertTrue(build.release_state(self.store, self.pid)["package"]["enabled"])
        with self.store.tx() as con:
            self.assertFalse(con.execute("SELECT key FROM settings WHERE key GLOB '*draft*'").fetchall())

    def test_stop_mid_copy_only_retires_completed_owned_files(self):
        original = Store.set_global
        def stop(store, name, value):
            original(store, name, value)
            if name.startswith(update_drafts._COPY_FILE) and len(value) > 2:
                raise KeyboardInterrupt

        with patch.object(Store, "set_global", stop), self.assertRaises(KeyboardInterrupt):
            self.start()
        drafts = self.root.parent / ".drafts"
        self.assertTrue(list(drafts.iterdir()))
        update_drafts.retry_cleanup(Store(self.store.path))
        self.assertFalse(list(drafts.iterdir()))
        self.assertTrue((self.root / "gradlew").exists())

    def test_transient_lock_has_a_fixed_retry_limit(self):
        target = self.blocked_discard()
        with patch.object(update_drafts, "_retry", side_effect=BlockingIOError()) as retry:
            for _ in range(4):
                update_drafts.retry_cleanup(self.store)
        self.assertEqual(retry.call_count, 2)
        update_drafts.retry_cleanup(self.store)
        self.assertTrue((target / "gradle.properties").is_file())

    def test_failed_copy_withdraws_only_our_short_write_or_metadata_failure(self):
        original = update_drafts.shutil.copyfileobj
        for operation in ("copyfileobj", "copystat"):
            with self.subTest(operation=operation):
                calls = []

                def fail(src, dest, *args, **kwargs):
                    calls.append(dest)
                    if operation == "copyfileobj":
                        if len(calls) == 1:
                            return original(src, dest)
                        dest.write(src.read(3))
                    raise OSError("disk full")

                with patch.object(update_drafts.shutil, operation, fail), self.assertRaisesRegex(OSError, "disk full"):
                    self.start()
                self.assertFalse(list((self.root.parent / ".drafts").iterdir()))
                self.assertEqual(Path(self.store.project(self.pid)["root"]), self.root)

    def test_failed_copy_never_withdraws_a_replacement(self):
        def replace(src, dest, **kwargs):
            self.changed = dest
            incoming = dest.with_name("replacement")
            incoming.write_bytes(b"keep")
            incoming.replace(dest)
            raise OSError("disk full")

        with patch.object(update_drafts.shutil, "copystat", replace), self.assertRaisesRegex(OSError, "disk full"):
            self.start()
        update_drafts.retry_cleanup(self.store)
        self.assertEqual(self.changed.read_bytes(), b"keep")

    def test_interrupted_partial_write_can_resume_cleanup_on_restart(self):
        def interrupt(src, dest, *args, **kwargs):
            dest.write(src.read(3))
            raise KeyboardInterrupt

        with patch.object(update_drafts.shutil, "copyfileobj", interrupt), self.assertRaises(KeyboardInterrupt):
            self.start()
        update_drafts.retry_cleanup(Store(self.store.path))
        self.assertFalse(list((self.root.parent / ".drafts").iterdir()))
        self.assertEqual(Path(self.store.project(self.pid)["root"]), self.root)

    def test_locked_discard_retries_only_its_own_files_once(self):
        release = build.package_jar(self.store, self.pid, **self.selection)
        saved = self.root / "run/saves/World/level.dat"
        saved.parent.mkdir(parents=True)
        saved.write_bytes(b"keep")
        target = self.blocked_discard()
        (target / "gradle.properties").unlink()  # Partial progress before a sharing violation.
        reopened = Store(self.store.path)
        update_drafts.retry_cleanup(reopened)
        self.assertFalse(target.parent.exists())
        self.assertEqual(saved.read_bytes(), b"keep")
        self.assertEqual(build.package_jar(reopened, self.pid, **self.selection), release)
        self.assertFalse(reopened.get_global(update_drafts._CLEANUP + target.parent.name))
        target.mkdir(parents=True)
        reopened.add_event(self.pid, "controller", "DRAFT_CLEANUP_PENDING", {"key": target.parent.name})
        update_drafts.retry_cleanup(reopened)
        self.assertTrue(target.is_dir())

    def test_retry_never_removes_changed_files_links_or_test_worlds(self):
        for rel in ("gradle.properties", "run/saves/W/level.dat", "extra", "backups/save.zip", "link"):
            with self.subTest(rel=rel):
                target = self.blocked_discard()
                path = target / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                if rel == "link":
                    path.hardlink_to(self.root / "gradle.properties")
                else:
                    path.write_bytes(b"keep")
                update_drafts.retry_cleanup(self.store)
                self.assertTrue(path.exists())
                self.assertTrue((target / "gradlew").exists())
                if rel == "link":
                    path.unlink()

    def test_retry_defers_until_a_different_active_draft_closes(self):
        old = self.blocked_discard()
        self.start()
        active = Path(self.store.project(self.pid)["root"])
        update_drafts.retry_cleanup(self.store)
        self.assertTrue((active / "gradle.properties").is_file())
        self.assertTrue((old / "gradle.properties").is_file())
        update_drafts.discard(self.store, self.pid, **self.current(), confirmed=True)
        update_drafts.retry_cleanup(self.store)
        self.assertFalse(old.parent.exists())

    def test_scratch_stays_local_during_backup_restore_and_draft_switch(self):
        probe = self.root / ".mod-orchestra/imports/001/probe/model.png"
        history = self.root / ".mod-orchestra/previews/001/model.png"
        for file in (probe, history):
            file.parent.mkdir(parents=True)
            file.write_bytes(b"preview")
        receipt = {"workspace": "original"}
        with self.store.tx() as con:
            con.execute("INSERT INTO project_settings VALUES(?,?,?)", (self.pid, "runtime_scratch", json.dumps(receipt)))
        bid = backups.create(self.store, self.pid)["id"]
        with zipfile.ZipFile(backups._path(self.pid, bid)) as archive:
            self.assertFalse(any("/imports/" in name for name in archive.namelist()))
            self.assertTrue(any("/previews/" in name for name in archive.namelist()))
            self.assertNotIn(b"runtime_scratch", archive.read("state.json"))
        self.start()
        draft = Path(self.store.project(self.pid)["root"])
        self.assertFalse((draft / probe.relative_to(self.root)).exists())
        self.assertTrue((draft / history.relative_to(self.root)).exists())
        self.assertIsNone(self.store.get_setting(self.pid, "runtime_scratch"))
        update_drafts.discard(self.store, self.pid, **self.current(), confirmed=True)
        self.assertEqual(self.store.get_setting(self.pid, "runtime_scratch"), receipt)
        # Legacy archives can restore their original imports into an empty workspace.
        with zipfile.ZipFile(backups._path(self.pid, bid), "a") as archive:
            archive.writestr("workspace/.mod-orchestra/imports/001/probe/model.png", b"legacy")
        workflow.rmtree_long(self.root / backups.IMPORT_SCRATCH)
        backups.restore(self.store, self.pid, bid)
        self.assertEqual(probe.read_bytes(), b"legacy")
        probe.write_bytes(b"newer")
        backups.restore(self.store, self.pid, bid)
        self.assertEqual(probe.read_bytes(), b"newer")
        self.assertEqual(history.read_bytes(), b"preview")
        self.assertEqual(self.store.get_setting(self.pid, "runtime_scratch"), receipt)

    def test_invalid_cleanup_receipt_cannot_interrupt_startup_or_delete_files(self):
        target = self.blocked_discard()
        name = update_drafts._CLEANUP + target.parent.name
        record = self.store.get_global(name)
        record["files"] = []
        self.store.set_global(name, record)
        update_drafts.retry_cleanup(self.store)
        self.assertTrue((target / "gradle.properties").exists())
        self.assertIsNone(self.store.get_global(name))

    def test_imports_case_variant_uses_platform_path_equality_through_restore(self):
        variant = self.root / ".mod-orchestra/Imports"
        distinct = variant != self.root / backups.IMPORT_SCRATCH
        variant.mkdir(exist_ok=True)
        marker = variant / "keep.txt"
        marker.write_bytes(b"original")
        bid = backups.create(self.store, self.pid)["id"]
        self.start()
        draft = Path(self.store.project(self.pid)["root"])
        self.assertEqual((draft / marker.relative_to(self.root)).exists(), distinct)
        update_drafts.discard(self.store, self.pid, **self.current(), confirmed=True)
        marker.write_bytes(b"updated")
        undo = backups.restore(self.store, self.pid, bid)["undo"]
        self.assertEqual(marker.read_bytes(), b"original" if distinct else b"updated")
        backups.restore(self.store, self.pid, undo)
        self.assertEqual(marker.read_bytes(), b"updated")

    def test_failed_atomic_write_only_cleans_its_own_temp(self):
        path = self.root.parent / "sample.json"
        sibling = path.with_suffix(".json.tmp")
        sibling.write_bytes(b"other")
        path.write_bytes(b"old")
        before = set(path.parent.iterdir())
        with patch.object(config.os, "replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            config.save_json(path, {"new": True})
        self.assertEqual(path.read_bytes(), b"old")
        self.assertEqual(sibling.read_bytes(), b"other")
        self.assertEqual(set(path.parent.iterdir()), before)

    def gates(self):
        return {row["id"].split(":")[1]: (row["state"], row["evidence_json"])
                for row in self.store.tasks(self.pid) if row["id"] in (f"{self.pid}:BUILD", f"{self.pid}:GAME")}

    def test_new_version_reopens_build_and_game_then_discard_restores_both(self):
        record_evidence(self.store, self.pid, "CONTENT_VERIFIED", actor="user", note="simulated")
        completed = self.gates()
        for gate in ("BUILD", "GAME"):
            self.assertEqual(completed[gate][0], "DONE")
            self.assertNotEqual(completed[gate][1], "[]")
        self.start()
        self.assertEqual(self.gates(), {"BUILD": ("READY", "[]"), "GAME": ("BACKLOG", "[]")})
        result = update_drafts.discard(self.store, self.pid, **self.current(), confirmed=True)
        self.assertFalse(result["needs_rebuild"])
        self.assertEqual(self.gates(), completed)

    def test_changed_jdk_allows_return_but_requires_new_build(self):
        self.start()
        self.java.write_bytes(b"upgraded JDK")
        result = update_drafts.discard(self.store, self.pid, **self.current(), confirmed=True)
        self.assertTrue(result["needs_rebuild"])
        self.assertEqual(self.gates(), {"BUILD": ("READY", "[]"), "GAME": ("BACKLOG", "[]")})
        self.assertEqual(Path(self.store.project(self.pid)["root"]), self.root)
        release = build.release_state(self.store, self.pid)
        self.assertFalse(release["test"]["enabled"] or release["package"]["enabled"])
        self.assertTrue(release["build"]["enabled"])
        self.assertTrue(release["build"]["rebuild"])

    def test_reopen_build_and_discard_keeps_saved_version_and_revokes_permissions(self):
        store, pid = self.store, self.pid
        self.assertEqual(update_drafts.view(store, pid, self.release), {"next_version": "1.0.1"})
        old = build.request_build(store, pid)
        store.decide_approval(old["id"], True)
        store.chat_add(pid, "user", "a saved conversation")
        jar = build.package_jar(store, pid, **self.selection)
        save = self.root / "run/saves/world/data"
        save.parent.mkdir(parents=True, exist_ok=True)
        save.write_bytes(b"original")
        model = self.root / "models/sample.bbmodel"
        model.parent.mkdir(exist_ok=True)
        model.write_bytes(b"original")
        draft = self.start()
        self.store = store = Store(store.path)
        self.assertEqual(draft["key"], self.current()["key"])
        root = Path(store.project(pid)["root"])
        self.assertEqual(root.name, pid)
        self.assertNotEqual(root, self.root)
        self.assertFalse(any((root / name).exists() for name in ("run", "build", ".gradle")))
        self.assertFalse(store.approvals(pid))
        self.assertEqual(build.release_state(store, pid)["version"], "1.0.1")
        self.assertFalse(build.release_state(store, pid)["test"]["enabled"])
        self.assertEqual((root / "models/sample.bbmodel").read_bytes(), b"original")
        (root / "models/sample.bbmodel").write_bytes(b"edited")
        store.chat_add(pid, "user", "a draft edit")
        synthetic_build(store, pid)
        self.assertTrue(build.release_state(store, pid)["test"]["enabled"])
        self.assertEqual(model.read_bytes(), b"original")
        update_drafts.discard(store, pid, **self.current(), confirmed=True)
        self.assertFalse(root.exists())
        self.assertEqual(Path(store.project(pid)["root"]), self.root)
        self.assertEqual(save.read_bytes(), b"original")
        self.assertEqual(store.chat_messages(pid)[-1]["text"], "a saved conversation")
        self.assertEqual(build.package_jar(store, pid, **self.selection), jar)
        self.assertFalse(any(a["state"] in ("PENDING", "GRANTED") for a in store.approvals(pid)))
        self.assertIsNone(store.get_setting(pid, "update_snapshot"))

    def test_refuses_unconfirmed_busy_nested_and_stale_switches(self):
        store, pid = self.store, self.pid
        with self.assertRaises(StateError):
            update_drafts.start(store, pid, confirmed=False, **self.selection)
        with self.assertRaises(StateError):
            update_drafts.start(store, pid, confirmed=True, version=self.selection["version"], revision="old")
        with execution(store, pid, "build"), self.assertRaises(StateError):
            self.start()
        self.start()
        with self.assertRaises(StateError):
            self.start()
        stale = self.current()
        with self.assertRaises(StateError):
            update_drafts.discard(store, pid, confirmed=False, **stale)
        store.chat_add(pid, "user", "a change in another window")
        with self.assertRaises(StateError):
            update_drafts.discard(store, pid, confirmed=True, **stale)
        self.assertTrue(store.get_setting(pid, "update_draft"))
        update_drafts.discard(store, pid, confirmed=True, **self.current())
        self.start()
        with self.assertRaises(StateError):
            update_drafts.discard(store, pid, confirmed=True, **stale)

    def test_snapshot_cannot_be_imported_overwritten_or_deleted(self):
        store, pid = self.store, self.pid
        bid = backups.create(store, pid)["id"]
        self.start()
        with self.assertRaises(StateError):
            workflow.delete_project(store, pid, remove_workspace=True)
        for function, args in ((backups.create, ()), (backups.restore, (bid,)), (backups.remove, (bid,))):
            with self.assertRaises(StateError):
                function(store, pid, *args)
        for key in ("update_draft", "update_snapshot"):
            with self.assertRaises(StateError):
                store.set_setting(pid, key, {})
        self.assertTrue(Path(store.project(pid)["root"]).is_dir())
        self.assertTrue(self.root.is_dir())

    def test_copy_refuses_link_and_failure_leaves_saved_build_active(self):
        target = self.root / "private.txt"
        target.write_bytes(b"original")
        (self.root / "alias.txt").hardlink_to(target)
        with self.assertRaises(StateError):
            self.start()
        self.assertIsNone(self.store.get_setting(self.pid, "update_draft"))
        self.assertEqual(Path(self.store.project(self.pid)["root"]), self.root)
        self.assertFalse(list((self.root.parent / ".drafts").glob("*")))
        self.assertTrue(build.release_state(self.store, self.pid)["test"]["enabled"])

    def test_stable_build_drift_does_not_discard_remaining_working_copy(self):
        self.start()
        root = Path(self.store.project(self.pid)["root"])
        jar = next((self.root / "build/libs").glob("*.jar"))
        original = jar.read_bytes()
        self.java.write_bytes(b"upgraded JDK")
        jar.write_bytes(b"damaged")
        with self.assertRaises(StateError):
            update_drafts.discard(self.store, self.pid, confirmed=True, **self.current())
        self.assertTrue(root.is_dir())
        self.assertEqual(Path(self.store.project(self.pid)["root"]), root)
        jar.write_bytes(original)
        update_drafts.discard(self.store, self.pid, confirmed=True, **self.current())
        self.assertFalse(root.exists())
