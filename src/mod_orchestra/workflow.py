"""Coordinator: typed actions, bounded planning, approval and deterministic execution."""
from __future__ import annotations
import json
import os
import re
import secrets
import shutil
import hashlib
import sqlite3
import unicodedata
from pathlib import Path
from .config import PROJECTS, PROFILE, save_json
from .fabric import generate, mod_version, validate_generated
from .redact import redact
from .spec import SCHEMA_VERSION, Spec, has_content, interpret, read_spec
from .state import Store, StateError, spec_revision
from .validation import InputError, project_id, validate_package


# Each package segment becomes a directory in the Java source tree.
_RESERVED_SEGMENTS = set("""
    abstract assert boolean break byte case catch char class const continue default do double else enum
    extends final finally float for goto if implements import instanceof int interface long native new
    package private protected public return short static strictfp super switch synchronized this throw
    throws transient try void volatile while true false null con prn aux nul
""".split()) | {f"{device}{n}" for device in ("com", "lpt") for n in range(10)}
_RESERVED_IDS = _RESERVED_SEGMENTS | {"minecraft", "java", "fabric", "fabricloader", "fabric_loader", "fabric_api", "geckolib"}
_PREVIEW_CHANGED = "Project ID changed. Preview it again before creating the project."


def _identity(pid: str) -> dict:
    return {"id": project_id(pid), "package": f"local.blockminion.{pid}"}


def preview_project(store: Store, name: str) -> dict:
    """Suggest a stable, portable identity without reserving it or creating a workspace."""
    if (not isinstance(name, str) or not 1 <= len(name.strip()) <= 80
            or any(unicodedata.category(c) in {"Cc", "Cs", "Zl", "Zp"} for c in name)
            or not any(c.isprintable() and not c.isspace() for c in name)):
        raise InputError("Enter a mod name on one line (1–80 characters).")
    normalized = unicodedata.normalize("NFKC", name.strip()).casefold()
    simple = "".join(c for c in unicodedata.normalize("NFKD", normalized) if not unicodedata.combining(c))
    slug = re.sub(r"[^a-z0-9]+", "_", simple).strip("_")
    if not slug:
        slug = "mod_" + hashlib.sha256(normalized.encode()).hexdigest()[:8]
    elif slug[0].isdigit() or len(slug) < 2 or slug in _RESERVED_IDS:
        slug = "mod_" + slug
    used = {p["id"] for p in store.projects()}
    number = 1
    while True:
        suffix = "" if number == 1 else f"_{number}"
        pid = slug[:40 - len(suffix)].rstrip("_") + suffix
        # lexists treats even dangling symlinks and empty directories as occupied.
        if pid not in used and not os.path.lexists(PROJECTS / pid):
            return _identity(pid)
        number += 1


def start_from_idea(store: Store, idea: str, *, name: str | None = None, package: str = "",
                    preview_id: str | None = None) -> dict:
    """Save the first chat turn locally. Natural language is never parsed as the old CLI grammar."""
    from .chat import MAX_TEXT
    if not isinstance(idea, str) or not 1 <= len(idea.strip()) <= MAX_TEXT:
        raise InputError(f"Describe your idea in 1–{MAX_TEXT} characters.")
    idea = idea.strip()
    if name is None:
        # The title becomes public metadata and part of the generated mod ID.
        title = " ".join(redact(idea).split())
        title = title if len(title) <= 56 else title[:55].rstrip() + "…"
        names = {p["name"] for p in store.projects()}
        name, n = title, 1
        while name in names:
            n += 1
            name = f"{title} ({n})"
        # Keep the original randomized ID for clients that supply no explicit mod name.
        ascii_name = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
        slug = re.sub(r"[^a-z0-9]+", "_", ascii_name.lower())[:18].strip("_") or "mod"
        preview = _identity(f"bm_{slug}_{secrets.token_hex(4)}")
    else:
        preview = preview_project(store, name)
    pid = preview["id"]
    if preview_id is not None and preview_id != pid:
        raise InputError(_PREVIEW_CHANGED)
    if not isinstance(package, str):
        raise InputError("Java package must be a dotted lowercase identifier, e.g. com.example.crystalmod")
    package = validate_package(package.strip() or preview["package"])
    if package.startswith("java.") or _RESERVED_SEGMENTS.intersection(package.split(".")):
        raise InputError("The Java package contains a reserved name.")
    spec = Spec(SCHEMA_VERSION, name.strip(), pid, package, idea, PROFILE["id"], [], [], [])
    project = _save_project(store, spec, conversation=True, suggested_id=True)
    plan_project(store, pid)
    return project


