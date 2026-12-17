"""R2: controller-driven dispatch of one bounded worker per READY task.

dispatch() is the only path by which an agent is started from application state:
  pick task -> lease -> envelope -> provider.run -> validate handoff -> task state + Footprint.
The worker never decides its own task state; the handoff's `status` is a claim the
controller maps onto the task after validation.
"""
from __future__ import annotations
import os
import re
import time
from pathlib import Path

from .capabilities import CAPABILITIES, handoff
from .fabric import accept_changes
from .provider import AgentProvider, ClaudeCodeProvider, GeminiCliProvider, AntigravityCliProvider, FakeProvider, TaskEnvelope, RunResult
from .redact import redact_obj
from .state import Store, StateError
from .validation import InputError

DISPATCHABLE_ROLES = tuple(r for r in CAPABILITIES if r not in ("controller", "user"))  # BUILD/GAME are never agent tasks
LEASE_TTL = 3600


def pick_task(store: Store, pid: str, task_id: str | None) -> dict:
    store.refresh_ready(pid)
    tasks = store.tasks(pid)
    if task_id:
        t = next((t for t in tasks if t["id"] == task_id), None)
        if t is None:
            raise StateError(f"Task not found: {task_id}")
        if not _dispatchable_now(store, pid, t):
            raise StateError(f"{task_id} is controller/user work (generate, build, game), not an agent task; use craftctl generate/build or Autopilot")
        if t["state"] != "READY":
            raise StateError(f"Task {task_id} is {t['state']}, not READY" + (f" (last error: {t['last_error']})" if t.get("last_error") else ""))
        return t
    ready = [t for t in tasks if t["state"] == "READY" and t["role"] in DISPATCHABLE_ROLES and _dispatchable_now(store, pid, t)]
    if not ready:
        raise StateError("No READY task to dispatch (or the ready ones wait on a trusted BUILD_PASS of the current source); run `craftctl next <project>`")
    # A pending repair blocks everything else: nothing downstream is worth running on a broken build.
    ready.sort(key=lambda t: (0 if ":REPAIR:" in t["id"] else 1, t["id"]))
    return ready[0]


PLANNER_OWNED = re.compile(r":(SPEC|SCAFFOLD|BUILD|GAME)$|:CONTENT:\d+$")


def _dispatchable_now(store: Store, pid: str, task: dict) -> bool:
    """Controller/user work is never dispatched to an agent whatever role the row carries (old plans had
    SCAFFOLD/CONTENT/BUILD/GAME as coder/qa). SPEC is the exception: the interpreter is an agent."""
    if PLANNER_OWNED.search(task["id"]) and not task["id"].endswith(":SPEC"):
        return False
    if task["role"] in ("controller", "user"):
        return False
    if task["role"] != "qa" and not task["id"].endswith(":GAME"):
        return True
    from .evidence import levels_for_current_source
    try:
        return "BUILD_PASS" in levels_for_current_source(store, pid, Path(store.project(pid)["root"]))
    except StateError:
        return False


def build_envelope(store: Store, pid: str, task: dict) -> TaskEnvelope:
    proj = store.project(pid)
    packet = handoff(store, pid, task["id"])
    extra = ""
    if ":REPAIR:" in task["id"]:
        from .repair import repair_context
        extra = repair_context(store, pid)
    elif task["id"].endswith(":SPEC"):
        from .interpreter import SPEC_INSTRUCTIONS
        extra = SPEC_INSTRUCTIONS
    elif ":SPRITES:" in task["id"]:
        from .models import SPRITES_INSTRUCTIONS, theme_block
        extra = SPRITES_INSTRUCTIONS + theme_block(store, pid)
    elif ":ARMOR3D:" in task["id"]:
        from .armor3d import ARMOR3D_INSTRUCTIONS
        from .models import theme_block
        extra = ARMOR3D_INSTRUCTIONS.replace("<material>", task["id"].split(":ARMOR3D:")[1].split(":")[0]) + theme_block(store, pid)
    elif ":ARMOR:" in task["id"]:
        from .models import ARMOR_INSTRUCTIONS, theme_block
        extra = ARMOR_INSTRUCTIONS.replace("<material>", task["id"].split(":ARMOR:")[1].split(":")[0]) + theme_block(store, pid)
    elif ":MODEL:" in task["id"]:
        from .models import MODEL_INSTRUCTIONS, theme_block
        from .feedback import feedback_context
        from .models import rig_block
        from .modeledit import pending_edit, edit_brief
        mob = task["id"].split(":MODEL:")[1]
        edit = pending_edit(store, pid, mob)
        if edit is not None:   # a modification: a short brief on the existing model, never the new-design brief
            extra = edit_brief(store, pid, mob, edit)
        else:
            extra = MODEL_INSTRUCTIONS.replace("<mob>", mob) + rig_block(store, pid, mob, Path(proj["root"])) + theme_block(store, pid) + feedback_context(store, pid, mob)
    specific = store.task_instructions(task["id"])
    if specific:
        extra = extra + "\n\n## Task-specific instructions\n" + specific
    from .skillset import for_task
    return TaskEnvelope(project_id=pid, task_id=task["id"], role=task["role"], title=task["title"],
                        workspace=Path(proj["root"]), packet=packet, extra_instructions=extra, skills=for_task(task["role"], specific, task["id"]))


