"""Creator-controlled split of a reviewed plan. Held steps never enter the task board."""
from __future__ import annotations

import re

from . import build, chat, creative
from .conversation import ConversationTransaction
from .state import StateError, Store
from .validation import InputError


_SAMPLE = re.compile(
    r"\b(?:playable sample|sample first|muestra jugable|primero una muestra|una muestra primero|"
    r"(?:start with|give me|i want|let me try) a (?:small )?sample(?=$|,| of\b)|"
    r"(?:empieza con|dame|quiero|haz) una (?:pequena )?muestra(?=$|,| de\b)|"
    r"(?:try|test|playtest|probar|probarlo|probarla|probarlos|probarlas|prueba|testear)\b.{0,100}?"
    r"\b(?:first(?![- ]person)|before (?:building|implementing|the rest)|primero|antes de)|"
    r"(?:first|primero),?\s+(?:let me |quiero )?(?:try|test|probar|prueba|testear))\b")
_DECLINE = re.compile(
    r"\b(?:skip|without|no|not|don't|dont|never|sin|omite|omitir|evita|saltar|salta)\b"
    r".{0,70}?\b(?:sample|preview|try|test|muestra|prueba|probar|testear)\b|"
    r"\b(?:(?:build|implement|launch) (?:everything|the full plan)|"
    r"(?:haz|crea|implementa|inicia) (?:todo|el plan completo)) (?:at once|de una vez)\b")


def _intent(messages):
    """Local presentation hint only. The newest creator preference wins within one exchange."""
    for message in reversed(messages):
        meta = message["meta"]
        if meta.get("plan") or meta.get("proposal") or meta.get("plan_decision"):
            break
        if message["role"] != "user":
            continue
        text = creative._words(meta.get("brief_summary", message["text"])).replace("’", "'")
        for clause in reversed(re.split(r"[.!?;\n]|\b(?:but|pero)\b", text)):
            if creative._asks_for_explanation(clause.strip()):
                continue
            if _DECLINE.search(clause):
                return False
            if _SAMPLE.search(clause):
                return True
    return None


def _saved_intent(store, pid, plan):
    if "sample_first" in plan:
        return plan["sample_first"]
    if plan.get("creator_brief", {}).get("sample"):
        return True
    if not plan.get("turn"):
        return None
    # Older plans can recover the request from the exchange that produced them.
    # Never borrow messages from a later revision or an unrelated completed plan.
    messages = store.chat_messages(pid)
    for i, message in enumerate(messages):
        if message["task"] == plan["turn"] and message["role"] == "coordinator" and message["meta"].get("plan"):
            return _intent(messages[:i])
    return None


def remember_intent(store, pid, proposal, current):
    review = store.get_setting(pid, chat.REVIEW_KEY) or {}
    prior = review.get("candidate") or current
    preference = _intent(store.chat_messages(pid))
    if preference is None and review.get("brief"):
        request = review["brief"]
        if request.get("sample") or (current or {}).get("creator_brief", {}).get("sample"):
            preference = bool(request.get("sample"))
    if preference is None and prior and not prior.get("launched"):
        preference = _saved_intent(store, pid, prior)
    if preference is not None:
        proposal["sample_first"] = preference


def _labels(steps, outcomes):
    ids = {s["step"] for s in steps}
    if outcomes:
        return [o["summary"] for o in outcomes if ids.issuperset(o["steps"])]
    return [" ".join(str(s.get("title") or s.get("text") or s.get("target") or
                         s.get("card") or s["action"]).split())[:240] for s in steps]


def _options(plan):
    """Keep each new shared base with its first variant, even without outcome metadata."""
    from .shared_base import base_card, feature_card
    steps = plan["steps"]
    outcomes = chat._outcomes(plan.get("outcomes"), steps)
    try:
        uses = [base_card(steps, step) for step in steps]
    except InputError:
        return []  # A legacy plan may need revision before it can be split.
    pending = set()
    options = []
    for through in range(1, len(steps)):
        first, rest = steps[:through], steps[through:]
        pending.discard(uses[through - 1])
        if first[-1]["action"] == "feature" and (card := feature_card(first[-1])) in uses[through:]:
            pending.add(card)
        ids = {s["step"] for s in first}
        if (pending or first[-1]["action"] == "research" or all(s["action"] == "research" for s in rest)
                or any(ids.intersection(s.get("references", [])) for s in rest)
                or any(ids.intersection(o["steps"]) and not ids.issuperset(o["steps"]) for o in outcomes)):
            continue
        summary = next((o["summary"] for o in outcomes if first[-1]["step"] in o["steps"]), None)
        options.append({"through": through, "summary": summary or _labels(first[-1:], [])[0]})
    return options


