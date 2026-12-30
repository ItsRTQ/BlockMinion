"""Conservative scheduling for one code task and one independent art assignment."""
from __future__ import annotations

from pathlib import Path
import re

from . import creative, shared_base
from .state import StateError
from .validation import InputError


def limit(store):
    value = store.get_global("minion_limit")
    return value if type(value) is int and value in (2, 3) else 1


def candidates(steps):
    """Adjacent pairs only. Keep explicit dependencies and ambiguous work serial."""
    pairs = []
    for i in range(len(steps) - 1):
        left, right = steps[i:i + 2]
        first = left.get("step", i + 1)
        if pairs and pairs[-1][1] == first:
            continue
        art, code = (left, right) if left["action"] == "make_3d" else (right, left)
        if (art["action"] != "make_3d" or art.get("kind", "item") != "item"
                or code["action"] not in ("feature", "change") or first in right.get("after", [])
                or any(s.get(k) for s in (left, right) for k in
                       ("attachments", "references", "reuse_base", "base_card"))):
            continue
        pairs.append([first, right.get("step", i + 2)])
    return pairs


def _request(store, pid, tid, kind):
    return next((e["payload"] for e in reversed(store.events_of(pid, kind + "_REQUESTED"))
                 if e["payload"].get("task") == tid), {})


def _targets(store, pid, designer):
    tid = designer["id"]
    if re.fullmatch(re.escape(pid) + r":SPRITES:[0-9]+", tid):
        request = _request(store, pid, tid, "SPRITES")
        return set(request.get("items", [])) if not request.get("armor") else set()
    if re.fullmatch(re.escape(pid) + r":ITEM3D:[a-z0-9_]+", tid):
        target = tid.split(":")[2]
        if _request(store, pid, tid, "ITEM3D").get("item") != target:
            return set()
        from .model3d import DIR
        directory = Path(store.project(pid)["root"]) / DIR
        if not any(directory.glob(target + ".*")):
            return {target}
    return set()


# Select only recognizable logic or data work. These hints decide scheduling,
# never write permission. The staged file policy remains authoritative.
_LOGIC = re.compile(
    r"\b(?:code[- ]only|java|logic|mechanics?|abilit(?:y|ies)|cooldowns?|mana|energy|magic|spells?|"
    r"jump\w*|dash\w*|sprint\w*|movement|speed|damage|health|durability|stats?|recipes?|loot|drops?|"
    r"tags?|advancements?|translations?|solo codigo|logica|mecanicas?|habilidad\w*|enfriamiento|"
    r"energia|magia|hechizos?|salt\w*|movimiento|velocidad|dano|salud|durabilidad|recetas?|botin)\b")
_REQUIRES_SERIAL = re.compile(
    r"\b(?:register\w*|registra\w*|mixin\w*|hooks?|fabric\.mod|gradle|dependencies|dependencias|"
    r"config\w*|assets?|textures?|texturas?|pixels?|sprites?|models?|modelos?|animations?|animaciones?|"
    r"icons?|iconos?|geometry|geometria|skins?|artwork|renderer\w*|shaders?|png|bbmodel|geckolib|"
    r"3d|recolou?r\w*|repaint\w*|delete|remove|elimina\w*|borra\w*)\b|"
    r"\b(?:new|add|create|introduce|nuevo|nueva|crea\w*|anad\w*|agrega\w*)\b[^.\n]{0,80}"
    r"\b(?:items?|blocks?|mobs?|weapons?|tools?|armor|wands?|shields?|swords?|entities|entity|"
    r"objetos?|bloques?|armas?|armaduras?|varitas?|escudos?|espadas?|entidad\w*)\b")