ANSWERABLE = ("coder", "designer", "debugger", "researcher")   # the spec's questions are answered in Spec, the coordinator's in the chat
MAX_ANSWER = 2000


def answer_task(store: Store, task_id: str, text: str) -> dict:
    """USER-ONLY: answer a worker that stopped to ask something, and let it go on.

    A worker may end WAITING_USER with a question in `needs_user`. Running the task again without the answer only gets
    the same question, so the answer is written into the task's own instructions (the question it asked, then the user's
    words) and the task goes back to READY. Nothing runs by itself: the user starts it like any other task."""
    text = (text or "").strip()
    if not text:
        raise InputError("Write your answer")
    if len(text) > MAX_ANSWER:
        raise InputError(f"Keep the answer under {MAX_ANSWER} characters")
    with store.tx() as con:
        row = con.execute("SELECT project_id, role, state FROM tasks WHERE id=?", (task_id,)).fetchone()
    if row is None:
        raise StateError(f"Task not found: {task_id}")
    if row["role"] not in ANSWERABLE or task_id.endswith(":SPEC") or ":CHAT:" in task_id or ":ASK:" in task_id:
        raise InputError("This task is not answered here: the spec's questions are answered in Spec, and the chat in the chat")
    if row["state"] not in ("WAITING_USER", "BLOCKED"):
        raise StateError(f"Task {task_id} is {row['state']}; only a task that stopped to ask (WAITING_USER or BLOCKED) can be answered")
    pid = row["project_id"]
    last = next((r for r in reversed(store.runs(pid)) if r["task_id"] == task_id and isinstance(r.get("handoff"), dict)), None)
    asked = [" ".join(str(q).split())[:400] for q in ((last or {}).get("handoff") or {}).get("needs_user") or [] if isinstance(q, str) and q.strip()][:8]
    block = ("\n\n## The user answered what you asked\nThese are the user's own words and they settle the question: go on with the task and do not ask it again.\n"
             + ("You asked:\n" + "\n".join("- " + q for q in asked) + "\n" if asked else "") + "Their answer:\n" + text + "\n")
    with store.tx() as con:
        had = con.execute("SELECT text FROM task_instructions WHERE task_id=?", (task_id,)).fetchone()
        con.execute("INSERT OR REPLACE INTO task_instructions(task_id, text) VALUES(?,?)", (task_id, (had["text"] if had else "") + block))
    store.add_event(pid, "user", "TASK_ANSWERED", {"task": task_id, "asked": asked, "answer": text[:300]})
    return store.requeue(task_id, "answered by the user") | {"answered": True}


