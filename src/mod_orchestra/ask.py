"""Ask: the user says what they want in their own words; a planner turns it into an ordered plan of the requests that already exist.

The planner (an agent with no tools: it only reads the context the controller gives it) returns `plan` in its handoff: an
ordered list of steps, each one an ACTION the controller knows how to request, with a target and the user's words. The
controller applies the plan by calling the same functions the buttons call (change request, feature, Make it 3D, Animate
with its escalation, art pass, modify), chaining each step after the ones it depends on. Nothing the planner says bypasses
a check: it chooses and orders; the controller requests, validates and installs as always. Steps the controller cannot apply
are reported, never guessed.
"""
from __future__ import annotations

import json
from pathlib import Path

from .state import Store, StateError
from .validation import InputError

ACTIONS = ("change", "feature", "make_3d", "animate", "art_pass", "modify_model", "research")
MAX_STEPS = 32
MAX_ASK = 2000

PLANNER_INSTRUCTIONS = """
## Your job on this task (planner — turn the user's request into a plan)
Read the request and the project below, then answer with a plan: the smallest ordered list of steps, each one of these actions,
that gives the user what they asked for on top of what already exists. Do not do any of the work yourself; do not invent content
the user did not ask for; when the request is unclear, ask with status WAITING_USER and a question in needs_user instead of
guessing. Order: code before art that depends on it (a mechanic before the animation of its moments; an entity before its model),
art before code that only wires it. Keep each step's `text` in the user's own words plus only what the step needs to be concrete.
Actions and their fields:
- change: {"card": an existing card id, "cards": [more card ids, optional], "text": what to change}   (any behaviour, mechanic, or fix on
  something that exists; list every card the same change applies to, so the coder does it once and consistently)
- feature: {"title": short, "text": what it does, "acceptance": [testable sentences], "derived_from": [existing local card or piece IDs, optional]}
  For a new variant of an earlier feature's shared Java base class, set "reuse_base" to that earlier step number,
  include it in "after" and write "register <mod_id>:<variant_id>" in text. This is not a recipe ingredient.
- make_3d: {"kind": "item|block|projectile", "target": id, "text": notes for the designer}
- animate: {"kind": "item|mob|block|projectile", "target": id, "anims": [{"name": snake, "what": ..., "when": ..., "loop": bool}]}
  (moments the code lacks are sent to a coder first by the controller; you need not add a change step for that)
- art_pass: {"card": card id}   (a feature that borrows vanilla visuals gets its own)
- modify_model: {"target": mob id, "text": what to change on the model, "may_change": [bones]}
  Each mob can have only one edit in a plan. For geometry and texture changes to the same mob, use separate plans.
Report the plan in your handoff as `"plan": [{"step": 1, "action": ..., "after": [step numbers], ...fields}]`, status DONE.
Number steps with unique positive integers. Dependencies must refer to earlier steps only. If more than 32 steps are
needed, ask the creator how to split the work before planning a smaller part. Never omit requested work silently.
"""


def validate_order(steps: list) -> None:
    """Validate before making any requests. Missing numbers default to the position in the list."""
    if len(steps) > MAX_STEPS:
        raise InputError(f"The plan has {len(steps)} steps. Split it into plans of at most {MAX_STEPS} steps.")
    seen = set()
    for i, step in enumerate(steps, 1):
        if not isinstance(step, dict):
            raise InputError(f"step {i}: not an object")
        number = step.get("step", i)
        if type(number) is not int or number <= 0 or number in seen:
            raise InputError(f"step {i}: expected a unique positive step number")
        after = step.get("after", [])
        if (not isinstance(after, list) or any(type(k) is not int or k not in seen for k in after)
                or len(set(after)) != len(after)):
            raise InputError(f"step {number}: 'after' must list earlier steps without duplicates")
        seen.add(number)


def assignment_problems(store: Store, pid: str, steps: list[dict]) -> list[str]:
    """Check the whole plan before it can queue work or stage a model edit."""
    from .modeledit import latest_model_event
    from .research import MAX_REFS_PER_STEP
    from .shared_base import contract

    problems, targets, research = [], set(), set()
    for i, step in enumerate(steps, 1):
        action = str(step.get("action", "")).lower()
        try:
            contract(pid, steps, step)
        except InputError as exc:
            problems.append(f"step {i}: {exc}")
        refs = step.get("references", [])
        if (not isinstance(refs, list) or len(refs) > MAX_REFS_PER_STEP
                or any(type(k) is not int for k in refs)):
            problems.append(f"step {i}: references must list up to {MAX_REFS_PER_STEP} integer research step numbers")
        else:
            problems.extend(f"step {i}: step {k} is not a research step before it" for k in refs if k not in research)
        if action == "research":
            research.add(step.get("step", i))
        if action != "modify_model":
            continue
        target = str(step.get("target", ""))
        if target in targets:
            problems.append(f"step {i}: only one edit per mob in a plan. Use separate plans for edits to {target}.")
            continue
        targets.add(target)
        # MODEL is a reusable task. An untouched placeholder may be READY before the first edit.
        latest = latest_model_event(store, pid, target)
        task = next((t for t in store.tasks(pid) if t["id"] == f"{pid}:MODEL:{target}"), None)
        if ((latest and latest["kind"] in ("MODEL_EDIT_REQUESTED", "MODEL_FEEDBACK"))
                or (task and task["state"] not in ("READY", "DONE", "CANCELLED"))):
            problems.append(f"step {i}: finish or cancel the pending design for {target} before editing it again.")
    return problems


