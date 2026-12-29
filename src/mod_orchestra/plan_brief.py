"""Local creator edits to an idea or an unlaunched proposal. No provider calls or execution grants."""
from __future__ import annotations

from . import chat
from .conversation import ConversationTransaction, is_draft
from .plan_run import _workspace
from .state import StateError, Store, spec_revision
from .validation import InputError

DRAFT_KEY = "draft_brief"
FIELDS = ("summary", "exclude", "sample", "criteria")


def editable(store, pid, plan):
    """Bind a form to the exact proposal, user decisions, workspace and conversation turn."""
    project = store.project(pid)
    staged = store.get_setting(pid, chat.REVIEW_KEY)
    draft = is_draft(store, pid)
    targets = []
    if draft:
        from .spec import has_content, read_spec
        spec = project["spec"]
        if (spec.get("questions") or project["spec_pending"] or not has_content(read_spec(spec))
                or any(t["state"] in chat.ACTIVE_TURN for t in store.tasks(pid))):
            return None
        initial = spec["idea"].split("\n\n[user answer]", 1)[0].strip()
        saved = store.get_setting(pid, DRAFT_KEY)
    else:
        if (not plan or not plan.get("turn") or plan.get("launched") or plan.get("sample_hold")
                or chat._pending_turn(store, pid)
                or staged):
            return None
        initial = plan.get("result") or ""
        targets = [o["summary"] for o in chat._outcomes(plan.get("outcomes"), plan["steps"])]
        if len(targets) < 2 or len(set(targets)) != len(targets):
            targets = []
        saved = plan.get("creator_brief")
    fields = {field: (saved or {}).get(field, "") for field in FIELDS}
    if not saved:
        fields["summary"] = initial if len(initial) <= 1200 else ""
    binding = [project["status"], project["spec_state"], project["created_at"], saved, plan]
    form = {"fields": fields, "targets": targets, "revision": chat._revision(store, pid, binding)}
    if draft:
        form["spec_revision"] = spec_revision(spec)
        form["saved"] = bool(saved)
    return form


def _values(payload, form):
    if set(payload) != {"revision", "fields", "omit", "language"} or payload["language"] not in ("en", "es"):
        raise InputError("Review this change in the plan editor.")
    fields, omit = payload["fields"], payload["omit"]
    targets = form["targets"]
    if (not isinstance(fields, dict) or set(fields) != set(FIELDS)
            or not all(isinstance(v, str) and len(v) <= 1200 and v.replace("\n", "").isprintable()
                       for v in fields.values())):
        raise InputError("Use up to 1,200 characters of plain text in each field.")
    if (not isinstance(omit, list) or any(type(i) is not int or not 0 <= i < len(targets) for i in omit)
            or len(set(omit)) != len(omit) or (omit and len(omit) == len(targets))):
        raise InputError("Keep at least one feature. Discard the plan to start over.")
    result = {k: fields[k].strip() for k in FIELDS}
    if omit and result["summary"] == form["fields"]["summary"]:
        result["summary"] = "\n".join(name for i, name in enumerate(targets) if i not in omit)
    if not result["summary"] or len(result["summary"]) > 1200:
        raise InputError("Describe the updated plan in 1–1,200 characters.")
    if not omit and result == form["fields"]:
        raise InputError("Make a change first.")
    return result | {"omitted": [targets[i] for i in omit]}


def _message(request, spanish):
    labels = (("Incluir", "Excluir", "Muestra jugable", "Cómo comprobarlo", "Dejar para después") if spanish else
              ("Include", "Exclude", "Playable sample", "How to check", "Leave for later"))
    lines = ["Revisa el plan con estos cambios." if spanish else "Revise the plan with these changes."]
    for key, label in zip((*FIELDS, "omitted"), labels):
        value = request[key]
        if value:
            lines.append(label + " · " + (" / ".join(value) if isinstance(value, list) else " ".join(value.splitlines())))
    text = "\n".join(lines)
    if len(text) > chat.MAX_TEXT:
        raise InputError("Shorten the request to fit one chat message.")
    return text