def apply_outcome(store: Store, pid: str, task: dict, lease: dict, run: dict, result: RunResult) -> dict:
    worker, version = lease["lease_owner"], lease["version"]
    log = str(result.log_path)
    if result.errors or result.handoff is None:
        error = "; ".join(result.errors)[:500] or "no handoff"
        store.set_task_state(task["id"], worker, version, "FAILED", error=error)
        store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                         session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=result.handoff, error=error)
        return {"task_state": "FAILED", "error": error}
    h = redact_obj(result.handoff)
    status = h["status"]
    if task["id"].endswith(":SPEC") and status in ("DONE", "WAITING_USER"):
        from .interpreter import apply_interpretation
        from .validation import InputError
        try:
            interp = apply_interpretation(store, pid, h, run["id"])
        except (InputError, StateError) as exc:
            error = f"interpreter proposal rejected: {exc}"
            store.set_task_state(task["id"], worker, version, "FAILED", error=error[:500])
            store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                             session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=error)
            # Format failures are the worker's, not the user's: retry once automatically with the reason in the packet.
            failures = sum(1 for r in store.runs(pid) if r["task_id"] == task["id"] and r["state"] == "FAILED")  # includes this run
            if failures <= MAX_AUTO_RETRIES:
                with store.tx() as con:
                    con.execute("INSERT OR REPLACE INTO task_instructions(task_id, text) VALUES(?,?)",
                                (task["id"], f"PREVIOUS ATTEMPT REJECTED BY THE CONTROLLER: {exc}\nFix exactly that. The `spec` object goes INSIDE the ```handoff JSON block."))
                store.requeue(task["id"], "auto-retry after rejected proposal")
                store.add_event(pid, "controller", "AUTO_RETRY", {"task": task["id"], "attempt": failures, "reason": str(exc)[:200]})
                return {"task_state": "FAILED", "error": error, "handoff": h, "auto_retry": {"task": task["id"], "attempt": failures}}
            return {"task_state": "FAILED", "error": error, "handoff": h}
        h = h | {"needs_user": interp["needs_user"], "interpretation": interp}
        status = "WAITING_USER"  # the user answers or approves; the controller, not the worker, closes SPEC via approve-spec
    if ":ADD_MOB:" in task["id"] and status == "DONE":
        _reopen_build(store, pid)
    if (":FEATURE:" in task["id"] or ":CHANGE:" in task["id"]) and status == "DONE":
        from .modmap import apply_card_handoff
        try:
            apply_card_handoff(store, pid, task["id"], h, run["id"])
        except (InputError, StateError) as exc:
            store.add_event(pid, "controller", "CARD_UPDATE_FAILED", {"task": task["id"], "error": str(exc)[:200]})
        _reopen_build(store, pid)
    if (":FEATURE:" in task["id"] or ":CHANGE:" in task["id"] or ":ARTPASS:" in task["id"]) and status == "DONE":
        from .artreq import after_coder_done   # what the coder made visible gets painted: ART (designer), then ARTWIRE (coder)
        art = after_coder_done(store, pid, task["id"], h)
        if art:
            h = h | {"art": art}
    if ":ARMOR3D:" in task["id"] and status == "DONE":
        from .armor3d import install_armor3d
        from .validation import InputError
        material = task["id"].split(":ARMOR3D:")[1].split(":")[0]
        try:
            a3 = install_armor3d(store, pid, task["id"], material, run_id=run["id"], actor=f"agent:{task['role']}")
        except (InputError, StateError, OSError) as exc:
            error = f"3D armor deliverables rejected: {exc}"
            store.set_task_state(task["id"], worker, version, "FAILED", error=error[:500])
            store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                             session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=error)
            return {"task_state": "FAILED", "error": error, "handoff": h}
        h = h | {"armor3d": a3}
        h["changed_files"] = sorted(set(h.get("changed_files") or []) | set(a3["installed"]))
    if ":ARMOR:" in task["id"] and status == "DONE":
        from .models import install_armor_design
        from .validation import InputError
        material = task["id"].split(":ARMOR:")[1].split(":")[0]
        try:
            ad = install_armor_design(store, pid, task["id"], material, run_id=run["id"], actor=f"agent:{task['role']}")
        except (InputError, StateError, OSError) as exc:
            error = f"armor deliverables rejected: {exc}"
            store.set_task_state(task["id"], worker, version, "FAILED", error=error[:500])
            store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                             session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=error)
            return {"task_state": "FAILED", "error": error, "handoff": h}
        h = h | {"armor": ad}
        h["changed_files"] = sorted(set(h.get("changed_files") or []) | set(ad["installed"]))
    if ":CHAT:" in task["id"] and status in ("DONE", "WAITING_USER"):
        from .chat import receive
        h = h | {"chat": receive(store, pid, task["id"], h)}
        status = "DONE"   # a coordinator's question is still a finished turn
    if ":RESEARCH:" in task["id"] and status == "DONE":
        from .research import receive as receive_reference
        from .validation import InputError
        try:
            ref = receive_reference(store, pid, task["id"], h)
        except (InputError, StateError) as exc:
            error = f"reference rejected: {exc}"
            store.set_task_state(task["id"], worker, version, "FAILED", error=error[:500])
            store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                             session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=error)
            return {"task_state": "FAILED", "error": error, "handoff": h}
        h = h | {"research": ref}
        h["changed_files"] = []   # a reference sheet is not the mod's source: it reopens no build and voids no evidence
    if ":ASK:" in task["id"] and status == "DONE":
        from .ask import apply_plan
        from .validation import InputError
        try:
            h = h | {"plan_applied": apply_plan(store, pid, task["id"], h)}
        except (InputError, StateError) as exc:
            error = f"plan not applied: {exc}"
            store.set_task_state(task["id"], worker, version, "FAILED", error=error[:500])
            store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                             session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=error)
            return {"task_state": "FAILED", "error": error, "handoff": h}
    if ":BLOCK3D:" in task["id"] and status == "DONE":
        from .blocks3d import install_block3d
        from .validation import InputError
        ident = task["id"].split(":BLOCK3D:")[1].split(":")[0]
        try:
            b3 = install_block3d(store, pid, task["id"], ident, run_id=run["id"], actor=f"agent:{task['role']}")
        except (InputError, StateError, OSError) as exc:
            error = f"3D block model rejected: {exc}"
            store.set_task_state(task["id"], worker, version, "FAILED", error=error[:500])
            store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                             session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=error)
            return {"task_state": "FAILED", "error": error, "handoff": h}
        h = h | {"block3d": b3}
        h["changed_files"] = sorted(set(h.get("changed_files") or []) | set(b3["installed"]))
    if ":ANIMATE:" in task["id"] and status == "DONE":
        from .animate import install_animate
        from .validation import InputError
        try:
            an = install_animate(store, pid, task["id"], run_id=run["id"], actor=f"agent:{task['role']}")
        except (InputError, StateError, OSError) as exc:
            error = str(exc) if str(exc).startswith("animation delivery refused") else f"animation delivery refused: {exc}"
            store.set_task_state(task["id"], worker, version, "FAILED", error=error[:500])
            store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                             session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=error)
            return {"task_state": "FAILED", "error": error, "handoff": h}
        h = h | {"animate": an}
        h["changed_files"] = sorted(set(h.get("changed_files") or []) | set(an["installed"]))
    if ":PROJ3D:" in task["id"] and status == "DONE":
        from .model3d import install_proj3d
        from .validation import InputError
        ident = task["id"].split(":PROJ3D:")[1].split(":")[0]
        try:
            p3 = install_proj3d(store, pid, task["id"], ident, run_id=run["id"], actor=f"agent:{task['role']}")
        except (InputError, StateError, OSError) as exc:
            error = f"3D projectile model rejected: {exc}"
            store.set_task_state(task["id"], worker, version, "FAILED", error=error[:500])
            store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                             session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=error)
            return {"task_state": "FAILED", "error": error, "handoff": h}
        h = h | {"proj3d": p3}
        h["changed_files"] = sorted(set(h.get("changed_files") or []) | set(p3["installed"]))
    if ":ITEM3D:" in task["id"] and status == "DONE":
        from .model3d import install_item3d
        from .validation import InputError
        ident = task["id"].split(":ITEM3D:")[1].split(":")[0]
        try:
            i3 = install_item3d(store, pid, task["id"], ident, run_id=run["id"], actor=f"agent:{task['role']}", hold=h.get("hold") if isinstance(h.get("hold"), dict) else None)
        except (InputError, StateError, OSError) as exc:
            error = f"3D item model rejected: {exc}"
            store.set_task_state(task["id"], worker, version, "FAILED", error=error[:500])
            store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                             session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=error)
            return {"task_state": "FAILED", "error": error, "handoff": h}
        h = h | {"item3d": i3}
        h["changed_files"] = sorted(set(h.get("changed_files") or []) | set(i3["installed"]))
    if ":ART:" in task["id"] and status == "DONE":
        from .artreq import install_art
        from .validation import InputError
        try:
            ai = install_art(store, pid, task["id"], run_id=run["id"], actor=f"agent:{task['role']}")
        except (InputError, StateError, OSError) as exc:
            error = str(exc)
            store.set_task_state(task["id"], worker, version, "FAILED", error=error[:500])
            store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                             session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=error)
            return {"task_state": "FAILED", "error": error, "handoff": h}
        h = h | {"art_installed": ai}
        h["changed_files"] = sorted(set(h.get("changed_files") or []) | set(ai["installed"]))
    if ":SPRITES:" in task["id"] and status == "DONE":
        from .models import install_sprites
        from .validation import InputError
        from .spritepaint import sprite_request
        request = sprite_request(store, pid, task["id"])
        ids = request.get("items", [])
        armor = request.get("armor", [])
        try:
            sp = install_sprites(store, pid, task["id"], ids, run_id=run["id"], actor=f"agent:{task['role']}", armor_materials=armor)
        except (InputError, StateError, OSError) as exc:
            error = f"sprite deliverables rejected: {exc}"
            store.set_task_state(task["id"], worker, version, "FAILED", error=error[:500])
            store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                             session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=error)
            return {"task_state": "FAILED", "error": error, "handoff": h}
        h = h | {"sprites": sp}
        h["changed_files"] = sorted(set(h.get("changed_files") or []) | set(sp["installed"]))
    if ":MODEL:" in task["id"] and status == "DONE":
        from .models import install_model
        from .validation import InputError
        from .modeledit import pending_edit, check_pending
        mob_id = task["id"].split(":MODEL:")[1]
        edit = pending_edit(store, pid, mob_id)
        try:
            if edit is not None:
                verdict = check_pending(store, pid, mob_id)
                if verdict["violations"]:
                    raise InputError("the modification touched what was not asked: " + "; ".join(verdict["violations"][:8]))
            installed = install_model(store, pid, mob_id, run_id=run["id"], actor=f"agent:{task['role']}")
            if edit is not None:
                store.add_event(pid, "controller", "MODEL_EDIT_APPLIED", {"mob": mob_id, "edit": edit["edit"], "run": run["id"],
                                                                          "added_bones": verdict["added_bones"], "changed_bones": verdict["changed_bones"]})
        except (InputError, StateError, OSError) as exc:
            error = f"model deliverables rejected: {exc}"
            store.set_task_state(task["id"], worker, version, "FAILED", error=error[:500])
            store.finish_run(run["id"], state="FAILED", exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                             session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=error)
            return {"task_state": "FAILED", "error": error, "handoff": h}
        h = h | {"model": installed}
        h["changed_files"] = sorted(set(h.get("changed_files") or []) | set(installed["installed"]))
        try:
            from .feedback import record_design_notes
            if edit is None:   # a modification explores nothing: the notes of the design it modifies stay the current ones
                record_design_notes(store, pid, mob_id, h, run["id"])
        except Exception:
            pass   # the notes are a thinking aid for the user: they must never fail a model
        _reopen_build(store, pid)
    accepted = None
    if status in ("DONE", "WAITING_USER"):
        # A task's edits are the union of what all its runs reported (an earlier run may have written the
        # files and a later one only verified them). Hashes are taken from the files as they are now.
        reported = set(h.get("changed_files") or [])
        for prev in store.runs(pid):
            if prev["task_id"] == task["id"] and prev["handoff"]:
                reported.update(prev["handoff"].get("changed_files") or [])
        root = Path(store.project(pid)["root"])
        if reported and (root / ".mod-orchestra/generation-manifest.json").is_file():
            accepted = accept_changes(root, run_id=run["id"], actor=f"agent:{task['role']}", changed=sorted(reported))
            store.add_event(pid, "controller", "CHANGES_ACCEPTED", {"run": run["id"], **accepted})
            h = h | {"accepted_changes": accepted}
            if accepted["accepted"]:
                _source_changed(store, pid)
    if status == "DONE":
        evidence = [{"kind": "WORKER_HANDOFF", "value": f"run:{run['id']}"},
                    {"kind": h["evidence"]["level"], "value": str(h["evidence"].get("pointer") or log)}]
        store.finish(task["id"], worker, version, evidence)
        task_state = "DONE"
    elif status == "WAITING_USER":
        store.set_task_state(task["id"], worker, version, "WAITING_USER", error=None)
        task_state = "WAITING_USER"
    elif status == "BLOCKED":
        store.set_task_state(task["id"], worker, version, "BLOCKED", error="; ".join(h["unknowns"] + h["risks"])[:500])
        task_state = "BLOCKED"
        from .escalate import from_needs   # a limitation is work: what the agent needs is made by the right role, and the agent waits behind it
        esc = from_needs(store, pid, task, h)
        if esc and esc.get("waiting"):
            h = h | {"escalation": esc}
    else:
        store.set_task_state(task["id"], worker, version, "FAILED", error="worker reported FAILED: " + "; ".join(h["risks"])[:400])
        task_state = "FAILED"
    store.finish_run(run["id"], state=task_state, exit_code=result.exit_code, duration_s=result.duration_s, log_path=log,
                     session_id=result.session_id, cost_usd=result.cost_usd, turns=result.turns, handoff=h, error=None)
    if h.get("escalation", {}).get("waiting"):
        task_state = "BACKLOG"   # parked behind the tasks that make what it needs; released on its own when they are DONE
    outcome = {"task_state": task_state, "handoff": h}
    # A worker that observed a failing gradle build (its own or the project's) hands the failure to the repair loop.
    if h.get("evidence", {}).get("level") == "BUILD_FAILED" or (status == "FAILED" and ":REPAIR:" in task["id"]):
        from .repair import open_repair_task
        try:
            outcome["repair"] = open_repair_task(store, pid, reason=f"worker {run['id']} ({task['role']}) reported build failure",
                                                 source=f"run:{run['id']}")
        except StateError as exc:
            outcome["repair"] = {"exhausted": True, "error": str(exc)}
    return outcome


