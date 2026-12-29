"""No game, network, or Gradle. Exercise the reviewed client recovery using recording doubles."""
import json
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import activity, build, game_assets, smoke, workflow
from mod_orchestra.state import StateError, Store
from release_fixture import KEYS, LIBRARIES, fake_jdk, library_path, seed_game_files, synthetic_build, synthetic_jar


MISSING = "> Task :downloadAssets FAILED\nExecution failed for task ':downloadAssets'.\n"
RUNTIME = """> Task :downloadAssets
> Task :configureClientLaunch
> Task :runClient FAILED

FAILURE: Build failed with an exception.

* What went wrong:
Execution failed for task ':runClient' (registered by plugin 'fabric-loom').
> Could not resolve all files for configuration ':runtimeClasspath'.
   > Could not resolve net.fabricmc:dev-launch-injector:0.2.1+build.8.
      > No cached version of net.fabricmc:dev-launch-injector:0.2.1+build.8 available for offline mode.
   > Could not resolve net.fabricmc:fabric-log4j-util:1.0.2.
      > No cached version of net.fabricmc:fabric-log4j-util:1.0.2 available for offline mode.
"""
LOADED = "Loading 2 mods\n - pearl 1.0.0\n"
READY = LOADED + "[Render thread/INFO] (Minecraft) Sound engine started\n"


MARKERS = "".join(f"BLOCKMINION_RUNTIME {name} {KEYS[name]}\n" for name in LIBRARIES)
PREPARED = "> Task :downloadAssets\n" + MARKERS + "BUILD SUCCESSFUL in 1s\n"


def fake_run(text, code=0, *, killed=False):
    def run(cmd, *, log, **kwargs):
        if text == PREPARED:
            seed_game_files(kwargs["cwd"])
        log.write_text(text, encoding="utf8")
        return {"exit_code": code, "duration_s": 3, "killed": killed}
    return run


class LongCachePaths(unittest.TestCase):
    def test_cache_path_preserves_identity_and_handles_network_shares(self):
        if os.name != "nt":
            self.assertEqual(game_assets._cache_root(Path("/project")), Path("/project"))
            return
        for source, expected in [(r"C:\project", r"\\?\C:\project"),
                                 (r"\\server\share\project", r"\\?\UNC\server\share\project")]:
            path = game_assets._cache_root(Path(source))
            self.assertEqual(path, Path(expected))
            self.assertEqual(game_assets._cache_root(path), path)

    def test_preflight_and_preparation_validate_deep_cache_entries(self):
        # Exercise both a long JAR name and a tree with directories beyond MAX_PATH.
        for length in (269, 390):
            with self.subTest(length=length):
                base = Path(self.enterContext(tempfile.TemporaryDirectory()))
                name = "dev-launch-injector"
                padding = length - len(str(library_path(base, name))) - 1
                root = base / ("x" * max(1, padding))
                self.assertGreaterEqual(len(str(library_path(root, name))), length)
                # Seed independently of the code under test, even on Windows without long paths enabled.
                storage = Path("\\\\?\\" + str(root)) if os.name == "nt" else root
                storage.mkdir()
                self.addCleanup(workflow.rmtree_long, root)
                for script in ("gradle.properties", "settings.gradle", "build.gradle"):
                    (storage / script).touch()
                seed_game_files(storage)

                def status(fresh):
                    return game_assets._preflight(root, 1, "test", fresh=fresh)["phase"]

                game_assets._check_cache(root)
                self.assertTrue(game_assets._materialized(root))
                self.assertTrue(game_assets._runtime_materialized(root, MARKERS))
                self.assertEqual(status(False), "idle")
                self.assertEqual(status(True), "idle")

                jar = library_path(storage, name)
                data = jar.read_bytes()
                jar.write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
                self.assertEqual(status(False), "assets_required")
                self.assertFalse(game_assets._runtime_materialized(root, MARKERS))
                jar.unlink()
                self.assertEqual(status(True), "assets_required")
                other = storage / "other.jar"
                other.write_bytes(data)
                os.link(other, jar)
                self.assertEqual(status(True), "blocked")
                with self.assertRaises(StateError):
                    game_assets._check_cache(root)


