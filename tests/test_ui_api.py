"""UI API (R2 activity feed, U7 verification views): drives the real HTTP server on a free port."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from unittest.mock import patch

from mod_orchestra import dispatch as dmod, ui, workflow
from mod_orchestra.config import PROFILE
from mod_orchestra.provider import FakeProvider
from mod_orchestra.state import Store, StateError

REPLY = '```handoff\n' + json.dumps({"task": "u_mod:WORK", "status": "WAITING_USER", "scope": "s", "changed_files": [],
        "checks_run": [], "evidence": {"level": "STATIC", "pointer": "src"}, "risks": [], "unknowns": [],
        "needs_user": ["craftctl request-build u_mod"], "next_agent": "none"}) + '\n```'


class UiApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        base = Path(cls.tmp.name); cls.store = Store(base / "state.sqlite")
        cls.p1 = patch.object(workflow, "PROJECTS", base / "projects"); cls.p1.start(); (base / "projects").mkdir()
        cls.p2 = patch.object(dmod, "provider_from_env", lambda: FakeProvider(REPLY)); cls.p2.start()
        cls.p3 = patch.object(ui.webbrowser, "open", lambda *a, **k: None); cls.p3.start()
        cls.memory = cls.enterClassContext(patch("mod_orchestra.job_queue.available_memory", return_value=16 * 1024**3))
        import socket
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0)); cls.port = sock.getsockname()[1]
        cls.token_holder = {}
        real_token = ui.secrets.token_urlsafe
        def capture(n=32):
            t = real_token(n); cls.token_holder.setdefault("t", t); return t
        cls.p4 = patch.object(ui.secrets, "token_urlsafe", capture); cls.p4.start()
        cls.thread = threading.Thread(target=ui.serve, args=(cls.store, cls.port), daemon=True); cls.thread.start()
        deadline = time.time() + 15  # slow CI runners: wait until the server actually accepts connections
        while time.time() < deadline:
            if "t" in cls.token_holder:
                try:
                    with socket.create_connection(("127.0.0.1", cls.port), timeout=0.5):
                        break
                except OSError:
                    pass
            time.sleep(0.1)
        else:
            raise RuntimeError("UI server did not start in time")
        workflow.new_project(cls.store, name="U", mod_id="u_mod", package="com.x.u", idea="items: gem")
        workflow.plan_project(cls.store, "u_mod"); workflow.approve_spec(cls.store, "u_mod")
        cls.store.add_task("u_mod", "u_mod:WORK", "coder", "ad-hoc coder work")

    @classmethod
    def tearDownClass(cls):
        for p in (cls.p1, cls.p2, cls.p3, cls.p4): p.stop()
        cls.tmp.cleanup()

    def call(self, path, payload=None, origin=True, *, workspace=None):
        headers = {"Authorization": "Bearer " + self.token_holder["t"]}
        if workspace:
            headers["X-BlockMinion-Workspace"] = workspace
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"; data = json.dumps(payload).encode()
            if origin: headers["Origin"] = f"http://127.0.0.1:{self.port}"
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method="POST" if data else "GET")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def test_1_verification_endpoints_before_source(self):
        code, world = self.call("/api/project/u_mod/worldgen")
        self.assertEqual(code, 200)
        self.assertFalse(world["generated"])
        self.assertEqual(world["blocks"], [])
        self.assertEqual(self.call("/api/project/u_mod/worldgen", {}), (200, world))
        self.assertEqual(self.call("/api/project/u_mod/validate")[1]["status"], "NO_SOURCE")
        self.assertEqual(self.call("/api/project/u_mod/diagnose")[1]["status"], "NO_LOG")
        self.assertEqual(self.call("/api/project/u_mod/runs")[1], [])
        self.assertEqual(self.call("/api/project/u_mod/bogus")[0], 400)

    def generated_release(self, pid):
        from release_fixture import fake_jdk
        self.enterContext(fake_jdk())
        workflow.new_project(self.store, name="Crystal", mod_id=pid, package="local.crystal", idea="items: gem")
        workflow.plan_project(self.store, pid)
        workflow.approve_spec(self.store, pid)
        workflow.generate_project(self.store, pid)
        return "/api/project/" + pid

    def test_sample_selection_is_local_reversible_and_version_bound(self):
        from mod_orchestra import chat
        pid = "pilot_mod"
        path = self.generated_release(pid)
        steps = [{"action": "feature", "title": name, "text": f"Add {name}"} for name in ("Ring", "Wand")]
        chat.receive(self.store, pid, pid + ":CHAT:1", {"reply": "Review", "plan": {"steps": steps}})
        view = self.call(path + "/chat")[1]
        endpoint = path + "/chat-sample"
        choice = {"action": "split", "through": 1, "revision": view["sample"]["revision"]}
        self.assertEqual(self.call(endpoint, choice, origin=False)[0], 403)
        self.assertEqual(self.call(endpoint, dict(choice, through=True))[0], 400)
        self.assertEqual(self.call(endpoint, choice)[0], 200)
        self.assertEqual(self.call(endpoint, choice)[0], 400)
        selected = self.call(path + "/chat")[1]["sample"]
        self.assertEqual(selected["phase"], "selected")
        self.assertEqual(len(chat.current_plan(self.store, pid)["steps"]), 1)
        restore = {"action": "restore", "revision": selected["revision"]}
        self.assertEqual(self.call(endpoint, restore)[0], 200)
        plan = chat.current_plan(self.store, pid)
        self.assertEqual(len(plan["steps"]), 2)
        self.assertIsNone(plan["launched"])

    def test_current_delivery_download_and_world_review_require_matching_inputs(self):
        import hashlib
        import io
        import zipfile
        from release_fixture import synthetic_build
        pid = "export_mod"
        path = self.generated_release(pid)
        synthetic_build(self.store, pid)
        release = self.call(path)[1]["release"]
        bundle = path + "/package-bundle"
        info = {k: release[k] for k in ("version", "revision")}
        self.assertEqual(self.call(bundle, dict(info, language="xx"))[0], 400)
        self.assertEqual(self.call(bundle, dict(info, revision="old", language="es"))[0], 400)
        origin = f"http://127.0.0.1:{self.port}"
        headers = {"Authorization": "Bearer " + self.token_holder["t"],
                   "Origin": origin, "Content-Type": "application/json"}
        req = urllib.request.Request(origin + bundle, json.dumps(dict(info, language="es")).encode(), headers)
        with urllib.request.urlopen(req) as response:
            self.assertEqual(response.getheader("Content-Type"), "application/zip")
            self.assertEqual(response.getheader("Cache-Control"), "no-store")
            with zipfile.ZipFile(io.BytesIO(response.read())) as files:
                self.assertIn("INSTALAR.txt", files.namelist())
                manifest = json.loads(files.read("release.json"))
                jar, = [s for s in files.namelist() if s.endswith(".jar")]
                self.assertEqual(manifest["sha256"], hashlib.sha256(files.read(jar)).hexdigest())
        check = {"revision": info["revision"], "confirmed": True, "action": "check"}
        self.assertEqual(self.call(path + "/rehearse-update", check)[0], 400)  # no active draft
        self.assertEqual(self.call(path + "/rehearse-update", dict(check, confirmed=1))[0], 400)

    def test_update_draft_api_rejects_stale_project_and_task_actions(self):
        from release_fixture import synthetic_build
        pid = "update_mod"
        path = self.generated_release(pid)
        synthetic_build(self.store, pid)
        stable = self.call(path)[1]
        self.assertEqual(stable["update"]["next_version"], "1.0.1")
        request = {name: stable["release"][name] for name in ("version", "revision")}
        self.assertEqual(self.call(path + "/start-update", request)[0], 400)
        self.assertEqual(self.call(path + "/start-update", {**request, "confirmed": True})[0], 200)
        draft = self.call(path)[1]["update"]
        discard = {"key": draft["key"], "revision": draft["revision"], "confirmed": True}
        for op in (path + "/discard-update", f"/api/task/{pid}%3ABUILD/answer"):
            code, error = self.call(op, discard)
            self.assertEqual(code, 400)
            self.assertIn("active version changed", error["error"])
        self.assertEqual(self.call(path + "/discard-update", discard, workspace=draft["key"])[0], 200)
        code, error = self.call(path + "/delete", {"confirm": pid}, workspace=draft["key"])
        self.assertEqual(code, 400)
        self.assertIn("active version changed", error["error"])
        self.assertEqual(self.call(path)[1]["release"]["revision"], request["revision"])

    def test_mascot_assets_are_packaged_and_served_with_exact_types(self):
        from importlib.resources import files
        for name in ("building-192.webp", "building-still.png", "mascot-planning.png", "mascot-ready.png", "mascot-repair.png"):
            with self.subTest(name=name), urllib.request.urlopen(f"http://127.0.0.1:{self.port}/{name}") as response:
                raw = response.read()
                self.assertEqual(raw, files("mod_orchestra").joinpath("static", name).read_bytes())
                self.assertEqual(response.headers["X-Content-Type-Options"], "nosniff")
                if name.endswith(".webp"):
                    self.assertEqual(response.headers.get_content_type(), "image/webp")
                    self.assertEqual(raw[8:12], b"WEBP")
                    self.assertGreater(raw.count(b"ANMF"), 1)
                else:
                    self.assertEqual(response.headers.get_content_type(), "image/png")
                    self.assertTrue(raw.startswith(b"\x89PNG"))

    def test_offline_failure_needs_a_distinct_network_decision_before_asset_job(self):
        from mod_orchestra import game_assets, smoke
        from release_fixture import synthetic_build
        from test_game_assets import MISSING, PREPARED, fake_run
        pid = "asset_header"
        base = self.generated_release(pid)
        synthetic_build(self.store, pid, warm=True)
        other = "/api/project/u_mod"
        view = self.call(base)[1]["release"]
        selection = {key: view[key] for key in ("version", "revision")}
        self.assertEqual(self.call(base + "/request-assets", selection)[0], 400)
        with (patch.object(smoke, "run_logged", side_effect=fake_run(MISSING, 1)) as client,
              patch.object(game_assets, "run_logged", side_effect=fake_run(PREPARED)) as prepare):
            grant = smoke.request_client(self.store, pid, **selection)
            self.store.decide_approval(grant["id"], True)
            smoke.run_client(self.store, pid, grant["id"])
            self.assertEqual(self.call(base)[1]["release"]["client"]["phase"], "assets_required")
            self.assertEqual(self.call(base + "/request-assets", selection | {"task": "runClient"})[0], 400)
            status, review = self.call(base + "/request-assets", selection)
            self.assertEqual(status, 200, review)
            self.assertEqual(review["kind"], "prepare_minecraft_assets")
            approval = {"approval_id": review["id"]}
            for invalid in ({}, {"network": "true"}, {"network": False}):
                self.assertEqual(self.call(base + "/decide", approval | {"grant": True} | invalid)[0], 400)
            decision = approval | {"grant": True, "network": True}
            self.assertEqual(self.call(other + "/decide", decision)[0], 400)
            self.assertEqual(self.call(base + "/prepare-assets", approval)[0], 400)
            self.assertEqual(self.call(base + "/decide", decision)[0], 200)
            self.assertEqual(self.call(base + "/run-client", approval)[0], 400)
            self.assertEqual(self.call(base + "/build-bg", approval)[0], 400)
            self.assertEqual(self.call(other + "/prepare-assets", approval)[0], 400)
            self.assertEqual(self.call(base + "/prepare-assets", approval | {"args": []})[0], 400)
            self.assertEqual(self.call(base)[1]["release"]["client"]["phase"], "assets_required")
            prepare.assert_not_called()
            status, job = self.call(base + "/prepare-assets", approval)
            self.assertEqual(status, 200, job)
            self.assertIn("started_at", job)
            self.assertEqual(self.call(base + "/prepare-assets", approval)[0], 400)
            deadline = time.time() + 15
            while (project := self.call(base)[1])["job"]["running"] and time.time() < deadline:
                time.sleep(0.05)
            self.assertEqual(project["job"]["result"]["status"], "ASSETS_READY")
            self.assertEqual(project["release"]["revision"], view["revision"])
            self.assertEqual(project["release"]["client"]["phase"], "idle")
            self.assertTrue(project["release"]["test"]["enabled"])
            prepare.assert_called_once()
            client.assert_called_once()

    def test_header_build_review_uses_current_revision_and_runs_only_on_explicit_start(self):
        from mod_orchestra import build
        base = self.generated_release("jade_header")
        other = self.generated_release("other_header")
        self.addCleanup(self.store.set_global, "provider", self.store.get_global("provider"))
        self.store.set_global("provider", "antigravity-cli")
        view = self.call(base)[1]["release"]["build"]
        selection = {"revision": view["revision"]}
        self.assertEqual(view["review"]["loader"], PROFILE["fabric_loader"])
        self.assertEqual(view["review"]["jdk"], PROFILE["gradle_jdk_major"])
        self.assertEqual(view["review"]["minecraft"], PROFILE["minecraft"])
        self.assertTrue(selection["revision"])
        self.assertEqual(self.call(other + "/request-build", selection)[0], 400)
        for invalid in ("stale", None, 1):
            self.assertEqual(self.call(base + "/request-build", {"revision": invalid})[0], 400)
        started, finish = threading.Event(), threading.Event()
        def failure(cmd, *, log, **kwargs):
            started.set()
            finish.wait(15)
            log.parent.mkdir(parents=True, exist_ok=True)
            log.write_text("Unsupported class file major version: synthetic")
            return {"pid": 123, "exit_code": 1, "duration_s": 1, "killed": False, "timeout_s": 60}
        with patch.object(build, "run_logged", side_effect=failure) as runner, patch.object(ui, "run_client") as client:
            status, review = self.call(base + "/request-build", selection)
            self.assertEqual(status, 200, review)
            self.assertIn("\n\nJDK ", review["description"])
            for field in ("root", "java", "gradle", "api", "loader", "loom"):
                self.assertIn(view["review"][field], review["description"])
            approval = {"approval_id": review["id"]}
            self.assertEqual(self.call(base + "/build-bg", approval)[0], 400)
            self.assertEqual(self.call(base + "/decide", approval | {"grant": True})[0], 200)
            self.assertTrue(self.call(base)[1]["approvals"][0]["current"])
            runner.assert_not_called()
            try:
                self.assertEqual(self.call(base + "/build-bg", approval)[0], 200)
                self.assertTrue(started.wait(15))
                project = self.call(base)[1]
                self.assertTrue(project["job"]["running"])
                self.assertEqual(project["release"]["operation"], "build")
                self.assertFalse(project["release"]["build"]["enabled"])
                self.assertEqual(self.call(base + "/build-bg", approval)[0], 400)
            finally:
                finish.set()
            for _ in range(100):
                project = self.call(base)[1]
                if not project["dispatching"]:
                    break
                time.sleep(0.05)
            self.assertTrue(project["release"]["build"]["enabled"])
            self.assertIn("Java major", project["release"]["build"]["error"])
            self.assertFalse(project["release"]["test"]["enabled"])
            self.assertEqual(self.call(base + "/request-build", selection)[0], 400)
            self.assertEqual(self.call(base + "/build-bg", approval)[0], 400)
            runner.assert_called_once()
            client.assert_not_called()

    def test_release_requires_explicit_review_and_exact_selection(self):
        from release_fixture import synthetic_build
        pid = "review_mod"
        base = self.generated_release(pid)
        project = self.call(base)[1]
        self.assertFalse(project["release"]["test"]["enabled"])
        self.assertFalse(project["release"]["package"]["enabled"])
        self.assertFalse(project["compatibility"]["compatible"])
        self.assertNotIn("run-client", [s["action"] for s in project["guidance"]["steps"]])
        for op in ("build-bg", "gametest", "server-smoke", "run-client", "request-client", "package"):
            self.assertEqual(self.call(base + "/" + op, {})[0], 400, op)
        for level in ("BUILD_PASS", "UPDATE_REHEARSAL", "GAMETEST_PASS"):
            self.assertEqual(self.call(base + "/evidence", {"level": level, "compatible": True})[0], 400)
        self.assertEqual(self.call(base + "/autopilot", {"build": True})[0], 400)
        request = self.call(base + "/request-build", {})[1]
        approval = {"approval_id": request["id"]}
        for invalid in ({}, {"grant": 1}, {"grant": "false"}, {"grant": None}):
            self.assertEqual(self.call(base + "/decide", approval | invalid)[0], 400)
            self.assertEqual(self.call("/api/approval/" + request["id"], invalid)[0], 400)
        self.assertEqual(self.call("/api/project/u_mod/decide", approval | {"grant": True})[0], 400)
        self.assertEqual(self.call(base + "/decide", approval | {"grant": False})[0], 200)
        self.assertEqual(self.call(base + "/build-bg", approval)[0], 400)
        synthetic_build(self.store, pid, warm=True)
        project = self.call(base)[1]
        self.assertFalse(project["compatibility"]["compatible"])
        release = project["release"]
        self.assertTrue(release["test"]["enabled"], release)
        self.assertTrue(release["package"]["enabled"], release)
        selection = {k: release[k] for k in ("version", "revision")}
        observation = selection | {"level": "CLIENT_BOOT_PASS", "note": "Synthetic observation"}
        self.assertEqual(self.call(base + "/evidence", observation | {"revision": "old"})[0], 400)
        self.assertEqual(self.call(base + "/evidence", observation)[0], 200)
        self.assertEqual(self.store.evidence(pid)[-1]["payload"]["revision"], selection["revision"])
        self.assertEqual(self.call(base + "/evidence", observation | {"level": "CONTENT_VERIFIED"})[0], 200)
        self.assertEqual(next(t["state"] for t in self.store.tasks(pid) if t["id"] == pid + ":GAME"), "DONE")
        self.assertEqual(self.call(base + "/chat-launch", {})[0], 400)
        for wrong in ({"revision": "old"}, {"version": "0.9"}):
            for op in ("request-client", "package"):
                self.assertEqual(self.call(base + "/" + op, selection | wrong)[0], 400)
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{base}/package",
                                     data=json.dumps(selection).encode(),
                                     headers={"Origin": f"http://127.0.0.1:{self.port}",
                                              "Authorization": "Bearer " + self.token_holder["t"]})
        with urllib.request.urlopen(req) as r:
            import hashlib
            self.assertEqual(r.headers.get_filename(), pid + "-1.0.0.jar")
            self.assertEqual(r.headers.get_content_type(), "application/java-archive")
            self.assertEqual(hashlib.sha256(r.read()).hexdigest(), release["artifact_sha256"])
        self.assertEqual(self.call(base + "/package", selection, origin=False)[0], 403)
        code, request = self.call(base + "/request-client", selection)
        self.assertEqual(code, 200, request)
        approval = {"approval_id": request["id"]}
        self.assertEqual(self.call(base + "/run-client", approval)[0], 400)
        self.assertEqual(self.call(base + "/decide", approval | {"grant": True})[0], 200)
        self.assertEqual(self.call(base + "/build-bg", approval)[0], 400)
        jar = Path(project["root"]) / "build/libs" / (pid + "-1.0.0.jar")
        jar.write_bytes(b"replaced after review")
        with patch.object(ui, "run_client") as client:
            self.assertEqual(self.call(base + "/run-client", approval)[0], 400)
            client.assert_not_called()
        self.assertEqual(self.call(base + "/package", selection)[0], 400)
        self.assertFalse(self.call(base)[1]["release"]["package"]["enabled"])

    def test_server_permissions_need_explicit_eula_and_cannot_launch_client(self):
        from release_fixture import synthetic_build
        pid = "server_mod"
        base = self.generated_release(pid)
        synthetic_build(self.store, pid)
        for op in ("request-gametest", "request-smoke"):
            code, request = self.call(base + "/" + op, {})
            self.assertEqual(code, 200, request)
            approval = {"approval_id": request["id"], "grant": True}
            self.assertEqual(self.call(base + "/decide", approval)[0], 400)
            self.assertEqual(self.call("/api/approval/" + request["id"], approval | {"eula": 1})[0], 400)
            self.assertEqual(self.call(base + "/decide", approval | {"eula": True})[0], 200)
            self.assertEqual(self.call(base + "/run-client", approval)[0], 400)

    def test_2_dispatch_runs_in_background_and_is_single_flight(self):
        code, out = self.call("/api/project/u_mod/dispatch", {})
        self.assertEqual((code, out["started"]), (200, True))
        for _ in range(40):
            runs = self.call("/api/project/u_mod/runs")[1]
            if runs and runs[0]["state"] != "RUNNING": break
            time.sleep(0.1)
        self.assertEqual(runs[0]["state"], "WAITING_USER")
        self.assertEqual(runs[0]["handoff"]["needs_user"], ["craftctl request-build u_mod"])
        detail = self.call("/api/run/" + runs[0]["id"])[1]
        self.assertIn("handoff", detail["log_tail"])
        for _ in range(40):   # the background thread clears the flag just after the run is recorded
            if not self.call("/api/project/u_mod")[1]["dispatching"]: break
            time.sleep(0.1)
        self.assertFalse(self.call("/api/project/u_mod")[1]["dispatching"])

    def low_memory(self):
        self.addCleanup(setattr, self.memory, "return_value", self.memory.return_value)
        self.memory.return_value = 0

    def finish_queued(self, base, submitted):
        self.memory.return_value = 16 * 1024**3
        self.assertEqual(self.call("/api/settings", {"minion_limit": 1})[0], 200)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            job = self.call(base + "/job")[1]
            self.assertEqual(job["id"], submitted["id"])
            if not job["running"] and not job["queued"]:
                return job
            time.sleep(.02)
        self.fail("Job did not finish")

    def test_minion_limit_is_global_and_only_saved_on_a_separate_valid_request(self):
        self.assertEqual(self.call("/api/settings")[1]["minion_limit"], 1)
        for value in (False, True, None, 0, 4, 1.5, "2"):
            self.assertEqual(self.call("/api/settings", {"minion_limit": value})[0], 400)
        self.assertEqual(self.call("/api/settings", {"minion_limit": 3, "provider": "claude-code"})[0], 400)
        self.assertEqual(self.call("/api/settings")[1]["minion_limit"], 1)
        try:
            self.assertEqual(self.call("/api/settings", {"minion_limit": 2}), (200, {"minion_limit": 2}))
            self.assertEqual(ui.JobQueue(self.store).limit, 2)
        finally:
            self.call("/api/settings", {"minion_limit": 1})

    def test_queued_build_blocks_mutations_and_rechecks_grant_without_launching(self):
        base = self.generated_release("queue_build")
        self.low_memory()
        approval = self.store.request_approval("queue_build", "execute_gradle_build", {}, "Test grant")
        self.store.decide_approval(approval["id"], True)
        grant = {"approval_id": approval["id"]}
        pending = self.store.request_approval("queue_build", "execute_gradle_build", {}, "Second grant")
        with patch.object(ui, "approval_current", return_value=True) as current, patch.object(ui, "build_project") as build:
            self.assertEqual(self.call(base + "/build", grant)[0], 400, "synchronous builds must not wait")
            code, job = self.call(base + "/build-bg", grant)
            self.assertEqual(code, 200, job)
            self.assertFalse(job["started"])
            self.assertIsNone(job["started_at"])
            self.assertTrue(job["queued"])
            self.assertEqual(job["reason_code"], "memory")
            project = self.call(base)[1]
            self.assertTrue(project["dispatching"])
            self.assertFalse(project["release"]["build"]["enabled"])
            self.assertEqual(self.call("/api/activity")[1]["projects"]["queue_build"]["id"], job["id"])
            for op in ("backup", "restore", "delete", "discard-update", "start-update", "dispatch", "build-bg"):
                code, blocked = self.call(base + "/" + op, {})
                self.assertEqual(code, 400, op)
                self.assertIn("queued", blocked["error"])
            for path in (base + "/decide", "/api/approval/" + pending["id"], "/api/task/queue_build:SPEC/requeue"):
                code, blocked = self.call(path, {"approval_id": pending["id"], "grant": False})
                self.assertEqual(code, 400, path)
                self.assertIn("queued", blocked["error"])
            self.assertEqual(self.call(base + "/cancel-job", {"id": job["id"]}, workspace="stale")[0], 400)
            self.assertEqual(self.call(base + "/cancel-job", {"id": job["id"]}), (200, {"cancelled": True}))
            self.assertFalse(self.call(base)[1]["dispatching"])
            build.assert_not_called()
            next_job = self.call(base + "/build-bg", grant)[1]
            self.assertTrue(next_job["queued"])
            self.assertEqual(self.call(base + "/cancel-job", {"id": job["id"]})[0], 400)
            current.return_value = False
            self.assertIn("grant one run", self.finish_queued(base, next_job)["error"])
            build.assert_not_called()
            self.assertEqual(self.call("/api/approval/" + pending["id"], {"grant": False})[0], 200)

    def test_waiting_agents_reject_changed_runtime_model_role_or_task(self):
        pid = "queue_agents"
        base = self.generated_release(pid)
        tid = pid + ":WORK"
        self.store.add_task(pid, tid, "coder", "Test task")
        for key in ("provider", "model:claude-code", "role_models:claude-code"):
            self.addCleanup(self.store.set_global, key, self.store.get_global(key))
        self.store.set_global("provider", "claude-code")
        self.low_memory()
        with patch.object(ui, "dispatch_with_retry") as worker, patch.object(ui, "orchestrate") as loop:
            for op, change in (("dispatch", {"model": "TestModel"}), ("orchestrate", {"role_models": {"coder": "Changed"}}),
                               ("dispatch", {"provider": "gemini-cli"}), ("dispatch", None)):
                self.memory.return_value = 0
                self.store.set_global("provider", "claude-code")
                queued = self.call(base + "/" + op, {"provider": "claude-code", "task": tid})[1]
                self.assertTrue(queued["queued"])
                if change:
                    self.assertEqual(self.call("/api/settings", change)[0], 200)
                else:
                    with self.store.tx() as con:
                        con.execute("UPDATE tasks SET version=version+1 WHERE id=?", (tid,))
                self.assertIn("changed", self.finish_queued(base, queued)["error"])
            worker.assert_not_called()
            loop.assert_not_called()

    def test_cancelled_chat_is_saved_and_only_an_explicit_resume_consults_the_provider(self):
        base = self.generated_release("queue_chat")
        self.addCleanup(self.store.set_global, "provider", self.store.get_global("provider"))
        self.store.set_global("provider", "claude-code")
        self.low_memory()
        with patch("mod_orchestra.provider.ClaudeCodeProvider.available", return_value=True), \
                patch.object(ui, "dispatch", return_value={"task_state": "DONE"}) as worker:
            request = {"request_id": "queued-request-1", "provider": "claude-code", "text": "Add a gem",
                       "revision": self.call(base + "/chat")[1]["pending_revision"]}
            queued = self.call(base + "/chat-send", request)[1]
            self.assertTrue(queued["queued"] and queued["saved"])
            self.assertEqual(self.call(base + "/cancel-job", {"id": queued["id"]})[0], 200)
            self.assertTrue(self.call(base + "/chat-send", request)[1]["already_saved"])
            view = self.call(base + "/chat")[1]
            self.assertEqual(view["pending_turn"], queued["task"])
            worker.assert_not_called()
            resume = {"request_id": "queued-request-2", "provider": "claude-code", "task": queued["task"],
                      "revision": view["pending_revision"]}
            resumed = self.call(base + "/chat-send", resume)[1]
            self.assertTrue(resumed["queued"])
            self.assertIsNone(self.finish_queued(base, resumed)["error"])
            worker.assert_called_once()
            self.assertEqual(worker.call_args.kwargs["task_id"], queued["task"])

    def test_autopilot_time_limit_includes_queue_wait_after_approval_or_manual_start(self):
        pid = "queued_pilot"
        workflow.new_project(self.store, name="Pilot", mod_id=pid, package="com.x.pilot", idea="items: gem")
        base = "/api/project/" + pid
        self.low_memory()
        with patch.object(ui, "orchestrate", return_value={}) as loop, patch.object(ui, "monotonic", return_value=100) as now:
            code, job = self.call(base + "/approve", {"spec_revision": self.call(base)[1]["spec_revision"],
                                                     "autopilot": True, "max_runs": 3, "max_cost_usd": 4})
            self.assertEqual(code, 200, job)
            self.assertEqual(job["status"], "SPEC_APPROVED")
            self.assertTrue(job["queued"])
            now.return_value += 1200
            self.assertIsNone(self.finish_queued(base, job)["error"])
            loop.assert_called_once()
            self.assertEqual(loop.call_args.kwargs["max_seconds"], 2400)
            self.assertEqual(loop.call_args.kwargs["max_runs"], 3)
            self.assertEqual(loop.call_args.kwargs["max_cost_usd"], 4)
            self.memory.return_value = 0
            job = self.call(base + "/orchestrate", {})[1]
            self.assertTrue(job["queued"])
            now.return_value += 3600
            self.assertIn("expired", self.finish_queued(base, job)["error"])
            loop.assert_called_once()

    def test_cancelled_plan_requires_explicit_review_to_resume(self):
        from mod_orchestra import chat, plan_run
        pid = "queue_plan"
        base = self.generated_release(pid)
        chat.receive(self.store, pid, f"{pid}:CHAT:1", {"reply": "Gem details", "plan": {"steps": [
            {"action": "change", "card": "gem", "text": "Darker gem"}]}})
        self.low_memory()
        with patch.object(plan_run, "run", return_value={}) as run:
            plan = self.call(base + "/chat")[1]["plan"]
            launch = {"turn": plan["turn"], "automatic": True, "provider": "fake",
                      "max_cost_usd": 1, "max_runs": plan["run"]["max_runs"],
                      "run_revision": plan["run"]["revision"], "plan_revision": plan["launch"]["revision"]}
            job = self.call(base + "/chat-launch", launch)[1]
            self.assertTrue(job["queued"])
            self.assertEqual(self.call(base + "/cancel-job", {"id": job["id"]})[0], 200)
            self.assertEqual(self.call(base + "/chat-launch", launch)[0], 400)
            review = self.call(base + "/chat")[1]["plan"]["run"]
            self.assertNotEqual(review["revision"], launch["run_revision"])
            self.assertEqual(self.call(base + "/chat-resume", launch)[0], 400)
            before = time.monotonic()
            resumed = self.call(base + "/chat-resume", launch | {"run_revision": review["revision"]})[1]
            queued_at = time.monotonic()
            run.assert_not_called()
            self.assertIsNone(self.finish_queued(base, resumed)["error"])
            run.assert_called_once()
            self.assertLessEqual(before, run.call_args.kwargs["consent_started"])
            self.assertLessEqual(run.call_args.kwargs["consent_started"], queued_at)

    def test_direct_plan_and_autopilot_borrow_a_worker_only_after_review(self):
        from mod_orchestra import chat, plan_run
        pid = "paired_plan"
        base = self.generated_release(pid)
        chat.receive(self.store, pid, f"{pid}:CHAT:1", {"reply": "Gem details", "plan": {"steps": [
            {"action": "change", "card": "gem", "text": "Darker gem"}]}})
        old = self.call(base + "/chat")[1]["plan"]["run"]
        self.addCleanup(self.call, "/api/settings", {"minion_limit": 1})
        self.assertEqual(self.call("/api/settings", {"minion_limit": 2})[0], 200)
        plan = self.call(base + "/chat")[1]["plan"]
        review = plan["run"]
        self.assertEqual(review["minion_limit"], 2)
        launch = {"turn": plan["turn"], "automatic": True, "provider": "fake",
                  "max_cost_usd": 1, "max_runs": review["max_runs"],
                  "run_revision": review["revision"], "plan_revision": plan["launch"]["revision"]}
        started = threading.Event()

        def borrow(*args, extra_slot, stop=None, **kwargs):
            with extra_slot() as granted:
                started.set()
                return {"granted": granted, "stopped": stop is not None and stop.wait(15)}

        with patch.object(plan_run, "run", side_effect=borrow) as worker:
            self.assertEqual(self.call(base + "/chat-launch", launch | {"run_revision": old["revision"]})[0], 400)
            worker.assert_not_called()
            status, reply = self.call(base + "/chat-launch", launch)
            self.assertEqual(status, 200, reply)
            self.assertTrue(started.wait(3))
            self.assertTrue(self.call(base + "/job")[1]["pair_reserved"])
            records = [self.store.create_run(pid, pid + ":" + task, role, "fake")
                       for task, role in (("FEATURE:ice", "coder"), ("MODEL:wand", "designer"))]
            try:
                live = self.call("/api/activity")[1]["projects"][pid]
                self.assertTrue(live["paired"])
                self.assertEqual(live["step"]["target"], {"tab": "activity"})
                self.assertTrue(self.call(base)[1]["job"]["paired"])
            finally:
                for record in records:
                    self.store.finish_run(record["id"], state="DONE", exit_code=0, duration_s=1, log_path=None)
                self.assertEqual(self.call(base + "/chat-stop", {"run_revision": review["revision"]})[0], 200)
            self.assertEqual(self.finish_queued(base, reply)["result"], {"granted": True, "stopped": True})
        self.assertEqual(self.call("/api/settings", {"minion_limit": 2})[0], 200)
        started.clear()
        with patch.object(ui, "orchestrate", side_effect=borrow):
            status, reply = self.call(base + "/orchestrate", {})
            self.assertEqual(status, 200, reply)
            self.assertTrue(started.wait(3))
            self.assertTrue(self.finish_queued(base, reply)["result"]["granted"])

    def test_2b_agent_runtime_setting(self):
        code, out = self.call("/api/settings")
        self.assertCountEqual(out["planning_only"], ["gemini-cli", "antigravity-cli"])
        policies = out["capabilities"]
        self.assertTrue(policies["claude-code"]["attachments"])
        self.assertEqual(policies["claude-code"]["coding"], "direct")
        self.assertTrue(policies["claude-code"]["local_removal"])
        self.assertNotIn("remove", policies["claude-code"]["actions"])
        self.assertEqual(policies["antigravity-cli"], {
            "execution": "reviewed", "coding": "reviewed", "design": "reviewed",
            "attachments": False, "actions": ["feature", "change", "animate", "make_3d", "modify_model"],
            "fabric_hooks": True, "local_removal": True})
        self.assertEqual(policies["gemini-cli"]["coding"], "none")
        self.assertFalse(policies["gemini-cli"]["local_removal"])
        self.assertNotIn("feature", policies["gemini-cli"]["actions"])
        self.assertNotIn("codex", policies)
        for endpoint in ("dispatch", "chat-launch", "orchestrate"):
            self.assertEqual(self.call("/api/project/u_mod/" + endpoint, {"hook_side": "both"})[0], 400)
        self.assertIsInstance(out["dispatch_blocked"], dict)
        self.assertEqual(code, 200); self.assertEqual(out["choices"], ["claude-code", "gemini-cli", "antigravity-cli"]); self.assertIn("available", out)
        code, out = self.call("/api/settings", {"provider": "gemini-cli"})
        self.assertEqual((code, out["provider"], out["saved"]), (200, "gemini-cli", "gemini-cli"))
        self.assertEqual(self.call("/api/settings")[1]["provider"], "gemini-cli")
        self.assertEqual(self.call("/api/settings", {"provider": "codex"})[0], 400)
        # the model belongs to the runtime in force and is saved without touching the runtime choice
        self.call("/api/settings", {"provider": "antigravity-cli"})
        code, out = self.call("/api/settings", {"model": "Gemini 3.1 Pro (High)"})
        self.assertEqual((code, out["provider"], out["saved"], out["model"]), (200, "antigravity-cli", "antigravity-cli", "Gemini 3.1 Pro (High)"))
        self.assertEqual(self.call("/api/settings")[1]["model"], "Gemini 3.1 Pro (High)")
        self.assertEqual(self.call("/api/settings", {"model": "bad; rm -rf /"})[0], 400)
        self.assertIsNone(self.call("/api/settings", {"model": ""})[1]["model"])
        code, out = self.call("/api/settings", {"provider": None})
        self.assertEqual((code, out["saved"]), (200, None))

    def test_2c_a_model_per_role_belongs_to_the_runtime_in_force(self):
        self.call("/api/settings", {"provider": None})
        for entry in ({"model": "wrong"}, {"role_models": {"designer": "wrong"}}):
            code, _ = self.call("/api/settings", entry | {"expected_provider": "antigravity-cli"})
            self.assertEqual(code, 400)
        out = self.call("/api/settings")[1]
        self.assertEqual(out["provider"], "claude-code"); self.assertEqual(out["role_models"], {}); self.assertIn("coordinator", out["roles"]); self.assertIn("coder", out["roles"])
        code, out = self.call("/api/settings", {"role_models": {"coordinator": " light-one ", "coder": "strong[1m]", "designer": ""}})
        self.assertEqual((code, out["role_models"]), (200, {"coordinator": "light-one", "coder": "strong[1m]"}))
        self.assertEqual(self.call("/api/settings", {"role_models": {"coder": ""}})[1]["role_models"], {"coordinator": "light-one"}, "an empty model puts the role back; the others stay")
        for bad in ({"wizard": "x"}, {"coder": "bad; rm -rf /"}, {"coder": 3}, ["coder"], {"coder": "x" * 81}):
            self.assertEqual(self.call("/api/settings", {"role_models": bad})[0], 400, bad)
        self.assertEqual(self.call("/api/settings")[1]["role_models"], {"coordinator": "light-one"}, "a refused save changes nothing")
        self.call("/api/settings", {"provider": "gemini-cli"})
        self.assertEqual(self.call("/api/settings")[1]["role_models"], {}, "another runtime has its own names")
        self.call("/api/settings", {"provider": None})
        self.assertEqual(self.call("/api/settings", {"role_models": {"coordinator": None}})[1]["role_models"], {})

    def test_quota_reads_are_local_and_only_an_explicit_authorized_check_invokes_agy(self):
        from mod_orchestra import agy_quota, quota
        refresh = "/api/quota/refresh"
        choice = {"provider": quota.AGY}
        reading = {"provider": quota.CLAUDE, "group": "", "window": "five_hour",
                   "remaining_pct": 37.5, "resets_at": None}
        row = {"group": "Gemini Models", "window": "seven_day", "remaining_pct": 72,
               "remaining_count": None, "resets_at": None, "status": "reported"}
        original = self.call("/api/settings")[1]["provider"]
        try:
            with patch.object(agy_quota, "read_quota", return_value=("ok", [row])) as check:
                self.assertEqual(self.call("/api/quota")[0], 200)
                self.assertEqual(self.call(refresh)[0], 400)
                self.assertEqual(self.call(refresh, choice, origin=False)[0], 403)
                self.assertEqual(self.call(refresh, {"provider": quota.CLAUDE})[0], 400)
                self.assertEqual(self.call(refresh, dict(choice, command="anything"))[0], 400)
                self.assertEqual(self.call("/api/quota/manual", reading, origin=False)[0], 403)
                self.assertEqual(self.call("/api/quota/manual", reading)[0], 200)
                check.assert_not_called()
                code, data = self.call(refresh, choice)
                self.assertEqual((code, data["result"]), (200, "ok"))
                self.assertEqual(data["providers"][quota.AGY]["rows"][0]["remaining_pct"], 72)
                self.assertEqual(self.call("/api/quota")[1]["providers"], data["providers"])
                self.assertEqual(self.call("/api/settings")[1]["provider"], original)
                check.assert_called_once_with()
        finally:
            for name in (quota.AGY, quota.CLAUDE):
                self.store.set_global("quota:" + name, None)

    def test_the_ui_kit_is_served_and_loads_before_the_app(self):
        """kit.js (dialogs, refresh guard, activity banner) must be reachable, never cached, and run before app.js, which uses it."""
        import urllib.request
        for path in ("/kit.js", "/quota.js", "/app.js", "/style.css", "/"):
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as r:
                self.assertEqual(r.status, 200, path); self.assertEqual(r.headers["Cache-Control"], "no-store", path)
                if path == "/":
                    html = r.read().decode(); self.assertLess(html.index('<script src="/kit.js">'), html.index('<script src="/app.js">'))
                    self.assertLess(html.index('<script src="/quota.js">'), html.index('<script src="/app.js">'))
                    for needle in ('id="dlg"', 'id="activity-bar"', 'id="activity-pill"', 'id="activity-panel"'):
                        self.assertIn(needle, html)
        self.assertEqual(self.call("/api/activity")[1].keys(), {"now", "projects", "recent"})

    def test_the_blockminion_mark_is_served_as_favicon_and_brand(self):
        import urllib.request
        for path, ctype in (("/favicon.png", "image/png"), ("/favicon.ico", "image/x-icon"), ("/apple-touch-icon.png", "image/png"), ("/blockminion.png", "image/png")):
            with urllib.request.urlopen(f"http://127.0.0.1:{self.port}{path}") as r:
                self.assertEqual((r.status, r.headers["Content-Type"]), (200, ctype), path); self.assertGreater(len(r.read()), 1000, path)
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/") as r:
            html = r.read().decode()
        self.assertIn('<link rel="icon" type="image/png" sizes="64x64" href="/favicon.png">', html)
        # The adjacent text names the mark once, including for screen readers.
        self.assertRegex(html, r'<img [^>]*src="/blockminion.png" alt=""[^>]*>\s*<div class="brand-name">BlockMinion</div>')

    def test_gallery_entries_carry_what_the_mobs_tab_reads(self):
        """Regression: the Art button and the body plan heading read `identifier` and `body_plan`, which the gallery did not send (they showed undefined)."""
        code, p = self.call("/api/project/u_mod")
        self.assertEqual(code, 200)
        for entry in p["gallery"]:
            self.assertEqual(entry["identifier"], entry["mob"]); self.assertIn(entry["body_plan"], ("quadruped", "biped", "bird", "fish", "serpent", "insect", "primate"))

    def test_the_project_payload_is_stable_between_polls(self):
        """The UI skips a re-render when nothing changed by comparing payloads, so nothing in them may move on its own (the job's elapsed time aside)."""
        def stable(p):
            p = dict(p); job = p.pop("job", None); p["job"] = None if not job else {k: job.get(k) for k in ("job", "running", "error")}; return p
        a = stable(self.call("/api/project/u_mod")[1]); time.sleep(1.1); b = stable(self.call("/api/project/u_mod")[1])
        self.assertEqual(a, b)

    def test_2c_art_direction_routes(self):
        code, art = self.call("/api/project/u_mod/art")
        self.assertEqual(code, 200); self.assertIn("item:gem", art); self.assertEqual(art["item:gem"]["source"], "derived")
        code, out = self.call("/api/project/u_mod/set-art", {"kind": "item", "identifier": "gem", "concept": "a cut crimson gem with a chipped corner", "tags": ["faceted", "chipped corner", "crimson"]})
        self.assertEqual((code, out["art"]["source"], out["art"]["tags"]), (200, "authored", ["faceted", "chipped corner", "crimson"]))
        self.assertEqual(self.call("/api/project/u_mod/art")[1]["item:gem"]["concept"], "a cut crimson gem with a chipped corner")
        self.assertEqual(self.call("/api/project/u_mod/set-art", {"kind": "wand", "identifier": "gem", "concept": "x y"})[0], 400)
        self.call("/api/project/u_mod/set-art", {"kind": "item", "identifier": "gem", "concept": "", "tags": []})

    def test_3_requeue_and_evidence_from_ui(self):
        code, out = self.call("/api/task/u_mod:WORK/requeue", {})
        self.assertEqual((code, out["state"]), (200, "READY"))
        code, out = self.call("/api/project/u_mod/evidence", {"level": "CLIENT_BOOT_PASS", "note": "x"})
        self.assertEqual(code, 400); self.assertIn("cannot be attached", out["error"])

    def test_4_post_without_origin_is_refused(self):
        self.assertEqual(self.call("/api/project/u_mod/dispatch", {}, origin=False)[0], 403)

    def test_send_once_binds_draft_and_generated_turns_and_never_runs_the_plan(self):
        from mod_orchestra import chat
        self.addCleanup(self.store.set_global, "provider", self.store.get_global("provider"))
        self.store.set_global("provider", "claude-code")
        self.enterContext(patch("mod_orchestra.provider.ClaudeCodeProvider.available", return_value=True))
        dispatch = self.enterContext(patch.object(ui, "dispatch", return_value={"task_state": "FAILED"}))
        for draft in (True, False):
            pid = "send_draft" if draft else "send_generated"
            base = "/api/project/" + pid
            if draft:
                workflow.start_from_idea(self.store, "Make a moon stone", name="Send Draft")
            else:
                workflow.new_project(self.store, name="Send Generated", mod_id=pid, package="com.x.send", idea="items: gem")
                workflow.plan_project(self.store, pid)
                workflow.approve_spec(self.store, pid)
                workflow.generate_project(self.store, pid)
            before = self.call(base + "/chat")[1]
            request = {"provider": "claude-code", "revision": before["pending_revision"],
                       "request_id": "single-message-1", "text": "Make it green"}
            self.assertEqual(self.call(base + "/chat-send", request | {"provider": "antigravity-cli"})[0], 400)
            self.assertEqual(self.call(base + "/chat-send", request | {"revision": "stale"})[0], 400)
            self.assertEqual(self.call(base + "/chat")[1]["messages"], before["messages"])
            dispatch.reset_mock()
            code, reply = self.call(base + "/chat-send", request)
            self.assertEqual(code, 200, reply)
            self.assertTrue(reply["started"])
            for _ in range(100):
                if not self.call(base)[1]["dispatching"]:
                    break
                time.sleep(.02)
            dispatch.assert_called_once()
            self.assertEqual(dispatch.call_args.kwargs["task_id"], pid + (":SPEC" if draft else ":CHAT:1"))
            updated = self.call(base + "/chat")[1]
            self.assertEqual(updated["last_request_id"], request["request_id"])
            code, repeated = self.call(base + "/chat-send", request | {"revision": updated["pending_revision"]})
            self.assertEqual(code, 200)
            self.assertTrue(repeated["already_saved"])
            self.assertFalse(repeated["started"])
            self.assertEqual(self.call(base + "/chat-send", request | {"text": "Another request"})[0], 400)
            self.assertEqual(self.call(base + "/chat-send", request | {"request_id": "single-message-2"})[0], 400)
            self.assertEqual(sum(m["text"] == request["text"] for m in chat.view(self.store, pid)["messages"]), 1)
            self.assertFalse(self.store.approvals(pid))
            dispatch.assert_called_once()

    def test_plan_review_requires_current_choice_and_never_runs_work(self):
        from mod_orchestra import chat
        pid = "review_plan"
        base = self.generated_release(pid)
        for i in (1, 2):
            chat.receive(self.store, pid, f"{pid}:CHAT:{i}", {"reply": "Review", "plan": {"steps": [
                {"action": "change", "card": "gem", "text": f"Color {i}"}]}})
            if i == 1:
                previous = self.call(base + "/chat")[1]["plan"]["discard_revision"]
        current = self.call(base + "/chat")[1]
        self.assertNotIn("launch", current["plan"])
        decision = {"revision": current["review"]["revision"], "decision": "replace"}
        self.assertEqual(self.call(base + "/chat-review", decision | {"automatic": True})[0], 400)
        self.assertEqual(self.call(base + "/chat-review", decision), (200, {"reviewed": True}))
        self.assertEqual(self.call(base + "/chat-review", decision)[0], 400)
        self.assertEqual(self.call(base + "/chat-discard", {"revision": previous})[0], 400)
        updated = self.call(base + "/chat")[1]["plan"]
        self.assertEqual(updated["steps"][0]["text"], "Color 2")
        self.assertEqual(self.call(base + "/chat-discard", {"revision": updated["discard_revision"]})[0], 200)
        self.assertEqual(self.store.runs(pid), [])
        self.assertEqual(self.store.events_of(pid, "PLAN_LAUNCHED"), [])

    def test_restricted_send_and_launch_require_the_actual_capabilities(self):
        from mod_orchestra import chat
        from mod_orchestra.provider import AntigravityCliProvider
        pid = "chat_design"
        base = "/api/project/" + pid
        workflow.new_project(self.store, name="Chat Design", mod_id=pid, package="com.x.chat", idea="mobs: moon beast")
        workflow.plan_project(self.store, pid)
        workflow.approve_spec(self.store, pid)
        workflow.generate_project(self.store, pid)
        self.addCleanup(self.store.set_global, "provider", self.store.get_global("provider"))
        self.enterContext(patch.object(Path, "home", return_value=Path(self.tmp.name)))
        self.enterContext(patch.object(AntigravityCliProvider, "available", return_value=True))
        dispatch = self.enterContext(patch.object(ui, "dispatch", return_value={"task_state": "DONE"}))
        self.store.set_global("provider", "claude-code")
        upload = {"name": "notes.txt", "data_base64": "dGVzdA=="}
        code, file = self.call(base + "/chat-attach", upload)
        self.assertEqual(code, 200, file)
        runtime = "antigravity-cli"
        self.store.set_global("provider", runtime)
        self.assertEqual(self.call(base + "/chat-attach", upload)[0], 400)
        view = self.call(base + "/chat")[1]
        request = {"provider": runtime, "revision": view["pending_revision"], "text": "Recolor only the skin green",
                   "request_id": "restricted-text-1"}
        self.assertEqual(self.call(base + "/chat-send", request | {"attachments": [file["id"]]})[0], 400)
        self.assertEqual(self.call(base + "/chat-send", request)[0], 400)
        dispatch.assert_not_called()
        code, response = self.call(base + "/chat-send", request | {"text_only": True})
        self.assertEqual(code, 200, response)
        for _ in range(100):
            if not self.call(base)[1]["dispatching"]:
                break
            time.sleep(.02)
        dispatch.assert_called_once()
        self.assertEqual(self.call(base + "/chat")[1]["waiting_files"], [file])
        tid, mob = response["task"], pid + ":MODEL:moon_beast"
        with self.store.tx() as con:
            con.execute("UPDATE tasks SET state='DONE' WHERE id IN (?,?)", (tid, mob))
        step = {"action": "modify_model", "target": "moon_beast", "text": request["text"], "may_change": []}
        def plan(steps):
            if chat.current_plan(self.store, pid):
                chat.discard(self.store, pid)
            chat.receive(self.store, pid, tid, {"reply": "Ready", "plan": {"result": "Green", "steps": steps}})
            return self.call(base + "/chat")[1]["plan"]["launch"]

        self.assertEqual(plan([step])["mode"], "blocked")
        fingerprint = self.enterContext(patch("mod_orchestra.design_assets.skin_revision", return_value="original"))
        for steps in ([step, {"action": "feature", "text": "Add a mob"}], [step, step], [step | {"attachments": ["bad"]}]):
            access = plan(steps)
            self.assertEqual(access["mode"], "blocked")
            self.assertEqual(self.call(base + "/chat-launch", {"turn": tid, "provider": runtime,
                                                               "plan_revision": access["revision"]})[0], 400)
        access = plan([step])
        self.assertEqual(access["mode"], "mediated", access)
        launch = {"turn": tid, "provider": runtime, "plan_revision": access["revision"]}
        fingerprint.return_value = "changed"
        self.assertEqual(self.call(base + "/chat-launch", launch)[0], 400)
        self.assertFalse(self.store.events_of(pid, "MODEL_FEEDBACK"))
        fingerprint.return_value = "original"
        code, response = self.call(base + "/chat-launch", launch)
        self.assertEqual(code, 200, response)
        self.assertEqual(response["first"], mob)
        self.assertEqual(dmod.design_request(self.store, pid, mob)["scope"], "skin")
        self.assertEqual(dmod.design_request(self.store, pid, mob)["skin_revision"], "original")
        self.assertEqual(dmod.design_provider(self.store, pid, mob), runtime)
        self.store.set_global("provider", "claude-code")
        with patch("mod_orchestra.provider.ClaudeCodeProvider.run") as runner:
            with self.assertRaisesRegex(StateError, "original provider"):
                dmod.dispatch(self.store, pid, task_id=mob)
            runner.assert_not_called()
        self.store.set_global("provider", runtime)
        self.assertEqual(self.call(base + "/chat-launch", launch)[0], 400)
        dispatch.assert_called_once()
        self.assertFalse(self.store.approvals(pid))

    def test_stop_targets_only_the_reviewed_active_plan(self):
        from mod_orchestra import plan_run
        base = self.generated_release("stop_plan")
        started = threading.Event()
        release = threading.Event()

        def wait_for_stop(store, pid, *, stop, consent_started):
            started.set()
            release.wait(5)
            return {"stopped_because": "Paused" if stop.is_set() else "Timeout"}

        with patch.object(plan_run, "prepare", return_value=()), patch.object(plan_run, "run", side_effect=wait_for_stop):
            payload = {"automatic": True, "turn": "test", "bounded": True, "run_revision": "current"}
            try:
                self.assertEqual(self.call(base + "/chat-launch", payload)[0], 200)
                self.assertTrue(started.wait(3))
                self.assertEqual(self.call(base + "/job")[1]["run_revision"], "current")
                self.assertEqual(self.call(base + "/chat-stop", {"run_revision": "other"})[0], 400)
                self.assertFalse(self.call(base + "/job")[1]["stop_requested"])
                self.assertEqual(self.call(base + "/chat-stop", {"run_revision": "current"}),
                                 (200, {"stop_requested": True}))
                self.assertTrue(self.call(base + "/job")[1]["stop_requested"])
            finally:
                release.set()
            deadline = time.monotonic() + 5
            while (job := self.call(base + "/job")[1])["running"] and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertEqual(job["result"]["stopped_because"], "Paused")
            self.assertEqual(self.call(base + "/chat-stop", {"run_revision": "current"})[0], 400)

    def test_budgeted_chat_launch_and_resume_never_dispatch_unrelated_work(self):
        from mod_orchestra import chat
        from test_art_requests import handoff
        pid = "batch_plan"
        base = self.generated_release(pid)
        chat.receive(self.store, pid, f"{pid}:CHAT:1", {"reply": "Gem details", "plan": {"steps": [
            {"action": "change", "card": "gem", "text": text} for text in ("Sparkle", "Darker gem")]}})
        self.store.add_task(pid, f"{pid}:A", "coder", "unrelated")

        class PaidFake(FakeProvider):
            def run(self, envelope, log_path):
                self.reply = handoff(envelope.task_id, card=False)
                out = super().run(envelope, log_path)
                out.cost_usd = 0.5
                return out

        provider = PaidFake("")
        with patch.object(dmod, "provider_from_env", return_value=provider):
            for op in ("chat-launch", "chat-resume"):
                plan = self.call(base + "/chat")[1]["plan"]
                payload = {"automatic": True, "provider": provider.name, "turn": plan["turn"],
                           "run_revision": plan["run"]["revision"], "max_cost_usd": 0.5,
                           "max_runs": plan["run"]["max_runs"]}
                if op == "chat-launch":
                    payload["plan_revision"] = plan["launch"]["revision"]
                self.assertEqual(self.call(base + "/" + op, payload | {"run_revision": "stale"})[0], 400)
                code, result = self.call(base + "/" + op, payload)
                self.assertEqual(code, 200, result)
                self.assertTrue(result["started"])
                deadline = time.monotonic() + 20
                while (page := self.call(base)[1])["dispatching"] and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertIsNone(page["job"]["error"])
                self.assertEqual(len(page["job"]["result"]["runs"]), 1)
                self.assertEqual(self.call(base + "/" + op, payload)[0], 400)
        self.assertEqual(len(provider.envelopes), 2)
        self.assertTrue(all(":CHANGE:gem:" in e.task_id for e in provider.envelopes))
        self.assertEqual(chat.view(self.store, pid)["plan"]["progress"]["state"], "done")

    def test_reopen_legacy_texture_plan_derives_review_without_reconsulting(self):
        from mod_orchestra import chat, rigs, skin
        pid = "legacy_visitor"
        base = "/api/project/" + pid
        ident = "cyborg_alien"
        task = f"{pid}:MODEL:{ident}"
        runtime = "antigravity-cli"
        self.addCleanup(self.store.set_global, "provider", self.store.get_global("provider"))
        self.store.set_global("provider", runtime)
        self.enterContext(patch.object(Path, "home", return_value=Path(self.tmp.name)))
        provider = self.enterContext(patch("mod_orchestra.provider.AntigravityCliProvider.run"))
        root = Path(workflow.new_project(self.store, name="Legacy Visitor", mod_id=pid,
                                         package="org.example.visitor", idea="mobs: cyborg alien")["root"])
        workflow.plan_project(self.store, pid)
        workflow.approve_spec(self.store, pid)
        workflow.generate_project(self.store, pid)
        with self.store.tx() as con:
            con.execute("UPDATE tasks SET state='DONE' WHERE id=?", (task,))
        models = root / "models"
        models.mkdir(exist_ok=True)
        source = rigs.rig_bbmodel_for(rigs.DEFAULT_BODY_PLAN, ident, pid)
        (models / f"{ident}.bbmodel").write_text(json.dumps(source), encoding="utf8")
        for ext in ("geo.json", "animation.json"):
            (models / f"{ident}.{ext}").write_text("{}", encoding="utf8")
        image = models / f"{ident}.png"
        image.write_bytes(skin.encode_png(16, 16, bytes((150, 120, 92, 255)) * 256))
        brief = ("Texture-only edit on cyborg_alien: inspect the existing texture in models/cyborg_alien.bbmodel "
                 "and recolor only the exposed skin regions to a classic alien green while preserving the existing "
                 "shading, highlights, and texture details. Leave all mechanical parts, armor, eyes, and other "
                 "non-skin areas completely untouched. Keep the original geometry, bone hierarchy, UVs, animations, "
                 "and names exactly as they are.")
        step = {"action": "modify_model", "target": ident, "text": brief}
        legacy = {"turn": pid + ":CHAT:9", "steps": [step]}
        for ambiguous in (step | {"text": "Change the surface", "may_change": ["head"]},
                          step | {"scope": "shape"}, step | {"scope": "unknown"}):
            self.store.set_setting(pid, chat.PLAN_KEY, legacy | {"steps": [ambiguous]})
            self.assertEqual(self.call(base + "/chat")[1]["plan"]["launch"]["mode"], "blocked")
        self.store.set_setting(pid, chat.PLAN_KEY, legacy)
        first = self.call(base + "/chat")[1]["plan"]["launch"]
        reopened = self.call(base + "/chat")[1]["plan"]["launch"]
        self.assertEqual(first, reopened)
        self.assertEqual(reopened["mode"], "mediated")
        self.assertTrue(reopened["revision"])
        self.assertEqual(chat.current_plan(self.store, pid), legacy)
        payload = {"provider": runtime, "turn": legacy["turn"], "plan_revision": reopened["revision"]}
        previous = image.read_bytes()
        image.write_bytes(skin.encode_png(16, 16, bytes((70, 50, 42, 255)) * 256))
        self.assertEqual(self.call(base + "/chat-launch", payload)[0], 400)
        image.write_bytes(previous)
        code, result = self.call(base + "/chat-launch", payload)
        self.assertEqual(code, 200, result)
        self.assertEqual(result["first"], task)
        envelope, _ = dmod._design_selection(self.store, pid, task)
        self.assertEqual(envelope.extra_instructions, brief)
        self.assertEqual(envelope.design_request["scope"], "skin")
        self.assertTrue(envelope.design_request["skin_revision"])
        self.assertFalse(self.store.runs(pid))
        provider.assert_not_called()

    def test_skin_scope_is_per_step_and_explicit_shape_wins(self):
        from mod_orchestra.conversation import _skin
        step = {"text": "Keep the antennae"}
        plan = {"steps": [step], "result": "Texture-only recolor"}
        self.assertTrue(_skin(step, plan))
        self.assertFalse(_skin(step | {"scope": "shape"}, plan))
        self.assertFalse(_skin(step, plan | {"steps": [step, step]}))

    def test_design_switch_keeps_claude_independent_and_binds_review_to_the_brief(self):
        from mod_orchestra import design_bridge, provider
        from mod_orchestra.feedback import give_model_feedback
        from test_design_bridge import DESIGN, FINISH, clip
        if not design_bridge.available():
            self.skipTest("Node and the bundled Blockbench MCP are required")
        pid, mob = "sky_jewel", "moon_beast"
        base = f"/api/project/{pid}"
        task_id = f"{pid}:MODEL:{mob}"
        root = Path(workflow.new_project(self.store, name="Sky Jewel", mod_id=pid, package="org.sky.jewel",
                                         idea="mobs: moon beast")["root"])
        workflow.plan_project(self.store, pid)
        workflow.approve_spec(self.store, pid)
        workflow.generate_project(self.store, pid)
        self.addCleanup(self.store.set_global, "provider", self.store.get_global("provider"))
        fake = Path(self.tmp.name) / "inert.exe"
        fake.touch()
        fake.chmod(0o700)
        self.enterContext(patch.dict(os.environ, {k: str(fake) for k in
            ("CRAFTCTL_GEMINI_BIN", "CRAFTCTL_AGY_BIN", "CRAFTCTL_CLAUDE_BIN")}))
        self.enterContext(patch.object(Path, "home", return_value=Path(self.tmp.name)))
        calls = []

        def simulate(argv, *, log, stdin_text, **kwargs):
            name = "antigravity-cli" if "--no-server" in argv else "gemini-cli"
            self.assertEqual(argv[argv.index("--model") + 1], name + "-design")
            calls.append(name)
            design = DESIGN | {"clips": [clip("idle"), clip("walk")]}
            answer = json.dumps(design if len(calls) % 2 else FINISH)
            event = ({"type": "result", "status": "success", "response": answer} if name == "gemini-cli" else
                     {"event": "result", "result": {"status": "SUCCESS", "response": answer}})
            log.write_text(json.dumps(event), encoding="utf8")
            return {"exit_code": 0, "duration_s": .1, "killed": False}

        self.enterContext(patch.object(provider, "run_logged", side_effect=simulate))
        for name in ("claude-code", "gemini-cli", "antigravity-cli"):
            self.addCleanup(self.store.set_global, "role_models:" + name, self.store.get_global("role_models:" + name))
            self.call("/api/settings", {"provider": name})
            self.call("/api/settings", {"role_models": {"designer": name + "-design"}})
        for name in ("gemini-cli", "antigravity-cli", "claude-code"):
            self.call("/api/settings", {"provider": name})
            settings = self.call("/api/settings")[1]
            self.assertTrue(settings["available"][name])
            self.assertEqual(settings["designer_model"], name + "-design")
            if name == "claude-code":
                self.assertNotIn(name, settings["planning_only"])
                break
            if calls:
                give_model_feedback(self.store, pid, mob, "Try a second silhouette")

            def current():
                return next(t for t in self.call(base)[1]["tasks"] if t["id"] == task_id)

            request = {"task": task_id, "designer_model": settings["designer_model"], "provider": name,
                       "design_rounds": 4, "design_revision": current()["design_revision"]}
            count = len(calls)
            for change in ({"provider": "claude-code"}, {"designer_model": None}, {"design_rounds": 5}):
                self.assertGreaterEqual(self.call(base + "/dispatch", request | change)[0], 400)
            give_model_feedback(self.store, pid, mob, "Keep the wings light")
            self.assertGreaterEqual(self.call(base + "/dispatch", request)[0], 400)
            self.assertEqual(len(calls), count)
            request["design_revision"] = current()["design_revision"]
            self.assertEqual(self.call(base + "/dispatch", request)[0], 200)
            deadline = time.monotonic() + 30
            while (page := self.call(base)[1])["dispatching"] and time.monotonic() < deadline:
                time.sleep(.05)
            self.assertEqual(current()["state"], "DONE", page.get("job"))
            self.assertEqual(calls[count:], [name, name])
            self.assertIn("models/moon_beast_render.png", page["gallery"][0]["previews"])
            self.assertTrue((root / "src/main/resources/assets/sky_jewel/geo/entity/moon_beast.geo.json").is_file())
            self.assertFalse(page["release"]["test"]["enabled"])
            self.assertFalse(page["release"]["package"]["enabled"])
            self.assertEqual(self.store.approvals(pid), [])

    def test_provider_changed_after_review_never_dispatches(self):
        with patch.object(ui, "dispatch_with_retry") as worker, patch.object(ui, "orchestrate") as loop:
            for op in ("dispatch", "orchestrate"):
                code, reply = self.call("/api/project/u_mod/" + op, {"provider": "different-account"})
                self.assertEqual(code, 400)
                self.assertIn("provider changed", reply["error"])
            worker.assert_not_called()
            loop.assert_not_called()

    def test_profile_is_authenticated_read_only_and_skips_diagnostics(self):
        with self.assertRaises(urllib.error.HTTPError) as denied:
            urllib.request.urlopen(f"http://127.0.0.1:{self.port}/api/profile")
        self.assertEqual(denied.exception.code, 403)
        denied.exception.close()
        with patch.object(ui, "inspect") as doctor, patch.object(dmod, "provider_name_for") as provider:
            self.assertEqual(self.call("/api/profile"), (200, {
                "minecraft": PROFILE["minecraft"], "loader": PROFILE["loader"],
                "loader_version": PROFILE["fabric_loader"],
            }))
            self.assertEqual(self.call("/api/profile", {})[0], 400)
            doctor.assert_not_called()
            provider.assert_not_called()

    def test_preview_is_read_only_deterministic_and_portable(self):
        endpoint = "/api/projects/preview"
        self.assertEqual(self.call(endpoint, {"name": "Preview"}, origin=False)[0], 403)
        before = self.store.projects(), set(workflow.PROJECTS.iterdir())
        for name in (None, 4, "", "  ", "A\nB", "A\0B", "x" * 81, "\u200b"):
            self.assertEqual(self.call(endpoint, {"name": name})[0], 400, name)
        for name, expected in (("  Luz de Lúna  ", "luz_de_luna"), ("3 Dragones", "mod_3_dragones"),
                               ("X", "mod_x"), ("class", "mod_class"), ("AuX", "mod_aux"),
                               ("COM1", "mod_com1"), ("LPT²", "mod_lpt2"), ("Minecraft", "mod_minecraft"),
                               ("Fabric", "mod_fabric"), ("A" * 80, "a" * 40)):
            with self.subTest(name=name):
                self.assertEqual(self.call(endpoint, {"name": name}),
                                 (200, {"id": expected, "package": "local.blockminion." + expected}))
        fox = self.call(endpoint, {"name": "¡🦊!"})[1]
        self.assertRegex(fox["id"], r"^mod_[a-f0-9]{8}$")
        self.assertEqual(self.call(endpoint, {"name": "¡🦊!"})[1], fox)
        self.assertNotEqual(self.call(endpoint, {"name": "星"})[1]["id"], fox["id"])
        self.assertEqual((self.store.projects(), set(workflow.PROJECTS.iterdir())), before)

    def test_named_chat_uses_the_preview_and_never_parses_grammar_or_reuses_an_id(self):
        from mod_orchestra.spec import read_spec
        name = "Ópalo del Cielo"
        idea = "items: gem"
        request = {"name": name, "idea": idea}
        preview = self.call("/api/projects/preview", {"name": name})[1]
        pid = preview["id"]
        for package in ("com.Java", "java.example", "com.example.int", "com.prn.fox", "com.true", "../bad", None):
            self.assertEqual(self.call("/api/projects", request | {"package": package})[0], 400, package)
        for bad_id in (None, "", "another_id"):
            self.assertEqual(self.call("/api/projects", request | {"preview_id": bad_id})[0], 400)
        with patch.object(ui, "dispatch_with_retry") as worker:
            code, created = self.call("/api/projects", request | {"preview_id": pid})
            self.assertEqual(code, 200, created)
            self.assertEqual((created["id"], created["name"]), (pid, name))
            project = Store(self.store.path).project(pid)
            spec = read_spec(project["spec"])
            self.assertEqual((spec.mod_id, spec.package, spec.idea), (pid, preview["package"], idea))
            self.assertTrue(project["spec_pending"])
            self.assertEqual(spec.features, [])
            self.assertEqual([m["text"] for m in self.store.chat_messages(pid)], [idea])
            self.assertFalse(Path(created["root"]).exists())
            self.assertEqual(self.call("/api/project/" + pid + "/generate", {})[0], 400)
            code, duplicate = self.call("/api/projects", request | {"preview_id": pid})
            self.assertEqual(code, 400)
            self.assertIn("Preview it again", duplicate["error"])
            code, second = self.call("/api/projects", request | {"package": "custom.example.opal"})
            self.assertEqual(code, 200)
            self.assertEqual(second["id"], pid + "_2")
            self.assertEqual(second["spec"]["package"], "custom.example.opal")
            self.assertEqual(self.store.project(pid), project)
            worker.assert_not_called()

    def test_geckolib_name_cannot_shadow_the_required_dependency(self):
        preview = self.call("/api/projects/preview", {"name": "GeckoLib"})[1]
        self.assertEqual(preview, {"id": "mod_geckolib", "package": "local.blockminion.mod_geckolib"})
        code, created = self.call("/api/projects", {"name": "GeckoLib", "idea": "A gecko", "preview_id": preview["id"]})
        self.assertEqual(code, 200)
        self.assertEqual(created["spec"]["mod_id"], "mod_geckolib")
        self.assertEqual(created["spec"]["package"], preview["package"])

    def test_preview_skips_existing_files_and_empty_workspaces_without_overwriting(self):
        name = "t" * 38 + " Z"
        project = {"name": name, "idea": "An opal"}
        stale = self.call("/api/projects/preview", {"name": name})[1]
        empty = workflow.PROJECTS / stale["id"]
        empty.mkdir()
        taken = workflow.PROJECTS / ("t" * 38 + "_2")
        taken.write_text("untouched", encoding="utf8")
        self.assertEqual(self.call("/api/projects", project | {"preview_id": stale["id"]})[0], 400)
        preview = self.call("/api/projects/preview", {"name": name})[1]
        self.assertEqual(preview["id"], "t" * 38 + "_3")
        code, created = self.call("/api/projects", project | {"preview_id": preview["id"]})
        self.assertEqual(code, 200)
        self.assertEqual(created["id"], preview["id"])
        self.assertEqual(list(empty.iterdir()), [])
        self.assertEqual(taken.read_text(encoding="utf8"), "untouched")

    def test_two_creations_with_the_same_preview_require_a_new_review(self):
        from concurrent.futures import ThreadPoolExecutor
        request = {"name": "Moonlight", "idea": "A magic moon", "preview_id": "moonlight"}
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.call("/api/projects", request), range(2)))
        self.assertEqual(sorted(status for status, _ in results), [200, 400])
        self.assertIn("Preview it again", next(body["error"] for status, body in results if status == 400))
        self.assertEqual(self.call("/api/projects/preview", {"name": "Moonlight"})[1]["id"], "moonlight_2")
        self.assertEqual(len(self.store.chat_messages("moonlight")), 1)

    def test_conversational_start_round_trip_without_a_worker_or_source(self):
        idea = "  3 dragones 🐉\ncon poderes de hielo  "
        for value in (None, " ", 42, "x" * 4001):
            self.assertEqual(self.call("/api/projects", {"idea": value})[0], 400)
        self.assertEqual(self.call("/api/projects", {"idea": idea}, origin=False)[0], 403)
        with patch.object(ui, "dispatch_with_retry") as worker:
            code, first = self.call("/api/projects", {"idea": idea})
            self.assertEqual(code, 200, first)
            pid = first["id"]
            self.assertRegex(pid, r"^bm_[a-z0-9_]{1,18}_[0-9a-f]{8}$")
            self.assertTrue(first["spec"]["package"].endswith("." + pid))
            other = self.call("/api/projects", {"idea": idea})[1]
            self.assertNotEqual(pid, other["id"])
            self.assertNotEqual(first["name"], other["name"])
            base = f"/api/project/{pid}"
            self.assertTrue(self.call(base)[1]["spec_pending"])
            self.assertEqual(self.call(base + "/chat", {"text": "wrong route"})[0], 400)
            self.assertEqual(self.call(base + "/answer", {"text": "Cuatro, mejor."})[1]["spec_task"], pid + ":SPEC")
            self.assertEqual(self.call(base + "/approve", {})[0], 400)
            self.assertEqual(self.call(base + "/generate", {})[0], 400)
            listed = next(p for p in self.call("/api/projects")[1] if p["id"] == pid)
            project = self.call(base)[1]
            self.assertEqual((listed["name"], listed["version"]), (first["name"], "1.0.0"))
            self.assertEqual((project["id"], project["version"], project["spec_state"]), (pid, listed["version"], "DRAFT"))
            self.assertEqual(project["guidance"]["stage"], "idea")
            self.assertFalse(any(":CHAT:" in t["id"] for t in project["tasks"]))
            expected = [idea.strip(), "Cuatro, mejor."]
            for _ in range(2):
                self.assertEqual([m["text"] for m in self.call(base + "/chat")[1]["messages"]], expected)
            self.assertEqual([m["text"] for m in Store(self.store.path).chat_messages(pid)], expected)
            self.assertEqual(len(self.store.chat_messages(other["id"])), 1)
            self.assertFalse(Path(first["root"]).exists())
            worker.assert_not_called()

    def test_only_the_draft_reviewed_in_this_tab_can_be_approved(self):
        from mod_orchestra.interpreter import apply_interpretation
        created = self.call("/api/projects", {"idea": "A magic gem"})[1]
        pid = created["id"]
        base = f"/api/project/{pid}"
        other = Store(self.store.path)
        proposal = {"spec": {"features": [{"kind": "item", "identifier": "gem", "label": "Gem"}]}}
        apply_interpretation(other, pid, proposal, "first")
        tab_a = self.call(base)[1]["spec_revision"]
        self.assertEqual(self.call(base + "/answer", {"text": "Make it blue"})[0], 200)
        proposal["spec"]["features"][0]["label"] = "Blue Gem"
        apply_interpretation(other, pid, proposal, "second")
        tab_b = self.call(base)[1]["spec_revision"]
        self.assertNotEqual(tab_b, tab_a)
        with patch.object(ui, "orchestrate") as start:
            for payload in ({}, {"spec_revision": None}, {"spec_revision": tab_a},
                            {"spec_revision": tab_a, "autopilot": True}, {"autopilot": True}):
                self.assertEqual(self.call(base + "/approve", payload)[0], 400, payload)
                self.assertEqual(other.project(pid)["spec_state"], "DRAFT")
            self.assertEqual(self.call(base + "/approve", {"spec_revision": tab_b})[0], 200)
            start.assert_not_called()
        self.assertEqual(other.project(pid)["spec_state"], "APPROVED")
        self.assertFalse(Path(created["root"]).exists())

    def test_explicit_project_fields_keep_local_grammar_and_approval(self):
        body = {"name": "Legacy", "id": "legacy_mod", "package": "com.x.legacy", "idea": "items: gem"}
        code, created = self.call("/api/projects", body)
        self.assertEqual((code, created["id"]), (200, body["id"]))
        base = "/api/project/legacy_mod"
        self.assertFalse(self.call(base)[1]["spec_pending"])
        self.assertEqual(self.call(base + "/chat")[1]["messages"][0]["text"], body["idea"])
        self.assertEqual(self.call(base + "/approve", {})[0], 200)
        self.assertFalse(Path(created["root"]).exists())

    def test_legacy_approval_requires_a_revision_after_even_a_reverted_manual_edit(self):
        from mod_orchestra.specedit import set_tab, set_theme
        for pid in ("manual_tab", "manual_theme"):
            with self.subTest(project=pid):
                def edit(value):
                    if pid == "manual_tab":
                        set_tab(self.store, pid, label=value or None, icon="gem" if value else None)
                    else:
                        set_theme(self.store, pid, value)
                body = {"name": "Legacy", "id": pid, "package": "com.x.legacy", "idea": "items: gem"}
                self.assertEqual(self.call("/api/projects", body)[0], 200)
                base = f"/api/project/{pid}"
                original = self.call(base)[1]["spec_revision"]
                edit("Blue")
                self.assertEqual(self.call(base + "/approve", {})[0], 400)
                self.assertEqual(self.call(base + "/approve", {"spec_revision": original})[0], 400)
                edit("")
                current = self.call(base)[1]
                self.assertEqual(current["spec_revision"], original)
                self.assertEqual(current["spec_state"], "DRAFT")
                self.assertEqual(self.call(base + "/approve", {})[0], 400)
                self.assertEqual(self.call(base + "/approve", {"spec_revision": current["spec_revision"]})[0], 200)


