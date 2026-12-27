"""Isolated updates, using inert build outputs and no external processes."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import backups, build, update_drafts, workflow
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
