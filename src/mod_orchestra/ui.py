"""Local-only browser GUI with per-process bearer token; no silent shell or network install."""
from __future__ import annotations
from dataclasses import asdict
import sqlite3
import threading
from time import monotonic
import json
import os
import re
from pathlib import Path
import secrets
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from urllib.parse import urlparse, parse_qs, unquote
from .state import Store, StateError
from .job_queue import JobQueue
from .validation import InputError
from .config import PROFILE
from .doctor import inspect
from .workflow import new_project, preview_project, start_from_idea, plan_project, approve_spec, generate_project, summary
from .build import request_build, build_project, tail_log, approval_current, package_jar, reconcile_execution
from .diagnostics import project_diagnose
from .dispatch import dispatch, dispatch_with_retry, orchestrate, pick_task, provider_for
from .provider import DESIGN_MAX_CALLS, PROVIDER_CAPABILITIES, capabilities_for, design_task
from .guidance import guidance
from .feedback import model_gallery, file_for_ui, give_model_feedback
from .interpreter import answer
from .smoke import request_smoke, server_smoke, request_client, run_client
from .game_assets import ASSET_KIND, request_assets, prepare_assets
from .evidence import record_evidence
from .fabric import mod_version, validate_generated
from .redact import redact
from . import quota, update_drafts

MAX_BODY = 7_000_000  # texture (≤2 MB) and sound (≤5 MB) uploads arrive base64-encoded
STATIC_IMAGES = {
    "/ship-scout.png": "image/png", "/ship-orbiter.png": "image/png",
    "/favicon.ico": "image/x-icon", "/favicon.png": "image/png", "/apple-touch-icon.png": "image/png",
    "/blockminion.png": "image/png", "/building-192.webp": "image/webp", "/building-still.png": "image/png",
    "/mascot-planning.png": "image/png", "/mascot-ready.png": "image/png", "/mascot-repair.png": "image/png",
}

def _save_settings(store, payload):
    from .dispatch import PROVIDER_NAMES, provider_name_for
    if "expected_provider" in payload and (payload["expected_provider"] != provider_name_for(store)
            or ("provider" in payload and payload["provider"] != payload["expected_provider"]
                and ("model" in payload or "role_models" in payload))):
        raise StateError("The selected provider changed. Review Settings before saving.")
    if "provider" in payload:
        name = payload.get("provider")
        if name not in PROVIDER_NAMES and name is not None:
            raise InputError(f"provider must be one of {', '.join(PROVIDER_NAMES)}")
        store.set_global("provider", name)   # None clears the saved choice (back to env / default)
    if "model" in payload:   # the model of the runtime now in force; empty clears it (the CLI picks its own default)
        model = (payload.get("model") or "").strip() or None
        if model is not None and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._()\-]{0,79}", model):
            raise InputError("model may only contain letters, digits, spaces and . _ ( ) -  (as printed by `agy models`)")
        store.set_global("model:" + provider_name_for(store), model)
    if "role_models" in payload:   # {role: model} for the runtime now in force; an empty model puts the role back on the runtime's
        from .provider import MODEL_NAME, ROLES_WITH_TASKS
        given = payload.get("role_models")
        if not isinstance(given, dict):
            raise InputError("role_models must be an object {role: model}")
        key = "role_models:" + provider_name_for(store)
        saved = dict(store.get_global(key) or {})
        for role, model in given.items():
            if role not in ROLES_WITH_TASKS:
                raise InputError(f"no role {role!r}; roles that run tasks: {', '.join(ROLES_WITH_TASKS)}")
            model = (model or "").strip() if isinstance(model, str) or model is None else None
            if model is None or (model and not MODEL_NAME.fullmatch(model)):
                raise InputError(f"the model for {role} may only contain letters, digits, spaces and . _ ( ) [ ] : -")
            saved.pop(role, None)
            if model:
                saved[role] = model
        store.set_global(key, saved or None)
    current = provider_name_for(store)
    return {"provider": current, "saved": store.get_global("provider"), "model": store.get_global("model:" + current),
            "designer_model": provider_for(store).model_for("designer"),
            "role_models": store.get_global("role_models:" + current) or {}}


def _worldgen(project):
    """A read-only view of declarations for the active version, including update drafts."""
    spec = project["spec"]
    return {**{k: spec.get(k, []) for k in ("structures", "biomes", "dimensions", "ores")},
            "mobs": [m["identifier"] for m in spec.get("mobs", [])],
            "blocks": [f["identifier"] for f in spec.get("features", []) if f["kind"] == "block"],
            "generated": project["status"] in ("SOURCE_GENERATED_UNVERIFIED", "BUILD_PASSED_GAME_UNTESTED",
                                                "BUILD_FAILED", "GAME_VERIFIED")}


def _job_revision(store, pid, provider):
    """Bind the user's click to this workspace and the work visible before a possible wait."""
    from .conversation import ConversationTransaction
    with store.tx() as connection:
        local = ConversationTransaction(store, connection)
        if local.get_setting(pid, "execution_lock"):
            raise StateError("Finish or reconcile the current execution before starting another job.")
        state = {"project": local.project(pid), "workspace": local.get_setting(pid, "update_draft", {}).get("key")}
        if provider is not None:
            current = provider_for(local)
            if (current.name, current.model, current.role_models) != (provider.name, provider.model, provider.role_models):
                raise StateError("The provider or model changed. Review Settings and start again.")
            # Task versions alone don't cover corrections, incoming messages or changes to plan settings.
            state["tasks"] = local.tasks(pid)
            state["instructions"] = list(map(tuple, connection.execute(
                "SELECT i.task_id, i.text FROM task_instructions i JOIN tasks t ON t.id=i.task_id "
                "WHERE t.project_id=? ORDER BY i.task_id", (pid,))))
            state["last_event"] = connection.execute("SELECT MAX(id) FROM events WHERE project_id=?", (pid,)).fetchone()[0]
            state["last_message"] = connection.execute("SELECT MAX(id) FROM chat WHERE project_id=?", (pid,)).fetchone()[0]
        return Store.digest("ui-job", state)


