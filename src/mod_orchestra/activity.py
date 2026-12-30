"""What the tool is doing right now and what it finished lately, for the UI's sidebar dots and its floating activity banner.

Pure functions over the store and the UI server's in-memory job registry, so they are testable without HTTP. A task id becomes a sentence a person
reads ("Designer · model of Brute") and a *target* the UI can open: the tab, the sub-tab and the card or mob to focus.
"""
from __future__ import annotations

import time
from pathlib import Path

from .game_assets import live_status
from .state import Store

JOB_LABELS = {"dispatch": "Agent", "orchestrate": "Autopilot", "build": "Building with Gradle", "gametest": "Running the GameTests",
              "server-smoke": "Server smoke test", "run-client": "Starting Minecraft", "prepare-assets": "Preparing game files"}
CONTROLLER_TARGETS = {"build": {"tab": "verify"}, "gametest": {"tab": "verify"}, "server-smoke": {"tab": "verify"},
                      "run-client": {"tab": "chat"}, "prepare-assets": {"tab": "chat"}}
RECENT_SECONDS = 15 * 60


def _words(slug: str) -> str:
    return slug.replace("_", " ").strip()


def describe_task(task_id: str, role: str | None = None) -> dict:
    """{label, target} for a task id such as `infectious:MODEL:brute`: a sentence, and the place of the UI where its result is seen."""
    tail = task_id.split(":", 1)[1] if ":" in task_id else task_id
    parts = tail.split(":")
    kind, arg = parts[0], (parts[1] if len(parts) > 1 else "")
    who = (role or "agent").capitalize()
    if kind == "SPEC":
        return {"label": "Interpreter · reading your idea and proposing the spec", "target": {"tab": "spec"}}
    if kind == "MODEL":
        return {"label": f"Designer · model of {_words(arg)}", "target": {"tab": "features", "sub": "mobs", "focus": f"mob:{arg}"}}
    if kind == "ADD_MOB":
        return {"label": f"{who} · adding the mob {_words(arg)}", "target": {"tab": "features", "sub": "mobs", "focus": f"mob:{arg}"}}
    if kind in ("SPRITES", "ARMOR", "ARMOR3D", "ADD_ORE"):
        what = {"SPRITES": "item icons", "ARMOR": f"worn armor of {_words(arg)}", "ARMOR3D": f"3D armor of {_words(arg)}", "ADD_ORE": f"ore {_words(arg)}"}[kind]
        return {"label": f"{who} · {what}", "target": {"tab": "features", "sub": "items"}}
    if kind == "FEATURE":
        return {"label": f"Coder · {_words(arg)}", "target": {"tab": "map", "focus": arg}}
    if kind == "CHANGE":
        return {"label": f"Coder · change on {_words(arg)}", "target": {"tab": "map", "focus": arg}}
    if kind == "REPAIR":
        return {"label": "Debugger · repairing the build", "target": {"tab": "activity"}}
    return {"label": f"{who} · {_words(' '.join(parts).lower())}", "target": {"tab": "activity"}}


def _reported_run(store: Store, pid: str, since: float, member: dict | None) -> dict | None:
    if member:
        # A stale lease can leave the recorded run superseded. Never report its sibling instead.
        return next((r for r in store.runs(pid) if r["id"] == member["run"]),
                    {"id": member["run"], "task_id": member["task"], "role": member["role"]})
    runs = [r for r in store.runs(pid) if (r.get("created_at") or 0) >= since - 1]
    return runs[-1] if runs else None


def _step(store: Store, pid: str, job: str, run: dict | None) -> dict:
    if run is not None:
        d = describe_task(run["task_id"], run.get("role"))
        return {"task": run["task_id"], "role": run.get("role"), "runtime": run.get("provider"), "label": d["label"], "target": d["target"], "since": run.get("created_at")}
    return {"task": None, "role": "controller", "runtime": None, "label": JOB_LABELS.get(job, job), "target": CONTROLLER_TARGETS.get(job, {"tab": "activity"}), "since": None}


def pair_running(runs, started):
    """A slot can be reserved during preparation or integration with no live pair."""
    return {r.get("role") for r in runs if r["state"] == "RUNNING" and (r.get("created_at") or 0) >= started} == {"coder", "designer"}