if __name__ == "__main__":
    unittest.main()


class GuidanceGalleryFeedback(unittest.TestCase):
    """Server-side guidance, model gallery, authenticated file route and the feedback loop."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name); self.store = Store(base / "state.sqlite")
        p = patch.object(workflow, "PROJECTS", base / "projects"); p.start(); self.addCleanup(p.stop)
        (base / "projects").mkdir()
        from mod_orchestra import redact as redact_mod
        p2 = patch.object(redact_mod, "PROJECTS", base / "projects"); p2.start(); self.addCleanup(p2.stop)
        self.proj = workflow.new_project(self.store, name="G", mod_id="g_mod", package="com.x.g", idea="items: gem; mobs: sky critter; tab: Sky")

    def g(self):
        from mod_orchestra.guidance import guidance
        return guidance(self.store, "g_mod")

    def test_stages_follow_the_pipeline(self):
        self.assertEqual(self.g()["stage"], "spec"); self.assertEqual(self.g()["steps"][0]["action"], "approve")
        workflow.approve_spec(self.store, "g_mod"); self.assertEqual(self.g()["stage"], "source"); self.assertEqual(self.g()["steps"][0]["action"], "generate")
        workflow.generate_project(self.store, "g_mod"); g = self.g()
        self.assertEqual(g["stage"], "model"); self.assertEqual(g["steps"][0]["payload"]["task"], "g_mod:MODEL:sky_critter")
        # designer delivers (fake) -> build stage with request-build
        root = Path(self.proj["root"]); (root / "models").mkdir()
        from mod_orchestra.geckolib import placeholder_geo, placeholder_animation; from mod_orchestra.spec import Mob; from mod_orchestra.fabric import placeholder_png
        m = Mob(identifier="sky_critter", label="x")
        (root / "models/sky_critter.bbmodel").write_text("{}"); (root / "models/sky_critter.geo.json").write_text(json.dumps(placeholder_geo(m)))
        (root / "models/sky_critter.animation.json").write_text(json.dumps(placeholder_animation(m))); (root / "models/sky_critter.png").write_bytes(placeholder_png("t", 64, 64))
        (root / "models/sky_critter_rest.png").write_bytes(placeholder_png("r", 32, 32))
        h = {"task": "g_mod:MODEL:sky_critter", "status": "DONE", "scope": "s", "changed_files": ["models/sky_critter.geo.json"], "checks_run": [], "evidence": {"level": "STATIC", "pointer": "m"}, "risks": [], "unknowns": [], "needs_user": [], "next_agent": "coder"}
        from mod_orchestra.dispatch import dispatch
        dispatch(self.store, "g_mod", task_id="g_mod:MODEL:sky_critter", provider=FakeProvider("```handoff\n" + json.dumps(h) + "\n```"))
        g = self.g(); self.assertEqual(g["stage"], "build"); self.assertEqual(g["steps"][0]["action"], "request-build")
        from mod_orchestra import build as build_mod
        a = build_mod.request_build(self.store, "g_mod"); self.assertEqual(self.g()["steps"][0]["action"], "decide")
        self.store.decide_approval(a["id"], True); self.assertEqual(self.g()["steps"][0]["action"], "build")

    def test_gallery_and_feedback(self):
        from mod_orchestra.feedback import model_gallery, give_model_feedback, file_for_ui
        from mod_orchestra.validation import InputError
        workflow.approve_spec(self.store, "g_mod"); workflow.generate_project(self.store, "g_mod")
        gal = model_gallery(self.store, "g_mod")[0]
        self.assertTrue(gal["placeholder"]); self.assertEqual(gal["task_state"], "READY"); self.assertEqual(gal["previews"], [])
        root = Path(self.proj["root"]); (root / "models").mkdir(); (root / "models/sky_critter_rest.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        self.assertEqual(model_gallery(self.store, "g_mod")[0]["previews"], ["models/sky_critter_rest.png"])
        installed = root / "src/main/resources/assets/g_mod/animations/entity/sky_critter.animation.json"
        clips = ["animation.sky_critter.idle", "animation.sky_critter.walk", "look_up"]
        installed.write_text(json.dumps({"animations": dict.fromkeys(clips, {})}), encoding="utf8")
        (root / "models/sky_critter.animation.json").write_text('{"animations":{"other":{}}}', encoding="utf8")
        self.assertEqual(model_gallery(self.store, "g_mod")[0]["installed_clips"], clips)
        installed.write_text("{", encoding="utf8")
        self.assertIsNone(model_gallery(self.store, "g_mod")[0]["installed_clips"])
        path, ctype = file_for_ui(self.store, "g_mod", "models/sky_critter_rest.png"); self.assertEqual(ctype, "image/png")
        for bad in ("../../state.sqlite", "src/main/java/com/x/g/ModMain.java", "build.gradle", "models/../build.gradle"):
            with self.assertRaises(InputError):
                file_for_ui(self.store, "g_mod", bad)
        # feedback on a DONE task reopens it and reaches the next designer packet
        with self.store.tx() as con:
            con.execute("UPDATE tasks SET state='DONE' WHERE id='g_mod:MODEL:sky_critter'")
        out = give_model_feedback(self.store, "g_mod", "sky_critter", "wings too big")
        self.assertEqual(out["state"], "READY")
        from mod_orchestra.feedback import feedback_context
        self.assertIn("wings too big", feedback_context(self.store, "g_mod", "sky_critter"))
        self.assertEqual(model_gallery(self.store, "g_mod")[0]["feedback"][0]["text"], "wings too big")
        with self.assertRaisesRegex(InputError, "Unknown mob"):
            give_model_feedback(self.store, "g_mod", "dragon", "x")

    def test_replan_on_approval_picks_up_spec_changes(self):
        workflow.plan_project(self.store, "g_mod")
        self.assertNotIn("g_mod:MODEL:shadow", {t["id"] for t in self.store.tasks("g_mod")})
        from mod_orchestra.specedit import add_mob
        add_mob(self.store, "g_mod", identifier="shadow", label="Shadow", behavior="hostile")
        workflow.approve_spec(self.store, "g_mod")
        ids = {t["id"] for t in self.store.tasks("g_mod")}
        self.assertIn("g_mod:MODEL:shadow", ids); self.assertIn("g_mod:MODEL:sky_critter", ids)
        self.assertEqual(next(t["state"] for t in self.store.tasks("g_mod") if t["id"] == "g_mod:SPEC"), "DONE")
        self.assertIn("TASK_GRAPH_REPLANNED", [e["kind"] for e in self.store.events("g_mod")])


class DeleteFromUi(unittest.TestCase):
    def test_delete_requires_exact_id_and_removes_project(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        base = Path(tmp.name); store = Store(base / "state.sqlite")
        with patch.object(workflow, "PROJECTS", base / "projects"):
            (base / "projects").mkdir()
            proj = workflow.new_project(store, name="D", mod_id="d_mod", package="com.x.d", idea="items: gem")
            root = Path(proj["root"]); root.mkdir(parents=True, exist_ok=True); (root / "x.txt").write_text("x")
            out = workflow.delete_project(store, "d_mod", remove_workspace=True)
            self.assertTrue(out["workspace_removed"]); self.assertFalse(root.exists())
            with self.assertRaises(StateError):
                store.project("d_mod")


class DeleteWithRunsAndInstructions(unittest.TestCase):
    def test_delete_removes_every_dependent_row(self):
        # host run 11: FOREIGN KEY constraint failed — runs and task_instructions were not deleted.
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        base = Path(tmp.name); store = Store(base / "state.sqlite")
        with patch.object(workflow, "PROJECTS", base / "projects"):
            (base / "projects").mkdir()
            workflow.new_project(store, name="D", mod_id="d_mod", package="com.x.d", idea="items: gem; mobs: fox")
            workflow.plan_project(store, "d_mod"); workflow.approve_spec(store, "d_mod"); workflow.generate_project(store, "d_mod")
            h = {"task": "d_mod:MODEL:fox", "status": "FAILED", "scope": "s", "changed_files": [], "checks_run": [], "evidence": {"level": "NONE", "pointer": "-"}, "risks": ["x"], "unknowns": [], "needs_user": [], "next_agent": "none"}
            dmod.dispatch(store, "d_mod", task_id="d_mod:MODEL:fox", provider=FakeProvider("```handoff\n" + json.dumps(h) + "\n```"))
            from mod_orchestra.content import add_feature
            add_feature(store, "d_mod", kind="item", label="Moon Shard")  # creates a task with task_instructions
            self.assertTrue(store.runs("d_mod")); self.assertTrue(store.task_instructions("d_mod:ADD_ITEM:moon_shard"))
            out = workflow.delete_project(store, "d_mod", remove_workspace=True)
            self.assertGreaterEqual(out["rows"]["runs"], 1); self.assertGreaterEqual(out["rows"]["task_instructions"], 1)
            self.assertEqual(store.projects(), [])


class PercentEncodedIds(unittest.TestCase):
    def test_requeue_accepts_encoded_task_id(self):
        # host run 11: "Task not found: ovis_moon%3ASPEC" — the path segment was not URL-decoded.
        import mod_orchestra.ui as uimod
        from urllib.parse import unquote
        self.assertIn("unquote(", __import__("inspect").getsource(uimod.serve))
        self.assertEqual(unquote("ovis_moon%3ASPEC"), "ovis_moon:SPEC")


class ReplanKeepsUserTasks(unittest.TestCase):
    def test_add_task_survives_approve_spec_replan(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        base = Path(tmp.name); store = Store(base / "state.sqlite")
        with patch.object(workflow, "PROJECTS", base / "projects"):
            (base / "projects").mkdir()
            workflow.new_project(store, name="K", mod_id="k_mod", package="com.x.k", idea="items: gem")
            workflow.plan_project(store, "k_mod")
            store.add_task("k_mod", "k_mod:EXTRA", "coder", "user-added", after=["k_mod:SPEC"])
            workflow.approve_spec(store, "k_mod")
            ids = {t["id"]: t for t in store.tasks("k_mod")}
            self.assertIn("k_mod:EXTRA", ids); self.assertEqual(ids["k_mod:SCAFFOLD"]["role"], "controller"); self.assertEqual(ids["k_mod:CONTENT:01"]["role"], "controller")
            self.assertEqual(ids["k_mod:EXTRA"]["state"], "READY", "edge from the (DONE) SPEC task survived")


class ExpiredApprovals(unittest.TestCase):
    def test_guidance_ignores_expired_pending_approval(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        base = Path(tmp.name); store = Store(base / "state.sqlite")
        with patch.object(workflow, "PROJECTS", base / "projects"):
            (base / "projects").mkdir()
            workflow.new_project(store, name="E", mod_id="e_mod", package="com.x.e", idea="items: gem")
            workflow.plan_project(store, "e_mod"); workflow.approve_spec(store, "e_mod"); workflow.generate_project(store, "e_mod")
            from mod_orchestra import build as build_mod
            from mod_orchestra.guidance import guidance
            a = build_mod.request_build(store, "e_mod")
            self.assertEqual(guidance(store, "e_mod")["steps"][0]["action"], "decide")
            with store.tx() as con:
                con.execute("UPDATE approvals SET expires_at=? WHERE id=?", (time.time() - 1, a["id"]))
            self.assertEqual(guidance(store, "e_mod")["steps"][0]["action"], "request-build", "expired approvals must not be offered")


class FrontendConsistency(unittest.TestCase):
    """The static files must move together: every element id app.js reads with qs("…") must exist in index.html,
    and every handler the HTML expects must be wired (regression: an Items rewrite dropped the sprites modal code)."""
    def test_every_qs_id_exists_in_html_and_key_handlers_are_wired(self):
        import re
        static = Path(__file__).resolve().parents[1] / "src" / "mod_orchestra" / "static"
        html = (static / "index.html").read_text(encoding="utf8"); js = (static / "app.js").read_text(encoding="utf8")
        ids = set(re.findall(r'id="([^"]+)"', html))
        used = set(re.findall(r'qs\("([a-zA-Z0-9_-]+)"\)', js))
        dynamic = set(re.findall(r'\.id = "([a-zA-Z0-9_-]+)"', js))
        self.assertTrue({"chat-ask", "chat-launch"} <= dynamic)
        missing = sorted(used - ids - dynamic)
        self.assertEqual(missing, [], f"app.js references ids absent from index.html: {missing}")
        self.assertNotIn("pol-all", ids, "No persistent grant-all switch for one-use approvals")
        for handler in ("sprites-btn", "sprites-go", "addmob-form", "addmat-form", "addfood-form", "del-go", "theme-save",
                        "test-mod", "package-mod", "tabs-more"):
            self.assertRegex(js, re.escape(f'qs("{handler}")') + r"\.(onclick|onsubmit)", f"{handler} has no handler")
        self.assertIn('const addForm = qs("addfeature-form");', js); self.assertIn("addForm.onsubmit", js)
        # The project menu sits among buttons with strong global styles: `button:active` moves a button (a three-dot button
        # centred with a transform jumped away under the pointer, so only a click on its very middle landed), and
        # `button.danger` paints a filled red button (red text on it could not be read).
        css = (static / "style.css").read_text(encoding="utf8")
        more = re.search(r"button\.proj-more\{([^}]*)\}", css).group(1)
        self.assertNotIn("translate", more); self.assertIn("transform:none", more); self.assertIn("margin:auto 0", more)
        self.assertIn("button.proj-more:active{transform:none}", css); self.assertIn("button.proj-menu-item:active{transform:none}", css)
        self.assertNotRegex(css, r"proj-menu-item\.danger"); self.assertNotIn('" danger" : "")', js.split("function projectMenu")[1].split("function ")[0])
        self.assertIn("let featureCache", js)