def new_project(store: Store, *, name: str, mod_id: str, package: str, idea: str, profile: str | None = None,
                conversation: bool = False) -> dict:
    pid = project_id(mod_id)
    spec = interpret(name=name, mod_id=pid, package=package, idea=idea, profile=profile or PROFILE["id"])
    if not has_content(spec):   # free-text idea: nothing the regex grammar could extract (no items, blocks or mobs); the interpreter agent fills the spec
        spec = spec.__class__(**{**spec.__dict__, "questions": [
            "Idea recorded as free text. Run `craftctl dispatch <id> --task <id>:SPEC` (or `craftctl orchestrate <id>`) so the interpreter proposes a spec, "
            "or rewrite the idea as 'items: a, b; blocks: c; tab: Label'."]})
    return _save_project(store, spec, conversation=conversation)


def _save_project(store: Store, spec: Spec, *, conversation: bool, suggested_id: bool = False) -> dict:
    root = PROJECTS / spec.mod_id
    if suggested_id and os.path.lexists(root):
        raise InputError(_PREVIEW_CHANGED)
    if root.is_symlink() or (root.exists() and (not root.is_dir() or any(root.iterdir()))):
        raise InputError("Workspace already exists; never overwrite an existing project")
    try:
        result = store.create_project(spec.mod_id, str(root.parent.resolve() / spec.mod_id), spec.name, spec.to_dict(),
                                      conversation=conversation, pending=conversation and not has_content(spec))
    except sqlite3.IntegrityError as exc:
        # Another request may have won the unique ID after the last preview.
        if suggested_id and exc.sqlite_errorcode in (sqlite3.SQLITE_CONSTRAINT_PRIMARYKEY, sqlite3.SQLITE_CONSTRAINT_UNIQUE):
            raise InputError(_PREVIEW_CHANGED) from exc
        raise
    return {"id": result["id"], "name": result["name"], "version": mod_version(result), "root": result["root"],
            "spec": result["spec"], "questions": spec.questions}


def plan_project(store: Store, pid: str) -> dict:
    return _plan(store, pid, store.project(pid), approve=False)


def _plan(store: Store, pid: str, project: dict, *, approve: bool, require_original: bool = False) -> dict:
    spec = read_spec(project["spec"])
    tasks = [
        {"id": f"{pid}:SPEC", "role": "interpreter", "title": "Review, resolve questions, approve idea", "ready": True},
        {"id": f"{pid}:SCAFFOLD", "role": "controller", "title": "Generate the approved Fabric starter workspace"},
    ]
    edges = [(f"{pid}:SPEC", f"{pid}:SCAFFOLD")]
    for index, feat in enumerate(spec.features, 1):
        tid = f"{pid}:CONTENT:{index:02d}"
        tasks.append({"id": tid, "role": "controller", "title": f"Generate {feat.kind}: {feat.label} (generator)"})
        edges.append((f"{pid}:SCAFFOLD", tid))
    for mob in spec.mobs:
        tid = f"{pid}:MODEL:{mob.identifier}"
        tasks.append({"id": tid, "role": "designer", "title": f"Blockbench/GeckoLib model + idle/walk + texture for mob: {mob.label}"})
        edges.append((f"{pid}:SCAFFOLD", tid))
        edges.append((tid, f"{pid}:BUILD"))
    tasks.append({"id": f"{pid}:BUILD", "role": "controller", "title": "Review and approve one build. Review again after repairs."})
    tasks.append({"id": f"{pid}:GAME", "role": "user", "title": "Server smoke (controller) + client verification (you): record CLIENT_BOOT_PASS and CONTENT_VERIFIED"})
    if spec.features:
        edges.extend((f"{pid}:CONTENT:{i:02d}", f"{pid}:BUILD") for i in range(1, len(spec.features) + 1))
    elif not spec.mobs:
        edges.append((f"{pid}:SCAFFOLD", f"{pid}:BUILD"))
    edges.append((f"{pid}:BUILD", f"{pid}:GAME"))
    store.set_tasks(pid, tasks, edges, replace=project["status"] in ("IDEA", "PLAN_READY"),
                    reviewed_spec=project["spec"] if approve else None, require_original=require_original)
    return {"project": pid, "tasks": tasks, "dependencies": edges, "blocking_questions": spec.questions,
            "note": "This is a bounded deterministic implementation plan, not a full AI-generated engineering plan."}


