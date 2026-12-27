"""Creative scope guides the next planning turn. It never conveys execution authority."""
from __future__ import annotations

import re
import unicodedata

from .validation import InputError

KEY = "creative_scope"
DEFAULT = "medium"
RULES = {
    "minimal": "Clarify only what is essential to deliver the request. No optional suggestions.",
    "medium": "Offer at most one relevant optional improvement per proposal, only when useful. "
              "Present it as an optional choice. A keeps the original, B adds that improvement, both is false.",
    "custom": "Explore and combine alternatives one decision at a time. Stop when the creator asks for a "
              "summary or the intended scope is clear. Resolve essential ambiguities before proposing work.",
}


def validate_scope(value):
    if not isinstance(value, str) or value not in RULES:
        raise InputError("Choose Minimal, Medium or Custom scope.")
    return value


def scope(store, pid):
    return validate_scope(store.get_setting(pid, KEY, DEFAULT))


def _optional_used(store, pid):
    for message in reversed(store.chat_messages(pid)):
        meta = message["meta"]
        if meta.get("plan") or meta.get("proposal"):
            break
        if meta.get("choice", {}).get("kind") == "optional":
            return True
    return False


def instructions(store, pid):
    level = scope(store, pid)
    rule = RULES[level]
    if level == "medium" and _optional_used(store, pid):
        rule = "The optional improvement has already been offered. Respect the answer and offer no more."
    return f"""

## Creative scope: {level}
{rule}
Preserve all requested features and previous decisions. Scope never changes spending limits or approvals.
Before planning, compare the proposal with the creator's words. Ask first if a decision would create
an unrequested resource, recurring cost, progression path, or replace an existing mechanic. Ask about
the player-visible tradeoff, never about implementation details. A name like "energy barrier" does
not imply an energy meter, extra durability loss or an activation cost. Never treat a proposed detail
as an answer. Respect A, B, Both, rejections and free text even after a scope change.
If the creator asks what an option means, explain it briefly without choosing for them or proposing work.
Use applicable vanilla notes. Check normal controls, conflicting cooldowns, what consumes or produces
resources, stacking, duplication, swapping equipment, death and reconnects. Prefer compatible vanilla
behavior, verify uncertain interactions against the target version and flag unverified claims.
When two meaningful alternatives would help, add a single top-level field inside the handoff JSON:
"choice": {{"kind":"decision", "question":"What changes in play?", "a":"First outcome", "b":"Second outcome", "both":false}}
Use kind "optional" only for an optional enhancement. Set both to true only if A and B can work together.
Use short plain text in the creator's language (question up to 240 characters, each option up to 160).
The interface supplies A/B, Both if compatible, and free text. Do not repeat them in reply.
With a choice, omit spec and plan, leave questions empty and wait for the creator's answer. Otherwise omit choice.
Never invent a second alternative for a clear instruction. If one detail is missing, a plain question suffices.
"""


def read_choice(store, pid, handoff):
    """Accept display text only. A choice can never carry actions, a plan or a draft."""
    raw = handoff.get("choice")
    if raw is None:
        return None
    if not isinstance(raw, dict) or raw.get("kind") not in ("decision", "optional"):
        raise InputError("A choice must be a decision or optional improvement.")
    if type(raw.get("both", False)) is not bool:
        raise InputError("Specify whether both alternatives are compatible.")
    choice = {"kind": raw["kind"], "both": raw.get("both", False)}
    for field, limit in (("question", 240), ("a", 160), ("b", 160)):
        value = raw.get(field)
        if not isinstance(value, str) or not 0 < len(value.strip()) <= limit:
            raise InputError(f"Choice {field} must be brief plain text (1–{limit} characters).")
        choice[field] = " ".join(value.split())
    if choice["a"].casefold() == choice["b"].casefold():
        raise InputError("Offer two distinct alternatives.")
    if choice["kind"] == "optional":
        level = scope(store, pid)
        if level == "minimal" or (level == "medium" and _optional_used(store, pid)):
            raise InputError("No more optional improvements are allowed for this proposal.")
        if level == "medium":
            choice["both"] = False
    return choice


class DecisionConflict(InputError):
    """A proposal conflicts with the creator's answer. Wait for an explicit new turn."""


def _words(text):
    return "".join(c for c in unicodedata.normalize("NFD", text.casefold())
                   if not unicodedata.combining(c)).replace("_", " ")


