"""SEC-001: atomic staging install."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import fabric, workflow
from mod_orchestra.fabric import STAGING_DIRNAME, sweep_orphan_stagings, staging_dir_for
from mod_orchestra.spec import interpret
from mod_orchestra.config import SUPPORTED_PROFILE
from mod_orchestra.state import Store, StateError


class Staging(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.projects = base / "projects"; self.projects.mkdir()
        self.store = Store(base / "state.sqlite")
        p = patch.object(workflow, "PROJECTS", self.projects); p.start(); self.addCleanup(p.stop)
        proj = workflow.new_project(self.store, name="Crystal Frontier", mod_id="cf_mod", package="com.x.cf", idea="items: gem")
        workflow.plan_project(self.store, "cf_mod"); workflow.approve_spec(self.store, "cf_mod")
        self.root = Path(proj["root"])

    def test_success_installs_atomically_and_leaves_no_staging(self):
        out = workflow.generate_project(self.store, "cf_mod")
        self.assertTrue((self.root / "build.gradle").is_file())
        self.assertRegex(out["staged_as"], r"^crystal_frontier-cf_mod-\d{8}-\d{6}-[0-9a-f]{4}$")
        self.assertEqual(list((self.projects / STAGING_DIRNAME).iterdir()), [])
        self.assertEqual(out["static_validation"]["status"], "PASS")

    def test_failure_never_touches_final_path(self):
        with patch.object(fabric, "verified_wrapper_file", side_effect=StateError("boom")):
            with self.assertRaisesRegex(StateError, "boom"):
                workflow.generate_project(self.store, "cf_mod")
        self.assertFalse(self.root.exists())
        self.assertEqual(list((self.projects / STAGING_DIRNAME).iterdir()), [])

    @staticmethod
    def lock(code=5):
        error = PermissionError("locked")
        error.winerror = code
        return error

    def test_transient_windows_locks_on_install_and_marker_removal(self):
        replace, unlink = os.replace, Path.unlink
        attempts = []

        def transient(source, target):
            attempts.append(source)
            if len(attempts) == 1:
                raise self.lock()
            replace(source, target)

        marker_calls = []
        def locked_marker(path, *args, **kwargs):
            if path == self.root / fabric._STAGE_RECEIPT:
                marker_calls.append(path)
                if len(marker_calls) == 1:
                    raise self.lock(32)
            unlink(path, *args, **kwargs)

        with patch.object(fabric.os, "replace", transient), patch.object(Path, "unlink", locked_marker):
            workflow.generate_project(self.store, "cf_mod")
        self.assertEqual(len(attempts), 2)
        self.assertEqual(len(marker_calls), 2)
        self.assertFalse((self.root / fabric._STAGE_RECEIPT).exists())
        self.assertTrue((self.root / "build.gradle").is_file())

    def test_persistent_lock_preserves_pre_generation_files_and_surfaces_error(self):
        logs = self.root / ".mod-orchestra/runs"
        logs.mkdir(parents=True)
        (logs / "keep.log").write_text("before")
        with patch.object(fabric.os, "replace", side_effect=self.lock(33)) as install, patch.object(time, "sleep"):
            with self.assertRaisesRegex(PermissionError, "locked"):
                workflow.generate_project(self.store, "cf_mod")
        self.assertEqual(install.call_count, 6)
        self.assertEqual((logs / "keep.log").read_text(), "before")
        self.assertEqual(list((self.projects / STAGING_DIRNAME).iterdir()), [])

    def test_retry_rechecks_for_destination_and_changed_staging(self):
        for collision in ("destination", "marker"):
            def collision_during_wait(source, target):
                if collision == "destination":
                    target.mkdir()
                else:
                    (source / fabric._STAGE_RECEIPT).write_bytes(b"changed")
                raise self.lock()

            with patch.object(fabric.os, "replace", side_effect=collision_during_wait) as install:
                with self.assertRaises(FileExistsError if collision == "destination" else StateError):
                    workflow.generate_project(self.store, "cf_mod")
            self.assertEqual(install.call_count, 1)
            if collision == "destination":
                self.assertEqual(list(self.root.iterdir()), [])
                self.root.rmdir()

    def test_retry_rechecks_manifest_and_generated_sources_and_preserves_logs(self):
        logs = self.root / ".mod-orchestra/runs"
        logs.mkdir(parents=True)
        (logs / "keep.log").write_text("before")
        for relative in (fabric._MANIFEST, "build.gradle", "extra.gradle"):
            def changed(source, target):
                (source / relative).write_bytes(b"changed")
                raise self.lock()

            with patch.object(fabric.os, "replace", side_effect=changed) as install:
                with self.assertRaisesRegex(StateError, "Staged files changed"):
                    workflow.generate_project(self.store, "cf_mod")
            self.assertEqual(install.call_count, 1)
            self.assertEqual((logs / "keep.log").read_text(), "before")
            self.assertFalse((self.root / "build.gradle").exists())

    def test_unrelated_permissions_error_is_not_retried(self):
        with patch.object(fabric.os, "replace", side_effect=PermissionError("denied")) as install:
            with self.assertRaisesRegex(PermissionError, "denied"):
                workflow.generate_project(self.store, "cf_mod")
        self.assertEqual(install.call_count, 1)

    def test_interruption_at_validation_keeps_only_verified_staging_eligible(self):
        spec = workflow.read_spec(self.store.project("cf_mod")["spec"])
        stages = self.projects / STAGING_DIRNAME
        with patch.object(fabric, "validate_generated", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                fabric.generate(spec, self.root)
            first, = stages.iterdir()
            with self.assertRaises(KeyboardInterrupt):
                fabric.generate(spec, self.root)
        second, = (p for p in stages.iterdir() if p != first)
        (second / "README.md").write_text("user edit")
        old = time.time() - 7200
        for stage in (first, second):
            os.utime(stage, (old, old))
        self.assertFalse(self.root.exists())
        self.assertEqual(sweep_orphan_stagings(self.projects), [first.name])
        self.assertEqual((second / "README.md").read_text(), "user edit")

    def test_simulated_crash_leaves_only_staging_and_sweep_removes_old_ones(self):
        # A crash = exception that skips our cleanup; emulate by raising BaseException subclass we don't catch.
        class Crash(BaseException):
            pass
        with patch.object(fabric, "os") as fake_os:
            fake_os.replace.side_effect = Crash()
            fake_os.name = "posix"
            with self.assertRaises(Crash):
                fabric.generate(workflow.read_spec(self.store.project("cf_mod")["spec"]), self.root)
        self.assertFalse(self.root.exists())
        leftovers = list((self.projects / STAGING_DIRNAME).iterdir())
        self.assertEqual(len(leftovers), 1)
        # Fresh staging is kept; an old one is swept.
        self.assertEqual(sweep_orphan_stagings(self.projects, max_age=3600), [])
        old = time.time() - 7200
        os.utime(leftovers[0], (old, old))
        self.assertEqual(sweep_orphan_stagings(self.projects, max_age=3600), [leftovers[0].name])
        self.assertEqual(list((self.projects / STAGING_DIRNAME).iterdir()), [])

    def test_collision_never_deletes_existing_staging(self):
        stage = self.projects / STAGING_DIRNAME / "cf_mod-20261212-123456-eac1"
        stage.mkdir(parents=True)
        (stage / "keep").write_text("user")
        with patch.object(fabric, "staging_dir_for", return_value=stage), self.assertRaises(FileExistsError):
            fabric.generate(workflow.read_spec(self.store.project("cf_mod")["spec"]), self.root)
        self.assertEqual((stage / "keep").read_text(), "user")

    def test_mismatched_unknown_and_linked_stagings_are_preserved(self):
        class Crash(BaseException):
            pass
        spec = workflow.read_spec(self.store.project("cf_mod")["spec"])
        root = self.projects / STAGING_DIRNAME
        for n, item in enumerate(("saves", "backup.zip", "README.md", "alias", "unmarked", "replaced")):
            stage = root / f"cf_mod-20261212-123456-000{n}"
            with patch.object(fabric, "staging_dir_for", return_value=stage), patch.object(fabric.os, "replace", side_effect=Crash), self.assertRaises(Crash):
                fabric.generate(spec, self.root)
            if item == "saves":
                (stage / item).mkdir()
            elif item == "alias":
                os.link(stage / "README.md", self.projects / item)
            elif item == "unmarked":
                (stage / fabric._STAGE_RECEIPT).unlink()
            elif item == "replaced":
                original = stage / "README.md"
                replacement = self.projects / "replacement"
                replacement.write_bytes(original.read_bytes())
                os.utime(replacement, ns=(original.stat().st_atime_ns, original.stat().st_mtime_ns))
                replacement.replace(original)
            else:
                (stage / item).write_text("mine")
            old = time.time() - 7200
            os.utime(stage, (old, old))
        self.assertEqual(sweep_orphan_stagings(self.projects), [])
        self.assertEqual(len(list(root.iterdir())), 6)
        self.assertTrue(all((d / "README.md").is_file() for d in root.iterdir()))

    def test_staging_name_omits_slug_when_equal_to_id(self):
        spec = interpret(name="Crystal Example", mod_id="crystal_example", package="com.x.c", idea="items: a_gem", profile=SUPPORTED_PROFILE)
        self.assertRegex(staging_dir_for(spec, self.projects / "crystal_example").name, r"^crystal_example-\d{8}-")

    def test_staging_label_budget_preserves_the_full_id_and_short_names(self):
        pid = "bm_a_sky_crystal_more_40c08ae6"
        boundary = "a" * (40 - len(pid) - 1)
        for name, label in ((boundary, f"{boundary}-{pid}"), (boundary + "b", pid),
                            ("A sky crystal. More detail. More detail. More detail.", pid)):
            with self.subTest(name=name):
                spec = interpret(name=name, mod_id=pid, package=f"local.blockminion.{pid}",
                                 idea="items: a_gem", profile=SUPPORTED_PROFILE)
                staged = staging_dir_for(spec, self.projects / pid)
                self.assertEqual(staged.parent, self.projects / STAGING_DIRNAME)
                self.assertRegex(staged.name, rf"^{label}-\d{{8}}-\d{{6}}-[0-9a-f]{{4}}$")
                self.assertEqual((spec.name, spec.mod_id), (name, pid))

    def test_nonempty_final_dir_is_refused_before_staging(self):
        self.root.mkdir(); (self.root / "keep.txt").write_text("mine")
        with self.assertRaises(Exception):
            workflow.generate_project(self.store, "cf_mod")
        self.assertTrue((self.root / "keep.txt").is_file())


if __name__ == "__main__":
    unittest.main()

    def test_pre_generation_run_logs_in_dot_mod_orchestra_are_kept(self):
        # UI flow: the interpreter run logs land in <workspace>/.mod-orchestra/runs before generation.
        logs = self.root / ".mod-orchestra" / "runs"; logs.mkdir(parents=True); (logs / "abc.log").write_text("interpreter log")
        workflow.generate_project(self.store, "cf_mod")
        self.assertTrue((self.root / "build.gradle").is_file())
        self.assertEqual((self.root / ".mod-orchestra" / "runs" / "abc.log").read_text(), "interpreter log")
        self.assertTrue((self.root / ".mod-orchestra" / "generation-manifest.json").is_file())