PROVIDER_NAMES = ("claude-code", "gemini-cli", "antigravity-cli", "fake")


def provider_by_name(name: str | None) -> AgentProvider:
    """claude-code (default), gemini-cli, or fake (+ CRAFTCTL_FAKE_REPLY_FILE) for exercising the UI/CLI without a model."""
    name = (name or "claude-code").strip().lower()
    if name == "fake":
        path = os.environ.get("CRAFTCTL_FAKE_REPLY_FILE")
        return FakeProvider(Path(path).read_text(encoding="utf8") if path and Path(path).is_file() else "")
    if name in ("gemini-cli", "gemini"):
        return GeminiCliProvider()
    if name in ("antigravity-cli", "antigravity", "agy"):
        return AntigravityCliProvider()
    if name in ("claude-code", "claude"):
        return ClaudeCodeProvider()
    raise StateError(f"unknown provider {name!r}; use one of {', '.join(PROVIDER_NAMES)}")


def provider_from_env() -> AgentProvider:
    """CRAFTCTL_PROVIDER selects the runtime for every role: claude-code (default), gemini-cli, or fake."""
    return provider_by_name(os.environ.get("CRAFTCTL_PROVIDER"))


def provider_name_for(store: Store | None) -> str:
    """The runtime name in force: the one saved from the UI, else CRAFTCTL_PROVIDER, else claude-code."""
    saved = store.get_global("provider") if store is not None else None
    return str(saved or os.environ.get("CRAFTCTL_PROVIDER") or "claude-code")