def _proposal_text(proposal):
    # Only proposed gameplay, never IDs, model metadata, file contents or chat commentary.
    for key in ("result", "steps", "behaviors", "assumptions", "outcomes"):
        rows = proposal.get(key)
        for row in rows if isinstance(rows, list) else [rows]:
            if isinstance(row, str):
                yield row
            elif isinstance(row, dict):
                fields = ("summary", "details") if key == "outcomes" else ("title", "text", "description", "acceptance")
                for field in fields:
                    value = row.get(field)
                    for item in value if isinstance(value, list) else [value]:
                        if isinstance(item, str):
                            yield item


def _asks_for_explanation(text):
    return bool(re.match(
        r"^(?:what (?:does|do|is|are|would)|how (?:does|do|would)|(?:can|could) you (?:explain|clarify)|"
        r"explain|que (?:es|son|significa|quiere decir|hace)|como funciona|puedes explicar\w*|explicame)\b",
        _words(text).lstrip("¿ ")))


def _discussion(store, pid):
    """Only the current planning exchange. A previous completed plan is not a new assignment."""
    messages = store.chat_messages(pid)
    start = 0
    for i, msg in enumerate(messages):
        meta = msg["meta"]
        if meta.get("plan") or meta.get("proposal") or meta.get("plan_decision"):
            start = i + 1
    requests, answers = [], []
    pending = None
    for msg in messages[start:]:
        if msg["role"] == "user":
            text = msg["text"].strip()
            if pending:
                if _asks_for_explanation(text):
                    continue
                # The UI sends labels, but chat also accepts a bare A/B/Both.
                first, _, notes = text.partition("\n")
                selected = _words(first).strip(". ")
                if selected in ("a", "b"):
                    first = pending[selected]
                elif pending["both"] and selected in ("both", "ambas", "ambos"):
                    first = pending["a"] + " + " + pending["b"]
                answers.append(pending)
                pending = None
                requests.append(first)
                text = notes.strip()
            if not text:
                continue
            requests.append(text)
        elif msg["meta"].get("choice"):
            pending = msg["meta"]["choice"]
    # A stored card alone does not mean the creator requested an explanation.
    # Only a new explanatory user turn can carry it into the next reply.
    replay = pending if pending and messages[-1]["role"] == "user" else None
    return requests, answers, replay


_LIMIT = (
    ("What should limit how often players can activate this ability?",
     "Wait for a cooldown between uses.", "Spend energy that refills over time."),
    ("¿Qué debería limitar la frecuencia de uso de esta habilidad?",
     "Esperar un tiempo entre usos.", "Gastar energía que se recupera con el tiempo."),
)
_XP = (
    ("How should the new levels affect Minecraft XP?",
     "Keep Minecraft XP for enchanting and repairs. Track progress separately.",
     "Replace Minecraft XP and decide how enchanting and repairs work."),
    ("¿Cómo deberían afectar los nuevos niveles a la XP de Minecraft?",
     "Conservar la XP para encantar y reparar. Llevar el progreso aparte.",
     "Reemplazar la XP y decidir cómo encantar y reparar."),
)
_POWERS = (
    ("Where should players get their powers?", "From their chosen class.", "From the equipment they wear."),
    ("¿De dónde salen los poderes?", "De la clase que elijan.", "Del equipo que lleven puesto."),
)
_WEAR = (
    ("Should activating the ability wear down the item?", "Keep normal wear.", "Spend extra durability on activation."),
    ("¿Activar la habilidad debería desgastar el objeto?", "Mantener el desgaste normal.",
     "Gastar durabilidad adicional al activarla."),
)
_COST = (
    ("Should each use also consume a resource?", "Keep the existing requirements.", "Add a resource cost per use."),
    ("¿Cada uso debería consumir también un recurso?", "Mantener los requisitos actuales.", "Añadir un coste por uso."),
)


def _has(pattern, text):
    return bool(re.search(r"\b(?:" + pattern + r")\b", text))


_ENERGY = (r"(?:spend|consume|cost|require|drain|gasta|cuesta)\w* "
           r"(?:\d+ )?(?:units? of |de )?energ(?:y|ia)(?! barrier)|energy cost|cost[eo] de energia")
_FREE = (r"(?:no|without|sin|zero|0) (?:an? )?(?:energy cost|cost[eo] de energia|energia)|"
         r"(?:not|don['’]t|never|no|sin) (?:spend|consume|gasta|cost)\w* energ(?:y|ia)|"
         r"cooldown only|only (?:a )?cooldown|solo cooldown")