def _portion(store, pid, original, selected, turn):
    """Revalidate at each transition. Only accepted predecessors may leave 'after'."""
    from .shared_base import base_card
    numbers = {s["step"]: i for i, s in enumerate(selected, 1)}
    steps = []
    for step in selected:
        row = step | {"step": numbers[step["step"]]}
        if card := base_card(original["steps"], step):
            row["base_card"] = card
            row.pop("reuse_base", None)
        if "after" in row:
            row["after"] = [numbers[n] for n in row["after"] if n in numbers]
        if "references" in row:
            row["references"] = [numbers[n] for n in row["references"]]
        steps.append(row)
    outcomes = [o | {"steps": [numbers[n] for n in o["steps"]]}
                for o in chat._outcomes(original.get("outcomes"), original["steps"])
                if numbers.keys() >= set(o["steps"])]
    summary = " ".join(_labels(steps, outcomes))
    candidate = chat.coerce_plan(store, pid, {"steps": steps, "outcomes": outcomes, "result": summary})
    if not chat._complete_revision(candidate):
        raise StateError("These steps no longer match this project. Review the plan again.")
    if brief := original.get("creator_brief"):
        candidate["creator_brief"] = brief | {"summary": candidate["result"], "sample": ""}
    return candidate | {"turn": turn, "launched": None}


def view(store, pid, plan, progress):
    if (not plan or not plan.get("turn") or chat._pending_turn(store, pid)
            or store.get_setting(pid, chat.REVIEW_KEY)):
        return None
    hold = plan.get("sample_hold")
    if not hold:
        if (progress or len(plan.get("steps", ())) < 2 or plan.get("problems") is None
                or not chat._complete_revision(plan)
                or not (options := _options(plan))):
            return None
        preference = _saved_intent(store, pid, plan)
        requested = plan.get("creator_brief", {}).get("sample", "") if preference else ""
        return {"phase": "choose", "revision": chat._revision(store, pid, plan), "options": options,
                "total": len(plan["steps"]), "sample_first": bool(preference),
                "recommended": len(plan["steps"]) > 8 if preference is None else preference,
                "requested": requested}

    original = hold["original"]
    remaining = original["steps"][hold["through"]:]
    outcomes = chat._outcomes(original.get("outcomes"), original["steps"])
    phase, release = "selected", None
    if progress:
        phase = "running"
        rows = progress["steps"]
        if not progress["busy"] and all(s["status"] in ("done", "skipped") for s in rows):
            phase = "incomplete"
            if (len(rows) == hold["through"] and all(s["status"] == "done" for s in rows)
                    and all(len(a["tasks"]) == len(s["tasks"])
                            for a, s in zip(plan["launched"]["applied"], rows))):
                phase = "build"
                # The verified release digest binds the exact source, task versions, JAR and build ID.
                try:
                    _, outputs = build._verified(store, pid)
                except (StateError, OSError, ValueError, KeyError, TypeError):
                    pass  # The header explains how to recover or rebuild.
                else:
                    phase, release = "ready", outputs["revision"]
    revision = chat._revision(store, pid, plan, [phase, release, progress])
    return {"phase": phase, "revision": revision, "through": hold["through"], "total": len(original["steps"]),
            "remaining": _labels(remaining, outcomes), "release": release}


def decide(store, pid, payload):
    """Save an unlaunched proposal or keep the completed sample. Never dispatch work here."""
    action = payload.get("action")
    keys = {"split": {"through"}, "restore": set(), "accept": {"confirmed"}, "stop": {"confirmed"}}
    if (not isinstance(action, str) or action not in keys or set(payload) != keys[action] | {"action", "revision"}
            or ("confirmed" in payload and payload["confirmed"] is not True)):
        raise InputError("Confirm one sample decision.")
    with store.tx() as con:
        local = ConversationTransaction(store, con)
        current = chat.current_plan(local, pid)
        sample = view(local, pid, current, chat.progress(local, pid, current))
        if (not sample or payload["revision"] != sample["revision"] or local.get_setting(pid, "execution_lock")
                or any(t["state"] in ("LEASED", "RUNNING", "VERIFYING") for t in local.tasks(pid))):
            raise StateError("Review the latest plan and build before deciding on the sample.")
        phase = sample["phase"]
        if action == "split" and phase == "choose":
            through = payload["through"]
            if type(through) is not int or through not in {o["through"] for o in sample["options"]}:
                raise InputError("Choose a complete sample from this plan.")
            if "sample_first" not in current and (preference := _saved_intent(local, pid, current)) is not None:
                current = current | {"sample_first": preference}
            plan = _portion(local, pid, current, current["steps"][:through], "sample-" + sample["revision"])
            plan["sample_hold"] = {"through": through, "original": current}
        elif action == "restore" and phase == "selected":
            plan = current["sample_hold"]["original"] | {"turn": "restored-" + sample["revision"]}
        elif action == "accept" and phase == "ready":
            original = current["sample_hold"]["original"]
            plan = _portion(local, pid, original, original["steps"][sample["through"]:], "rest-" + sample["revision"])
        elif action == "stop" and phase in ("build", "ready", "incomplete"):
            plan = {k: v for k, v in current.items() if k != "sample_hold"}
        else:
            raise StateError("This decision is unavailable for the current sample.")
        local.set_setting(pid, chat.PLAN_KEY, plan, actor="user")
        local.add_event(pid, "user", "SAMPLE_DECISION", {"action": action, "turn": current["turn"],
                        "through": sample.get("through", payload.get("through")), "release": sample.get("release")})
    return {"ok": True}