def provider_for(store: Store | None) -> AgentProvider:
    saved = store.get_global("provider") if store is not None else None
    provider = provider_by_name(saved) if saved else provider_from_env()
    model = store.get_global("model:" + provider.name) if store is not None else None   # chosen in the UI, per runtime
    if model and not isinstance(provider, FakeProvider):
        provider.model = str(model)
    roles = store.get_global("role_models:" + provider.name) if store is not None else None   # {role: model}, per runtime
    if isinstance(roles, dict) and not isinstance(provider, FakeProvider):
        provider.role_models = {str(r): str(m) for r, m in roles.items() if m}
    return provider


def dispatch(store: Store, pid: str, *, task_id: str | None = None, provider: AgentProvider | None = None) -> dict:
    proj = store.project(pid)
    provider = provider or provider_for(store)
    if not store.tasks(pid):
        from .workflow import plan_project
        plan_project(store, pid)
    if proj["spec_state"] != "APPROVED" and task_id and not task_id.endswith(":SPEC"):
        raise StateError("Dispatch requires a user-approved spec (craftctl approve-spec); only the SPEC task may run before approval")
    task = pick_task(store, pid, task_id)
    if proj["spec_state"] != "APPROVED" and not task["id"].endswith(":SPEC"):
        raise StateError("Dispatch requires a user-approved spec (craftctl approve-spec); only the SPEC task may run before approval")
    worker = f"agent:{task['role']}"
    lease = store.claim(task["id"], worker, ttl=LEASE_TTL)
    if not lease:
        raise StateError(f"Could not lease {task['id']}")
    run = store.create_run(pid, task["id"], task["role"], provider.name)
    log_path_early = Path(proj["root"]) / ".mod-orchestra" / "runs" / f"{run['id']}.log"
    with store.tx() as con:
        con.execute("UPDATE runs SET log_path=? WHERE id=?", (str(log_path_early), run["id"]))
    log_path = Path(proj["root"]) / ".mod-orchestra" / "runs" / f"{run['id']}.log"
    try:
        envelope = build_envelope(store, pid, task)
        if task["role"] == "designer" and ":SPRITES:" in task["id"]:
            envelope.sprite_run = (run["id"], lease["version"], store.path.resolve())
        result = provider.run(envelope, log_path)
    except Exception as exc:  # provider crash: release the task, record the run, re-raise
        store.release(task["id"], worker, lease["version"], f"provider error: {exc}")
        store.finish_run(run["id"], state="FAILED", exit_code=None, duration_s=None, log_path=str(log_path), error=str(exc)[:500])
        raise
    existed = {t["id"] for t in store.tasks(pid)}
    outcome = apply_outcome(store, pid, task, lease, run, result)
    store.refresh_ready(pid)
    try:   # work this run called for (wire a model, paint and place art) belongs to the plan step it came from
        from .chat import adopt_follow_ups
        adopt_follow_ups(store, pid, task["id"], [t["id"] for t in store.tasks(pid) if t["id"] not in existed])
    except Exception as exc:
        store.add_event(pid, "controller", "PLAN_NOTE_FAILED", {"task": task["id"], "error": str(exc)[:200]})
    try:   # a step of the chat's plan ended: the chat says so (never at the cost of the run's own result)
        from .chat import note_progress
        files = (outcome.get("handoff") or {}).get("changed_files") or []
        sheet = (outcome.get("handoff") or {}).get("research")
        note = (f"reference sheet on {sheet['subject']} at {sheet['path']}, from {sheet['sources']} source{'' if sheet['sources'] == 1 else 's'}" if sheet
                else f"{len(files)} file{'' if len(files) == 1 else 's'} changed" if files else "")
        note_progress(store, pid, task["id"], note)
    except Exception as exc:
        store.add_event(pid, "controller", "PLAN_NOTE_FAILED", {"task": task["id"], "error": str(exc)[:200]})
    return {"run": run["id"], "task": task["id"], "role": task["role"], "provider": provider.name,
            "exit_code": result.exit_code, "duration_s": result.duration_s, "cost_usd": result.cost_usd, "turns": result.turns,
            "log": str(log_path), **outcome}