def project_context(store: Store, pid: str) -> str:
    """What the planner can see: cards, 3D things, declared moments, pending tasks."""
    from .artreq import events_store
    from .model3d import _index
    from .modmap import mod_map
    proj = store.project(pid); ws = Path(proj["root"])
    m = mod_map(store, pid)
    lines = ["## The project", f"id: {pid}; status: {proj['status']}", "cards (id · kind · title):"]
    lines += [f"- {c['id']} · {c['kind']} · {c.get('title', '')}" + (f" · produces {c['produces']}" if c.get("produces") else "") for c in m["cards"] if c.get("kind") != "vanilla"]
    from .composition import context
    if details := context(m["components"]):
        lines.append(details)
    _, idx = _index(ws, pid)
    if idx.get("items") or idx.get("blocks") or idx.get("projectiles"):
        lines.append("3D already: items " + ", ".join(i["id"] for i in idx.get("items", [])) + "; blocks " + ", ".join(b["id"] for b in idx.get("blocks", [])) + "; projectiles " + ", ".join(idx.get("projectiles", [])))
    from .model3d import projectile_assets, projectiles_without_art
    ready, bare = projectile_assets(store, pid), projectiles_without_art(store, pid)
    if ready:
        lines.append("projectiles with art of their own (can be made 3D; animated once 3D): " + ", ".join(sorted(ready)))
    if bare:
        lines.append("made things without art of their own (art_pass on their feature first): " + ", ".join(f"{i} (feature {c})" if c else i for i, c in sorted(bare.items())))
    ev = events_store(ws)["events"]
    if ev:
        lines.append("moments the code emits: " + "; ".join(f"{item}: {', '.join(names)}" for item, names in ev.items()))
    open_tasks = [t for t in store.tasks(pid) if t["state"] in ("READY", "BACKLOG", "RUNNING", "LEASED", "WAITING_USER")]
    if open_tasks:
        lines.append("open tasks: " + ", ".join(f"{t['id']} ({t['state']})" for t in open_tasks[:12]))
    return "\n".join(lines)


def request_ask(store: Store, pid: str, text: str) -> dict:
    """USER-ONLY: a free-text request becomes a planner task."""
    text = (text or "").strip()
    if not text:
        raise InputError("Say what you want, in your own words")
    if len(text) > MAX_ASK:
        raise InputError(f"Keep it under {MAX_ASK} characters")
    proj = store.project(pid)
    if proj["status"] not in ("SOURCE_GENERATED_UNVERIFIED", "BUILD_PASSED_GAME_UNTESTED", "BUILD_FAILED", "GAME_VERIFIED"):
        raise StateError("Generate the project first; before that, the spec is the place to ask")
    n = sum(1 for t in store.tasks(pid) if ":ASK:" in t["id"]) + 1
    task_id = f"{pid}:ASK:{n}"
    brief = PLANNER_INSTRUCTIONS + "\n" + project_context(store, pid) + "\n\n## The user's request (their words, verbatim)\n" + text
    store.add_task(pid, task_id, "planner", f"Plan: {text[:60]}")
    with store.tx() as con:
        con.execute("INSERT OR REPLACE INTO task_instructions(task_id, text) VALUES(?,?)", (task_id, brief))
    store.add_event(pid, "user", "ASK_REQUESTED", {"task": task_id, "text": text[:600]})
    return {"task": task_id, "next": {"action": "dispatch", "payload": {"task": task_id}}}


