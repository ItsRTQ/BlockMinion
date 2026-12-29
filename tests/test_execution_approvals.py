"""No Gradle, Minecraft or provider process. Test the same controller gates with recording doubles."""
import os
import re
import stat
import subprocess
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import Mock, patch

from mod_orchestra import broker, build, cli, evidence, fabric, gametest, modeledit, smoke, workflow
from mod_orchestra.execution import execution, reconcile_execution
from mod_orchestra.state import Store, StateError
from release_fixture import fake_jdk, synthetic_build


class ExecutionApprovals(unittest.TestCase):
    pid = "opal"

    def setUp(self):
        self.java = self.enterContext(fake_jdk())
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(base / "db.sqlite")
        self.enterContext(patch.object(workflow, "PROJECTS", base / "projects"))
        project = workflow.new_project(self.store, name="Opal", mod_id=self.pid, package="com.example.opal", idea="items: gem")
        workflow.approve_spec(self.store, self.pid)
        workflow.generate_project(self.store, self.pid)
        self.root = Path(project["root"])
        self.jar = self.root / "build/libs/opal-1.0.0.jar"

    def grant(self, request=build.request_build):
        approval = request(self.store, self.pid)
        self.store.decide_approval(approval["id"], True, eula=True)
        return approval["id"]

    def release(self):
        return build.release_state(self.store, self.pid)

    @staticmethod
    def client(cmd, *, cwd, log, **kwargs):
        log.write_text("Loading 2 mods\n - opal 1.0.0\n", encoding="utf8")
        return {"exit_code": 0, "duration_s": 1}

    def test_release_requires_controller_build_and_exact_artifact_and_version(self):
        self.assertEqual(self.release()["test"]["reason"], "NO_BUILD")
        synthetic_build(self.store, self.pid)
        state = self.release()
        self.assertEqual(state["test"], {"enabled": True, "reason": "NONE"})
        self.assertTrue(state["package"]["enabled"])
        name, data = build.package_jar(self.store, self.pid, state["version"], state["revision"])
        self.assertEqual((name, data), (self.jar.name, self.jar.read_bytes()))
        with self.assertRaises(StateError):
            build.package_jar(self.store, self.pid, "../../other", state["revision"])
        with self.assertRaises(StateError):
            smoke.request_client(self.store, self.pid, version="1.0.0", revision="older")
        self.jar.rename(self.jar.with_name("opal-2.0.0.jar"))
        self.assertEqual(self.release()["package"]["reason"], "MISSING")
        self.jar.write_bytes(b"wrong")
        self.assertFalse(self.release()["test"]["enabled"])
        with self.assertRaises(StateError):
            build.package_jar(self.store, self.pid, state["version"], state["revision"])
        evidence.record_evidence(self.store, self.pid, "BUILD_PASS", actor="user", jar=self.jar)
        self.assertEqual(self.release()["package"]["reason"], "UNVERIFIED")

    def test_header_rebuild_after_accepted_texture_edit_with_done_build_task(self):
        self.store.set_global("provider", "antigravity-cli")
        first = self.release()["build"]
        self.assertTrue(first["enabled"])
        self.assertFalse(first["rebuild"])
        synthetic_build(self.store, self.pid)
        self.assertEqual(next(t["state"] for t in self.store.tasks(self.pid) if t["id"] == "opal:BUILD"), "DONE")
        # A real wrapper leaves these directories behind, including on older workspaces.
        cache = self.root / ".gradle/blockminion-home/caches"
        cache.mkdir(parents=True)
        (cache / "metadata.bin").write_bytes(b"runtime cache")
        self.assertTrue(self.release()["test"]["enabled"])
        grant = self.grant()
        before = self.release()["build"]["revision"]
        relative = "src/main/resources/assets/opal/textures/item/gem.png"
        texture = self.root / relative
        texture.parent.mkdir(exist_ok=True, parents=True)
        texture.write_bytes(b"synthetic texture change")
        self.assertEqual(self.release()["build"]["reason"], "STALE")
        fabric.accept_changes(self.root, run_id="designer", actor="designer", changed=[relative])
        manifest = self.root / ".mod-orchestra/generation-manifest.json"
        accepted = manifest.read_bytes()
        stale = self.release()
        self.assertEqual(stale["test"]["reason"], "STALE")
        self.assertFalse(stale["package"]["enabled"])
        self.assertTrue(stale["build"]["enabled"] and stale["build"]["rebuild"])
        self.assertEqual(stale["build"]["issues"], [])
        with patch.object(build, "run_logged") as runner:
            with self.assertRaises(StateError):
                build.request_build(self.store, self.pid, revision=before)
            with self.assertRaises(StateError):
                build.build_project(self.store, self.pid, grant)
            runner.assert_not_called()
        revision = stale["build"]["revision"]
        review = build.request_build(self.store, self.pid, revision=revision)
        self.assertEqual(build.request_build(self.store, self.pid, revision=revision)["id"], review["id"])
        self.store.decide_approval(review["id"], False)
        synthetic_build(self.store, self.pid)
        self.assertTrue(self.release()["test"]["enabled"])
        self.assertTrue(self.release()["package"]["enabled"])
        self.assertEqual(manifest.read_bytes(), accepted)
        with self.assertRaises(StateError):
            build.request_build(self.store, self.pid, revision=revision)

    def test_legacy_manual_pass_offers_rebuild_but_cannot_launch_or_package(self):
        self.jar.parent.mkdir(parents=True, exist_ok=True)
        self.jar.write_bytes(b"unverified legacy artifact")
        evidence.record_evidence(self.store, self.pid, "BUILD_PASS", actor="user", jar=self.jar)
        release = self.release()
        self.assertTrue(release["build"]["enabled"] and release["build"]["rebuild"])
        self.assertFalse(release["test"]["enabled"])
        self.assertFalse(release["package"]["enabled"])

    def test_review_changes_reports_only_relative_labels_and_never_accepts_drift(self):
        synthetic_build(self.store, self.pid)
        grant = self.grant()
        manifest = self.root / ".mod-orchestra/generation-manifest.json"
        accepted = manifest.read_bytes()
        revision = self.release()["build"]["revision"]
        tracked = "src/main/java/com/example/opal/ModMain.java"
        removed = "src/main/resources/fabric.mod.json"
        extra = "src/main/java/com/example/opal/Unreported.java"
        original = {rel: (self.root / rel).read_bytes() for rel in (tracked, removed)}
        (self.root / tracked).write_text("sensitive-content")
        (self.root / removed).unlink()
        (self.root / extra).write_text("unreported")
        state = self.release()
        self.assertFalse(state["build"]["enabled"] or state["test"]["enabled"] or state["package"]["enabled"])
        self.assertIsNone(state["build"]["revision"])
        self.assertCountEqual(state["build"]["issues"], [{"kind": "CHANGED", "path": tracked},
                                                        {"kind": "MISSING", "path": removed},
                                                        {"kind": "UNEXPECTED", "path": extra}])
        with patch.object(build, "run_logged") as runner:
            with self.assertRaises(StateError):
                build.request_build(self.store, self.pid, revision=revision)
            with self.assertRaises(StateError):
                build.build_project(self.store, self.pid, grant)
            runner.assert_not_called()
        self.assertEqual(manifest.read_bytes(), accepted)
        (self.root / extra).unlink()
        for rel, data in original.items():
            (self.root / rel).write_bytes(data)
        self.assertEqual(self.release()["build"]["issues"], [])
        self.assertTrue(self.release()["test"]["enabled"])

    def test_only_exact_gradle_cache_directory_is_allowed(self):
        for rel in (".gradle", "shadow.gradle", "custom.gradle.kts", "build.gradle", "user.properties",
                    "gradle/wrapper/gradle-wrapper.properties", ".gradle/blockminion-home",
                    ".gradle/init.gradle", ".gradle/blockminion-home/init.gradle.kts",
                    ".gradle/blockminion-home/init.d", ".gradle/blockminion-home/gradle.properties"):
            with self.subTest(rel=rel):
                path = self.root / rel
                path.parent.mkdir(parents=True, exist_ok=True)
                original = path.read_bytes() if path.is_file() else None
                if rel in ("shadow.gradle", ".gradle/blockminion-home/init.d"):
                    path.mkdir()
                else:
                    path.write_text("secret-test-data")
                state = self.release()
                self.assertFalse(state["build"]["enabled"])
                kind = "UNSAFE_PATH" if rel == ".gradle/blockminion-home" else "GRADLE"
                self.assertEqual(state["build"]["issues"], [{"kind": kind, "path": rel}])
                with self.assertRaises(StateError):
                    build.request_build(self.store, self.pid)
                if original is not None:
                    path.write_bytes(original)
                elif path.is_dir():
                    path.rmdir()
                else:
                    path.unlink()
        self.assertFalse(self.store.approvals(self.pid))
        self.assertTrue(self.release()["build"]["enabled"])

    def test_cache_junction_and_source_links_do_not_expose_targets_or_use_grants(self):
        grant = self.grant()
        actual_lstat = Path.lstat
        for rel in (".gradle", ".gradle/blockminion-home", "src/main/java", ".gradle/blockminion-home/caches",
                    ".gradle/blockminion-home/caches/modules-2", ".gradle/blockminion-home/wrapper",
                    ".gradle/blockminion-home/wrapper/dists", "build/libs", "build/classes",
                    "build/classes/java/main", "build/resources", "build/resources/main"):
            (self.root / rel).mkdir(parents=True, exist_ok=True)
            def junction(path):
                if path == self.root / rel:
                    return Mock(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
                return actual_lstat(path)
            with self.subTest(rel=rel), patch.object(Path, "lstat", junction), patch.object(build, "run_logged") as runner:
                state = self.release()["build"]
                self.assertFalse(state["enabled"])
                self.assertEqual(state["issues"], [{"kind": "UNSAFE_PATH", "path": rel}])
                with self.assertRaises(StateError):
                    build.request_build(self.store, self.pid)
                with self.assertRaises(StateError):
                    build.build_project(self.store, self.pid, grant)
                runner.assert_not_called()
        self.assertEqual(self.store.approvals(self.pid)[0]["state"], "GRANTED")

    def test_deep_output_link_blocks_verification_and_rebuild(self):
        synthetic_build(self.store, self.pid)
        texture = "src/main/resources/assets/opal/textures/item/gem.png"
        (self.root / texture).write_bytes(b"accepted texture")
        fabric.accept_changes(self.root, run_id="designer", actor="designer", changed=[texture])
        self.assertEqual(self.release()["test"]["reason"], "STALE")
        grant = self.grant()
        approval = next(a for a in self.store.approvals(self.pid) if a["id"] == grant)
        self.assertTrue(build.approval_current(self.store, self.pid, approval))
        relative = "build/resources/main/assets/opal/model.json"
        target = self.root / relative
        target.parent.mkdir(parents=True)
        outside = self.root.parent / "unread"
        outside.write_text("not an input")
        os.link(outside, target)
        state = self.release()
        self.assertFalse(state["test"]["enabled"] or state["package"]["enabled"] or state["build"]["enabled"])
        self.assertIsNone(state["build"]["revision"])
        self.assertEqual(state["build"]["issues"], [{"kind": "UNSAFE_PATH", "path": relative}])
        self.assertFalse(build.approval_current(self.store, self.pid, approval))
        with patch.object(build, "run_logged") as runner:
            with self.assertRaises(StateError):
                build.request_build(self.store, self.pid)
            with self.assertRaises(StateError):
                build.build_project(self.store, self.pid, grant)
            runner.assert_not_called()

    def test_version_lookup_does_not_read_aliased_properties_or_project_root(self):
        project = self.store.project(self.pid)
        original = Path.lstat
        def junction(path):
            if path == self.root:
                return Mock(st_mode=stat.S_IFDIR, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return original(path)
        with patch.object(Path, "lstat", junction), patch.object(Path, "read_text") as read:
            self.assertIsNone(fabric.mod_version(project))
            read.assert_not_called()
        os.link(self.root / "gradle.properties", self.root.parent / "aliased")
        with patch.object(Path, "read_text") as read:
            self.assertIsNone(fabric.mod_version(project))
            read.assert_not_called()

    def test_failed_build_keeps_suggestion_until_verified_retry(self):
        failed = synthetic_build(self.store, self.pid, exit_code=1)
        ticket = failed["repair"]["task"]
        def suggestion():
            return next(t["state"] for t in self.store.tasks(self.pid) if t["id"] == ticket)
        reopened = build.release_state(Store(self.store.path), self.pid)
        self.assertTrue(reopened["build"]["enabled"])
        self.assertIn("exit code 1", reopened["build"]["error"])
        self.assertIn("Suggested check", reopened["build"]["error"])
        self.assertNotIn("cannot find symbol", reopened["build"]["error"])
        self.assertFalse(reopened["test"]["enabled"])
        request = build.request_build(self.store, self.pid, revision=reopened["build"]["revision"])
        self.store.decide_approval(request["id"], False)
        self.assertEqual(suggestion(), "READY")
        synthetic_build(self.store, self.pid, exit_code=2)
        self.assertEqual(suggestion(), "READY")
        synthetic_build(self.store, self.pid)
        self.assertEqual(suggestion(), "CANCELLED")
        self.assertTrue(self.release()["test"]["enabled"])
        self.assertIsNone(self.release()["build"]["error"])

    def test_retry_does_not_retire_a_claimed_repair_or_an_unrelated_task(self):
        ticket = synthetic_build(self.store, self.pid, exit_code=1)["repair"]["task"]
        revision = self.release()["build"]["revision"]
        lease = self.store.claim(ticket, "debugger")
        self.assertEqual(self.release()["build"]["reason"], "BUSY")
        self.store.release(ticket, "debugger", lease["version"], "paused")
        self.assertEqual(self.release()["build"]["reason"], "PENDING")
        with self.assertRaises(StateError):
            build.request_build(self.store, self.pid, revision=revision)
        synthetic_build(self.store, self.pid)
        self.assertFalse(self.release()["test"]["enabled"])
        self.assertFalse(self.store.events_of(self.pid, "REPAIR_SUPERSEDED"))

    def test_concurrent_replay_and_active_recovery_cannot_enter_runner_twice(self):
        synthetic_build(self.store, self.pid, warm=True)
        grant = self.grant(smoke.request_client)
        entered, leave = threading.Event(), threading.Event()
        other = Store(self.store.path)
        def blocked(*args, **kwargs):
            entered.set()
            self.assertTrue(leave.wait(10))
            return self.client(*args, **kwargs)
        with patch.object(smoke, "run_logged", side_effect=blocked) as runner, ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(smoke.run_client, self.store, self.pid, grant)
            try:
                self.assertTrue(entered.wait(10))
                self.assertEqual(self.release()["test"]["reason"], "BUSY")
                self.assertEqual(self.release()["operation"], "runClient")
                with self.assertRaises(StateError):
                    smoke.run_client(other, self.pid, grant)
                with self.assertRaises(StateError):
                    reconcile_execution(other, self.pid, confirmed_stopped=True)
            finally:
                leave.set()
            self.assertTrue(future.result()["mod_loaded"])
            with self.assertRaises(StateError):
                smoke.run_client(other, self.pid, grant)
            runner.assert_called_once()
            args = runner.call_args.args[0]
            self.assertIn("--offline", args)
            self.assertIn("compileJava", args)
            self.assertIn("--init-script", args)
        self.assertNotIn("CLIENT_BOOT_PASS", {e["level"] for e in self.store.evidence(self.pid)})

    def test_changed_inputs_and_wrong_grants_do_not_launch(self):
        grant = self.grant()
        self.assertTrue(build.approval_current(self.store, self.pid, self.store.approvals(self.pid)[0]))
        self.java.write_bytes(b"a different java")
        self.assertFalse(build.approval_current(self.store, self.pid, self.store.approvals(self.pid)[0]))
        with patch.object(build, "run_logged") as runner, self.assertRaises(StateError):
            build.build_project(self.store, self.pid, grant)
        runner.assert_not_called()
        synthetic_build(self.store, self.pid, warm=True)
        client = self.grant(smoke.request_client)
        with patch.object(smoke, "run_watch") as server, self.assertRaises(StateError):
            smoke.server_smoke(self.store, self.pid, client)
        server.assert_not_called()
        (self.root / "run/blockminion-runClient-1").mkdir(parents=True)
        with patch.object(smoke, "run_logged") as runner:
            with self.assertRaises(StateError):
                smoke.run_client(self.store, self.pid, client)
            client = self.grant(smoke.request_client)
            (self.root / "build/classes/java/main/ModMain.class").write_bytes(b"mutated")
            with self.assertRaises(StateError):
                smoke.run_client(self.store, self.pid, client)
            runner.assert_not_called()

    def test_denied_expired_and_other_project_build_grants_never_launch(self):
        denied = build.request_build(self.store, self.pid)["id"]
        self.store.decide_approval(denied, False)
        expired = self.grant()
        with self.store.tx() as con:
            con.execute("UPDATE approvals SET expires_at=0 WHERE id=?", (expired,))
        workflow.new_project(self.store, name="Topaz", mod_id="topaz", package="com.example.topaz", idea="items: gem")
        workflow.approve_spec(self.store, "topaz")
        workflow.generate_project(self.store, "topaz")
        other = build.request_build(self.store, "topaz")["id"]
        self.store.decide_approval(other, True)
        with patch.object(build, "run_logged") as runner:
            for token in (denied, expired, other):
                with self.assertRaises(StateError):
                    build.build_project(self.store, self.pid, token)
            runner.assert_not_called()

    def test_missing_java_and_changed_wrapper_leave_grant_unused(self):
        self.java.unlink()
        self.assertEqual(self.release()["build"]["reason"], "NO_JAVA")
        missing = self.grant()
        with patch.object(build, "run_logged") as runner:
            with self.assertRaisesRegex(StateError, "not consumed"):
                build.build_project(self.store, self.pid, missing)
            self.assertEqual(self.store.approvals(self.pid)[0]["state"], "GRANTED")
            self.java.write_bytes(b"new java")
            grant = self.grant()
            wrapper = self.root / "gradlew.bat"
            wrapper.write_bytes(b"changed")
            fabric.accept_changes(self.root, run_id="r", actor="user", changed=[wrapper.name])
            with self.assertRaisesRegex(StateError, "wrapper"):
                build.build_project(self.store, self.pid, grant)
            self.assertEqual(self.store.approvals(self.pid)[0]["state"], "GRANTED")
            runner.assert_not_called()

    def test_failed_attempt_spends_the_grant_without_reusing_old_build(self):
        synthetic_build(self.store, self.pid)
        grant = self.grant()
        duplicate = self.grant()
        pending = build.request_build(self.store, self.pid)["id"]
        with patch.object(build, "run_logged", side_effect=OSError("launch failed token=secret-12345678")) as runner:
            with self.assertRaises(OSError):
                build.build_project(self.store, self.pid, grant)
            with self.assertRaises(StateError):
                build.build_project(self.store, self.pid, grant)
            with self.assertRaises(StateError):
                build.build_project(self.store, self.pid, duplicate)
            with self.assertRaises(StateError):
                self.store.decide_approval(pending, True)
            runner.assert_called_once()
        self.assertNotIn("secret-12345678", self.release()["build"]["error"])
        self.assertEqual(self.release()["package"]["reason"], "FAILED")
        self.assertIsNone(self.store.get_setting(self.pid, "execution_lock"))
        with self.assertRaises(StateError):
            smoke.request_client(self.store, self.pid)
        for level in ("BUILD_PASS", "SERVER_BOOT_PASS", "CLIENT_BOOT_PASS", "CONTENT_VERIFIED"):
            with self.assertRaises(StateError):
                evidence.record_evidence(self.store, self.pid, level, actor="user")
        self.assertEqual(evidence.levels_for_current_source(self.store, self.pid, self.root), set())

    def test_rebuilding_identical_source_resets_game_observations(self):
        synthetic_build(self.store, self.pid)
        with execution(self.store, self.pid, "observation"):
            for level in ("SERVER_BOOT_PASS", "CLIENT_BOOT_PASS", "CONTENT_VERIFIED"):
                evidence.record_evidence(self.store, self.pid, level, actor="user")
        game = next(t for t in self.store.tasks(self.pid) if t["id"] == f"{self.pid}:GAME")
        self.assertEqual(game["state"], "DONE")
        self.assertEqual(self.store.project(self.pid)["status"], "GAME_VERIFIED")
        new = synthetic_build(self.store, self.pid)
        self.assertEqual(evidence.current_evidence_ids(self.store, self.pid, self.root), {new["evidence"]["id"]})
        self.assertEqual(evidence.levels_for_current_source(self.store, self.pid, self.root), {"BUILD_PASS"})
        self.assertEqual(self.store.project(self.pid)["status"], "BUILD_PASSED_GAME_UNTESTED")

    def test_rebuild_does_not_clear_an_unapplied_model_edit(self):
        pid = "opal_mob"
        project = workflow.new_project(self.store, name="Opal mob", mod_id=pid, package="com.example.mob",
                                       idea="hostile mobs: spitter")
        workflow.approve_spec(self.store, pid)
        workflow.generate_project(self.store, pid)
        synthetic_build(self.store, pid)
        self.assertTrue(build.release_state(self.store, pid)["test"]["enabled"])
        models = Path(project["root"]) / "models"
        models.mkdir(exist_ok=True)
        for _, ext in modeledit.EXPORTS:
            (models / f"spitter.{ext}").write_text("{}")
        tid = f"{pid}:MODEL:spitter"
        lease = self.store.claim(tid, "designer")
        self.store.finish(tid, "designer", lease["version"], [{"kind": "STATIC", "value": "fixture"}])
        modeledit.request_model_edit(self.store, pid, "spitter", "Add a tail")
        self.assertEqual(build.release_state(self.store, pid)["build"]["reason"], "PENDING")
        synthetic_build(self.store, pid)
        state = build.release_state(self.store, pid)
        for action in ("test", "package"):
            self.assertEqual(state[action], {"enabled": False, "reason": "STALE"})

    def test_cli_checks_eula_and_approval_freshness(self):
        synthetic_build(self.store, self.pid)
        observed = cli.dispatch(cli.parser().parse_args(["--state-db", str(self.store.path), "evidence", self.pid,
                                                         "CLIENT_BOOT_PASS", "--note", "fixture"]))
        self.assertEqual(observed["level"], "CLIENT_BOOT_PASS")
        request = smoke.request_smoke(self.store, self.pid)
        def decide(*extra):
            return cli.dispatch(cli.parser().parse_args(["--state-db", str(self.store.path), "decide",
                                                         request["id"], "grant", *extra]))
        with self.assertRaisesRegex(StateError, "EULA"):
            decide()
        self.assertEqual(decide("--eula")["status"], "GRANT")
        request = build.request_build(self.store, self.pid)
        self.java.write_bytes(b"changed")
        with self.assertRaisesRegex(StateError, "current"):
            decide()

    def test_interrupted_rebuild_cannot_resurrect_previous_release_after_recovery(self):
        synthetic_build(self.store, self.pid)
        grant = self.grant()
        def interrupted(*args, on_started, **options):
            on_started(12345)
            raise KeyboardInterrupt
        with patch.object(build, "run_logged", side_effect=interrupted), self.assertRaises(KeyboardInterrupt):
            build.build_project(self.store, self.pid, grant)
        self.assertTrue(self.release()["recovery"])
        self.assertIsNone(self.release()["operation"])
        with patch("mod_orchestra.execution._alive", return_value=False):
            reconcile_execution(self.store, self.pid, confirmed_stopped=True)
        self.assertEqual(self.release()["test"]["reason"], "UNVERIFIED")
        self.assertFalse(self.release()["package"]["enabled"])

    def test_eula_and_fresh_junit_required_even_if_log_says_passed(self):
        synthetic_build(self.store, self.pid)
        for request in (smoke.request_smoke, gametest.request_gametest):
            grant = request(self.store, self.pid)
            self.assertIn("Minecraft EULA", grant["description"])
            with self.assertRaisesRegex(StateError, "EULA"):
                self.store.decide_approval(grant["id"], True)
        self.store.decide_approval(grant["id"], True, eula=True)
        old = self.root / "build/gametest/junit.xml"
        old.parent.mkdir(parents=True)
        old.write_text('<testsuite><testcase name="old"/></testsuite>')
        def missing(cmd, *, log, **kwargs):
            log.write_text("All 5 required tests passed")
            self.assertEqual((log.parent / "eula.txt").read_text().strip(), "eula=true")
            self.assertIn("server-ip=127.0.0.1", (log.parent / "server.properties").read_text())
            return {"exit_code": 0, "duration_s": 1}
        with patch.object(gametest, "run_watch", side_effect=missing):
            result = gametest.run_gametest(self.store, self.pid, grant["id"])
        self.assertEqual(result["status"], "GAMETEST_FAILED")
        self.assertTrue(old.exists())

    def test_junit_ignores_neither_parent_errors_nor_missing_or_skipped_cases(self):
        path = self.root / "test.xml"
        for xml in ('<testsuites errors="1"><testsuite><testcase/></testsuite></testsuites>',
                    '<testsuite tests="0"><testcase/></testsuite>',
                    '<testsuite tests="2"><testcase/></testsuite>',
                    '<testsuite><testcase><skipped/></testcase></testsuite>',
                    '<testsuite tests="-1"><testcase/></testsuite>',
                    '<testsuite/>', '<bad', '<?xml version="1.0" encoding="bad"?><testsuite/>'):
            with self.subTest(xml=xml):
                path.write_text(xml)
                row = gametest.parse_junit(path)
                self.assertTrue(row["errors"] or row["failures"] or not row["tests"] or row["incomplete"])

    def test_stale_review_and_unreported_files_cannot_be_used(self):
        synthetic_build(self.store, self.pid)
        grant = self.grant()
        path = self.root / "src/main/java/com/example/opal/New.java"
        path.write_text("// unreported")
        self.assertEqual(self.release()["test"]["reason"], "STALE")
        fabric.accept_changes(self.root, run_id="r", actor="user", changed=[path.relative_to(self.root).as_posix()])
        with patch.object(build, "run_logged") as runner, self.assertRaises(StateError):
            build.build_project(self.store, self.pid, grant)
        runner.assert_not_called()
        props = self.root / "gradle.properties"
        props.write_text(props.read_text() + "\norg.gradle.java.home=somewhere-else\n")
        fabric.accept_changes(self.root, run_id="r", actor="user", changed=[props.name])
        with self.assertRaises(StateError):
            build.request_build(self.store, self.pid)

    def test_unsafe_runtime_path_and_alias_do_not_touch_outside_file(self):
        synthetic_build(self.store, self.pid, warm=True)
        grant = self.grant(smoke.request_client)
        outside = self.root.parent / "sentinel"
        outside.write_text("untouched")
        (self.root / "run").mkdir()
        os.link(outside, self.root / "run/eula.txt")
        self.assertEqual(self.release()["test"]["reason"], "UNSAFE")
        with patch.object(smoke, "run_logged") as runner, self.assertRaises(StateError):
            smoke.run_client(self.store, self.pid, grant)
        runner.assert_not_called()
        self.assertEqual(outside.read_text(), "untouched")

    def test_junction_or_symlink_in_run_parent_is_not_followed(self):
        synthetic_build(self.store, self.pid, warm=True)
        grant = self.grant(smoke.request_client)
        real_stat = Path.lstat
        for mode, flags in ((stat.S_IFDIR, stat.FILE_ATTRIBUTE_REPARSE_POINT), (stat.S_IFLNK, 0)):
            def linked(path):
                if path == self.root / "run":
                    return Mock(st_mode=mode, st_file_attributes=flags)
                return real_stat(path)
            with patch.object(Path, "lstat", linked), patch.object(smoke, "run_logged") as runner:
                self.assertEqual(self.release()["test"]["reason"], "UNSAFE")
                with self.assertRaisesRegex(StateError, "Unsafe link"):
                    smoke.run_client(self.store, self.pid, grant)
                runner.assert_not_called()

    def test_unknown_process_outcome_requires_explicit_recovery_and_new_grants(self):
        grant = self.grant()
        with self.assertRaises(StateError), execution(self.store, self.pid, "test") as active:
            active.run(lambda *a, **kw: {"exit_code": None}, [])
        self.assertTrue(self.release()["recovery"])
        with self.assertRaises(StateError):
            reconcile_execution(self.store, self.pid, confirmed_stopped=False)
        reconcile_execution(self.store, self.pid, confirmed_stopped=True)
        self.assertFalse(self.release()["recovery"])
        self.assertEqual(self.store.approvals(self.pid)[0]["state"], "DENIED")

    def test_timeout_and_failed_tree_cleanup_require_reconciliation_even_when_wrapper_exits(self):
        for run, options in ((broker.run_logged, {}), (broker.run_watch, {"ready": re.compile("Ready")})):
            with self.subTest(runner=run.__name__):
                proc = Mock(pid=12345, returncode=1)
                proc.wait.side_effect = [subprocess.TimeoutExpired(["fake"], 0), 1]
                proc.poll.return_value = None if options else 1
                stop = (patch.object(broker.subprocess, "run", return_value=Mock(returncode=1)) if os.name == "nt"
                        else patch.object(broker.os, "killpg", side_effect=OSError("unconfirmed")))
                with patch.object(broker.subprocess, "Popen", return_value=proc), stop as kill:
                    with self.assertRaisesRegex(StateError, "not confirmed"), execution(self.store, self.pid, "test") as active:
                        active.run(run, ["fake"], log=self.root / "timeout.log", cwd=self.root, timeout=0, **options)
                kill.assert_called_once()
                proc.kill.assert_called_once()
                self.assertTrue(self.release()["recovery"])
                with patch("mod_orchestra.execution._alive", return_value=True), self.assertRaises(StateError):
                    reconcile_execution(self.store, self.pid, confirmed_stopped=True)
                with patch("mod_orchestra.execution._alive", return_value=False):
                    reconcile_execution(self.store, self.pid, confirmed_stopped=True)