_NO_WEAR = (r"(?:no|without|zero|0) (?:extra |additional )?(?:shield )?(?:wear|durability cost)|"
            r"sin desgaste adicional")
_EXTRA_WEAR = (r"(?:cost|lose|spend|consume|gasta|pierde|cuesta)\w* "
               r"(?:\d+ (?:energy|energia) (?:and|y|\+) )?(?:\d+ )?(?:de |extra )?(?:shield )?(?:durability|durabilidad)|"
               r"durability (?:cost|per cast|per activation|per use)|durabilidad por uso")
_RECURRING = (r"(?:consum\w*|spend\w*|burn\w*|gast\w*) (?:\d+ )?(?:units? of |de )?"
              r"(?:fuel|mana|combustible|coins?|monedas?)")


# Ignore only cost labels in a list of preserved properties of existing gear.
# Keep the rest of the clause for checks against a new or changed activation fee.
_PRESERVED_COSTS = re.compile(
    r"\b(?:without (?:modifying \w+ or )?(?:changing|modifying)|preserv(?:e|ing)) "
    r"(?:[\w:.-]+ ){0,8}[\w:.-]+['’]s (?:stats?, )?"
    r"(?:energy cost(?:(?:, | and )durability cost)?|durability cost)"
    r"(?=[,.;]|$| and )")


def _spending(text):
    text = _PRESERVED_COSTS.sub("", text)
    return re.sub(r"\b(?:" + _FREE + "|" + _NO_WEAR + r")\b", "", text)


def _new_energy_charge(previous, proposed):
    # "Energy cost parameter" is not a commitment to spend a specific amount.
    def amounts(text):
        return set(re.findall(r"\b(\d+) (?:units? of |de )?energ(?:y|ia)\b", text))

    return _has(_ENERGY, proposed) and bool(amounts(proposed) - amounts(previous))


def _limit_conflict(requests, proposed, spanish):
    """A known, rejected recurring charge cannot silently reappear on the next turn."""
    rejected = wear_rejected = cost_rejected = False
    for request in requests:
        text = _words(request).strip()
        if any(text == _words(labels[1]) for labels in _WEAR) or _has(_NO_WEAR, text):
            wear_rejected = True
        elif _has(_EXTRA_WEAR, text) or any(text == _words(labels[2]) for labels in _WEAR):
            wear_rejected = False
        if any(text == _words(labels[1]) for labels in _COST):
            cost_rejected = True
        elif _has(_RECURRING, text) or any(text == _words(labels[2]) for labels in _COST):
            cost_rejected = False
        if _has(_FREE, text) or any(text == _words(labels[1]) for labels in _LIMIT + _COST):
            rejected = True
        elif _has(_ENERGY + r"|(?:allow|add|use|permitir|agrega|gastar) energ(?:y|ia)(?! barrier)", text):
            rejected = False
    if rejected and _has(_ENERGY, proposed):
        raise DecisionConflict(
            "La propuesta gasta energía aunque elegiste no gastarla. Pide una revisión sin ese coste."
            if spanish else "You ruled out energy costs, but this proposal spends energy. Ask for a revision without that cost.")
    if wear_rejected and _has(_EXTRA_WEAR, proposed):
        raise DecisionConflict(
            "Elegiste desgaste normal. Pide una revisión sin desgaste adicional al activar la habilidad."
            if spanish else "You chose normal wear. Ask for a revision without extra durability loss on activation.")
    if cost_rejected and _has(_RECURRING, proposed):
        raise DecisionConflict(
            "Elegiste conservar los requisitos actuales. Pide una revisión sin el coste adicional."
            if spanish else "You chose the existing requirements. Ask for a revision without the additional cost.")