def apply_plan(store: Store, pid: str, task_id: str, handoff: dict, *, reviewed_skins=None) -> dict:
    """Turn the planner's steps into real requests, chained; report what could not be applied."""
    from .animate import request_animate
    from .artreq import request_art_pass
    from .blocks3d import request_block3d
    from .model3d import request_item3d, request_proj3d
    from .modeledit import request_model_edit
    from .modmap import request_change, request_feature
    from .shared_base import contract
    raw = handoff.get("plan")
    if not isinstance(raw, list) or not raw:
        raise InputError("the planner returned no plan")
    validate_order(raw)
    problems = assignment_problems(store, pid, raw)
    if problems:
        raise InputError("The plan cannot run as written. " + "; ".join(problems[:5]))
    created: dict[int, list[str]] = {}
    sheets: dict[int, str] = {}   # research step -> where its reference sheet will be
    applied, skipped = [], []
    for i, step in enumerate(raw, start=1):
        n = int(step.get("step") or i); action = str(step.get("action", "")).lower()
        after = [t for k in (step.get("after") or []) if isinstance(k, int) for t in created.get(k, [])]
        try:
            if action == "change":
                tid = request_change(store, pid, str(step.get("card", "")), str(step.get("text", "")), [str(c) for c in (step.get("cards") or [])])["task"]; tids = [tid]
            elif action == "feature":
                bases = step.get("derived_from", [])
                if not isinstance(bases, list) or any(not isinstance(cid, str) for cid in bases):
                    raise InputError("derived_from must list existing component IDs")
                reuse = contract(pid, raw, step)
                if reuse:
                    bases = [*bases, reuse[0]]
                    origin = f"{pid}:FEATURE:{reuse[0]}"
                    if origin not in after and any(origin in tasks for tasks in created.values()):
                        after.append(origin)
                tid = request_feature(store, pid, title=str(step.get("title") or step.get("text", ""))[:80], description=str(step.get("text", "")),
                                      acceptance=[str(a) for a in (step.get("acceptance") or [])],
                                      reuse=reuse,
                                      derived_from=list(dict.fromkeys(bases)), after=after or None)["task"]; tids = [tid]
            elif action == "make_3d":
                kind, target, notes = str(step.get("kind", "item")), str(step.get("target", "")), str(step.get("text", ""))
                out = request_block3d(store, pid, target, notes) if kind == "block" else request_proj3d(store, pid, target, notes) if kind == "projectile" else request_item3d(store, pid, target, notes)
                tids = [out["task"]]
            elif action == "animate":
                out = request_animate(store, pid, str(step.get("kind", "item")), str(step.get("target", "")), list(step.get("anims") or []))
                tids = [s["task"] for s in out["plan"]]
            elif action == "art_pass":
                tids = [request_art_pass(store, pid, str(step.get("card", "")))["task"]]
            elif action == "research":
                from .research import request_research
                out = request_research(store, pid, str(step.get("text", "")))
                tids = [out["task"]]; sheets[n] = out["path"]
            elif action == "modify_model" and step.get('target') in (reviewed_skins or {}):
                from .feedback import give_model_feedback
                target = step["target"]
                tids = [give_model_feedback(store, pid, target, step["text"], scope="skin",
                                            skin_revision=reviewed_skins[target])["task"]]
            elif action == "modify_model":
                tids = [request_model_edit(store, pid, str(step.get("target", "")), str(step.get("text", "")), may_change=list(step.get("may_change") or []))["task"]]
            else:
                skipped.append({"step": n, "why": f"unknown action {action!r}"}); created[n] = after; continue
        except (InputError, StateError) as exc:
            skipped.append({"step": n, "action": action, "why": str(exc)[:300]}); created[n] = after; continue   # what waits for this step waits for what it waited for
        if step.get("attachments"):   # the files the plan named for this step: each of its workers is told where they are
            from .attachments import worker_block
            block = worker_block(store, pid, step["attachments"])
            for tid in tids if block else []:
                with store.tx() as con:
                    row = con.execute("SELECT text FROM task_instructions WHERE task_id=?", (tid,)).fetchone()
                    con.execute("INSERT OR REPLACE INTO task_instructions(task_id, text) VALUES(?,?)", (tid, (row["text"] if row else "") + "\n" + block))
        used = [sheets[k] for k in (step.get("references") or []) if isinstance(k, int) and k in sheets]
        if used:   # the reference sheets the plan named for this step: each of its workers is told where they are
            from .research import worker_block as reference_block
            for tid in tids:
                with store.tx() as con:
                    row = con.execute("SELECT text FROM task_instructions WHERE task_id=?", (tid,)).fetchone()
                    con.execute("INSERT OR REPLACE INTO task_instructions(task_id, text) VALUES(?,?)", (tid, (row["text"] if row else "") + "\n" + reference_block(used)))
        if after and action != "feature":   # the step's first task waits for the steps it depends on (feature took `after` itself)
            store.wait_for(tids[0], after)
        created[n] = tids
        applied.append({"step": n, "action": action, "tasks": tids})
    store.add_event(pid, "controller", "PLAN_APPLIED", {"task": task_id, "applied": applied, "skipped": skipped})
    first = next((a["tasks"][0] for a in applied), None)
    return {"applied": applied, "skipped": skipped, "first": first}