def approve_spec(store: Store, pid: str, *, ui_revision: str | None = None) -> None:
    project = store.project(pid)
    # A tab may still be showing an earlier, already superseded proposal. Older
    # API clients without a revision can approve only the original local grammar.
    spec = read_spec(project["spec"])
    require_original = ui_revision == ""  # None is the non-UI path (CLI or pre-authorized policy).
    if (ui_revision and ui_revision != spec_revision(project["spec"])) or (require_original and not has_content(spec)):
        raise StateError("The draft changed. Review it again before approving.")
    if spec.questions:
        raise StateError("Open questions remain; answer them with: craftctl answer " + pid + ' "<answer>" — ' + " | ".join(spec.questions))
    if project["spec_state"] != "DRAFT":
        raise StateError("Spec is already approved")
    from .plan_brief import draft_conflict
    if conflict := draft_conflict(store, pid, project["spec"]):
        raise StateError(conflict)
    # Approval applies to this exact snapshot and the graph derived from it.
    _plan(store, pid, project, approve=True, require_original=require_original)
    store.refresh_ready(pid)


def generate_project(store: Store, pid: str) -> dict:
    project = store.project(pid)
    if project["spec_state"] != "APPROVED":
        raise StateError("Spec approval required before generation")
    if project["status"] != "PLAN_READY":
        raise StateError("Generation is only allowed once per approved new project")
    t_id = pid + ":SCAFFOLD"
    lease = store.claim(t_id, "coder", ttl=600, approved_spec=project["spec"])
    if not lease:
        raise StateError(unavailable_message(store, t_id))
    try:
        output = generate(read_spec(project["spec"]), Path(project["root"]))  # validated in staging, installed atomically
    except Exception as exc:
        # generate() leaves nothing at the final path; give the lease back so a retry can run.
        store.release(t_id, "coder", lease["version"], f"generation failed: {exc}")
        raise
    if not store.finish(t_id, "coder", lease["version"], [{"kind": "STATIC_MANIFEST", "value": output["manifest"]}]):
        raise StateError("Scaffold lease expired")
    store.refresh_ready(pid)
    # Contents generated in one atomic generator step: record each as static evidence, never BUILD evidence.
    for task in store.tasks(pid):
        if ":CONTENT:" in task["id"]:
            lease = store.claim(task["id"], "generator", ttl=600)
            if lease is None:
                raise StateError("Content task unavailable")
            if not store.finish(task["id"], "generator", lease["version"], [{"kind": "STATIC_MANIFEST", "value": output["manifest"]}]):
                raise StateError("Content task lease expired")
    store.refresh_ready(pid)
    store.update_project(pid, status="SOURCE_GENERATED_UNVERIFIED")
    store.add_event(pid, "generator", "SOURCE_GENERATED", output)
    try:   # the first design of every icon is planned here, not left to a button: Autopilot dispatches it like a MODEL task
        from .models import ensure_initial_sprites
        planned = ensure_initial_sprites(store, pid)
        if planned:
            output = {**output, "sprites_task": planned["task"]}
    except Exception as exc:   # icon planning must never fail a generation
        store.add_event(pid, "controller", "SPRITES_NOT_PLANNED", {"error": str(exc)[:300]})
    try:   # the approved spec's behaviors become custom cards and coder tasks, in order
        from .modmap import plan_behaviors
        tasks = plan_behaviors(store, pid)
        if tasks:
            output = {**output, "behavior_tasks": tasks}
    except Exception as exc:
        store.add_event(pid, "controller", "BEHAVIORS_NOT_PLANNED", {"error": str(exc)[:300]})
    return output


def unavailable_message(store: Store, task_id: str) -> str:
    info = store.lease_info(task_id)
    if info is None:
        return f"Task {task_id} does not exist"
    if info["holder"]:
        return (f"Task {task_id} is {info['state']} by '{info['holder']}' for {info['seconds_left']}s more. "
                f"Wait, or run: craftctl release {task_id}")
    return f"Task {task_id} is {info['state']}, not READY"