def clarify(store, pid, handoff, *, proposal):
    """Prefer worker discovery. Backstop clear signs of a material decision in a premature proposal."""
    from .chat import current_plan

    requests, answers, pending = _discussion(store, pid)
    if pending and not handoff.get("questions"):
        # Reuse the validated alternatives. A pure explanation can accompany the
        # same cards, while a premature proposal and its summary stay hidden.
        return pending | {"fallback": bool(proposal)}
    explicit = read_choice(store, pid, handoff)
    if not explicit and (not isinstance(proposal, dict) or not proposal or handoff.get("questions")):
        return None
    requested = _words(" ".join(requests))
    spanish = _has(r"quiero|anade|agrega|crea|dame|ponle|dale|escudo|barrera|clases|niveles|habilidad|experiencia", requested)
    if explicit:
        if any(all(_words(explicit[k]) == _words(prev[k]) for k in ("question", "a", "b")) for prev in answers):
            raise DecisionConflict("Ya respondiste. Pide una propuesta que respete tu respuesta." if spanish else
                                   "You already answered this. Ask for a proposal that follows your answer.")
        return explicit
    if not requested:
        return None
    proposed = _words(" ".join(_proposal_text(proposal)))
    if not proposed:
        return None
    spending = _spending(proposed)
    _limit_conflict(requests, spending, spanish)

    def unresolved(labels):
        return not any(prev["question"] in {pair[0] for pair in labels} for prev in answers)

    def ask(labels, both):
        question, a, b = labels[int(spanish)]
        raw = {"kind": "decision", "question": question, "a": a, "b": b, "both": both}
        return read_choice(store, pid, {"choice": raw}) | {"fallback": True}

    # Require paired evidence from the creator and the proposal. These checks
    # suggest choices, never default values or permission to change anything.
    xp = r"xp|experience|experiencia"
    if (_has(xp, requested) and _has(xp, proposed)
            and _has(r"level(?:s|ing)?|niveles|progresion|progression|rpg", requested)
            and _has(r"replace\w*|reemplaz\w*|separat\w*|aparte|parallel|paralel\w*|vanilla xp", proposed)
            and not _has(r"replace\w*|reemplaz\w*|separat\w*|aparte|parallel|paralel\w*|keep vanilla xp", requested)
            and unresolved(_XP)):
        return ask(_XP, False)
    if (_has(r"class(?:es)?|clases?", requested)
            and _has(r"powers?|abilit(?:y|ies)|poderes|habilidades|rpg", requested)
            and _has(r"equipment|gear|armo[u]?r|equipo|armadura", proposed)
            and not _has(r"equipment|gear|armo[u]?r|equipo|armadura|class only|solo la clase", requested)
            and unresolved(_POWERS)):
        return ask(_POWERS, True)
    ability = r"barriers?|barreras?|abilit(?:y|ies)|habilidad(?:es)?|spells?|hechizos?"
    if "steps" in proposal and _has(ability, proposed):
        original = current_plan(store, pid)
        if original and not original.get("launched"):
            # A request to review the pending plan can omit the feature name.
            # Compare the costs, keeping worker suggestions out of creator intent.
            previous = _spending(_words(" ".join(_proposal_text(original))))
            if _has(ability, previous):
                if (_new_energy_charge(previous, spending) and unresolved(_COST) and unresolved(_LIMIT)
                        and not _has(_ENERGY + r"|\d+ energy|allow energy|energy pool|energy meter", requested)):
                    return ask(_COST, False)
                if (_has(_EXTRA_WEAR, spending) and not _has(_EXTRA_WEAR, previous)
                        and not _has(r"durability|durabilidad|wear|desgaste", requested) and unresolved(_WEAR)):
                    return ask(_WEAR, False)
    limits = (_ENERGY + "|" + _FREE +
              r"|cooldowns?|recharge\w*|energy (?:pool|meter)|mana|enfriamiento|recarga\w*|"
              r"sin coste|unlimited|no limits|free to use|entre usos")
    if _has(ability, requested) and _has(ability, proposed):
        new_barrier = _has(r"(?:give|add|create|grant|dale|agrega|anade|crea) "
                           r"(?:[\w'-]+ ){0,5}(?:an? energy barrier|una barrera de energia)", requested)
        changed = re.sub(r"\b(?:keep|preserve|retain|mantener|conservar)\b[^.,;!?\n]{0,90}"
                         r"\b(?:unchanged|as is|intact|sin cambios)\b", "", proposed)
        if (_has(limits, changed) or new_barrier) and (
                not _has(limits, requested) and unresolved(_LIMIT)):
            return ask(_LIMIT, True)
        if (_has(_EXTRA_WEAR, spending)
                and not _has(r"durability|durabilidad|wear|desgaste", requested) and unresolved(_WEAR)):
            return ask(_WEAR, False)
    # Only explicit spending, not a material name in a recipe or a themed title.
    if (unresolved(_COST) and (
            (_has(_ENERGY, spending) and _has(r"cooldown|enfriamiento", requested)
             and not _has(_ENERGY + "|" + _FREE + r"|allow energy|energy pool|energy meter", requested))
            or (_has(_RECURRING, proposed) and _has(r"per (?:use|tick|second|cast)|each use|por (?:uso|segundo)", proposed)
                and not _has(r"fuel|mana|combustible|coins?|monedas?", requested)))):
        return ask(_COST, False)
    return None