STALE_RUN_AFTER = LEASE_TTL + 300


def reconcile_stale_runs(store: Store, pid: str) -> list[str]:
    """Restart safety: a run still RUNNING long after its lease could have expired belonged to a
    controller that died mid-dispatch. Mark it FAILED so the board is honest; the task's lease has
    expired on its own and refresh_ready puts it back to READY."""
    stale = []
    now = time.time()
    for r in store.runs(pid):
        if r["state"] == "RUNNING" and now - r["created_at"] > STALE_RUN_AFTER:
            store.finish_run(r["id"], state="FAILED", exit_code=None, duration_s=None, log_path=r.get("log_path"),
                             error="controller restarted while this run was in progress")
            stale.append(r["id"])
    store.refresh_ready(pid)
    return stale


MAX_AUTO_RETRIES = 1


def dispatch_with_retry(store: Store, pid: str, *, task_id: str | None = None, provider: AgentProvider | None = None) -> dict:
    """One dispatch and, when the controller rejected the worker's output for a format reason and reopened the task with the reason in its packet, the
    retry that Autopilot would also make: the same rule for the UI's Run agent button, so a rejected proposal is fixed by the agent, not by you pressing it again."""
    out = dispatch(store, pid, task_id=task_id, provider=provider)
    for _ in range(MAX_AUTO_RETRIES):
        retry = out.get("auto_retry")
        if not retry:
            break
        out = dispatch(store, pid, task_id=retry["task"], provider=provider)
    return out
