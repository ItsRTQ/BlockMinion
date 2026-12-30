"""One reviewed chat plan, bounded by calls and time. Never drain the project queue."""
from __future__ import annotations

from decimal import Decimal
import time

from . import chat, pairing
from .conversation import ConversationTransaction, coding_access
from .dispatch import dispatch, provider_for
from .provider import capabilities_for
from .state import StateError, Store
from .validation import InputError

MAX_CALLS = 12
MAX_SECONDS = 3600
HOOK_REQUEST = "pending_plan_hook"


def _models(provider):
    return {role: provider.model_for(role) for role in chat.FOLLOW_UP_ROLES}


def _next(prog):
    return next((row for row in prog["steps"] if row["status"] not in ("done", "skipped")), None)


def _brief(store, task):
    return Store.digest("coding-brief", {"title": task["title"], "role": task["role"],
                                         "instructions": store.task_instructions(task["id"])})


def _workspace(store, pid):
    project = store.project(pid)
    # Restoring the same source and plan must not revive an earlier confirmation.
    with store.tx() as con:
        reset = con.execute("SELECT MAX(id) FROM events WHERE project_id=? "
                            "AND kind IN ('BACKUP_RESTORED','UPDATE_DISCARDED')", (pid,)).fetchone()[0]
    return Store.digest("plan-workspace", {"root": project["root"], "spec": project["spec"],
                                          "draft": store.get_setting(pid, "update_draft"), "reset": reset})


def offer(store, pid, plan, provider, prog=None, *, access=None):
    """Bind Launch to the visible plan and the current attempt, never to a provider name alone."""
    if not plan.get("turn") or not plan.get("steps") or plan.get("problems") or store.get_setting(pid, chat.REVIEW_KEY):
        return None
    cap = capabilities_for(provider.name)
    if cap.coding == "none" or any(s.get("action") not in cap.actions for s in plan["steps"]):
        return None
    launched = plan.get("launched")
    versions = {}
    retry = False
    if launched:
        if not launched.get("automatic") or launched.get("skipped"):
            return None
        prog = prog or chat.progress(store, pid, plan)
        row = _next(prog) or {}
        retry = bool(cap.coding == "reviewed" and row.get("retry")
                     and any(t["id"] == row["retry"] and t["state"] == "FAILED" for t in row["tasks"]))
        if prog["busy"] or any(s.get("stale_edit") for s in prog["steps"]) or not (row.get("start") or retry):
            return None
        ids = {tid for step in launched["applied"] for tid in step["tasks"]}
        versions = {t["id"]: (t["version"], _brief(store, t) if cap.coding == "reviewed" else None)
                    for t in store.tasks(pid) if t["id"] in ids}
        if len(versions) != len(ids):
            return None
    project = store.project(pid)
    if project["spec_state"] != "APPROVED" or chat._pending_turn(store, pid):
        return None
    coding = {}
    if cap.coding == "reviewed":
        access = access or coding_access(project, plan, provider)
        if access.get("mode") != "coding" or (launched and any(len(a["tasks"]) != 1 for a in launched["applied"])):
            return None
        remaining = prog["total"] - prog["done"] if launched else len(plan["steps"])
        coding = {"coding": True, "source_revision": access["source_revision"], "bounded": True,
                  "max_runs": min(remaining, MAX_CALLS), "retry": retry,
                  "step": row["step"] if launched else plan["steps"][0].get("step", 1),
                  "fabric_hooks": cap.fabric_hooks}
    if cap.execution == "direct":
        coding["minion_limit"] = pairing.limit(store)
    messages = store.chat_messages(pid, 1)
    revision = Store.digest("plan-run", {"pid": pid, "plan": plan, "versions": versions,
                                         "message": messages[-1]["id"] if messages else None,
                                         "workspace": _workspace(store, pid), "provider": provider.name,
                                         "models": _models(provider), **coding})
    if retry and cap.fabric_hooks:
        pending = store.get_setting(pid, HOOK_REQUEST) or {}
        if pending.get("binding") == revision:
            coding["hook_request"] = pending["request"]
            revision = Store.digest("hook-review", pending)
    return {"provider": provider.name, "revision": revision, "max_runs": MAX_CALLS, **coding}