def rmtree_long(path: Path) -> None:
    r"""shutil.rmtree that survives Windows MAX_PATH (Loom caches nest very deep): use the \\?\ prefix there."""
    target = str(path)
    if os.name == "nt" and not target.startswith("\\\\?\\"):
        target = "\\\\?\\" + target
    shutil.rmtree(target)


def delete_project(store: Store, pid: str, *, remove_workspace: bool) -> dict:
    """USER-ONLY. Removes the workspace first (only on explicit request and only inside PROJECTS), then the
    Footprint rows, so a failed directory removal never leaves an orphan directory without its record."""
    project = store.project(pid)
    if store.get_setting(pid, "execution_lock"):
        raise StateError("Finish or reconcile the current execution before deleting the project.")
    if store.get_setting(pid, "update_draft"):
        raise StateError("Discard the update draft before deleting this project.")
    root = Path(project["root"]).resolve()
    existed = root.is_dir()
    removed = False
    if remove_workspace and existed:
        projects_root = PROJECTS.resolve()
        if projects_root not in root.parents:
            raise StateError(f"Refusing to delete a directory outside {projects_root}: {root}")
        rmtree_long(root)
        removed = True
    result = store.delete_project(pid)
    result.update({"workspace": str(root), "workspace_existed": existed, "workspace_removed": removed})
    return result


def summary(store: Store, pid: str, *, busy: bool = False) -> dict:
    from .build import release_state, approval_current
    from .compatibility import compatibility
    from .evidence import current_evidence_ids
    project = store.project(pid)
    release = release_state(store, pid)
    if busy:
        release["build"].update(enabled=False, reason="BUSY", revision=None)
        for action in ("test", "package"):
            release[action] = {"enabled": False, "reason": "BUSY"}
    evidence = store.evidence(pid)
    current = current_evidence_ids(store, pid, Path(project["root"]), evidence) if release["package"]["enabled"] else set()
    tasks = store.tasks(pid)
    return {"id": pid, "name": project["name"], "root": project["root"], "version": release["version"],
            "release": release, "compatibility": compatibility(store, pid, release, evidence),
            "spec_pending": project["spec_pending"], "spec_revision": spec_revision(project["spec"]),
            "status": project["status"], "spec_state": project["spec_state"], "spec": project["spec"],
            "tasks": [{"id": t["id"], "title": t["title"], "role": t["role"], "state": t["state"]} for t in tasks],
            "approvals": [{"id": a["id"], "kind": a["kind"], "state": a["state"], "description": a["description"],
                           "expires_at": a["expires_at"], "current": a["state"] in ("PENDING", "GRANTED")
                           and approval_current(store, pid, a)} for a in store.approvals(pid)],
            "evidence": [{"level": e["level"], "actor": e["actor"], "note": e["note"], "artifact_sha256": e["artifact_sha256"],
                          "created_at": e["created_at"], "current": e["id"] in current}
                         for e in evidence if e["level"] != "UPDATE_REHEARSAL"],
            "runs_all": store.runs(pid),
            "events": store.events(pid, 40)}


def export_state_markdown(store: Store, pid: str) -> str:
    data = summary(store, pid)
    lines = ["# Project State", "", f"Project: {data['name']} ({pid})", f"Status: {data['status']}",
             f"Spec: {data['spec_state']}", "", "## Evidence"]
    lines += [f"- {e['level']} by {e['actor']}" + (f" — {e['note']}" if e["note"] else "")
              + (f" (sha256 {e['artifact_sha256'][:12]}…)" if e["artifact_sha256"] else "")
              for e in data["evidence"]] or ["- none recorded"]
    lines += ["", "## Task board"]
    for task in data["tasks"][:50]:
        lines.append(f"- {task['state']}: {task['id']} — {task['title']} [{task['role']}]")
    lines.extend(["", "## Recent events"])
    for event in data["events"][:10]:
        lines.append(f"- {event['kind']} by {event['actor']} (event {event['id']})")
    result = "\n".join(lines)[:7000] + "\n"
    # Deliberately bounded output. SQLite retains full event history.
    return result
