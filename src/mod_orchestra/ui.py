"""Local-only browser GUI with per-process bearer token; no silent shell or network install."""
from __future__ import annotations
import sqlite3
import threading
import time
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
from .validation import InputError
from .doctor import inspect
from .workflow import new_project, plan_project, approve_spec, generate_project, summary
from .build import request_build, build_project, tail_log
from .diagnostics import project_diagnose
from .dispatch import dispatch, dispatch_with_retry, orchestrate
from .guidance import guidance
from .feedback import model_gallery, file_for_ui, give_model_feedback
from .interpreter import answer
from .smoke import request_smoke, server_smoke, run_client
from .evidence import record_evidence
from .fabric import validate_generated
from .redact import redact

MAX_BODY = 7_000_000  # texture (≤2 MB) and sound (≤5 MB) uploads arrive base64-encoded

def serve(store: Store, port: int = 8765) -> None:
    if not 1024 <= port <= 65535:
        raise ValueError("Use a port between 1024 and 65535")
    token = secrets.token_urlsafe(32)
    origin = f"http://127.0.0.1:{port}"

    inflight: dict[str, dict] = {}   # pid -> {"thread", "job", "started", "result", "error"}
    inflight_lock = threading.Lock()
    finished_jobs: list[dict] = []   # the last jobs that ended, newest last: the banner shows what finished and where to look

    def start_job(pid: str, job: str, fn) -> dict:
        """The UI is the user: long operations (agent runs, builds, smokes, the game client) run in a
        background thread; the page polls /api/project/<id> whose `job` field shows progress and outcome."""
        with inflight_lock:
            cur = inflight.get(pid)
            if cur and cur["thread"].is_alive():
                raise StateError(f"'{cur['job']}' is still running for this project; wait for it to finish")
            entry = {"job": job, "started": time.time(), "result": None, "error": None}
            def worker():
                try:
                    entry["result"] = fn()
                except Exception as exc:
                    entry["error"] = str(exc)[:500]
                    store.add_event(pid, "controller", "JOB_ERROR", {"job": job, "error": str(exc)[:400]})
                finally:
                    entry["finished"] = time.time()
                    try:
                        from .activity import finished_entry
                        with inflight_lock:
                            finished_jobs.append(finished_entry(store, pid, entry)); del finished_jobs[:-30]
                    except Exception:
                        pass   # the banner is a convenience: it must never break a job
            th = threading.Thread(target=worker, name=f"{job}-{pid}", daemon=True)
            entry["thread"] = th
            inflight[pid] = entry
            th.start()
        return {"started": True, "project": pid, "job": job}

    def job_status(pid: str) -> dict | None:
        e = inflight.get(pid)
        if not e:
            return None
        return {"job": e["job"], "running": e["thread"].is_alive(), "elapsed_s": round(time.time() - e["started"], 1),
                "result": e.get("result") if not e["thread"].is_alive() else None, "error": e.get("error")}

    def start_dispatch(pid: str, task_id: str | None) -> dict:
        return start_job(pid, "dispatch", lambda: dispatch_with_retry(store, pid, task_id=task_id))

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

        def handle_api(self, body: dict | None = None):
            path = unquote(urlparse(self.path).path)  # ids may arrive percent-encoded (task ids contain ':')
            payload = body or {}
            if self.command == "GET":
                if path == "/api/doctor": return inspect()
                if path == "/api/settings":
                    from .dispatch import provider_name_for, PROVIDER_NAMES
                    from .provider import ClaudeCodeProvider, GeminiCliProvider, AntigravityCliProvider
                    current = provider_name_for(store)
                    from .provider import ROLES_WITH_TASKS
                    return {"provider": current, "saved": store.get_global("provider"), "env": os.environ.get("CRAFTCTL_PROVIDER"),
                            "model": store.get_global("model:" + current),
                            "model_env": os.environ.get({"antigravity-cli": "CRAFTCTL_AGY_MODEL", "claude-code": "CRAFTCTL_CLAUDE_MODEL"}.get(current, "CRAFTCTL_GEMINI_MODEL")),
                            "roles": list(ROLES_WITH_TASKS), "role_models": store.get_global("role_models:" + current) or {},
                            "choices": [n for n in PROVIDER_NAMES if n != "fake"],
                            "available": {"claude-code": ClaudeCodeProvider().available(), "gemini-cli": GeminiCliProvider().available(),
                                          "antigravity-cli": AntigravityCliProvider().available()}}
                if path == "/api/activity":
                    from .activity import snapshot
                    with inflight_lock:
                        done = list(finished_jobs)
                    return snapshot(store, inflight, done)
                if path == "/api/projects": return store.projects()
                if path.startswith("/api/run/"):
                    run_id = path.removeprefix("/api/run/")
                    if "/" in run_id: raise InputError("Unexpected run path")
                    return run_detail(run_id)
                if path.startswith("/api/project/"):
                    parts = path.strip("/").split("/")
                    if len(parts) == 3:
                        pid = parts[2]
                        js = job_status(pid)
                        return summary(store, pid) | {"dispatching": bool(js and js["running"]), "job": js,
                                                      "guidance": guidance(store, pid), "gallery": model_gallery(store, pid)}
                    if len(parts) != 4: raise InputError("Unexpected subpath")
                    pid, op = parts[2], parts[3]
                    if op == "runs": return store.runs(pid)
                    if op == "backups":
                        from .backups import listing
                        return listing(store, pid)
                    if op == "guidance": return guidance(store, pid)
                    if op == "gallery": return model_gallery(store, pid)
                    if op == "job": return job_status(pid) or {"job": None, "running": False}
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
                if path == "/api/settings":
                    from .dispatch import PROVIDER_NAMES, provider_name_for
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
                            "role_models": store.get_global("role_models:" + current) or {}}
                if path == "/api/projects":
                    return new_project(store, name=payload["name"], mod_id=payload["id"], package=payload["package"], idea=payload["idea"])
                if path.startswith("/api/project/"):
                    parts = path.strip("/").split("/")
                    if len(parts) != 4:
                        raise InputError("Invalid project command")
                    pid, op = parts[2], parts[3]
                    if op == "plan": return plan_project(store, pid)
                    if op == "approve":
                        approve_spec(store, pid)
                        if payload.get("autopilot"):
                            start_job(pid, "orchestrate", lambda: orchestrate(store, pid, max_runs=int(payload.get("max_runs", 5)), max_cost_usd=float(payload.get("max_cost_usd", 5.0))))
                            return {"status": "SPEC_APPROVED", "autopilot": True}
                        return {"status": "SPEC_APPROVED"}
                    if op == "generate": return generate_project(store, pid)
                    if op == "request-build": return request_build(store, pid)
                    if op == "build": return build_project(store, pid, payload["approval_id"])
                    if op == "dispatch": return start_dispatch(pid, payload.get("task") or None)
                    if op == "orchestrate":
                        return start_job(pid, "orchestrate", lambda: orchestrate(store, pid, max_runs=int(payload.get("max_runs", 5)),
                                                                                    max_cost_usd=float(payload.get("max_cost_usd", 5.0))))
                    if op == "build-bg": return start_job(pid, "build", lambda: build_project(store, pid, payload["approval_id"]))
                    if op == "request-smoke": return request_smoke(store, pid)
                    if op == "request-gametest":
                        from .gametest import request_gametest
                        return request_gametest(store, pid)
                    if op == "gametest":
                        from .gametest import run_gametest
                        return start_job(pid, "gametest", lambda: run_gametest(store, pid, payload["approval_id"]))
                    if op == "server-smoke": return start_job(pid, "server-smoke", lambda: server_smoke(store, pid, payload["approval_id"]))
                    if op == "run-client": return start_job(pid, "run-client", lambda: run_client(store, pid))
                    if op == "answer": return answer(store, pid, str(payload.get("text", "")))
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
                        from .dispatch import AUTOPILOT_DEFAULT
                        policy = {k: bool(payload.get(k, False)) for k in AUTOPILOT_DEFAULT}
                        store.set_setting(pid, "autopilot", policy)
                        return policy
                    if op in ("backup", "restore", "delete-backup"):
                        from . import backups
                        with inflight_lock:
                            cur = inflight.get(pid)
                            if cur and cur["thread"].is_alive():
                                raise StateError("A job is still running for this project")
                        if op == "backup":
                            return backups.create(store, pid, str(payload.get("note") or ""))
                        if op == "restore":
                            return backups.restore(store, pid, str(payload.get("backup") or ""))
                        return backups.remove(store, pid, str(payload.get("backup") or ""))
                    if op == "delete":
                        from .workflow import delete_project
                        if payload.get("confirm") != pid:
                            raise InputError("Type the project id to confirm deletion")
                        with inflight_lock:
                            cur = inflight.get(pid)
                            if cur and cur["thread"].is_alive():
                                raise StateError("A job is still running for this project")
                        return delete_project(store, pid, remove_workspace=bool(payload.get("workspace")))
                    if op == "add-feature":
                        from .content import add_feature
                        return add_feature(store, pid, kind=str(payload.get("kind", "item")), label=str(payload.get("label", "")), identifier=payload.get("identifier") or None,
                                           shape=str(payload.get("shape") or ""), color=str(payload.get("color") or ""),
                                           tool=str(payload.get("tool") or ""), mining_level=str(payload.get("mining_level") or ""), variants=[str(v) for v in (payload.get("variants") or [])])
                    if op == "worldgen":
                        sp = store.project(pid)["spec"]
                        return {"structures": sp.get("structures", []), "biomes": sp.get("biomes", []), "dimensions": sp.get("dimensions", []), "ores": sp.get("ores", []),
                                "mobs": [m["identifier"] for m in sp.get("mobs", [])], "blocks": [f["identifier"] for f in sp.get("features", []) if f["kind"] == "block"],
                                "generated": store.project(pid)["status"] in ("SOURCE_GENERATED_UNVERIFIED", "BUILD_PASSED_GAME_UNTESTED", "BUILD_FAILED", "GAME_VERIFIED")}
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
                    if op == "chat":
                        from .chat import send
                        return send(store, pid, str(payload.get("text", "")), [str(a) for a in (payload.get("attachments") or [])][:50], [str(t) for t in (payload.get("tasks") or [])][:50])
                    if op == "chat-attach":   # one file per request (base64): what it is is decided by its bytes
                        from .attachments import add_base64
                        return add_base64(store, pid, str(payload.get("name", "")), str(payload.get("data_base64", "")))
                    if op == "chat-detach":
                        from .attachments import remove
                        return remove(store, pid, str(payload.get("id", "")))
                    if op == "chat-launch":
                        from .chat import launch
                        return launch(store, pid)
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
                        return skip_step(store, pid, int(payload.get("step") or 0))
                    if op == "chat-discard":
                        from .chat import discard
                        return discard(store, pid)
                    if op == "ask":
                        from .ask import request_ask
                        return request_ask(store, pid, str(payload.get("text", "")))
                    if op == "animate":
                        from .animate import request_animate
                        return request_animate(store, pid, str(payload.get("kind", "")), str(payload.get("ident", "")), list(payload.get("anims") or []),
                                               [str(r) for r in payload.get("remove") or []], str(payload.get("notes", "")))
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
                    if op == "mob-scale":
                        from .models import set_mob_scale
                        return set_mob_scale(store, pid, str(payload.get("mob", "")), payload.get("scale"))
                    if op == "mob-drops":
                        from .models import set_mob_drops
                        return set_mob_drops(store, pid, str(payload.get("mob", "")), list(payload.get("drops") or []))
                    if op == "feedback": return give_model_feedback(store, pid, str(payload.get("mob", "")), str(payload.get("text", "")), scope=str(payload.get("scope") or "all"),
                                                   take=payload.get("take"), mood=payload.get("mood") if isinstance(payload.get("mood"), dict) else None)
                    if op == "decide":
                        store.decide_approval(payload["approval_id"], bool(payload.get("grant", True)))
                        return {"id": payload["approval_id"], "status": "GRANT" if payload.get("grant", True) else "DENY"}
                    if op == "evidence":
                        return record_evidence(store, pid, payload["level"], actor="user", note=str(payload.get("note", "")),
                                               jar=Path(payload["jar"]) if payload.get("jar") else None)
                if path.startswith("/api/task/"):
                    parts = path.strip("/").split("/")
                    if len(parts) == 4 and parts[3] == "answer":
                        from .dispatch import answer_task
                        return answer_task(store, parts[2], str(payload.get("text") or ""))
                    if len(parts) != 4 or parts[3] != "requeue": raise InputError("Unknown task command")
                    return store.requeue(parts[2], str(payload.get("reason") or "requeued from UI"))
                if path.startswith("/api/approval/"):
                    approval_id = path.removeprefix("/api/approval/")
                    if "/" in approval_id: raise InputError("Unexpected approval path")
                    store.decide_approval(approval_id, payload["grant"] is True)
                    return {"status": "DECIDED"}
            raise InputError("Unknown endpoint")

        def do_GET(self):
            path = urlparse(self.path).path
            if path in ("/favicon.ico", "/favicon.png", "/apple-touch-icon.png", "/blockminion.png"):   # the BlockMinion mark
                raw = files("mod_orchestra").joinpath("static", path[1:]).read_bytes()
                self.send_response(200); self.send_header("Content-Type", "image/x-icon" if path.endswith(".ico") else "image/png")
                self.send_header("Cache-Control", "private, max-age=86400"); self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw); return
            if path in ("/", "/app.js", "/kit.js", "/mapcore.js", "/mapview.js", "/style.css"):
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
                self.response(self.handle_api(payload))
            except (InputError, StateError, ValueError, KeyError, OSError, sqlite3.Error) as exc:
                self.response({"error": str(exc)}, 400)

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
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