HUMAN_NEEDED = ("WAITING_USER", "BLOCKED", "FAILED")


AUTOPILOT_DEFAULT = {"approve_spec": False, "generate": False, "build": False, "gametest": False, "server_smoke": False}


def autopilot_policy(store: Store, pid: str) -> dict:
    """What the user has pre-authorised Autopilot to do for this project (set only by the user)."""
    return AUTOPILOT_DEFAULT | (store.get_setting(pid, "autopilot", {}) or {})


def _autopilot_gate(store: Store, pid: str, policy: dict, gates: list[dict]) -> tuple[bool, str]:
    """Perform one controller-side gate the user pre-authorised. Returns (did_something, stop_reason)."""
    from .guidance import guidance
    g = guidance(store, pid)
    stage, questions = g["stage"], g.get("questions") or []
    proj = store.project(pid)
    if stage == "spec" and proj["spec_state"] != "APPROVED":
        if questions:
            return False, "the interpreter has questions for you: " + " | ".join(questions)
        if not policy["approve_spec"]:
            return False, f"spec drafted — approve it (craftctl approve-spec {pid}) or enable Autopilot's 'approve spec' for this project"
        from .workflow import approve_spec
        approve_spec(store, pid); gates.append({"gate": "approve_spec"}); store.add_event(pid, "controller", "AUTOPILOT_GATE", {"gate": "approve_spec"})
        return True, ""
    if stage == "source":
        if not policy["generate"]:
            return False, "spec approved — generate the source"
        from .workflow import generate_project
        generate_project(store, pid); gates.append({"gate": "generate"}); store.add_event(pid, "controller", "AUTOPILOT_GATE", {"gate": "generate"})
        return True, ""
    if stage == "build":
        if not policy["build"]:
            return False, "ready to build — request/grant/run the trusted build, or enable Autopilot's 'build'"
        from .build import request_build, build_project
        a = request_build(store, pid); store.decide_approval(a["id"], True)
        res = build_project(store, pid, a["id"]); gates.append({"gate": "build", "status": res["status"]})
        store.add_event(pid, "controller", "AUTOPILOT_GATE", {"gate": "build", "status": res["status"]})
        if res["status"] != "BUILD_PASS" and (res.get("repair") or {}).get("exhausted"):
            return False, "build failed and the repair loop is exhausted: " + str(res["repair"].get("error"))
        return True, ""
    if stage == "server" and policy.get("gametest") and "GAMETEST_PASS" not in g.get("levels", []):
        from .gametest import request_gametest, run_gametest
        a = request_gametest(store, pid); store.decide_approval(a["id"], True)
        res = run_gametest(store, pid, a["id"]); gates.append({"gate": "gametest", "status": res["status"]})
        store.add_event(pid, "controller", "AUTOPILOT_GATE", {"gate": "gametest", "status": res["status"]})
        if res["status"] != "GAMETEST_PASS" and (res.get("repair") or {}).get("exhausted"):
            return False, "GameTests failed and the repair loop is exhausted"
        return True, ""
    if stage == "server":
        if not policy["server_smoke"]:
            return False, "built — run the dedicated-server smoke, or enable Autopilot's 'server smoke'"
        from .smoke import request_smoke, server_smoke
        a = request_smoke(store, pid); store.decide_approval(a["id"], True)
        res = server_smoke(store, pid, a["id"]); gates.append({"gate": "server_smoke", "status": res["status"]})
        store.add_event(pid, "controller", "AUTOPILOT_GATE", {"gate": "server_smoke", "status": res["status"]})
        if res["status"] != "SERVER_BOOT_PASS" and (res.get("repair") or {}).get("exhausted"):
            return False, "server smoke failed and the repair loop is exhausted"
        return True, ""
    if stage == "client":
        return False, f"ready for your eyes: launch the client (craftctl run-client {pid}), then record CLIENT_BOOT_PASS / CONTENT_VERIFIED"
    if stage == "verified":
        return False, "verified on this exact source — nothing left for Autopilot"
    return False, "no READY tasks and no gate Autopilot can cross here"


