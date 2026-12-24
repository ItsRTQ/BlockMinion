"""Controller-only conversation decisions. Saving an idea, consulting and executing are distinct."""
from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import re

from . import chat
from .provider import TEXT_ONLY_PROVIDERS, planning_blocked, require_provider_task
from .state import Store, StateError
from .validation import InputError


class ConversationTransaction(Store):
    """Short-lived store for an existing transaction. Never passed to a worker thread."""
    def __init__(self, store, connection):
        self.path = store.path
        self.connection = connection

    @contextmanager
    def tx(self):
        yield self.connection


def is_draft(store, pid):
    return store.project(pid)["status"] in ("IDEA", "PLAN_READY")


def _pending(store, pid):
    if is_draft(store, pid):
        return next((t for t in store.tasks(pid) if t["id"] == f"{pid}:SPEC"), None)
    return chat._pending_turn(store, pid)


def turn_state(store, pid):
    pending = _pending(store, pid)
    messages = store.chat_messages(pid)
    files = False
    for message in reversed(messages):
        if message["role"] == "coordinator":
            break
        if message["meta"].get("attachments"):
            files = True
            break
    revision = Store.digest("consult", {"pid": pid, "status": store.project(pid)["status"],
                                         "pending": pending, "last": messages[-1]["id"] if messages else None})
    return {"pending_revision": revision, "pending_attachments": files,
            "last_request_id": store.get_setting(pid, "last_chat_request")}