def _coding_queue(store, pid, progress, count):
    """Pin the exact tasks and their expected READY versions before sharing any source."""
    tasks = {t["id"]: t for t in store.tasks(pid)}
    queue = []
    for row in progress["steps"]:
        if row["status"] in ("done", "skipped"):
            continue
        if len(row["tasks"]) != 1:
            raise StateError("Review the updated task list before continuing.")
        task = tasks[row["tasks"][0]["id"]]
        if task["role"] != "coder" or task["state"] not in ("BACKLOG", "READY"):
            raise StateError("Review the coding tasks before continuing.")
        # refresh_ready increments the version exactly once when dependencies finish.
        queue.append({"task": task["id"], "step": row["step"], "brief": _brief(store, task),
                      "version": task["version"] + int(task["state"] == "BACKLOG")})
        if len(queue) == count:
            break
    if len(queue) != count or len({item["task"] for item in queue}) != count:
        raise StateError("Review the updated coding steps before continuing.")
    return queue


def prepare(store, pid, payload, *, resume):
    """Validate and consume the review in the same transaction that creates the tasks."""
    cost = payload.get("max_cost_usd")
    bounded = payload.get("bounded") is True
    if (payload.get("automatic") is not True or type(payload.get("max_runs")) is not int
            or (not bounded and (type(cost) not in (int, float) or not 0.5 <= cost <= 50))):
        raise InputError("Confirm the number of calls and a spending threshold from 0.50 to 50 USD.")
    provider = provider_for(store)
    plan = chat.current_plan(store, pid)
    review = offer(store, pid, plan, provider) if plan else None
    if (not review or payload.get("provider") != provider.name or payload.get("turn") != plan["turn"]
            or payload.get("run_revision") != review["revision"] or bool(plan.get("launched")) != resume):
        raise StateError("The plan, provider or task changed. Review the current plan again.")
    if bounded and (not review.get("bounded") or "max_cost_usd" in payload):
        raise InputError("Review the current provider and run limits.")
    # A legacy single-call approval can never authorize automatic continuation.
    count = 1 if review.get("coding") and not bounded else review["max_runs"]
    if payload["max_runs"] != count:
        raise InputError("Confirm the current number of calls.")
    if review.get("coding") and payload.get("share_source") is not True:
        raise InputError("Confirm sharing selected source with Antigravity for this coding step.")
    if "hook_side" in payload and (not review.get("fabric_hooks") or payload["hook_side"] not in ("common", "client", "both")):
        raise InputError("Review the Fabric hooks for this coding step.")
    if payload.get("hook_side") != review.get("hook_request", {}).get("side"):
        raise InputError("Review the requested Minecraft change for this step.")
    if not resume:
        if not payload.get("plan_revision"):
            raise StateError("Review the current plan before launching.")
        chat.launch(store, pid, expected_turn=plan["turn"], revision=payload["plan_revision"], automatic=True,
                    bounded=bounded)
        plan = chat.current_plan(store, pid)
    plan["launched"]["attempt"] = plan["launched"].get("attempt", 0) + 1
    coding = None
    if review.get("coding"):
        row = _next(chat.progress(store, pid, plan))
        if review["retry"]:
            store.requeue(row["retry"], "Reviewed retry of the Antigravity coding step")
            store.refresh_ready(pid)
            row = _next(chat.progress(store, pid, plan))
        if not row or not row.get("start") or row["step"] != review["step"]:
            raise StateError("The reviewed coding step is not ready.")
        queue = _coding_queue(store, pid, chat.progress(store, pid, plan), count)
        coding = {**queue[0], "source": review["source_revision"], "queue": queue, "bounded": bounded,
                  "hook_side": payload.get("hook_side")}
        if store.get_setting(pid, HOOK_REQUEST):
            store.set_setting(pid, HOOK_REQUEST, None, actor="controller")
    store.set_setting(pid, chat.PLAN_KEY, plan, actor="user")
    store.add_event(pid, "user", "PLAN_RUN_REQUESTED", {"turn": plan["turn"], "resume": resume,
                    "provider": provider.name, "models": _models(provider), "max_runs": count,
                    "max_cost_usd": cost, **({"coding": coding} if coding else {})})
    return plan, provider, cost, _workspace(store, pid), coding