def running_now(store: Store, inflight: dict[str, dict], now: float | None = None) -> dict[str, dict]:
    """pid -> what is happening in that project right now (only projects with a job in flight)."""
    now = now or time.time()
    out = {}
    for pid, entry in list(inflight.items()):
        label = JOB_LABELS.get(entry["job"], entry["job"])
        if entry.get("queued"):
            step = _step(store, pid, entry["job"], None)
            step.update(label=entry["reason"], target={"tab": "activity"})
            out[pid] = {"id": entry["id"], "job": entry["job"], "job_label": label, "step": step,
                        "queued": True, "running": False, "started_at": None, "elapsed_s": 0,
                        "reason": entry["reason"], "reason_code": entry["reason_code"], "position": entry["position"]}
            continue
        if not (entry["running"] if "running" in entry else entry["thread"].is_alive()):
            continue
        runs = [r for r in store.runs(pid) if r["state"] == "RUNNING"]
        out[pid] = {"id": entry.get("id"), "queued": False, "running": True, "job": entry["job"], "job_label": label,
                    "started_at": entry["started"], "elapsed_s": round(now - entry["started"], 1),
                    "step": _step(store, pid, entry["job"], runs[-1] if runs else None)}
        if entry.get("pair_reserved") and pair_running(runs, entry["started"]):
            out[pid]["paired"] = True
            out[pid]["step"]["target"] = {"tab": "activity"}
        if entry["job"] in ("run-client", "prepare-assets"):
            live = live_status(Path(store.project(pid)["root"]), pid, store.get_setting(pid, "execution_lock"))
            out[pid]["phase"] = live["phase"]
            if live["phase"] == "running":
                out[pid]["step"]["label"] = out[pid]["job_label"] = "Game client running"
    return out


def finished_entry(store: Store, pid: str, entry: dict) -> dict:
    """Report the member needing attention even if its sibling was created last."""
    result = entry.get("result") if isinstance(entry.get("result"), dict) else {}
    # Do not surface unrelated earlier failures (cosmetic sprites or recovered retries).
    runs = result.get("runs") if entry["job"] == "orchestrate" else None
    pair = runs[-2:] if isinstance(runs, list) else []
    member = next((r for state in ("FAILED", "BLOCKED", "WAITING_USER") for r in pair
                   if r.get("paired") and r.get("task_state") == state), None)
    run = _reported_run(store, pid, entry["started"], member)
    step = _step(store, pid, entry["job"], run)
    task_state = member["task_state"] if member else result.get("task_state")
    expected = {"run-client": "CLIENT_CLOSED", "prepare-assets": "ASSETS_READY"}.get(entry["job"])
    # A declined tool scope leaves a retryable task, not a failed CLI job.
    paused = entry["job"] == "orchestrate" and result.get("plan_paused") is True
    if paused:
        step["target"] = {"tab": "chat"}
    permission = paused and run is not None and result.get("hook_request_run") == run["id"]
    failed = (bool(entry.get("error")) or task_state == "FAILED"
              or (run is not None and run.get("state") == "FAILED" and not permission)
              or (expected is not None and result.get("status") != expected)
              or (entry["job"] == "build" and result.get("status") == "BUILD_FAILED"))
    reason = result.get("reason")
    if expected:
        step["label"] = "Game session" if entry["job"] == "run-client" else "Game file preparation"
        if failed and not reason:
            reason = "CLIENT_FAILED" if entry["job"] == "run-client" else "ASSETS_FAILED"
    waiting = task_state == "WAITING_USER" or (member is not None and task_state == "BLOCKED")
    if waiting and member:
        step["target"] = {"tab": "activity"}
    return {"id": entry.get("id"), "project": pid, "job": entry["job"], "job_label": step["label"] if expected else JOB_LABELS.get(entry["job"], entry["job"]),
            "started_at": entry["started"], "reason": reason, "state": "failed" if failed else "waiting" if waiting else "done",
            "finished_at": entry.get("finished") or time.time(), "elapsed_s": round((entry.get("finished") or time.time()) - entry["started"], 1), "step": step,
            "error": (entry.get("error") or (member or {}).get("error") or result.get("error") or "")[:300] or None}


def snapshot(store: Store, inflight: dict[str, dict], finished: list[dict], now: float | None = None) -> dict:
    """The payload of GET /api/activity: what runs now, and what finished in the last quarter of an hour (newest first)."""
    now = now or time.time()
    names = {p["id"]: p.get("name") or p["id"] for p in store.projects()}
    projects = running_now(store, inflight, now)
    for pid, a in projects.items():
        a["name"] = names.get(pid, pid)
    recent = [dict(f, name=names.get(f["project"], f["project"])) for f in reversed(finished) if now - f["finished_at"] <= RECENT_SECONDS][:12]
    return {"now": now, "projects": projects, "recent": recent}
