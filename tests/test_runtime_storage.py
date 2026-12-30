"""Disposable project and recording doubles. Never execute Java, Gradle or Minecraft."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import build, game_assets, runtime_storage, smoke, workflow
from mod_orchestra.state import StateError, Store
from release_fixture import fake_jdk, synthetic_build


class RuntimeStorage(unittest.TestCase):
    pid = "pearl"

    def setUp(self):
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(base / "state.sqlite")
        self.enterContext(fake_jdk())
        self.enterContext(patch.object(workflow, "PROJECTS", base / "projects"))
        proj = workflow.new_project(self.store, name="Pearl", mod_id=self.pid, package="local.pearl", idea="items: gem")
        workflow.approve_spec(self.store, self.pid)
        workflow.generate_project(self.store, self.pid)
        self.root = Path(proj["root"])
        self.runs = self.root / "run"
        self.jar = self.root / "build/libs/pearl-1.0.0.jar"

    def client(self, changed=None, code=1):
        def runner(cmd, *, log, **kwargs):
            (log.parent / "resources").mkdir()
            log.write_text("Loading 2 mods\n - pearl 1.0.0\n[Render thread/INFO] (Minecraft) Sound engine started\n")
            if changed:
                changed(log.parent)
            return {"exit_code": code, "duration_s": 1}
        request = smoke.request_client(self.store, self.pid)
        self.store.decide_approval(request["id"], True)
        with patch.object(smoke, "run_logged", side_effect=runner):
            result = smoke.run_client(self.store, self.pid, request["id"])
        return Path(result["target"])

    def test_only_latest_scratch_retained_no_approval_path_reuse(self):
        synthetic_build(self.store, self.pid, warm=True)
        stale = smoke.request_client(self.store, self.pid)
        for n, code in enumerate((1, 1, 0, 0), 1):
            folder = self.client(code=code)
            self.assertEqual(folder.name, f"blockminion-runClient-{n}")
            self.assertEqual(list(self.runs.iterdir()), [folder])
            self.assertTrue((folder / "controller.log").is_file())
            self.assertFalse(build.approval_current(self.store, self.pid, stale))

    def test_failed_start_keeps_only_latest_scratch_and_never_reuses_approval(self):
        synthetic_build(self.store, self.pid, warm=True)
        for n in (1, 2):
            request = smoke.request_client(self.store, self.pid)
            self.store.decide_approval(request["id"], True)
            with patch.object(smoke, "run_logged", side_effect=OSError("startup failed")), self.assertRaises(OSError):
                smoke.run_client(self.store, self.pid, request["id"])
            self.assertEqual(list(self.runs.iterdir()), [self.runs / f"blockminion-runClient-{n}"])
        self.assertEqual(self.client().name, "blockminion-runClient-3")
        self.assertEqual(len(list(self.runs.iterdir())), 1)

    def test_uncertain_process_does_not_grant_cleanup(self):
        synthetic_build(self.store, self.pid, warm=True)
        first = self.client()
        request = smoke.request_client(self.store, self.pid)
        self.store.decide_approval(request["id"], True)
        with patch.object(smoke, "run_logged", return_value={"terminated": False, "exit_code": 1}), self.assertRaises(StateError):
            smoke.run_client(self.store, self.pid, request["id"])
        self.assertTrue(first.exists())
        self.assertEqual(list(self.store.get_setting(self.pid, "runtime_scratch")["runClient"]), [first.name])

    def test_older_scratch_retries_are_bounded_and_unknown_logs_are_protected(self):
        synthetic_build(self.store, self.pid, warm=True)
        first = self.client()
        original = Path.unlink

        def locked(path, *args, **kwargs):
            if path.parent == first:
                raise PermissionError("file locked")
            return original(path, *args, **kwargs)

        with patch.object(Path, "unlink", locked):
            for _ in range(3):
                self.client()
        self.assertNotIn(first.name, self.store.get_setting(self.pid, "runtime_scratch")["runClient"])
        protected = self.client(lambda t: (t / "logs").mkdir())
        self.client()
        self.assertTrue((first / "launch.gradle").is_file())
        self.assertTrue((protected / "logs").exists())

    def test_protect_unknown_legacy_world_modified_link_and_welcome(self):
        synthetic_build(self.store, self.pid, warm=True)
        legacy = self.runs / "blockminion-runClient-1"
        legacy.mkdir(parents=True)
        (legacy / "controller.log").write_text("legacy")
        world = self.client(lambda t: (t / "saves").mkdir())
        modified = self.client()
        (modified / "controller.log").write_text("user edits")
        other = self.client(lambda t: (t / "mine.png").write_bytes(b"keep"))
        linked = self.client()
        os.link(linked / "controller.log", self.root.parent / "sentinel")
        welcome = self.client(lambda t: (t / "options.txt").write_text("version:3955\nonboardAccessibility:false\n"), 0)
        seeded = self.client()
        self.assertTrue((seeded / "options.txt").is_file())
        self.client()
        self.assertFalse(seeded.exists())
        for preserved in legacy, world, modified, other, linked, welcome:
            self.assertTrue((preserved / "controller.log").exists())
        self.assertEqual((modified / "controller.log").read_text(), "user edits")
        self.assertTrue((world / "saves").exists())

    def test_retry_locked_file_and_keep_latest_preparation(self):
        synthetic_build(self.store, self.pid)
        release = build.release_state(self.store, self.pid)

        def fail(cmd, *, log, **kwargs):
            log.write_text("recorded failure")
            return {"exit_code": 1, "duration_s": 1}

        def prepare(runner=fail):
            request = game_assets.request_assets(self.store, self.pid, version=release["version"], revision=release["revision"])
            self.store.decide_approval(request["id"], True, network=True)
            with patch.object(game_assets, "run_logged", side_effect=runner):
                game_assets.prepare_assets(self.store, self.pid, request["id"])

        with self.assertRaises(OSError):
            prepare(OSError("could not start preparation"))
        with patch.object(Path, "unlink", side_effect=PermissionError):
            prepare()
        self.assertEqual(len(list(self.runs.iterdir())), 2)
        prepare()
        self.assertEqual(list(self.runs.iterdir()), [self.runs / "blockminion-downloadAssets-3"])

    def rebuild_failure(self, change):
        request = build.request_build(self.store, self.pid)
        self.store.decide_approval(request["id"], True)
        def runner(*args, **kwargs):
            change()
            return {"exit_code": 1, "duration_s": 1, "killed": False, "timeout_s": 1, "pid": 1}
        with patch.object(build, "run_logged", side_effect=runner):
            self.assertEqual(build.build_project(self.store, self.pid, request["id"])["status"], "BUILD_FAILED")
        self.assertFalse(build.release_state(self.store, self.pid)["package"]["enabled"])

    def test_recover_missing_release_without_reviving_evidence(self):
        synthetic_build(self.store, self.pid)
        expected = self.jar.read_bytes()
        self.rebuild_failure(self.jar.unlink)
        self.assertEqual(self.jar.read_bytes(), expected)
        self.assertFalse(list((self.root / "build").glob("*.recovery")))

    def test_copy_or_metadata_failure_keeps_the_jar_and_no_orphan(self):
        synthetic_build(self.store, self.pid)
        expected = self.jar.read_bytes()
        previous = build._last_pass(self.store, self.pid)
        for function in ("_fingerprint", "_save"):
            with patch.object(runtime_storage, function, side_effect=OSError), self.assertRaises(OSError):
                runtime_storage.protect_release(self.store, self.pid, self.root, self.jar, previous)
            self.assertEqual(self.jar.read_bytes(), expected)
            self.assertFalse(list((self.root / "build").glob("*.recovery")))

    def test_locked_recovery_is_retired_after_a_successful_retry(self):
        synthetic_build(self.store, self.pid)
        runtime_storage.protect_release(self.store, self.pid, self.root, self.jar, build._last_pass(self.store, self.pid))
        with patch.object(Path, "unlink", side_effect=PermissionError):
            runtime_storage.finish_build(self.store, self.pid, self.root, self.jar, True)
        saved, = (self.root / "build").glob("*.recovery")
        synthetic_build(self.store, self.pid)
        self.assertFalse(saved.exists())

    def test_failed_partial_rebuild_keeps_good_bytes_until_success(self):
        synthetic_build(self.store, self.pid)
        expected = self.jar.read_bytes()
        unrelated = self.jar.parent / "user.jar"
        unrelated.write_bytes(b"keep")
        self.rebuild_failure(lambda: self.jar.write_bytes(b"partial"))
        saved, = (self.root / "build").glob("*.recovery")
        self.assertEqual(saved.read_bytes(), expected)
        self.assertEqual(self.jar.read_bytes(), b"partial")
        for _ in range(2):
            synthetic_build(self.store, self.pid)
        self.assertFalse(saved.exists())
        self.assertEqual(unrelated.read_bytes(), b"keep")
        self.assertEqual(set(self.jar.parent.iterdir()), {self.jar, unrelated})
        self.assertFalse(list((self.root / "build").glob("*.recovery")))