def save(store, pid, payload):
    from .interpreter import answer
    with store.tx() as con:
        local = ConversationTransaction(store, con)
        plan = chat.current_plan(local, pid)
        form = editable(local, pid, plan)
        if not form or form["revision"] != payload.get("revision"):
            raise StateError("This plan changed. Review the current proposal before editing.")
        request = _values(payload, form)
        text = _message(request, payload["language"] == "es")
        # A copied proposal or a list rebuilt from checked outcomes is not a creator's opt-in to costs.
        inclusion = payload["fields"]["summary"].strip()
        kept = "\n".join(label for i, label in enumerate(form["targets"]) if i not in payload["omit"])
        if inclusion in (form["fields"]["summary"], kept):
            inclusion = ""
        if is_draft(local, pid):
            # Reopen SPEC and invalidate approval without auto-dispatching the interpreter.
            answer(local, pid, text, brief_summary=inclusion)
            local.set_setting(pid, DRAFT_KEY, request | {"language": payload["language"]})
        else:
            # The existing review gate blocks Launch, automatic runs and stale discard decisions.
            local.set_setting(pid, chat.REVIEW_KEY, {"original": Store.digest("original", plan),
                              "candidate": None, "clarifying": True, "turn": plan["turn"],
                              "brief": request, "workspace": _workspace(local, pid), "unsent": True,
                              "inclusion": inclusion})
            # This row invalidates stale Send buttons. Unsent text stays out of all provider histories.
            local.chat_add(pid, "system", "Edits saved locally. Send to request a revision.", meta={"brief_saved": True})
        local.add_event(pid, "user", "PLAN_BRIEF_SAVED", {"revision": form["revision"]})
    return {"saved": True}


def draft_conflict(store, pid, proposal):
    """A fee excluded on the draft remains excluded through interpreter turns and approval."""
    from .creative import excluded_cost
    request = store.get_setting(pid, DRAFT_KEY)
    if request and request.get("exclude") and excluded_cost(request["exclude"], proposal):
        if request.get("language") == "es":
            return "El borrador todavía incluye un coste que excluiste. Pide una revisión sin ese coste."
        return "The draft still includes a cost you excluded. Ask for a revision without that cost."
    return None


def approve_draft(store, pid, payload):
    from .workflow import approve_spec
    with store.tx() as con:
        local = ConversationTransaction(store, con)
        form = editable(local, pid, None) if is_draft(local, pid) else None
        if not form or payload != {"revision": form["revision"], "spec_revision": form["spec_revision"]}:
            raise StateError("The draft changed. Review the latest proposal.")
        approve_spec(local, pid, ui_revision=form["spec_revision"])
    return {"reviewed": True}


def conflict(store, pid, original, candidate, review):
    """Do not accept a restored workspace or an unchanged deferred assignment with a fresh label."""
    if review["workspace"] != _workspace(store, pid):
        return "workspace"
    if not candidate:
        return None
    omitted = review["brief"]["omitted"]

    def norm(value):
        return " ".join(value.casefold().split())

    def assignment(step):
        if isinstance(step.get("text"), str) and step["text"].strip():
            text = norm(step["text"])
            if step["action"] in ("change", "art_pass", "modify_model"):
                targets = [step.get("card"), step.get("target"), *(step.get("cards") or [])]
                return text, frozenset(target for target in targets if isinstance(target, str) and target)
            return text
        return Store.digest("assignment", {k: v for k, v in step.items() if k not in ("step", "after", "title")})

    requested_exclusion = review["brief"]["exclude"]
    if requested_exclusion:
        from .creative import excluded_cost
        if (excluded_cost(requested_exclusion, candidate)
                or {assignment(s) for s in original["steps"]} == {assignment(s) for s in candidate["steps"]}):
            return "excluded"
    if not omitted:
        return None
    excluded = {norm(text) for text in omitted}
    if any(norm(o["summary"]) in excluded for o in candidate.get("outcomes", ())):
        return "omitted"
    kept = {n for item in original["outcomes"] if norm(item["summary"]) not in excluded for n in item["steps"]}
    must_change = set()
    for item in original["outcomes"]:
        if norm(item["summary"]) in excluded:
            # Shared prerequisites may remain when the feature has its own step.
            # An entirely shared feature needs the shared work split or revised.
            must_change.update(set(item["steps"]) - kept or item["steps"])
    deferred = {assignment(step) for step in original["steps"] if step["step"] in must_change}
    if any(assignment(step) in deferred for step in candidate["steps"]):
        return "omitted"
    return None