def prepare_send(store, pid, payload, provider):
    """Commit a single local message and request marker together, before launching one paid turn."""
    from . import attachments
    from .interpreter import answer
    request_id = payload.get("request_id")
    if not isinstance(request_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{12,100}", request_id):
        raise InputError("A unique message request is required.")
    if payload.get("provider") != provider.name:
        raise StateError("Review the selected provider before sending.")
    key = "chat_send:" + request_id
    fingerprint = Store.digest("message", {k: v for k, v in payload.items() if k != "revision"})
    previous = store.get_setting(pid, key)
    if previous:
        if previous["fingerprint"] != fingerprint:
            raise StateError("This message ID was already used for another request.")
        return previous["task"], False
    state = turn_state(store, pid)
    if payload.get("revision") != state["pending_revision"]:
        raise StateError("The conversation changed. Review the latest message before sending.")
    draft = is_draft(store, pid)
    restricted = provider.name in TEXT_ONLY_PROVIDERS
    text, files, tasks = (payload.get("text", ""), payload.get("attachments", []), payload.get("tasks", []))
    if not isinstance(text, str) or not all(isinstance(ids, list) and all(isinstance(i, str) for i in ids)
                                            for ids in (files, tasks)):
        raise InputError("Invalid chat message.")
    if draft and (files or tasks) or files and (restricted or payload.get("text_only")):
        raise InputError("Attachments are not available for this conversation.")
    if restricted and (state["pending_attachments"] or attachments.waiting(store, pid)) and payload.get("text_only") is not True:
        raise StateError("Choose text only or switch to a provider that can read your attachments.")
    if provider.name in planning_blocked() or (hasattr(provider, "available") and not provider.available()):
        raise StateError("The selected provider is unavailable. Check Settings before sending.")
    pending = _pending(store, pid)
    if payload.get("task"):
        if text or files or tasks or not pending or payload["task"] != pending["id"]:
            raise StateError("This is not the pending conversation.")
        tid = pending["id"]
        if pending["state"] != "READY":
            if payload.get("retry") is not True or pending["state"] not in ("FAILED", "BLOCKED", "CANCELLED"):
                raise StateError("Review the previous attempt before retrying.")
            store.requeue(tid, "Explicit conversation retry")
    elif draft:
        tid = answer(store, pid, text)["spec_task"]
    else:
        tid = chat.send(store, pid, text, files, tasks)["task"]
    require_provider_task(provider.name, pid, tid, "interpreter" if draft else "coordinator")
    store.set_setting(pid, key, {"task": tid, "fingerprint": fingerprint})
    store.set_setting(pid, "last_chat_request", request_id)
    return tid, True


def _skin(step, plan):
    # Older coordinators used natural language only. Narrow these edits, never unlock a bone.
    if step.get("scope"):
        return step["scope"] == "skin"
    text = step["text"]
    if len(plan["steps"]) == 1:
        text += " " + str(plan.get("result", ""))
    return bool(re.search(r"\b(?:texture|skin)[ -]only\b|\bonly (?:the )?(?:skin|texture)\b|"
                          r"\brecolou?r\b|\b(?:solo|únicamente) (?:la )?(?:piel|textura)\b", text, re.I))


def plan_access(store, pid, plan):
    """Preflight the entire ordered plan. No model staging, task creation or agent calls here."""
    from . import animate, blocks3d, escalate, model3d, modeledit
    from .design_assets import skin_revision
    from .dispatch import provider_for
    from .spec import read_spec

    provider = provider_for(store)
    mediated = provider.name in TEXT_ONLY_PROVIDERS
    project = store.project(pid)
    sources, skins, seen = {}, {}, set()

    def result(reason=""):
        digest = Store.digest("chat-plan", {"pid": pid, "plan": plan, "provider": provider.name,
                                            "model": provider.model_for("designer") if mediated else None,
                                            "spec": project["spec"], "sources": sources})
        return {"mode": "blocked" if reason else "mediated" if mediated else "direct",
                "reason": reason, "revision": digest}, skins

    if plan.get("problems") or not plan.get("turn") or plan.get("launched") or not plan.get("steps"):
        return result("unsupported")
    if chat._pending_turn(store, pid):
        return result("pending")
    if not mediated:
        return result()
    if provider.name in planning_blocked() or project["spec_state"] != "APPROVED":
        return result("blocked")
    tasks = {t["id"]: t for t in store.tasks(pid)}
    spec = read_spec(project["spec"])
    try:
        for step in plan["steps"]:
            action, target = step["action"], step.get("target")
            kind = "mob" if action == "modify_model" else step.get("kind", "item")
            if (step.get("attachments") or step.get("references") or not isinstance(target, str)
                    or not isinstance(kind, str) or (kind, target) in seen):
                return result("unsupported")
            seen.add((kind, target))
            if action == "modify_model":
                tid = f"{pid}:MODEL:{target}"
                task = tasks.get(tid)
                if (not task or task["role"] != "designer" or task["state"] != "DONE"
                        or modeledit.pending_edit(store, pid, target)):
                    return result("missing")
                text = step.get("text")
                if not isinstance(text, str) or not text.strip() or len(text) > chat.MAX_TEXT:
                    return result("unsupported")
                if step.get("scope") not in (None, "shape", "skin"):
                    return result("unsupported")
                sources[target] = skin_revision(Path(project["root"]), target)
                if _skin(step, plan):
                    skins[target] = sources[target]
                elif (step.get("scope") != "shape" or _skin({"text": text}, plan)
                      or len(text) > modeledit.MAX_REQUEST
                      or not set(step.get("may_change") or []) <= set(modeledit.current_bones(store, pid, target))):
                    return result("unsupported")
            elif action == "animate" and kind in animate.KINDS:
                animate._check_target(store, pid, kind, target)
                clips, _ = animate.coerce_anims(kind, step.get("anims") or [], [])
                if (any(clip.get("player") for clip in clips)
                        or escalate.missing_moments(store, pid, kind, target, clips)):
                    return result("unsupported")
            elif action == "make_3d" and kind in ("block", "item"):
                candidates = blocks3d.candidates if kind == "block" else model3d.candidates
                if target not in candidates(spec):
                    return result("unsupported")
            else:
                return result("unsupported")
    except (KeyError, OSError, ValueError, TypeError, StateError, InputError):
        return result("missing")
    return result()