def run(store, pid, plan, provider, threshold, workspace, coding=None, *, stop=None, consent_started=None,
        extra_slot=None):
    """Recheck between calls. No automatic retries, controller gates or implicit grants."""
    started = time.monotonic()
    # Waiting counts against the Launch or Resume approval, but not the reported execution time.
    deadline = (started if consent_started is None else consent_started) + MAX_SECONDS
    runs, cost, unknown = [], Decimal(0), False
    limit = Decimal(str(threshold)) if threshold is not None else None
    source = coding["source"] if coding else None
    hook_request = None

    def still_current(local):
        current = provider_for(local)
        return (current.name == provider.name and _models(current) == _models(provider)
                and capabilities_for(current.name).coding == ("reviewed" if coding else "direct")
                and chat.current_plan(local, pid) == plan and not chat._pending_turn(local, pid)
                and local.project(pid)["spec_state"] == "APPROVED" and _workspace(local, pid) == workspace)

    def check_current():
        with store.tx() as connection:
            local = ConversationTransaction(store, connection)
            if not still_current(local) or local.get_setting(pid, "execution_lock"):
                raise StateError("The plan, workspace or provider changed. Review this coding step again.")
            current = next(t for t in local.tasks(pid) if t["id"] == tid)
            if expected["brief"] != _brief(local, current):
                raise StateError("The coding assignment changed. Review it again.")

    def pair_guard(local, *, publishing=False):
        if stop is not None and stop.is_set():
            raise StateError("Plan paused at your request.")
        # A reservation or deadline controls starting calls, never discards paid work.
        if (not still_current(local) or local.get_setting(pid, chat.REVIEW_KEY)
                or (not publishing and (pairing.limit(local) < 2 or time.monotonic() >= deadline))):
            raise StateError("The plan, project, provider or limits changed. Review the current plan.")

    while True:
        with store.tx() as connection:
            local = ConversationTransaction(store, connection)
            if not still_current(local):
                reason = "Plan, project or provider changed. Review the current plan."
                break
            prog = chat.progress(local, pid, plan)
            stale = next((s for s in prog["steps"] if s.get("stale_edit")), None)
            if stale:
                reason = stale["error"]
                break
            row = _next(prog)
            if not row:
                reason = "Plan complete."
                break
            if prog["busy"] or local.get_setting(pid, "execution_lock") or not row.get("start"):
                reason = f"Review step {row['step']} and its dependencies in the plan."
                break
            tid = row["start"]
            task = next(t for t in local.tasks(pid) if t["id"] == tid)
            if stop is not None and stop.is_set():
                reason = "Plan paused at your request."
                break
            if coding:
                if len(runs) >= len(coding["queue"]):
                    reason = "Approved steps complete. Review the remaining steps before continuing."
                    break
                remaining = coding["queue"][len(runs):]
                expected = remaining[0]
                try:
                    current = _coding_queue(local, pid, prog, len(remaining))
                except StateError:
                    current = None
                if current != remaining or expected["task"] != tid or expected["version"] != task["version"]:
                    reason = "The coding step changed. Review it again."
                    break
            if task["role"] not in chat.FOLLOW_UP_ROLES or ":REPAIR:" in tid:
                reason = "Review the next task in Activity."
                break
            pair = None
            if not coding and extra_slot and len(runs) + 2 <= MAX_CALLS and pairing.limit(local) > 1:
                pair = pairing.plan_pair(local, pid, plan, prog, row)
        if len(runs) >= MAX_CALLS or (limit is not None and cost >= limit) or time.monotonic() >= deadline:
            reason = "Call, spending or time limit reached. Review the remaining steps and resume the plan."
            break
        entry = next(a for a in plan["launched"]["applied"] if tid in a["tasks"])
        binding = entry.get("assignment") if entry["tasks"][0] == tid else None
        results = None
        if pair:
            from .parallel import run_pair
            with extra_slot() as acquired:
                if acquired:
                    try:
                        results = run_pair(store, pid, *pair, provider, guard=pair_guard, stop=stop)
                    except StateError as exc:
                        reason = str(exc)
                        break
        if results is None:
            if stop is not None and stop.is_set():
                reason = "Plan paused at your request."
                break
            if coding:
                results = [dispatch(store, pid, task_id=tid, provider=provider,
                                    coding_review=(source, expected["version"], check_current,
                                                   coding["hook_side"] if not runs else None))]
            else:
                results = [dispatch(store, pid, task_id=tid, provider=provider, model_assignment=binding)]
        # Both calls count even when one failed, the cost is unknown, or Stop was requested.
        for out in results:
            runs.append({k: out.get(k) for k in ("run", "task", "role", "task_state", "cost_usd", "duration_s", "error")})
            if len(results) == 2:
                runs[-1]["paired"] = True
            unknown |= out["cost_unknown"]
            if not out["cost_unknown"]:
                cost += Decimal(str(out["cost_usd"]))
            if not coding and out.get("plan_follow_ups"):
                owner = next(a for a in plan["launched"]["applied"] if out["task"] in a["tasks"])
                owner["tasks"].extend(out["plan_follow_ups"])
        if stop is not None and stop.is_set() and not coding:
            reason = "Plan paused at your request."
            break
        failed = next((r for r in results if r["task_state"] != "DONE" or r.get("plan_follow_ups") is None), None)
        if failed:
            step = next(a["step"] for a in plan["launched"]["applied"] if failed["task"] in a["tasks"])
            if coding and failed.get("hook_request") and failed["task_state"] == "FAILED":
                hook_request = failed["hook_request"]
                reason = f"Step {step} needs permission to change how Minecraft works. Review the plan to continue."
            else:
                reason = f"Step {step} needs review. Check the plan and Activity."
            break
        if coding:
            out = results[0]
            if coding["bounded"]:
                if out["plan_follow_ups"] or not out.get("source_revision"):
                    reason = "The task list or source needs review before continuing."
                    break
                source = out["source_revision"]
                continue
            progress = chat.progress(store, pid, chat.current_plan(store, pid))
            if progress and progress["state"] == "done":
                reason = "Plan complete."
            else:
                reason = "Cost unknown. Review the next coding step before resuming."
            break
        if unknown:
            reason = "Cost unknown. Review the result before starting another run."
            break
    total = None if unknown else float(round(cost, 4))
    store.add_event(pid, "controller", "PLAN_RUN_STOPPED", {"turn": plan["turn"], "reason": reason,
                    "runs": len(runs), "cost_usd": total, "cost_unknown": unknown})
    if reason != "Plan complete.":
        with store.tx() as connection:
            local = ConversationTransaction(store, connection)
            if _workspace(local, pid) == workspace and chat.current_plan(local, pid) == plan:
                local.chat_add(pid, "system", reason, meta={"plan_turn": plan["turn"], "plan_state": "paused"})
                if hook_request and still_current(local):
                    review = offer(local, pid, plan, provider)
                    if (review and review.get("retry") and review["step"] == row["step"]
                            and review["source_revision"] == source):
                        local.set_setting(pid, HOOK_REQUEST, {"binding": review["revision"], "request": hook_request},
                                          actor="controller")
    pause = {}
    if coding and coding["bounded"] and reason != "Plan complete.":
        pause = {"task_state": "WAITING_USER", "plan_paused": True}
        if hook_request:
            pause["hook_request_run"] = runs[-1]["run"]
    return {**pause, "project": pid, "runs": runs, "gates": [], "total_cost_usd": total, "cost_unknown": unknown,
            "elapsed_s": round(time.monotonic() - started, 1), "stopped_because": reason}
