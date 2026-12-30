"""One project controller, two staged direct workers, one publication decision."""
from __future__ import annotations

import math
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from . import chat, claude_quota, dispatch, model_storage, pairing
from .conversation import ConversationTransaction
from .execution import safe_path
from .pair_stage import Stages
from .provider import RunResult, TaskEnvelope, require_provider_task, validate_handoff
from .redact import redact
from .state import StateError


@dataclass
class _Job:
    task: dict
    lease: dict
    run: dict
    log: Path
    envelope: TaskEnvelope
    instructions: str
    sprite_revision: str | None = None
    result: RunResult | None = None
    error: str = ""

    def summary(self):
        result = self.result
        cost = result.cost_usd if result else None
        known = type(cost) in (int, float) and math.isfinite(cost) and cost >= 0
        return dict(run=self.run["id"], task=self.task["id"], role=self.task["role"],
                    provider=self.run["provider"], cost_unknown=not known, cost_usd=cost if known else None,
                    duration_s=result.duration_s if result else None, turns=result.turns if result else None,
                    exit_code=result.exit_code if result else None, log=str(self.log), plan_follow_ups=[])

    def discard(self, local, error, *, state="FAILED", handoff=None):
        # A lost or superseded lease must never fail the replacement task.
        summary = self.summary()
        if local.connection.execute("SELECT 1 FROM runs WHERE id=? AND state='RUNNING'", (summary["run"],)).fetchone():
            local.set_task_state(summary["task"], self.lease["lease_owner"], self.lease["version"],
                                 state, error=error)
            local.finish_run(summary["run"], state=state, error=error, handoff=handoff, log_path=summary["log"],
                             exit_code=summary["exit_code"], duration_s=summary["duration_s"],
                             turns=summary["turns"], cost_usd=summary["cost_usd"])
        return dict(summary, task_state=state, error=error, handoff=handoff)

    def publish(self, local, pid, stages):
        if self.error:
            return self.discard(local, self.error)
        handoff = self.result.handoff
        if handoff["status"] in ("WAITING_USER", "BLOCKED"):
            questions = {key: [redact(line)[:400] for line in handoff.get(key, [])[:8] if isinstance(line, str)]
                         for key in ("needs_user", "risks", "unknowns", "questions")}
            reason = "; ".join(questions["unknowns"] + questions["risks"])[:500] or None
            return self.discard(local, reason, state=handoff["status"],
                                handoff=dict(questions, task=self.task["id"], status=handoff["status"], changed_files=[]))
        stages.publish(self.task["role"])
        tracked = dispatch._OutcomeStore(local)
        outcome = dispatch.apply_outcome(tracked, pid, self.task, self.lease, self.run, self.result)
        if outcome["task_state"] != "DONE":
            raise StateError(outcome.get("error") or "Could not install paired work.")
        follow = chat.adopt_follow_ups(local, pid, self.task["id"], tracked.created) if tracked.created else []
        return self.summary() | outcome | {"plan_follow_ups": follow}


def _assignment(local, pid, tasks, guard, stop, jobs=(), *, publishing=False):
    if stop is not None and stop.is_set():
        raise StateError("Stopped. No paired edits were applied.")
    guard(local, publishing=publishing)
    project = local.project(pid)
    active = {t["id"] for t in local.tasks(pid) if t["state"] in ("LEASED", "RUNNING")}
    if (project["spec_state"] != "APPROVED" or local.get_setting(pid, "execution_lock")
            or active != {j.task["id"] for j in jobs}):
        raise StateError("The project is busy or changed. Review it before continuing.")
    for task in tasks:
        if local.connection.execute(
                "SELECT 1 FROM task_edges e JOIN tasks t ON t.id=e.predecessor "
                "WHERE e.successor=? AND t.state!='DONE'", (task["id"],)).fetchone():
            raise StateError("An earlier task must finish before this work can start.")
    for job in jobs:
        tid = job.task["id"]
        lease = local.lease_info(tid)
        if (not lease or lease["holder"] != job.lease["lease_owner"] or not lease["seconds_left"]
                or lease["version"] != job.lease["version"] or local.task_instructions(tid) != job.instructions
                or not local.connection.execute("SELECT 1 FROM runs WHERE id=? AND state='RUNNING'",
                                                (job.run["id"],)).fetchone()):
            raise StateError("A paired assignment changed. Review it before continuing.")
        if job.sprite_revision and dispatch._sprite_selection(
                local, job.envelope, job.run["id"], lease["version"]) != job.sprite_revision:
            raise StateError("The requested sprites changed. Review them again.")
    return project["root"], project["spec"], project["status"]


def _claim(local, pid, tasks, provider):
    current = {t["id"]: t for t in local.tasks(pid)}
    if (provider.name not in ("claude-code", "fake")
            or any(current.get(t["id"]) != t or t["state"] != "READY" for t in tasks)
            or not pairing.independent(local, pid, *tasks)):
        raise StateError("These steps are no longer independent and ready.")
    jobs = []
    for task in tasks:
        tid, role = task["id"], task["role"]
        require_provider_task(provider.name, pid, tid, role)
        lease = local.claim(tid, f"agent:{role}", ttl=dispatch.LEASE_TTL)
        if not lease:
            raise StateError("Could not reserve both tasks.")
        run = local.create_run(pid, tid, role, provider.name)
        envelope = dispatch.build_envelope(local, pid, task)
        log = safe_path(envelope.workspace, f".mod-orchestra/runs/{run['id']}.log")
        local.connection.execute("UPDATE runs SET log_path=? WHERE id=?", (str(log), run["id"]))
        job = _Job(task, lease, run, log, envelope, local.task_instructions(tid))
        if ":SPRITES:" in tid:
            job.sprite_revision = dispatch._sprite_selection(local, envelope, run["id"], lease["version"], describe=True)
        jobs.append(job)
    return jobs