def orchestrate(store: Store, pid: str, *, max_runs: int = 5, max_cost_usd: float = 5.0, max_seconds: int = 3600,
                provider: AgentProvider | None = None) -> dict:
    """Coordinator loop: dispatch READY tasks one at a time; cross only the gates the user pre-authorised
    in the project's Autopilot policy (approve spec, generate, build, server smoke). Stops for questions,
    exhausted repairs, budgets, and always before the client (the user's eyes)."""
    started = time.time()
    if not store.tasks(pid):
        from .workflow import plan_project
        plan_project(store, pid)
    stale = reconcile_stale_runs(store, pid)
    try:
        from .models import ensure_initial_sprites
        ensure_initial_sprites(store, pid)   # projects generated before icons were designed automatically
    except Exception:
        pass
    policy = autopilot_policy(store, pid)
    runs, cost, gates = [], 0.0, []
    reason = "no READY tasks"
    while True:
        if len(runs) >= max_runs:
            reason = f"max_runs ({max_runs}) reached"; break
        if cost >= max_cost_usd:
            reason = f"max_cost_usd ({max_cost_usd}) reached"; break
        if time.time() - started > max_seconds:
            reason = f"max_seconds ({max_seconds}) reached"; break
        store.refresh_ready(pid)
        if not any(t["state"] == "READY" and t["role"] in DISPATCHABLE_ROLES and _dispatchable_now(store, pid, t) for t in store.tasks(pid)):
            did, why = _autopilot_gate(store, pid, policy, gates)
            if did:
                continue
            reason = why; break
        out = dispatch(store, pid, provider=provider)
        runs.append({k: out.get(k) for k in ("run", "task", "role", "task_state", "cost_usd", "duration_s", "error")})
        cost += float(out.get("cost_usd") or 0.0)
        if ":SPRITES:" in out["task"] and out["task_state"] != "DONE":
            # Icons are cosmetic: a failed or half-done icon run never stops the build and the game test. It is recorded and the user redesigns from the UI.
            store.add_event(pid, "controller", "SPRITES_NOT_DONE", {"task": out["task"], "state": out["task_state"], "error": str(out.get("error") or "")[:300]})
            continue
        if out["task_state"] == "DONE" and ":REPAIR:" in out["task"]:
            if policy["build"]:
                continue  # Autopilot will run the trusted build itself at the gate
            reason = (f"repair {out['task']} DONE by the debugger; confirm with the trusted build: "
                      f"craftctl request-build {pid}; craftctl decide <id> grant; craftctl build {pid} --approval-id <id>")
            break
        if out["task_state"] in HUMAN_NEEDED:
            rep = out.get("repair") or {}
            if rep.get("task") and not rep.get("exhausted"):
                continue  # the controller opened a repair task; keep going, the debugger is next
            if out.get("auto_retry"):
                continue  # a format failure was requeued with the reason; run it again
            if out["task_state"] == "WAITING_USER" and out["task"].endswith(":SPEC"):
                continue  # the spec proposal is in; the gate step decides (approve if authorised and no questions)
            needs = (out.get("handoff") or {}).get("needs_user") or []
            reason = f"{out['task_state']} on {out['task']}" + (": " + "; ".join(needs) if needs else "")
            if rep.get("exhausted"):
                reason = "repair loop exhausted: " + rep.get("error", "")
            break
    store.add_event(pid, "controller", "ORCHESTRATE_STOPPED", {"reason": reason, "runs": len(runs), "cost_usd": round(cost, 4), "gates": gates})
    return {"project": pid, "runs": runs, "gates": gates, "total_cost_usd": round(cost, 4), "elapsed_s": round(time.time() - started, 1),
            "stopped_because": reason, "stale_runs_reconciled": stale}


def _source_changed(store: Store, pid: str) -> None:
    """Accepted edits mean the source differs from what any evidence was observed on."""
    proj = store.project(pid)
    if proj["status"] in ("BUILD_PASSED_GAME_UNTESTED", "BUILD_FAILED", "GAME_VERIFIED"):
        store.update_project(pid, status="SOURCE_GENERATED_UNVERIFIED")
        store.add_event(pid, "controller", "VERIFICATION_RESET", {"reason": "source revised; previous evidence applies to an earlier manifest"})


def accept_run_changes(store: Store, run_id: str) -> dict:
    """USER-ONLY: accept the files a given run reported as changed, after reviewing its handoff."""
    for p in store.projects():
        for r in store.runs(p["id"]):
            if r["id"] == run_id:
                files = (r["handoff"] or {}).get("changed_files") or []
                if not files:
                    raise StateError(f"Run {run_id} reported no changed files")
                root = Path(p["root"])
                out = accept_changes(root, run_id=run_id, actor="user", changed=files)
                store.add_event(p["id"], "user", "CHANGES_ACCEPTED", {"run": run_id, **out})
                if out["accepted"]:
                    _source_changed(store, p["id"])
                return out | {"project": p["id"], "task": r["task_id"]}
    raise StateError(f"Run not found: {run_id}")


def _reopen_build(store: Store, pid: str) -> None:
    """New content after a build: the BUILD and GAME tasks must run again on the new source."""
    for tid in (f"{pid}:BUILD", f"{pid}:GAME"):
        t = next((x for x in store.tasks(pid) if x["id"] == tid), None)
        if t and t["state"] == "DONE":
            with store.tx() as con:
                con.execute("UPDATE tasks SET state='BACKLOG',version=version+1,lease_owner=NULL,lease_expiry=NULL WHERE id=?", (tid,))
                store.event(con, pid, "controller", "TASK_REOPENED", {"task": tid, "reason": "new content"})
    store.refresh_ready(pid)