def _code_scope(store, pid, coder, request):
    """Read the assignment itself, excluding general worker rules and sample paths."""
    if ":FEATURE:" in coder["id"]:
        from .modmap import custom_cards
        card = custom_cards(store, pid).get(request.get("card"))
        if not card:
            return ""
        text = "\n".join([card["title"], card["description"], *card["acceptance"]])
    else:
        change = request.get("request", "")
        if not change or len(change) >= 300:  # CHANGE_REQUESTED truncates beyond this
            return ""
        text = coder["title"] + "\n" + change
    text = creative._words(text)
    return text if _LOGIC.search(text) and not _REQUIRES_SERIAL.search(text) else ""


def independent(store, pid, coder, designer):
    """Check actual requests, including indirect dependencies from the mod map.

    Called on newly created tasks (possibly behind a barrier) and again before
    claim. File-level checks at publication are still required.
    """
    from .modmap import mod_map
    cid, did = coder["id"], designer["id"]
    if (coder["role"] != "coder" or designer["role"] != "designer"
            or not cid.startswith((pid + ":FEATURE:", pid + ":CHANGE:"))):
        return False
    with store.tx() as con:
        if con.execute("SELECT 1 FROM runs WHERE task_id IN (?,?) LIMIT 1", (cid, did)).fetchone():
            return False  # retries and earlier work always run in isolation
    try:
        targets = _targets(store, pid, designer)
        if not targets or shared_base.required(store, pid, cid):
            return False
        kind = cid.split(":")[1]
        request = _request(store, pid, cid, kind)
        text = _code_scope(store, pid, coder, request)
        if not text:
            return False
        cards = set(request.get("cards") or [request.get("card")])
        graph = mod_map(store, pid)["components"]
    except (InputError, StateError, OSError):
        return False
    nodes = graph["nodes"]
    if not (cards | targets) <= nodes.keys():
        return False
    # A change on a set, its ingredient, or a dependent feature can affect an
    # individual piece. Ignore shared vanilla ingredients, which cannot be edited.
    related = set(targets)
    links = {}
    for edge in graph["links"]:
        a, b = edge["from"], edge["to"]
        if a in nodes and b in nodes:
            links.setdefault(a, set()).add(b)
            links.setdefault(b, set()).add(a)
    pending = list(targets)
    while pending:
        for other in links.get(pending.pop(), ()):
            if other not in related:
                related.add(other)
                pending.append(other)
    if cards & related:
        return False
    files = {path.casefold() for item in related for path in nodes[item]["files"]}
    if any(path.casefold() in files for card in cards for path in nodes[card]["files"]):
        return False
    # Catch plain-language references even if a planner omitted derived_from.
    notes = creative._words(_request(store, pid, did, did.split(":")[1]).get("notes", ""))
    return not any(re.search(r"\b" + re.escape(t.replace("_", " ")) + r"\b", body)
                   for ids, body in ((targets, text), (cards, notes)) for t in ids)


def ordered_pair(first, second):
    return (first, second) if first["role"] == "coder" else (second, first)


def plan_pair(store, pid, plan, progress, row):
    second = next((b for a, b in plan["launched"].get("pairs", []) if a == row["step"]), None)
    other = next((s for s in progress["steps"] if s["step"] == second), None)
    if not other or not other.get("start") or any(len(s["tasks"]) != 1 for s in (row, other)):
        return None
    tasks = {t["id"]: t for t in store.tasks(pid)}
    pair = ordered_pair(tasks[row["start"]], tasks[other["start"]])
    return pair if independent(store, pid, *pair) else None


def autonomous_pair(store, pid, first):
    """Autopilot never borrows a step or follow-up from a reviewed plan."""
    if first["role"] not in ("coder", "designer"):
        return None
    planned = {tid for e in store.events_of(pid, "PLAN_APPLIED")
               for a in e["payload"]["applied"] for tid in a["tasks"]}
    planned.update(tid for e in store.events_of(pid, "PLAN_STEP_GREW") for tid in e["payload"]["tasks"])
    if first["id"] in planned:
        return None
    for other in store.tasks(pid):
        if other["id"] in planned or other["state"] != "READY" or other["role"] == first["role"]:
            continue
        pair = ordered_pair(first, other)
        if independent(store, pid, *pair):
            return pair
    return None
