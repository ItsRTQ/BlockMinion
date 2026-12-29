"""Structural checks for planned variants that explicitly depend on a shared Java base."""
from __future__ import annotations

import re
from pathlib import Path

from .spec import behavior_id
from .state import StateError
from .validation import InputError

# Plans saved before reuse_base used wording such as "Using the shared Ovis weapon base from Step 1".
_LEGACY = re.compile(
    r"\b(?:using|use|reuse|extend|usando|usar|reutiliza)\s+(?:\w+[\s-]+){0,7}"
    r"(?:base(?: class)?|clase base)\s+(?:from |in |del |de )?(?:step|paso)\s+(\d{1,3})\b", re.I)
_MISSING = "Could not identify the shared base class. Review the earlier feature before continuing."
_DISCONNECTED = "This change did not use the planned shared base. Ask the coordinator to reuse it before continuing."


def feature_card(step):
    return behavior_id(str(step.get("title") or step.get("text", ""))[:80])


def base_card(steps, step):
    """Resolve a reference before splitting a plan can change its step numbers."""
    if str(step.get("action", "")).lower() != "feature":
        return None
    if "base_card" in step:
        card = step["base_card"]
        if "reuse_base" in step or not isinstance(card, str) or not re.fullmatch(r"[a-z0-9_]{1,40}", card):
            raise InputError("Check the shared base feature.")
        return card
    if "reuse_base" in step:
        number = step["reuse_base"]
    elif match := _LEGACY.search(str(step.get("text", ""))):
        number = int(match[1])
    else:
        return None
    for i, prior in enumerate(steps, 1):
        if prior is step or prior.get("step", i) == step.get("step"):
            break
        if type(number) is int and prior.get("step", i) == number and prior.get("action") == "feature":
            return feature_card(prior)
    raise InputError("Choose an earlier feature step for the shared base.")


def contract(pid, steps, step):
    """Bind an earlier feature to the particular new registry entry, never a recipe ingredient."""
    if not (card := base_card(steps, step)):
        return None
    text = str(step.get("text", ""))
    ident = rf"\b{re.escape(pid)}:[a-z][a-z0-9_]{{0,63}}\b"
    explicit = re.findall(r"\b(?i:register|registra|registrar)\s+[\x60*]*(" + ident + ")", text)
    ids = set(explicit)
    if len(ids) != 1:
        raise InputError("Identify one new variant with 'register mod_id:variant_id'.")
    return card, ids.pop()


def required(store, pid, tid):
    """The controller writes the first line once. It survives retries, plan replacement and renumbering."""
    if not tid.startswith(pid + ":FEATURE:"):
        return None
    match = re.match(r"Shared base: ([a-z0-9_]+) for ([a-z0-9_:]+)\n", store.task_instructions(tid))
    if not match:
        return None
    from .modmap import custom_cards
    prior = custom_cards(store, pid).get(match[1])
    if not prior or prior["status"] != "generated":
        raise StateError(_MISSING)
    return prior["files"], match[2]


def resolve(required, source):
    """Use only files already in the approved source. A record of stats isn't the base class."""
    paths, target = required
    classes = []
    for path in paths:
        if path.endswith(".java") and path in source:
            name = Path(path).stem
            if re.search(rf"\bclass\s+{re.escape(name)}\b", _java(source[path])):
                classes.append(path)
    if len(classes) != 1:
        raise StateError(_MISSING)
    return classes[0], target


def instructions(binding):
    path, target = binding
    return (f"Required shared base: {path}. Register \"{target.split(':')[-1]}\" by constructing this "
            "class, calling its registration factory or instantiating a subclass of it. "
            "Use its existing configuration API. Put the literal ID and construction together in "
            "one registration statement. Do not change the base or create an independent implementation.")


# Strip literals even when they contain comment markers. Preserve only exact ID literals as anchors.
_LITERAL = re.compile(r'//[^\r\n]*|/\*.*?\*/|""".*?"""|"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'', re.S)


def _java(text, target=""):
    def literal(match):
        value = match[0]
        if target and value.startswith('"') and value[1:-1] in (target, target.split(":")[-1]):
            return '"@target"'
        return " "
    return re.sub(r"\bimport\s+[^;]+;", "", _LITERAL.sub(literal, text))


_REGISTER = re.compile(r"\b(?:(\w+)\s*\.\s*)?register(?:Item|Weapon)?\s*\(")


def _arguments(call):
    """Split a registration into arguments without mixing nested constructors or later calls."""
    depth, start = 0, 0
    args = []
    for i, char in enumerate(call):
        if not depth and char in ",)":
            args.append(call[start:i].strip())
            if char == ")":
                return args
            start = i + 1
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
    return []


def validate(binding, source, edits):
    """Require new wiring in the registered variant, not a reference elsewhere in the module."""
    path, target = binding
    base = Path(path).stem
    java = {p: _java(data.decode("utf8"), target) for p, data in edits.items()
            if p.endswith(".java") and p != path}
    if path in edits:
        raise StateError("Keep the shared base unchanged while adding a variant.")
    subclasses = [Path(p).stem for p, code in java.items()
                  if re.search(rf"\bclass\s+{re.escape(Path(p).stem)}\s+extends\s+(?:\w+\.)*{base}\b", code)]
    types = "|".join(re.escape(name) for name in [base, *subclasses])
    link = re.compile(rf"new\s+(?:\w+\.)*(?:{types})\s*\(|(?:\w+\.)*{base}\s*\.\s*(?:create|of|build)\s*\(")
    wired = False
    for p, text in java.items():
        previous = _java(source.get(p, ""), target)
        for statement in re.split(r"[;{}]", text):
            if '"@target"' not in statement or statement.strip() in previous:
                continue
            match = _REGISTER.search(statement)
            if not match:
                continue
            args = _arguments(statement[match.end():])
            if not any('"@target"' in arg for arg in args):
                continue
            if match[1] != base and not (len(args) >= 2 and link.match(args[-1]) and '"@target"' in args[-2]):
                raise StateError(_DISCONNECTED)
            wired = True
    if not wired:
        raise StateError(_DISCONNECTED)