def serve(store: Store, port: int = 8765) -> None:
    if not 1024 <= port <= 65535:
        raise ValueError("Use a port between 1024 and 65535")
    token = secrets.token_urlsafe(32)
    origin = f"http://127.0.0.1:{port}"

    jobs = JobQueue(store)
    # Serialize project changes and job admission without holding a global lock over a build.
    commands = [threading.Lock() for _ in range(64)]

    def start_job(pid, job, fn, *, provider=None, **options):
        revision = _job_revision(store, pid, provider)

        def checked():
            if _job_revision(store, pid, provider) != revision:
                raise StateError("The project or task changed while waiting. Review it before starting again.")
            return fn()

        return jobs.submit(pid, job, checked, **options)

    def selected_provider(payload: dict):
        provider = provider_for(store)
        if "provider" in payload and payload["provider"] != provider.name:
            raise StateError("The selected provider changed. Review the request again.")
        return provider

    def pair_options(pid, provider):
        # Capture eligibility at approval. A later limit increase must not turn a
        # queued serial job into a concurrent one. Each reservation rechecks capacity.
        if jobs.limit > 1 and capabilities_for(provider.name).execution == "direct":
            return {"extra_slot": lambda: jobs.extra_slot(pid)}
        return {}

    def start_dispatch(pid: str, payload: dict) -> dict:
        task_id = payload.get("task") or None
        provider = selected_provider(payload)
        if capabilities_for(provider.name).execution != "direct":
            if not isinstance(task_id, str):
                raise InputError("Select the specific task you want to run.")
            if design_task(pid, task_id, "designer"):
                if (payload.get("provider") != provider.name or "designer_model" not in payload
                        or payload["designer_model"] != provider.model_for("designer")
                        or payload.get("design_rounds") != DESIGN_MAX_CALLS):
                    raise StateError("Review the designer, model and maximum number of calls before starting.")
                provider.confirmed_design_revision = check_design_revision(pid, task_id, payload)
        if task_id is None:
            task_id = pick_task(store, pid, None)["id"]
        return start_job(pid, "dispatch", lambda: dispatch_with_retry(store, pid, task_id=task_id, provider=provider),
                         provider=provider)

    def send_message(pid, payload):
        from .conversation import ConversationTransaction, prepare_send
        with store.tx() as connection:
            local = ConversationTransaction(store, connection)
            provider = provider_for(local)
            task, fresh = prepare_send(local, pid, payload, provider)
            if not fresh:
                return {"task": task, "saved": True, "started": False, "already_saved": True,
                        "error": "This message was already saved. Check Activity before retrying."}
            provider.text_only_confirmed = payload.get("text_only") is True
        try:
            job = start_job(pid, "dispatch", lambda: dispatch(store, pid, task_id=task, provider=provider),
                            provider=provider)
            return job | {"task": task, "saved": True}
        except Exception:
            return {"task": task, "saved": True, "started": False,
                    "error": "Message saved. Check Activity before retrying."}

    def check_design_revision(pid, task_id, payload):
        from .dispatch import design_revision
        current = design_revision(store, pid, task_id)
        if not current or payload.get("design_revision") != current:
            raise StateError("The design request changed. Review the current task again.")
        return current

    def start_autopilot(pid: str, payload: dict, *, approve_revision: str | None = None):
        from .plan_run import MAX_SECONDS
        deadline = monotonic() + MAX_SECONDS
        provider = selected_provider(payload)
        runs, cost = int(payload.get("max_runs", 5)), float(payload.get("max_cost_usd", 5.0))
        if not (1 <= runs <= 50 and 0.5 <= cost <= 50):
            raise InputError("Check the run count and spending limit.")
        if approve_revision is not None:
            approve_spec(store, pid, ui_revision=approve_revision)
        options = pair_options(pid, provider)

        def run_autopilot():
            remaining = int(deadline - monotonic())
            if remaining <= 0:
                raise StateError("The Autopilot time limit expired while waiting. Review and start again.")
            return orchestrate(store, pid, provider=provider, max_runs=runs, max_cost_usd=cost,
                               max_seconds=remaining, **options)

        return start_job(pid, "orchestrate", run_autopilot, provider=provider)

    def decide(approval_id: str, payload: dict, pid: str) -> dict:
        grant = payload.get("grant")
        if type(grant) is not bool:
            raise InputError("Choose whether to grant or deny this request.")
        request = next((a for a in store.approvals(pid) if a["id"] == approval_id), None)
        if not request or (grant and not approval_current(store, pid, request)):
            raise StateError("Request no longer matches this project. Review it again.")
        store.decide_approval(approval_id, grant, eula=payload.get("eula") is True, network=payload.get("network") is True)
        return {"id": approval_id, "status": "GRANT" if grant else "DENY"}

    def selection(payload: dict) -> dict:
        if not all(isinstance(payload.get(k), str) and payload[k] for k in ("version", "revision")):
            raise InputError("Select the current built version and try again.")
        return {k: payload[k] for k in ("version", "revision")}

    def run_detail(run_id: str) -> dict:
        for p in store.projects():
            for r in store.runs(p["id"]):
                if r["id"] == run_id:
                    log = Path(r["log_path"]) if r.get("log_path") else None
                    tail = ""
                    live = []
                    if log and log.is_file():
                        text = log.read_bytes()[-262144:].decode("utf-8", "replace")
                        tail = redact("\n".join(text.splitlines()[-150:]))
                        from .provider import live_summary
                        live = [redact(l) for l in live_summary(text)]
                    return r | {"log_tail": tail, "live": live}
        raise InputError("Run not found")

    class Handler(BaseHTTPRequestHandler):
        server_version = "CraftCtlLocal/0.1"
        def log_message(self, fmt, *args):
            pass  # Do not log secrets or request bodies.

        def response(self, data: object, code: int = 200) -> None:
            raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def authorized(self) -> bool:
            host = self.headers.get("Host", "")
            return host == f"127.0.0.1:{port}" and self.headers.get("Authorization") == "Bearer " + token

        def handle_api(self, body: dict | None = None, *, approval_project=None):
            path = unquote(urlparse(self.path).path)  # ids may arrive percent-encoded (task ids contain ':')
            payload = body or {}
            if "hook_side" in payload and (payload.get("automatic") is not True
                                           or not re.fullmatch(r"/api/project/[^/]+/chat-(launch|resume)", path)):
                raise InputError("Fabric hooks require a reviewed coding step in the chat plan.")
            if self.command == "GET":
                if path == "/api/profile":
                    return {"minecraft": PROFILE["minecraft"], "loader": PROFILE["loader"],
                            "loader_version": PROFILE["fabric_loader"]}
                if path == "/api/doctor": return inspect()
                if path == "/api/quota": return quota.snapshot(store)
                if path == "/api/settings":
                    from .design_bridge import available as design_available
                    from .dispatch import provider_name_for, PROVIDER_NAMES
                    from .provider import ClaudeCodeProvider, GeminiCliProvider, AntigravityCliProvider
                    current = provider_name_for(store)
                    from .provider import ROLES_WITH_TASKS, PLANNING_ONLY, planning_blocked
                    return {"provider": current, "minion_limit": jobs.limit,
                            "dispatch_blocked": planning_blocked(), "planning_only": list(PLANNING_ONLY),
                            "capabilities": {name: asdict(policy) for name, policy in PROVIDER_CAPABILITIES.items()},
                            "design_available": design_available(),
                            "designer_model": provider_for(store).model_for("designer"),
                            "saved": store.get_global("provider"), "env": os.environ.get("CRAFTCTL_PROVIDER"),
                            "model": store.get_global("model:" + current),
                            "model_env": os.environ.get({"antigravity-cli": "CRAFTCTL_AGY_MODEL", "claude-code": "CRAFTCTL_CLAUDE_MODEL"}.get(current, "CRAFTCTL_GEMINI_MODEL")),
                            "roles": list(ROLES_WITH_TASKS), "role_models": store.get_global("role_models:" + current) or {},
                            "choices": [n for n in PROVIDER_NAMES if n != "fake"],
                            "available": {"claude-code": ClaudeCodeProvider().available(), "gemini-cli": GeminiCliProvider().available(),
                                          "antigravity-cli": AntigravityCliProvider().available()}}
                if path == "/api/activity":
                    from .activity import snapshot
                    return snapshot(store, *jobs.activity())
                if path == "/api/projects":
                    return [p | {"version": mod_version(p), "update_active": bool(store.get_setting(p["id"], "update_draft"))}
                            for p in store.projects()]
                if path.startswith("/api/run/"):
                    run_id = path.removeprefix("/api/run/")
                    if "/" in run_id: raise InputError("Unexpected run path")
                    return run_detail(run_id)
                if path.startswith("/api/project/"):
                    parts = path.strip("/").split("/")
                    if len(parts) == 3:
                        pid = parts[2]
                        js = jobs.status(pid)
                        busy = bool(js and (js["running"] or js["queued"]))
                        data = summary(store, pid, busy=busy)
                        if js and js.get("pair_reserved"):
                            from .activity import pair_running
                            js["paired"] = pair_running(data["runs_all"], js["started_at"])
                        for task in data["tasks"]:
                            task["design_mediated"] = design_task(pid, task["id"], task["role"])
                            if task["design_mediated"] and task["state"] in ("READY", "FAILED", "WAITING_USER", "BLOCKED"):
                                from .dispatch import design_provider, design_revision
                                try:
                                    task["design_provider"] = design_provider(store, pid, task["id"])
                                    task["design_revision"] = design_revision(store, pid, task["id"])
                                except (StateError, InputError, OSError) as exc:
                                    task.update(design_mediated=False, design_error=redact(str(exc))[:350])
                        update = update_drafts.view(store, pid, data["release"])
                        if store.project(pid)["root"] != data["root"]:
                            raise StateError("The active version changed. Reopen this project.")
                        return data | {"dispatching": busy, "job": js, "update": update,
                                       "guidance": guidance(store, pid, release=data["release"], approvals=data["approvals"]),
                                       "gallery": model_gallery(store, pid)}
                    if len(parts) != 4: raise InputError("Unexpected subpath")
                    pid, op = parts[2], parts[3]
                    if op == "runs": return store.runs(pid)
                    if op == "worldgen": return _worldgen(store.project(pid))
                    if op == "backups":
                        from .backups import listing
                        return listing(store, pid)
                    if op == "guidance": return guidance(store, pid)
                    if op == "gallery": return model_gallery(store, pid)
                    if op == "job": return jobs.status(pid) or {"job": None, "running": False, "queued": False}
                    if op == "autopilot":
                        from .dispatch import autopilot_policy
                        return autopilot_policy(store, pid)
                    if op == "items":
                        from .catalog import item_catalog
                        return item_catalog(store, pid)
                    if op == "map":
                        from .modmap import mod_map
                        from .mapmeta import load as load_map_meta
                        return mod_map(store, pid) | {"meta": load_map_meta(store, pid)}   # the user's organisation rides beside the graph, never inside it
                    if op == "art":
                        from .content import list_art
                        return list_art(store, pid)
                    if op == "chat":
                        from .chat import view
                        return view(store, pid)
                    if op == "made":
                        from .made import view as made_view
                        return made_view(store, pid)
                    if op == "projectiles":
                        from .model3d import projectile_assets
                        return projectile_assets(store, pid)
                    if op == "hold-styles":
                        from .model3d import _index as _m3d_index
                        from .pose import STYLES, CONTEXTS
                        return {"styles": _m3d_index(Path(store.project(pid)["root"]), pid)[1].get("styles") or {}, "all": list(STYLES), "contexts": list(CONTEXTS)}
                    if op == "features":
                        from .content import list_features
                        return list_features(store, pid)
                    if op == "contact-sheet":
                        from .content import latest_contact_sheet
                        return {"path": latest_contact_sheet(store, pid)}
                    if op == "logs": return {"text": tail_log(store, pid, 200)}
                    if op == "diagnose": return project_diagnose(store, pid)
                    if op == "validate":
                        root = Path(store.project(pid)["root"])
                        if not (root / ".mod-orchestra" / "generation-manifest.json").is_file():
                            return {"status": "NO_SOURCE", "checked": 0, "problems": ["No generated source yet"]}
                        return validate_generated(root)
                    raise InputError("Unknown project query")
            else:
                if path == "/api/quota/refresh": return quota.refresh(store, payload)
                if path == "/api/quota/manual": return quota.manual(store, payload)
                if path == "/api/settings":
                    if "minion_limit" in payload:
                        if set(payload) != {"minion_limit"}:
                            raise InputError("Save the minion limit separately.")
                        return jobs.configure(payload["minion_limit"])
                    from .conversation import ConversationTransaction
                    with store.tx() as connection:
                        return _save_settings(ConversationTransaction(store, connection), payload)
                if path == "/api/projects/preview":
                    return preview_project(store, payload.get("name"))
                if path == "/api/projects":
                    if set(payload) == {"idea"}:
                        return start_from_idea(store, payload["idea"])
                    if "name" in payload and "idea" in payload and set(payload) <= {"idea", "name", "package", "preview_id", "creative_scope"}:
                        if "preview_id" in payload and not isinstance(payload["preview_id"], str):
                            raise InputError("Invalid preview ID")
                        from . import creative
                        from .conversation import ConversationTransaction
                        level = creative.validate_scope(payload.get(creative.KEY, creative.DEFAULT))
                        with store.tx() as connection:
                            local = ConversationTransaction(store, connection)
                            project = start_from_idea(local, payload["idea"], name=payload["name"] or "",
                                                      package=payload.get("package", ""), preview_id=payload.get("preview_id"))
                            local.set_setting(project["id"], creative.KEY, level, actor="user")
                            return project
                    if set(payload) != {"idea", "name", "id", "package"}:
                        raise InputError("Invalid project fields")
                    return new_project(store, name=payload["name"], mod_id=payload["id"], package=payload["package"],
                                       idea=payload["idea"], conversation=True)
                if path.startswith("/api/project/"):
                    parts = path.strip("/").split("/")
                    if len(parts) != 4:
                        raise InputError("Invalid project command")
                    pid, op = parts[2], parts[3]
                    if op == "cancel-job":
                        if set(payload) != {"id"} or not isinstance(payload["id"], str):
                            raise InputError("Select a queued job.")
                        return jobs.cancel(pid, payload["id"])
                    if op in ("gear-preview", "gear-apply"):
                        from . import gear_edits
                        if op == "gear-preview" and set(payload) == {"text"}:
                            return gear_edits.preview(store, pid, payload["text"])
                        if op == "gear-apply" and set(payload) == {"text", "ids", "revision", "confirmed"}:
                            return gear_edits.apply(store, pid, **payload)
                        raise InputError("Review the current gear selection.")
                    if op == "rehearse-update":
                        from .rehearsal import rehearse
                        if (set(payload) != {"revision", "confirmed", "action"}
                                or payload["action"] not in ("check", "prepare", "cancel")
                                or payload["confirmed"] is not True or not isinstance(payload["revision"], str)):
                            raise InputError("Review the current update first.")
                        return rehearse(store, pid, **payload)
                    if op in ("start-update", "discard-update"):
                        if op == "start-update":
                            result = update_drafts.start(store, pid, **selection(payload), confirmed=payload.get("confirmed"))
                        else:
                            result = update_drafts.discard(store, pid, key=payload.get("key"), revision=payload.get("revision"),
                                                           confirmed=payload.get("confirmed"))
                        jobs.forget(pid)
                        return result
                    if op in ("build", "build-bg", "run-client", "prepare-assets", "gametest", "server-smoke"):
                        from .gametest import run_gametest
                        if op == "prepare-assets" and set(payload) != {"approval_id"}:
                            raise InputError("Only a reviewed game file request can run.")
                        job = "build" if op == "build-bg" else op
                        kind, run = {
                            "build": ("execute_gradle_build", build_project),
                            "prepare-assets": (ASSET_KIND, prepare_assets),
                            "run-client": ("run_minecraft_client", run_client),
                            "gametest": ("run_gametests", run_gametest),
                            "server-smoke": ("run_dedicated_server_smoke", server_smoke),
                        }[job]
                        approval_id = payload.get("approval_id")

                        def check_grant():
                            if not any(a["id"] == approval_id and a["kind"] == kind and a["state"] == "GRANTED"
                                       and approval_current(store, pid, a) for a in store.approvals(pid)):
                                raise StateError("Review the current version and grant one run before starting.")

                        def execute_once():
                            # Grants can expire while queued. The execution function still consumes exactly one.
                            check_grant()
                            return run(store, pid, approval_id)

                        check_grant()
                        return start_job(pid, job, execute_once, synchronous=op == "build")
                    if op == "request-client": return request_client(store, pid, **selection(payload))
                    if op == "request-assets":
                        if set(payload) != {"version", "revision"}:
                            raise InputError("Select the current release only.")
                        return request_assets(store, pid, **selection(payload))
                    if op == "package": return package_jar(store, pid, **selection(payload))
                    if op == "package-bundle":
                        from .delivery import package_bundle
                        if set(payload) != {"version", "revision", "language"} or payload["language"] not in ("en", "es"):
                            raise InputError("Review the current release and language.")
                        return package_bundle(store, pid, **selection(payload), language=payload["language"])
                    if op == "reconcile-execution":
                        return reconcile_execution(store, pid, confirmed_stopped=payload.get("confirmed_stopped") is True)
                    if op == "plan": return plan_project(store, pid)
                    if op == "approve":
                        revision = payload.get("spec_revision", "")
                        if not isinstance(revision, str):
                            raise InputError("Review the current draft before approving.")
                        if payload.get("autopilot") is True:
                            job = start_autopilot(pid, payload, approve_revision=revision)
                            return {"status": "SPEC_APPROVED", "autopilot": True, **job}
                        approve_spec(store, pid, ui_revision=revision)
                        return {"status": "SPEC_APPROVED"}
                    if op == "generate": return generate_project(store, pid)
                    if op == "request-build":
                        if "revision" in payload and not isinstance(payload["revision"], str):
                            raise InputError("Select a build revision before requesting review.")
                        return request_build(store, pid, revision=payload.get("revision"))
                    if op == "dispatch": return start_dispatch(pid, payload)
                    if op == "orchestrate": return start_autopilot(pid, payload)
                    if op == "request-smoke": return request_smoke(store, pid)
                    if op == "request-gametest":
                        from .gametest import request_gametest
                        return request_gametest(store, pid)
                    if op == "answer": return answer(store, pid, payload.get("text", ""))
                    if op == "add-mob":
                        from .models import add_mob_after_generation
                        from .spec import Mob
                        from .specedit import add_mob as add_mob_spec
                        from .spec import coerce_spawn
                        m = Mob(identifier=str(payload.get("identifier", "")).strip(), label=str(payload.get("label", "")).strip() or str(payload.get("identifier", "")),
                                behavior=str(payload.get("behavior", "passive")), drops=tuple(payload.get("drops") or ()), spawn=coerce_spawn(payload.get("spawn")),
                                body_plan=str(payload.get("body_plan", "quadruped")))
                        if store.project(pid)["status"] in ("SOURCE_GENERATED_UNVERIFIED", "BUILD_PASSED_GAME_UNTESTED", "BUILD_FAILED", "GAME_VERIFIED"):
                            return add_mob_after_generation(store, pid, m)
                        return add_mob_spec(store, pid, identifier=m.identifier, label=m.label, behavior=m.behavior, drops=list(m.drops), spawn=payload.get("spawn"), body_plan=m.body_plan)
                    if op == "autopilot":
                        from .dispatch import autopilot_policy
                        if any(payload.values()):
                            raise InputError("Autopilot pauses for your approval at each gate.")
                        return autopilot_policy(store, pid)
                    if op in ("backup", "restore", "delete-backup"):
                        from . import backups
                        if op == "backup":
                            return backups.create(store, pid, str(payload.get("note") or ""))
                        if op == "restore":
                            return backups.restore(store, pid, str(payload.get("backup") or ""))
                        return backups.remove(store, pid, str(payload.get("backup") or ""))
                    if op == "delete":
                        from .workflow import delete_project
                        if payload.get("confirm") != pid:
                            raise InputError("Type the project id to confirm deletion")
                        result = delete_project(store, pid, remove_workspace=bool(payload.get("workspace")))
                        jobs.forget(pid)
                        return result
                    if op == "add-feature":
                        from .content import add_feature
                        return add_feature(store, pid, kind=str(payload.get("kind", "item")), label=str(payload.get("label", "")), identifier=payload.get("identifier") or None,
                                           shape=str(payload.get("shape") or ""), color=str(payload.get("color") or ""),
                                           tool=str(payload.get("tool") or ""), mining_level=str(payload.get("mining_level") or ""), variants=[str(v) for v in (payload.get("variants") or [])])
                    if op == "worldgen":
                        return _worldgen(store.project(pid))
                    if op == "add-structure":
                        from .specedit import add_structure
                        return add_structure(store, pid, identifier=str(payload.get("identifier", "")), label=str(payload.get("label", "")), layers=[[str(r) for r in l] for l in (payload.get("layers") or [])],
                                             legend={str(k): str(v) for k, v in (payload.get("legend") or {}).items()}, spacing=int(payload.get("spacing", 32)), separation=int(payload.get("separation", 8)),
                                             biomes=[str(b) for b in (payload.get("biomes") or [])] or None, step=str(payload.get("step") or "surface_structures"))
                    if op == "add-biome":
                        from .specedit import add_biome
                        return add_biome(store, pid, identifier=str(payload.get("identifier", "")), label=str(payload.get("label", "")), base=payload.get("base") or "plains",
                                         temperature=payload.get("temperature"), downfall=payload.get("downfall"), sky_color=payload.get("sky_color"), fog_color=payload.get("fog_color"),
                                         water_color=payload.get("water_color"), grass_color=payload.get("grass_color") or "", foliage_color=payload.get("foliage_color") or "", mobs=payload.get("mobs") or [])
                    if op == "add-dimension":
                        from .specedit import add_dimension
                        return add_dimension(store, pid, identifier=str(payload.get("identifier", "")), label=str(payload.get("label", "")), biomes=payload.get("biomes") or [],
                                             sky=payload.get("sky") or "overworld", fixed_time=int(payload.get("fixed_time", -1)), noise=payload.get("noise") or "minecraft:overworld")
                    if op == "set-variants":
                        from .specedit import set_variants
                        return set_variants(store, pid, str(payload.get("block", "")), [str(v) for v in (payload.get("variants") or [])])
                    if op == "add-enchantment":
                        from .content import add_enchantment_any
                        return add_enchantment_any(store, pid, identifier=str(payload.get("identifier", "")), label=str(payload.get("label", "")), kind=str(payload.get("kind", "damage")),
                                                   max_level=int(payload.get("max_level", 3)), items=payload.get("items") or None, weight=int(payload.get("weight", 5)))
                    if op == "add-ore":
                        from .content import add_ore_any
                        return add_ore_any(store, pid, **{k: v for k, v in payload.items()})
                    if op == "add-material":
                        from .content import add_material_any
                        return add_material_any(store, pid, **{k: v for k, v in payload.items()})
                    if op == "add-food":
                        from .content import add_food_any
                        return add_food_any(store, pid, **{k: v for k, v in payload.items()})
                    if op == "map-layout":
                        store.set_setting(pid, "map_layout", {str(k): v for k, v in (payload.get("layout") or {}).items() if isinstance(v, dict)})
                        return {"saved": True}
                    if op == "map-meta":   # folders, tags and positions: view metadata only, no file of the mod changes
                        from .mapmeta import save as save_map_meta
                        return {"meta": save_map_meta(store, pid, payload.get("meta"))}
                    if op == "feature":
                        from .modmap import request_feature
                        return request_feature(store, pid, title=str(payload.get("title", "")), description=str(payload.get("description", "")),
                                               acceptance=[str(a) for a in (payload.get("acceptance") or [])], derived_from=[str(d) for d in (payload.get("derived_from") or [])])
                    if op == "chat-scope":
                        from .conversation import ConversationTransaction, change_scope
                        with store.tx() as connection:
                            return change_scope(ConversationTransaction(store, connection), pid, payload)
                    if op == "chat-send":
                        return send_message(pid, payload)
                    if op == "chat":
                        from .chat import send
                        if payload.get("attachments") and not capabilities_for(selected_provider(payload).name).attachments:
                            raise InputError("This provider cannot read attachments.")
                        return send(store, pid, str(payload.get("text", "")), [str(a) for a in (payload.get("attachments") or [])][:50], [str(t) for t in (payload.get("tasks") or [])][:50])
                    if op == "chat-attach":   # one file per request (base64): what it is is decided by its bytes
                        from .attachments import add_base64
                        from .conversation import is_draft
                        if is_draft(store, pid) or not capabilities_for(selected_provider(payload).name).attachments:
                            raise InputError("Attachments require a generated project and a file-capable provider.")
                        return add_base64(store, pid, str(payload.get("name", "")), str(payload.get("data_base64", "")))
                    if op == "chat-detach":
                        from .attachments import remove
                        return remove(store, pid, str(payload.get("id", "")))
                    if op == "chat-stop": return jobs.stop(pid, payload.get("run_revision"))
                    if op == "chat-remove":
                        from .removal_apply import execute
                        return execute(store, pid, payload)
                    if op in ("chat-launch", "chat-resume"):
                        consent_started = monotonic()
                        from .chat import launch
                        if not isinstance(payload.get("turn"), str) or not payload["turn"]:
                            raise InputError("Review the latest plan before launching it.")
                        from .conversation import ConversationTransaction
                        with store.tx() as connection:
                            local = ConversationTransaction(store, connection)
                            if op == "chat-launch" and "automatic" not in payload:
                                if payload.get("provider") != provider_for(local).name or not payload.get("plan_revision"):
                                    raise StateError("Review the latest provider and plan before launching.")
                                return launch(local, pid, expected_turn=payload["turn"], revision=payload["plan_revision"])
                            from . import plan_run
                            approved = plan_run.prepare(local, pid, payload, resume=op == "chat-resume")
                            provider = provider_for(local)
                            options = pair_options(pid, provider)
                        stop = threading.Event() if payload.get("bounded") is True or options else None

                        def run_plan():
                            return plan_run.run(store, pid, *approved, stop=stop, consent_started=consent_started,
                                                **options)

                        return start_job(pid, "orchestrate", run_plan, provider=provider, stop=stop,
                                         run_revision=payload.get("run_revision"))
                    if op == "made-adopt":   # something found in the code becomes tracked content (a card)
                        from .made import adopt
                        return adopt(store, pid, str(payload.get("id", "")), kind=payload.get("kind") or None, card=payload.get("card") or None, what=str(payload.get("what") or ""))
                    if op == "made-ignore":
                        from .made import ignore
                        return ignore(store, pid, str(payload.get("id", "")), bool(payload.get("ignored", True)))
                    if op == "made-scan":
                        from .made import scan
                        return scan(store, pid)
                    if op == "chat-skip":
                        from .chat import skip_step
                        from .conversation import ConversationTransaction
                        with store.tx() as connection:
                            return skip_step(ConversationTransaction(store, connection), pid,
                                             int(payload.get("step") or 0), revision=payload.get("skip_revision"))
                    if op == "chat-sample":
                        from . import playable_sample
                        return playable_sample.decide(store, pid, payload)
                    if op == "chat-brief":
                        from .plan_brief import save
                        return save(store, pid, payload)
                    if op == "chat-approve-draft":
                        from .plan_brief import approve_draft
                        return approve_draft(store, pid, payload)
                    if op == "chat-review":
                        from .chat import review_decision
                        return review_decision(store, pid, payload)
                    if op == "chat-discard":
                        from .chat import discard
                        if not payload.get("revision"):
                            raise InputError("Review the current plan before discarding it.")
                        return discard(store, pid, revision=payload["revision"])
                    if op == "ask":
                        from .ask import request_ask
                        return request_ask(store, pid, str(payload.get("text", "")))
                    if op == "animate":
                        from .animate import request_animate
                        kind, ident = str(payload.get("kind", "")), str(payload.get("ident", ""))
                        prior = payload.get("replace_task")
                        if prior:
                            from .provider import design_target
                            failed = any(t["id"] == prior and t["state"] == "FAILED" for t in store.tasks(pid))
                            if (not failed or not design_task(pid, prior, "designer") or ":ANIMATE:" not in prior
                                    or design_target(prior) != (kind, ident)):
                                raise StateError("Only a failed animation request for this asset can be replaced.")
                            check_design_revision(pid, prior, payload)
                        return request_animate(store, pid, kind, ident, list(payload.get("anims") or []),
                                               [str(r) for r in payload.get("remove") or []], str(payload.get("notes", "")),
                                               replace_task=prior)
                    if op == "reinstall-3d":
                        from .model3d import reinstall_item3d
                        return reinstall_item3d(store, pid, str(payload.get("item", "")))
                    if op == "item3d":
                        from .model3d import request_item3d
                        return request_item3d(store, pid, str(payload.get("item", "")), str(payload.get("notes", "")))
                    if op == "proj3d":
                        from .model3d import request_proj3d
                        return request_proj3d(store, pid, str(payload.get("projectile", "")), str(payload.get("notes", "")))
                    if op == "block3d":
                        from .blocks3d import request_block3d
                        return request_block3d(store, pid, str(payload.get("block", "")), str(payload.get("notes", "")))
                    if op == "hold":
                        from .model3d import set_hold
                        return set_hold(store, pid, str(payload.get("item", "")), style=payload.get("style"), front=payload.get("front"), top=payload.get("top"),
                                        size=payload.get("size"))
                    if op == "hold-style":
                        from .model3d import set_style_tweaks
                        return set_style_tweaks(store, pid, str(payload.get("style", "")), dict(payload.get("tweaks") or {}))
                    if op == "item3d-estimate":
                        from .model3d import designer_cost
                        return designer_cost(store)
                    if op == "art-pass":
                        from .artreq import request_art_pass
                        return request_art_pass(store, pid, str(payload.get("card", "")))
                    if op == "change":
                        from .modmap import request_change
                        return request_change(store, pid, str(payload.get("card", "")), str(payload.get("request", "")), [str(c) for c in payload.get("cards") or []])
                    if op == "card":
                        from .modmap import update_card
                        return update_card(store, pid, str(payload.get("card", "")), by="user", description=payload.get("description"),
                                           acceptance=payload.get("acceptance"), note=payload.get("note") or "edited by the user")
                    if op == "armor3d-design":
                        from .armor3d import request_armor3d
                        return request_armor3d(store, pid, str(payload.get("material", "")), str(payload.get("notes") or ""))
                    if op == "armor-design":
                        from .models import request_armor_design
                        return request_armor_design(store, pid, str(payload.get("material", "")), str(payload.get("notes") or ""))
                    if op == "theme":
                        from .specedit import set_theme
                        return set_theme(store, pid, str(payload.get("theme") or ""))
                    if op == "sprites":
                        from .models import request_sprites
                        return request_sprites(store, pid, list(payload.get("identifiers") or []), str(payload.get("notes") or ""), list(payload.get("armor") or []))
                    if op == "restore-sprites":
                        from .content import restore_designer_sprites
                        return restore_designer_sprites(store, pid)
                    if op == "retint-armor":
                        from .content import retint_armor
                        return retint_armor(store, pid, str(payload.get("material", "")), str(payload.get("color") or ""), str(payload.get("accent") or ""), match_icon=bool(payload.get("match_icon")))
                    if op == "set-sound":
                        from .content import set_sound_file
                        return set_sound_file(store, pid, identifier=str(payload.get("identifier", "")), ogg_base64=str(payload.get("ogg_base64", "")))
                    if op == "set-texture":
                        from .content import set_texture
                        return set_texture(store, pid, kind=str(payload.get("kind", "item")), identifier=str(payload.get("identifier", "")), png_base64=str(payload.get("png_base64", "")))
                    if op == "reference":
                        from .references import add_reference
                        return add_reference(store, pid, str(payload.get("mob", "")), str(payload.get("data", "")))
                    if op == "remove-reference":
                        from .references import remove_reference
                        return remove_reference(store, pid, str(payload.get("mob", "")), str(payload.get("name", "")))
                    if op == "behavior-carriers":
                        from .content import set_behavior_carriers
                        return set_behavior_carriers(store, pid, str(payload.get("behavior", "")), list(payload.get("carriers") or []))
                    if op == "set-art":
                        from .content import set_art
                        return set_art(store, pid, str(payload.get("kind", "")), str(payload.get("identifier", "")), concept=str(payload.get("concept", "")),
                                       tags=payload.get("tags") or [], silhouette=str(payload.get("silhouette", "")),
                                       reference=str(payload.get("reference", "")), avoid=payload.get("avoid") or [],
                                       mood=payload.get("mood") if isinstance(payload.get("mood"), dict) else None)
                    if op == "rename-feature":
                        from .content import rename_feature
                        return rename_feature(store, pid, str(payload.get("identifier", "")), str(payload.get("label", "")))
                    if op == "remove-feature":
                        from .content import remove_feature
                        return remove_feature(store, pid, str(payload.get("identifier", "")))
                    if op == "open-model":
                        from .feedback import open_in_blockbench
                        kind = "item" if payload.get("item") else "projectile" if payload.get("projectile") else "block" if payload.get("block") else "mob"
                        return open_in_blockbench(store, pid, str(payload.get(kind, "")), kind)
                    if op in ("model-edit", "model-edit-cancel", "model-import", "model-reinstall"):
                        from . import modeledit
                        import base64 as _b64m
                        mob = str(payload.get("mob", ""))
                        if op == "model-edit":
                            return modeledit.request_model_edit(store, pid, mob, str(payload.get("text", "")), may_change=[str(b) for b in payload.get("may_change") or []])
                        if op == "model-edit-cancel":
                            return modeledit.cancel_model_edit(store, pid, mob)
                        if op == "model-reinstall":
                            return modeledit.reinstall_from_blockbench(store, pid, mob)
                        try:
                            files = {k: _b64m.b64decode(str(payload.get(k + "_base64") or ""), validate=True) for k in ("bbmodel", "png")}
                        except ValueError:
                            raise InputError("the files must be base64") from None
                        return modeledit.import_model(store, pid, mob, files)
                    if op == "repair-mob-registration":
                        from .mob_registration import repair
                        return repair(store, pid, str(payload.get("mob", "")), revision=payload.get("revision"),
                                      confirmed=payload.get("confirmed"))
                    if op == "mob-scale":
                        from .models import set_mob_scale
                        return set_mob_scale(store, pid, str(payload.get("mob", "")), payload.get("scale"))
                    if op == "mob-drops":
                        from .models import set_mob_drops
                        return set_mob_drops(store, pid, str(payload.get("mob", "")), list(payload.get("drops") or []))
                    if op == "feedback": return give_model_feedback(store, pid, str(payload.get("mob", "")), str(payload.get("text", "")), scope=str(payload.get("scope") or "all"),
                                                   take=payload.get("take"), mood=payload.get("mood") if isinstance(payload.get("mood"), dict) else None)
                    if op == "decide":
                        return decide(payload["approval_id"], payload, pid)
                    if op == "evidence":
                        from .build import _verified
                        from .execution import execution
                        if payload["level"] not in ("CLIENT_BOOT_PASS", "CONTENT_VERIFIED", "SERVER_BOOT_PASS"):
                            raise InputError("Only game observations can be recorded here.")
                        if not payload.get("revision"):
                            raise StateError("Evidence cannot be attached until you review and build the current project.")
                        observed = selection(payload)
                        with execution(store, pid, "observation"):
                            source, outputs = _verified(store, pid, held=True)
                            if observed != {"version": source["version"], "revision": outputs["revision"]}:
                                raise StateError("The build changed. Check the version you observed.")
                            return record_evidence(store, pid, payload["level"], actor="user",
                                                   note=str(payload.get("note", "")), payload=observed)
                if path.startswith("/api/task/"):
                    parts = path.strip("/").split("/")
                    if len(parts) == 4 and parts[3] == "answer":
                        from .dispatch import answer_task
                        return answer_task(store, parts[2], str(payload.get("text") or ""))
                    if len(parts) != 4 or parts[3] != "requeue": raise InputError("Unknown task command")
                    if "design_revision" in payload:
                        check_design_revision(parts[2].split(":")[0], parts[2], payload)
                    return store.requeue(parts[2], str(payload.get("reason") or "requeued from UI"))
                if path.startswith("/api/approval/") and approval_project is not None:
                    decide(path.removeprefix("/api/approval/"), payload, approval_project)
                    return {"status": "DECIDED"}
            raise InputError("Unknown endpoint")

        def do_GET(self):
            path = urlparse(self.path).path
            if path in STATIC_IMAGES:
                raw = files("mod_orchestra").joinpath("static", path[1:]).read_bytes()
                self.send_response(200); self.send_header("Content-Type", STATIC_IMAGES[path])
                self.send_header("Cache-Control", "private, max-age=86400"); self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw); return
            if path in ("/", "/app.js", "/kit.js", "/quota.js", "/mapcore.js", "/mapview.js", "/style.css"):
                if self.headers.get("Host") != f"127.0.0.1:{port}":
                    return self.response({"error": "Invalid host"}, 403)
                resource = "index.html" if path == "/" else path[1:]
                raw = files("mod_orchestra").joinpath("static", resource).read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8" if path == "/" else "text/javascript; charset=utf-8" if path.endswith(".js") else "text/css; charset=utf-8")
                self.send_header("Cache-Control", "no-store")  # index.html, app.js and style.css must always move together
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                return
            if path.startswith("/api/project/") and path.endswith("/vanilla-texture"):
                qs = parse_qs(urlparse(self.path).query)
                if self.headers.get("Host") != f"127.0.0.1:{port}" or qs.get("token", [""])[0] != token:
                    return self.response({"error": "Unauthorized"}, 403)
                pid = path.strip("/").split("/")[2]
                try:
                    from .catalog import vanilla_texture
                    raw = vanilla_texture(Path(store.project(pid)["root"]), qs.get("kind", ["item"])[0], qs.get("name", [""])[0])
                except (InputError, StateError) as exc:
                    return self.response({"error": str(exc)}, 404)
                self.send_response(200); self.send_header("Content-Type", "image/png"); self.send_header("Cache-Control", "private, max-age=3600")
                self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
                return
            if path.startswith("/api/project/") and path.endswith("/file"):
                # <img src> cannot carry headers: the page passes the token as a query parameter for this one route.
                qs = parse_qs(urlparse(self.path).query)
                if self.headers.get("Host") != f"127.0.0.1:{port}" or qs.get("token", [""])[0] != token:
                    return self.response({"error": "Unauthorized"}, 403)
                pid = path.strip("/").split("/")[2]
                rel, inline = qs.get("path", [""])[0].replace("\\", "/"), True
                try:
                    if rel.startswith("attachments/"):   # a file the user attached in the chat: pictures are shown, the rest is a download
                        from .attachments import file_for_ui as attached_file
                        file_path, ctype, inline = attached_file(store, pid, rel)
                    else:
                        file_path, ctype = file_for_ui(store, pid, rel)
                except (InputError, StateError) as exc:
                    return self.response({"error": str(exc)}, 404)
                raw = file_path.read_bytes()
                self.send_response(200)
                if not inline:
                    self.send_header("Content-Disposition", f'attachment; filename="{file_path.name}"')
                self.send_header("Content-Type", ctype); self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff"); self.send_header("Content-Length", str(len(raw)))
                self.end_headers(); self.wfile.write(raw)
                return
            if not self.authorized(): return self.response({"error": "Unauthorized"}, 403)
            try:
                self.response(self.handle_api())
            except (InputError, StateError, ValueError, KeyError, OSError) as exc:
                self.response({"error": str(exc)}, 400)

        def do_POST(self):
            if not self.authorized() or self.headers.get("Origin") != origin:
                return self.response({"error": "Unauthorized or invalid origin"}, 403)
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 <= size <= MAX_BODY:
                    return self.response({"error": "Request too large"}, 413)
                payload = json.loads(self.rfile.read(size) or b"{}")
                if not isinstance(payload, dict): raise InputError("JSON object required")
                parts = unquote(urlparse(self.path).path).strip("/").split("/")
                legacy_approval = len(parts) == 3 and parts[:2] == ["api", "approval"]
                if legacy_approval or (len(parts) == 4 and parts[:2] in (["api", "project"], ["api", "task"])):
                    if legacy_approval:
                        with store.tx() as con:
                            row = con.execute("SELECT project_id FROM approvals WHERE id=?", (parts[2],)).fetchone()
                        if not row:
                            raise StateError("Approval not found")
                        pid, op = row["project_id"], "decide"
                    else:
                        pid, op = parts[2].split(":", 1)[0], parts[3]
                    with commands[hash(pid) % len(commands)]:
                        workspace = store.get_setting(pid, "update_draft", {}).get("key", "")
                        if self.headers.get("X-BlockMinion-Workspace", "") != workspace:
                            raise StateError("The active version changed. Reopen this project before continuing.")
                        if op not in ("worldgen", "item3d-estimate", "chat-stop", "cancel-job") and jobs.busy(pid):
                            raise StateError("A job is running or queued for this project. Wait for it to finish.")
                        if op not in ("worldgen", "item3d-estimate", "reconcile-execution", "cancel-job") and store.get_setting(pid, "execution_lock"):
                            raise StateError("Finish or reconcile the current execution before making changes.")
                        result = self.handle_api(payload, approval_project=pid if legacy_approval else None)
                    if parts[1] == "project" and op in ("package", "package-bundle"):
                        name, data = result
                        bundle = parts[3] == "package-bundle"
                        suffix = "zip" if bundle else "jar"
                        if not re.fullmatch(r"[A-Za-z0-9._+-]+\." + suffix, name):
                            raise StateError("Invalid artifact name")
                        self.send_response(200)
                        self.send_header("Content-Type", "application/zip" if bundle else "application/java-archive")
                        self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("X-Content-Type-Options", "nosniff")
                        self.send_header("Content-Length", str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                        return
                    self.response(result)
                else:
                    self.response(self.handle_api(payload))
            except (InputError, StateError, ValueError, KeyError, OSError, sqlite3.Error) as exc:
                self.response({"error": str(exc)}, 400)

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        update_drafts.retry_cleanup(store)
        url = f"{origin}/#{token}"
        print("Local app URL: " + url, flush=True)
        print("Access token is stored only in this process. Close the terminal to stop the server.", flush=True)
        try:
            webbrowser.open(url)
        except Exception:
            pass
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            pass
        finally:
            jobs.close()