def _check_ownership(stages, handoff):
    """A Coder cannot indirectly reserve the Designer's assets for a follow-up."""
    targets = {stages.item} if stages.item else stages.sprite_names
    cards = [handoff.get("card", {}), *handoff.get("cards", {}).values()]
    files = set(handoff["changed_files"])
    for card in cards:
        if targets.intersection(card.get("produces") or []) or not files.issuperset(card.get("files") or []):
            raise StateError("The Coder's card claims work outside its assignment.")
    if (targets.intersection(handoff.get("geo_items") or [])
            or any(e.get("item") in targets for e in handoff.get("animation_events") or [])
            or any(a.get("id") in targets or targets.intersection(a.get("for") or [])
                   or str(a.get("path", "")).replace("\\", "/") in stages.icons
                   for a in handoff.get("art_needed") or [])):
        raise StateError("This feature needs the same assets as the Designer. Review the tasks separately.")


def _work(store, jobs, provider, stages):
    # Neither provider receives a database handle or the other worker's workspace.
    def run(env, log):
        # Completion order can differ from the order the controller collects results.
        return provider.run(env, log), time.time()

    envelopes = [stages.envelope(j.envelope) for j in jobs]
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="minion") as pool:
        futures = [pool.submit(run, env, j.log) for env, j in zip(envelopes, jobs)]
        for job, future in zip(jobs, futures):
            try:
                result, checked_at = future.result()
                job.result = result
                claude_quota.observe(store, provider, result, checked_at)
                if result.errors or result.exit_code or result.killed:
                    job.error = redact("; ".join(result.errors))[:500] or "Worker did not finish."
                elif (validate_handoff(result.handoff) or result.handoff["task"] != job.task["id"]
                      or result.handoff["status"] not in ("DONE", "WAITING_USER", "BLOCKED")):
                    job.error = "Worker did not return a completed handoff for this assignment."
            except Exception as exc:
                job.error = redact(str(exc))[:500] or "Worker failed."
    # A worker failure can leave a usable sibling. A scope violation stops both.
    for job in jobs:
        if not job.error and job.result.handoff["status"] == "DONE":
            stages.validate(job.task["role"], job.result.handoff)
            if job.task["role"] == "coder":
                _check_ownership(stages, job.result.handoff)


def run_pair(store, pid, coder, designer, provider, *, guard, stop=None):
    """Called only while holding a second slot. Never re-run a provider on failure."""
    tasks = coder, designer
    with store.tx() as connection:
        local = ConversationTransaction(store, connection)
        baseline = _assignment(local, pid, tasks, guard, stop)
        jobs = _claim(local, pid, tasks, provider)
        if jobs[1].sprite_revision:
            from .spritepaint import sprite_request
            request = sprite_request(local, pid, designer["id"])
            designer = dict(designer, sprite_names=request["items"])
    root = Path(baseline[0])
    conflicts = []
    outcomes = None
    try:
        with Stages(root, pid, coder, designer) as stages:
            with store.tx() as connection:
                local = ConversationTransaction(store, connection)
                if _assignment(local, pid, tasks, guard, stop, jobs) != baseline:
                    raise StateError("Project changed before dispatch.")
            _work(store, jobs, provider, stages)
            with store.tx() as connection:
                local = ConversationTransaction(store, connection)
                if _assignment(local, pid, tasks, guard, stop, jobs, publishing=True) != baseline:
                    raise StateError("Project changed during paired work.")
                stages.check_current()
                with model_storage.installation(root, connection, before_write=stages.check_target) as conflicts:
                    pending = [job.publish(local, pid, stages) for job in jobs]
                    model_storage.verify_installation()
                    if stop is not None and stop.is_set():
                        raise StateError("Stopped. No paired edits were applied.")
            outcomes = pending
    except Exception as exc:
        error = redact(str(exc))[:500] or "Paired work failed."
        if conflicts:
            error = f"Restoration incomplete. Review {', '.join(conflicts[:3])}. {error}"[:500]
        if outcomes is None:
            with store.tx() as connection:
                local = ConversationTransaction(store, connection)
                outcomes = [job.discard(local, error) for job in jobs]
        else:
            store.add_event(pid, "controller", "PAIR_CLEANUP_FAILED", {"error": error})
    store.refresh_ready(pid)
    try:
        # The caller accounts for results in role order. Chat follows the plan,
        # and announces completion only after both step notices are visible.
        with store.tx() as connection:
            local = ConversationTransaction(store, connection)
            launched = (chat.current_plan(local, pid) or {}).get("launched") or {}
            order = {tid: i for i, entry in enumerate(launched.get("applied", [])) for tid in entry["tasks"]}
            ordered = sorted(outcomes, key=lambda result: order.get(result["task"], -1))
            for index, outcome in enumerate(ordered):
                files = (outcome.get("handoff") or {}).get("changed_files") or []
                summary = f"{len(files)} file{'' if len(files) == 1 else 's'} changed" if files else ""
                chat.note_progress(local, pid, outcome["task"], summary, announce_completion=index == len(ordered) - 1)
    except Exception as exc:
        store.add_event(pid, "controller", "PLAN_NOTE_FAILED", {"tasks": [j.task["id"] for j in jobs],
                                                              "error": redact(str(exc))[:200]})
    return outcomes