class GameAssets(unittest.TestCase):
    pid = "pearl"

    def setUp(self):
        self.java = self.enterContext(fake_jdk())
        base = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.store = Store(base / "test.sqlite")
        self.enterContext(patch.object(workflow, "PROJECTS", base / "projects"))
        self.enterContext(patch("mod_orchestra.redact.PROJECTS", base / "projects"))
        project = workflow.new_project(self.store, name="Pearl", mod_id=self.pid, package="local.pearl", idea="items: gem")
        self.root = Path(project["root"])
        workflow.approve_spec(self.store, self.pid)
        workflow.generate_project(self.store, self.pid)
        synthetic_build(self.store, self.pid)
        self.release = build.release_state(self.store, self.pid)
        self.selection = {k: self.release[k] for k in ("version", "revision")}
        self.no_build = self.enterContext(patch.object(build, "run_logged", side_effect=AssertionError("unexpected build")))
        self.client = self.enterContext(patch.object(smoke, "run_logged", side_effect=fake_run(MISSING, 1)))
        self.prepare = self.enterContext(patch.object(game_assets, "run_logged", side_effect=fake_run(PREPARED)))

    def phase(self):
        return build.release_state(self.store, self.pid)["client"]["phase"]

    def play(self):
        # Even a warm cache can fail offline (for example, lost Gradle metadata).
        seed_game_files(self.root)
        request = smoke.request_client(self.store, self.pid, **self.selection)
        self.store.decide_approval(request["id"], True)
        return smoke.run_client(self.store, self.pid, request["id"])

    def request(self):
        return game_assets.request_assets(self.store, self.pid, **self.selection)["id"]

    def grant(self):
        request = self.request()
        self.store.decide_approval(request, True, network=True)
        return request

    def run_assets(self, grant):
        return game_assets.prepare_assets(self.store, self.pid, grant)

    def legacy_failure(self):
        result = self.play()
        self.assertEqual(result["status"], "CLIENT_FAILED")
        self.assertEqual(result["reason"], "DOWNLOAD_ASSETS")
        event = self.store.events_of(self.pid, "CLIENT_RUN")[-1]
        payload = event["payload"]
        self.assertIn("<projects>", payload["log"])
        payload.pop("reason")
        with self.store.tx() as con:
            con.execute("UPDATE events SET payload_json=? WHERE id=?", (json.dumps(payload), event["id"]))
        self.assertEqual(self.phase(), "assets_required")
        return result

    def test_legacy_matching_launch_recovers_once_without_rebuild_or_game(self):
        seed_game_files(self.root)
        self.assertEqual(self.phase(), "idle")
        with self.assertRaises(StateError):
            self.request()
        self.legacy_failure()
        request = self.request()
        self.assertEqual(self.request(), request)
        self.assertEqual(self.phase(), "assets_required")
        self.prepare.assert_not_called()
        with self.assertRaises(StateError):
            self.store.decide_approval(request, True)
        with self.assertRaises(StateError):
            self.run_assets(request)
        self.store.decide_approval(request, True, network=True)
        with self.assertRaises(StateError):
            smoke.run_client(self.store, self.pid, request)
        self.assertEqual(self.run_assets(request)["status"], "ASSETS_READY")
        self.assertEqual(self.phase(), "idle")
        self.prepare.assert_called_once()
        args, kwargs = self.prepare.call_args
        cmd = args[0]
        self.assertEqual(kwargs["cwd"], self.root)
        self.assertEqual(kwargs["env"]["GRADLE_USER_HOME"], str(self.root / ".gradle/blockminion-home"))
        self.assertEqual(cmd[0], str(self.root / ("gradlew.bat" if os.name == "nt" else "gradlew")))
        self.assertEqual(cmd[-1], ":downloadAssets")
        self.assertFalse({"runClient", "--offline", "build", "runServer"}.intersection(cmd))
        self.assertEqual(Path(cmd[cmd.index("--init-script") + 1]).read_text(), game_assets._GUARD)
        self.assertIn("graph.allTasks.size() != 1", game_assets._GUARD)
        self.assertIn("https://resources.download.minecraft.net/", game_assets._GUARD)
        self.assertEqual(build.release_state(self.store, self.pid)["revision"], self.selection["revision"])
        self.no_build.assert_not_called()
        self.client.assert_called_once()
        with self.assertRaises(StateError):
            self.run_assets(request)
        with self.assertRaises(StateError):
            self.request()
        self.client.side_effect = fake_run(READY)
        self.assertEqual(self.play()["status"], "CLIENT_CLOSED")
        self.assertIn("--offline", self.client.call_args.args[0])
        self.assertEqual([e["level"] for e in self.store.evidence(self.pid)].count("BUILD_PASS"), 1)

    def test_cold_build_prepares_before_first_launch_with_independent_consent(self):
        anchor = self.store.events_of(self.pid, "BUILD_RESULT")[-1]["id"]
        self.assertEqual(self.release["client"], {"phase": "assets_required", "reason": "GAME_FILES_MISSING", "attempt": anchor})
        with self.assertRaisesRegex(StateError, "Prepare Minecraft"):
            smoke.request_client(self.store, self.pid, **self.selection)
        request = self.request()
        with self.assertRaises(StateError):
            self.run_assets(request)
        self.store.decide_approval(request, True, network=True)
        self.assertEqual(self.run_assets(request)["status"], "ASSETS_READY")
        self.assertEqual(self.phase(), "idle")
        self.prepare.assert_called_once()
        self.client.assert_not_called()
        self.no_build.assert_not_called()
        self.assertFalse(self.store.events_of(self.pid, "LAUNCH_ATTEMPT"))

    def test_local_preflight_survives_an_unrelated_client_failure(self):
        self.client.side_effect = fake_run("unrelated crash", 1)
        self.play()
        self.assertEqual(self.phase(), "failed")
        library_path(self.root, "dev-launch-injector").unlink()
        self.assertEqual(self.phase(), "assets_required")
        self.assertEqual(self.run_assets(self.grant())["status"], "ASSETS_READY")
        self.assertEqual(self.phase(), "idle")
        self.client.assert_called_once()

    def test_partial_cache_rechecks_when_requesting_and_spending_approvals(self):
        seed_game_files(self.root)
        # Windows can report the bucket's creation time on the first scan and
        # the last object write on the next. Both polls need one stable signature.
        bucket = self.root / game_assets._ASSETS / "objects/aa"
        os.utime(bucket, (1_700_000_000, 1_700_000_000))
        clock = self.enterContext(patch.object(game_assets, "time"))
        clock.monotonic.return_value = 1
        with patch.object(game_assets, "_materialized", wraps=game_assets._materialized) as inspect:
            self.assertEqual(self.phase(), "idle")
            self.assertEqual(self.phase(), "idle")
            inspect.assert_called_once()
        grant = smoke.request_client(self.store, self.pid, **self.selection)["id"]
        self.store.decide_approval(grant, True)
        obj = bucket / ("a" * 40)
        obj.write_bytes(b"")
        with self.assertRaisesRegex(StateError, "Prepare Minecraft"):
            smoke.run_client(self.store, self.pid, grant)
        self.client.assert_not_called()
        self.assertEqual(self.phase(), "assets_required")
        obj.unlink()
        self.assertEqual(self.phase(), "assets_required")
        pending = self.grant()
        seed_game_files(self.root)
        with self.assertRaises(StateError):
            self.run_assets(pending)
        self.prepare.assert_not_called()

    def test_unsafe_cache_disables_game_but_keeps_package_available(self):
        seed_game_files(self.root)
        obj = self.root / game_assets._ASSETS / "objects/aa" / ("a" * 40)
        obj.unlink()
        os.link(self.java, obj)
        release = build.release_state(self.store, self.pid)
        self.assertEqual(release["test"], {"enabled": False, "reason": "UNSAFE"})
        self.assertTrue(release["package"]["enabled"])
        with self.assertRaises(StateError):
            self.request()
        self.prepare.assert_not_called()

    def test_missing_fabric_runtime_recovers_historical_generic_failure_with_fresh_review(self):
        self.client.side_effect = fake_run(RUNTIME, 1)
        result = self.play()
        self.assertEqual(result["reason"], "DOWNLOAD_RUNTIME")
        event = self.store.events_of(self.pid, "CLIENT_RUN")[-1]
        for old in ({"reason": "CLIENT_FAILED"}, {}):
            payload = dict(event["payload"])
            payload.pop("reason")
            payload.update(old)
            with self.store.tx() as con:
                con.execute("UPDATE events SET payload_json=? WHERE id=?", (json.dumps(payload), event["id"]))
            state = build.release_state(self.store, self.pid)["client"]
            self.assertEqual((state["phase"], state["reason"]), ("assets_required", "DOWNLOAD_RUNTIME"))
        with patch.object(game_assets, "_GUARD", "previous asset-only guard"):
            stale = self.grant()
        with self.assertRaises(StateError):
            self.run_assets(stale)
        self.prepare.assert_not_called()
        request = game_assets.request_assets(self.store, self.pid, **self.selection)
        for name, version in LIBRARIES.items():
            self.assertIn(name, request["description"])
            self.assertIn(version, request["description"])
        self.assertIn("runtimeClasspath", game_assets._GUARD)
        self.assertIn("componentFilter", game_assets._GUARD)
        self.assertEqual(self.run_assets(self.grant())["status"], "ASSETS_READY")
        self.assertEqual(self.phase(), "idle")
        self.prepare.assert_called_once()
        self.client.assert_called_once()
        self.no_build.assert_not_called()

    def test_runtime_recovery_excludes_unrelated_errors_and_loaded_clients(self):
        for text in (LOADED + RUNTIME, RUNTIME.replace("runtimeClasspath", "compileClasspath"),
                     RUNTIME.replace("net.fabricmc:", "unreviewed:"), RUNTIME.replace("runClient", "runServer"),
                     RUNTIME.replace("available for offline mode", "in cache")):
            self.client.side_effect = fake_run(text, 1)
            self.assertEqual(self.play()["reason"], "CLIENT_FAILED")
            self.assertEqual(self.phase(), "failed")
            with self.assertRaises(StateError):
                self.request()
        self.prepare.assert_not_called()

    def test_preparation_requires_both_resolved_runtime_jars_in_cache(self):
        self.play()
        def incomplete(*args, **kwargs):
            result = fake_run(PREPARED)(*args, **kwargs)
            jar = library_path(self.root, "fabric-log4j-util")
            if problem == "missing":
                jar.unlink()
            elif problem == "corrupt":
                jar.write_bytes(b"not a jar")
            elif problem == "replaced":
                # Valid ZIP structure, nonempty class, different bytes under the original cache key.
                jar.write_bytes(synthetic_jar("replaced"))
            elif problem == "wrong file":
                kwargs["log"].write_text(PREPARED.replace(KEYS["fabric-log4j-util"], "e"*40))
            else:
                kwargs["log"].write_text(PREPARED.replace(MARKERS, ""))
            return result
        self.prepare.side_effect = incomplete
        for problem in ("missing", "corrupt", "wrong file", "no markers", "replaced"):
            with self.subTest(problem=problem):
                result = self.run_assets(self.grant())
                self.assertEqual(result["reason"], "RUNTIME_FAILED")
                self.assertEqual(self.phase(), "assets_required")
        self.client.assert_called_once()

    def test_runtime_alias_blocked_before_consuming_grant(self):
        self.play()
        grant = self.grant()
        jar = library_path(self.root, "dev-launch-injector")
        jar.unlink()
        os.link(self.java, jar)
        with self.assertRaises(StateError):
            self.run_assets(grant)
        self.prepare.assert_not_called()

    def test_inconclusive_or_mismatched_historical_evidence_never_suggests_online_approval(self):
        result = self.legacy_failure()
        log = Path(result["log"])
        log.write_text("unrelated crash\n")
        self.assertEqual(self.phase(), "failed")
        log.write_text(MISSING)
        self.assertEqual(self.phase(), "assets_required")
        with self.store.tx() as con:
            con.execute("UPDATE approvals SET digest='wrong' WHERE kind='run_minecraft_client'")
        self.assertEqual(self.phase(), "failed")
        with self.assertRaises(StateError):
            self.request()
        self.prepare.assert_not_called()

    def test_no_false_success_for_other_crashes_timeouts_and_early_exit(self):
        for text, code, killed, expected in [("offline", 1, False, "CLIENT_FAILED"),
                                             (READY + MISSING, 1, False, "CLIENT_FAILED"),
                                             (READY, 0, True, "CLIENT_TIMEOUT"),
                                             (LOADED, 0, False, "CLIENT_EARLY_EXIT")]:
            self.client.side_effect = fake_run(text, code, killed=killed)
            result = self.play()
            self.assertEqual(result["reason"], expected)
            self.assertEqual(self.phase(), "failed")
            with self.assertRaises(StateError):
                self.request()
            finished = activity.finished_entry(self.store, self.pid, {"job": "run-client", "started": 0, "result": result})
            self.assertEqual((finished["state"], finished["reason"]), ("failed", expected))
        self.prepare.assert_not_called()

    def test_failed_preparation_requires_fresh_grant_and_does_not_launch(self):
        self.play()
        (self.root / game_assets._INDEX).unlink()
        for runner in (fake_run("", 0), fake_run(PREPARED + "\n", 0), fake_run("error", 1), fake_run("", 1, killed=True)):
            grant = self.grant()
            self.prepare.side_effect = runner
            result = self.run_assets(grant)
            self.assertEqual(result["status"], "ASSETS_FAILED")
            self.assertEqual(self.phase(), "assets_required")
            entry = activity.finished_entry(self.store, self.pid, {"job": "prepare-assets", "started": 0, "result": result})
            self.assertEqual(entry["state"], "failed")
            with self.assertRaises(StateError):
                self.run_assets(grant)
        self.client.assert_called_once()

    def test_concurrent_grants_denial_expiry_and_artifact_change(self):
        self.play()
        denied = self.request()
        self.store.decide_approval(denied, False)
        with self.assertRaises(StateError):
            self.run_assets(denied)
        expired = self.grant()
        with self.store.tx() as con:
            con.execute("UPDATE approvals SET expires_at=0 WHERE id=?", (expired,))
        with self.assertRaises(StateError):
            self.run_assets(expired)
        with self.assertRaises(StateError):
            game_assets.request_assets(self.store, self.pid, version="1.0.0", revision="stale")
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = list(pool.map(lambda _: self.request(), range(2)))
        self.assertEqual(first, second)
        self.store.decide_approval(first, True, network=True)
        (self.root / "build/libs/pearl-1.0.0.jar").write_bytes(b"changed")
        with self.assertRaises(StateError):
            self.run_assets(first)
        self.prepare.assert_not_called()

    def test_cache_alias_rejected_without_execution(self):
        self.play()
        grant = self.grant()
        link = self.root / ".gradle/blockminion-home/caches/fabric-loom/assets/indexes/unsafe.json"
        os.link(self.java, link)
        with self.assertRaises(StateError):
            self.run_assets(grant)
        self.prepare.assert_not_called()

    def test_proxy_settings_never_reach_online_preparation(self):
        proxies = {"HTTP_PROXY": "http://proxy.invalid:1", "https_proxy": "http://proxy.invalid:2",
                   "NO_PROXY": "example.invalid", "ORG_GRADLE_PROJECT_loom_resources_base": "https://invalid.invalid/",
                   "GRADLE_OPTS": "-Dorg.gradle.daemon.registry.base=elsewhere"}
        # Install the synthetic environment before review. A later change to
        # reviewed Gradle inputs would already invalidate this release.
        with patch.dict(os.environ, proxies), patch.object(build, "run_logged"):
            synthetic_build(self.store, self.pid)
            self.selection["revision"] = build.release_state(self.store, self.pid)["revision"]
            self.play()
            self.assertEqual(self.run_assets(self.grant())["status"], "ASSETS_READY")
            env = self.prepare.call_args.kwargs["env"]
            self.assertFalse(any(k.lower().endswith("_proxy") for k in env))
            self.assertFalse(set(proxies).intersection(env))
            self.assertEqual(env["GRADLE_USER_HOME"], str(self.root / ".gradle/blockminion-home"))

    def test_aliased_daemon_registry_revokes_preflight_without_spending_grant(self):
        self.play()
        registry = self.root / ".gradle/blockminion-home/daemon" / build.PROFILE["gradle"] / "registry.bin"
        registry.parent.mkdir(parents=True)
        registry.write_bytes(b"existing synthetic registry")
        grant = self.grant()
        registry.unlink()
        other = self.root.parent / "unrelated.bin"
        other.write_bytes(b"must not change")
        os.link(other, registry)
        approval = next(a for a in self.store.approvals(self.pid) if a["id"] == grant)
        self.assertFalse(build.approval_current(self.store, self.pid, approval))
        with self.assertRaises(StateError):
            self.run_assets(grant)
        self.prepare.assert_not_called()
        self.assertEqual(other.read_bytes(), b"must not change")
        self.assertEqual(next(a["state"] for a in self.store.approvals(self.pid) if a["id"] == grant), "GRANTED")

    def test_progress_requires_render_marker_and_isolated_current_log(self):
        entered, leave = threading.Event(), threading.Event()
        def running(*args, log, **kwargs):
            log.write_text(LOADED)
            entered.set()
            self.assertTrue(leave.wait(10))
            return fake_run(READY)(*args, log=log, **kwargs)
        self.client.side_effect = running
        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(self.play)
            try:
                self.assertTrue(entered.wait(10))
                self.assertEqual(self.phase(), "starting")
                self.client.call_args.kwargs["log"].write_text(READY)
                self.assertEqual(self.phase(), "running")
            finally:
                leave.set()
            self.assertEqual(job.result()["status"], "CLIENT_CLOSED")
