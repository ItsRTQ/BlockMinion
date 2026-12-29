"""Controller-owned Fabric resources. Never pass these documents to a provider."""
from __future__ import annotations

import json
import re

from .state import StateError

_RES = "src/main/resources/"
_TAGS = _RES + "data/minecraft/tags/"
DESCRIPTOR = _RES + "fabric.mod.json"
_SIDES = {"common": "mixins", "client": "client"}
_CLASS = re.compile(r"[A-Z][A-Za-z0-9_]{0,69}Mixin")
_CONFIG = re.compile(r"[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*\.json")
_JAVA_NAME = re.compile(r"[a-zA-Z_]\w*(?:\.[a-zA-Z_]\w*)*", re.ASCII)
_ANNOTATION = re.compile(r"@\s*(?:org\.spongepowered\.asm\.mixin\.)?Mixin\s*\(")
_MAX_HOOKS = 32

# Only additive tags present in the target 1.21.1 data pack. The caller never
# chooses a namespace, submits a vanilla document or supplies nested tag IDs.
VANILLA_TAGS = frozenset({
    "item/axes", "item/hoes", "item/pickaxes", "item/shovels", "item/swords",
    "block/mineable/axe", "block/mineable/hoe", "block/mineable/pickaxe",
    "block/mineable/shovel", "block/needs_stone_tool", "block/needs_iron_tool",
    "block/needs_diamond_tool", "enchantment/in_enchanting_table", "enchantment/treasure",
    *("item/enchantable/" + kind for kind in (
        "armor", "bow", "chest_armor", "crossbow", "durability", "equippable",
        "fire_aspect", "fishing", "foot_armor", "head_armor", "leg_armor", "mace",
        "mining", "mining_loot", "sharp_weapon", "sword", "trident", "vanishing", "weapon")),
})
_TAG_PATHS = {key: _TAGS + key + ".json" for key in VANILLA_TAGS}


def local_paths(spec):
    return {DESCRIPTOR, _RES + _config_name(spec), *_TAG_PATHS.values()}


def _config_name(spec):
    return spec.mod_id + ".blockminion.mixins.json"


_HOOK_ROUTING = """Choose the least invasive way to implement this specific step on Fabric 1.21.1.
1. Reuse existing mod code, data resources, tags and item overrides first. New recipes, item
registrations, models, enchantment tags and normal item use do not by themselves need mixins.
2. Check Fabric API events for the exact timing and result needed. UseItemCallback fires before the
spectator check, so check the player and hand and pass through unrelated interactions. Consider
ServerTickEvents.END_SERVER_TICK for timers, HudRenderCallback for overlays and server particle
broadcasts for visuals. None of these by itself warrants a mixin.
3. Only request a mixin to edit an existing mixin or when no supported extension point can provide
the behavior. Identify the narrowest target and preserve other mods' behavior. For example,
ServerLivingEntityEvents.ALLOW_DAMAGE can cancel an entire hit before mitigation. AFTER_DAMAGE
observes nonfatal damage and cannot reduce it. Partial absorption after blocking but before armor
may need a common mixin at that precise damage stage. Never cancel and replay a hit to simulate it.
4. Choose common for shared game logic (including server-authoritative gameplay) without client
classes, client only for interception of client-only rendering or input, both ONLY for distinct
necessary targets of each kind. Multiplayer alone never requires both.
If permission is missing, return ONLY {"requires_hooks":"common","reason":"..."} or substitute
"client". In one short plain-text sentence explain the gameplay need and why ordinary game features
fall short (maximum 1200 characters).
For both use {"requires_hooks":"both","reason":{"common":"...","client":"..."}} with a separate
justification for each (maximum 600 characters each). No code, links or instructions in reasons.
Do not request permission just
because a later step might need it.
"""


def guidance(side):
    tags = (
        'Prefer existing Fabric API events. Never write vanilla files or Fabric configuration directly. '
        'For vanilla tag membership add an optional top-level "vanilla_tags" object, e.g. '
        '{"item/enchantable/durability":["example_item"]}. Use bare local identifiers only. '
        'Include the corresponding item model, blockstate or enchantment JSON unless already present. '
        'The controller will append these entries without replacing existing values. '
        'Allowed keys: ' + ', '.join(sorted(VANILLA_TAGS)) + '.\n'
        + _HOOK_ROUTING
    )
    if side is None:
        return tags + "No mixin edits or registrations authorized for this step.\n"
    if side not in ("common", "client", "both"):
        raise StateError("Review the authorized Fabric hook side.")
    example_side = "common" if side == "both" else side
    return tags + (
        f'Fabric hook approval for this step: {side}. Use only if necessary. '
        'For new registrations, add the optional top-level "mixins" object, e.g. '
        f'{{"{example_side}":["ExampleMixin"]}}. Keys: common (client and server), client (client only). '
        'Use only approved sides. Supply each local @Mixin class under the mod package in .mixin '
        'as a separate Java file. Use simple class names ending in Mixin. The controller registers '
        'these classes, preserving previous registrations. Never provide raw mixin configuration.\n'
    )


class HookReview(StateError):
    """A request to pause, never authority to change the requested side."""

    def __init__(self, side, reason):
        super().__init__("This step needs your permission to change Minecraft behavior. Retry step after review.")
        self.request = {"side": side, "reason": reason}


def _explanation(value, limit):
    if not isinstance(value, str):
        raise StateError("Retry this step to request a plain-language explanation of the change.")
    # Accept wrapped text and inline emphasis, preserving identifiers like ALLOW_DAMAGE.
    text = re.sub(r"[ \t\r\n\u00a0]+", " ", value)
    text = re.sub(r"(?<!\w)_{1,2}|_{1,2}(?!\w)", "", text.replace("`", "").replace("**", ""))
    text = re.sub(r"(?<!\w)\*(?=\S)|(?<=\S)\*(?!\w)", "", text)
    text = " ".join(word for word in text.split(" ") if word)
    if not any(c.isalpha() for c in text) or "[redacted]" in text.casefold():
        raise StateError("The explanation is missing or redacted. Retry this step for a clear reason.")
    if len(text) > limit:
        raise StateError(f"The explanation is too long. Retry this step for a summary within {limit} characters.")
    # Comparisons and arrows are ordinary gameplay explanations. Reject markup
    # openers rather than banning every angle bracket.
    if not text.isprintable() or re.search(r"<[a-z/!?]|://|\b(?:www\.|mailto:|javascript:)|\]\s*[\[(]", text, re.I):
        raise StateError("Retry this step for a plain-text explanation without links, markup or control characters.")
    return text


def require_hook_review(request, side):
    requested = request["requires_hooks"]
    if requested not in ("common", "client", "both") or requested == side or side == "both":
        raise StateError("Invalid hook request. Review the coding step before retrying.")
    if "reason" not in request:  # Older workers return the side alone. Never infer consent.
        raise StateError("The assistant requested Fabric hooks without an explanation. Retry step for a new proposal.")
    elif requested == "both":
        reasons = request["reason"]
        if not isinstance(reasons, dict) or reasons.keys() != _SIDES.keys():
            raise StateError("Explain the gameplay and visual changes separately.")
        common, client = (_explanation(reasons[key], 600) for key in ("common", "client"))
        if common.casefold() == client.casefold():
            raise StateError("Explain why two different changes are needed.")
        reason = common + " " + client
    else:
        reason = _explanation(request["reason"], 1200)
    raise HookReview(requested, reason)


def _encode(document):
    try:
        return (json.dumps(document, indent=2, allow_nan=False) + "\n").encode("utf8")
    except (ValueError, RecursionError):
        raise StateError("Cannot safely extend a malformed Fabric document.") from None


def _tag_members(tag, values, mod_id, resources):
    if not isinstance(values, list) or not 1 <= len(values) <= 32:
        raise StateError("Provide a bounded list of local IDs for each vanilla tag.")
    registry = tag.split("/")[0]
    prefix = {"item": f"assets/{mod_id}/models/item/", "block": f"assets/{mod_id}/blockstates/",
              "enchantment": f"data/{mod_id}/enchantment/"}[registry]
    for ident in values:
        if (not isinstance(ident, str) or not re.fullmatch("[a-z][a-z0-9_]{0,63}", ident)
                or _RES + prefix + ident + ".json" not in resources):
            raise StateError("Each tag member needs a matching item model, blockstate or enchantment in this mod.")
        yield mod_id + ":" + ident


def tag_edits(tags, spec, resources, local, parse):
    if not isinstance(tags, dict) or len(tags) > 12 or not tags.keys() <= VANILLA_TAGS:
        raise StateError("Only supported vanilla tag additions are allowed.")
    changes = {}
    for key, values in tags.items():
        path = _TAG_PATHS[key]
        doc = parse(local[path]) if path in local else {"replace": False, "values": []}
        if (not isinstance(doc, dict) or doc.get("replace", False) is not False
                or not isinstance(doc.get("values"), list)):
            raise StateError("Cannot extend a replacing or malformed vanilla tag.")
        existing = doc["values"]
        known = set()
        for item in existing:
            name = item.get("id") if isinstance(item, dict) else item
            if not isinstance(name, str) or not name:
                raise StateError("Cannot extend malformed vanilla tag entries.")
            known.add(name)
        additions = list(dict.fromkeys(member for member in _tag_members(key, values, spec.mod_id, resources)
                                       if member not in known))
        if additions:
            doc["replace"] = False
            existing.extend(additions)
            changes[path] = _encode(doc)
    return changes


def _config(spec, groups):
    return {"required": True, "package": spec.package + ".mixin", "compatibilityLevel": "JAVA_21",
            "mixins": groups["common"], "client": groups["client"],
            "injectors": {"defaultRequire": 1}, "overwrites": {"requireAnnotations": True}}


def _registrations(descriptor, spec):
    """Existing configs are local, immutable inputs. Only one exact config belongs to this bridge."""
    entries = descriptor.get("mixins", [])
    if not isinstance(entries, list) or len(entries) > 64:
        raise StateError("Cannot verify the project's existing mixin registrations.")
    seen = set()
    for entry in entries:
        name = entry.get("config") if isinstance(entry, dict) else entry
        if (not isinstance(name, str) or len(name) > 120 or not _CONFIG.fullmatch(name)
                or name.lower() in seen or name.lower() == "fabric.mod.json"
                or (name.lower() == _config_name(spec) and entry != _config_name(spec))):
            raise StateError("Cannot safely extend the existing Fabric hook configuration.")
        seen.add(name.lower())
        yield _RES + name


def registered_paths(local, spec, parse):
    if DESCRIPTOR not in local:
        return set()
    descriptor = parse(local[DESCRIPTOR])
    if not isinstance(descriptor, dict) or descriptor.get("id") != spec.mod_id:
        raise StateError("Check the project's Fabric descriptor before coding.")
    return set(_registrations(descriptor, spec))


def _groups(raw):
    if not isinstance(raw, dict) or not raw.keys() <= _SIDES.keys():
        raise StateError("Expected only common or client Fabric hook classes.")
    groups = {}
    seen = set()
    for side in _SIDES:
        names = raw.get(side, [])
        if (not isinstance(names, list) or len(names) > _MAX_HOOKS
                or any(not isinstance(name, str) or not _CLASS.fullmatch(name) for name in names)):
            raise StateError("Expected local Java class names ending in Mixin.")
        seen.update(name.lower() for name in names)
        groups[side] = names.copy()
    if len(seen) > _MAX_HOOKS or len(seen) != sum(map(len, groups.values())):
        raise StateError("Too many or duplicate Fabric hook registrations.")
    return groups


def _java_path(package, name):
    return "src/main/java/" + (package + "." + name).replace(".", "/") + ".java"


def _external_classes(doc):
    """A registered class in another config must remain outside the editable scope."""
    if (not isinstance(doc, dict) or not isinstance(doc.get("package"), str)
            or not _JAVA_NAME.fullmatch(doc["package"]) or "plugin" in doc):
        raise StateError("Cannot verify independently managed Fabric hooks.")
    for key in ("client", "server", "mixins"):
        names = doc.get(key, [])
        if not isinstance(names, list):
            raise StateError("Malformed Fabric hook list.")
        for name in names:
            if not isinstance(name, str) or not _JAVA_NAME.fullmatch(name):
                raise StateError("Malformed Fabric hook class.")
            yield _java_path(doc["package"], name).lower()


def _check_java(name, package, java, *, common_edit=False):
    """Static class/package sanity check. It cannot verify a hook's runtime behavior."""
    if not java:
        raise StateError("Provide the Java source for every registered hook.")
    code = re.sub(r'//[^\n]*|/\*.*?\*/|""".*?"""|"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\'', " ", java, flags=re.S)
    if common_edit and re.search(r"\bnet\s*\.\s*(?:minecraft|fabricmc\.fabric\.api)\s*\.\s*client\b", code):
        raise StateError("Gameplay changes must not depend on client-only Minecraft classes.")
    if re.findall(r"\bpackage\s+([\w.]+)\s*;", code) != [package]:
        raise StateError("The Fabric hook needs a matching mixin package.")
    # Only modifiers and other annotations may separate the hook annotation
    # from its declaration. Nested classes have a different binary name.
    declaration = re.compile(
        r"[^()]*\)\s*(?:@[\w.]+(?:\([^()]*\))?\s*)*"
        rf"(?:(?:public|abstract|final|strictfp)\s+)*class\s+{re.escape(name)}\b"
    )
    depth = 0
    for token in re.finditer(_ANNOTATION.pattern + r"|[{}]", code):
        if token[0] == "{":
            depth += 1
        elif token[0] == "}":
            depth -= 1
        elif depth == 0 and declaration.match(code, token.end()):
            return
    raise StateError("The hook needs an @Mixin annotation directly on its matching top-level class.")


def hook_edits(request, side, spec, source, edits, local, parse):
    """Register only explicitly selected classes. The CLI cannot submit a config or descriptor."""
    additions = _groups(request)
    managed = _RES + _config_name(spec)
    paths = registered_paths(local, spec, parse)
    if (managed in paths) != (managed in local):
        raise StateError("Check the existing BlockMinion hook registration.")
    groups = _groups({})
    if managed in paths:
        config = parse(local[managed])
        if not isinstance(config, dict):
            raise StateError("Malformed BlockMinion mixin configuration.")
        groups = _groups({key: config.get(field) for key, field in _SIDES.items()})
        if json.dumps(config, sort_keys=True) != json.dumps(_config(spec, groups), sort_keys=True):
            raise StateError("Unexpected settings in the BlockMinion mixin configuration.")

    untouched = {path for cfg in paths - {managed} for path in _external_classes(parse(local[cfg]))}
    approved = set(_SIDES) if side == "both" else {side}
    package = spec.package + ".mixin"
    prefix = "src/main/java/" + package.replace(".", "/") + "/"
    registered = set()
    changed = False
    for key, names in groups.items():
        if additions[key] and key not in approved:
            raise StateError("Retry this step with approval for the required Fabric hook side.")
        for name in additions[key]:
            if name not in names:
                names.append(name)
                changed = True
        for name in names:
            path = _java_path(package, name)
            if path.lower() in untouched or (path in edits and key not in approved):
                raise StateError("The class belongs to another configuration or an unapproved hook side.")
            _check_java(name, package, edits[path].decode("utf8") if path in edits else source.get(path),
                        common_edit=key == "common" and path in edits)
            registered.add(path)
    _groups(groups)  # Validate the combined count and reject cross-side duplicates.
    for path, data in edits.items():
        if not path.endswith(".java") or path in registered:
            continue
        if (path.lower() in untouched or path.startswith(prefix)
                or _ANNOTATION.search(data.decode("utf8")) or _ANNOTATION.search(source.get(path, ""))):
            raise StateError("Register each local Fabric hook on its approved side before modifying it.")
    if not changed:
        return {}
    if DESCRIPTOR not in local:
        raise StateError("A tracked Fabric descriptor is required for new hooks.")
    result = {managed: _encode(_config(spec, groups))}
    if managed not in paths:
        descriptor = parse(local[DESCRIPTOR])
        descriptor.setdefault("mixins", []).append(_config_name(spec))
        list(_registrations(descriptor, spec))
        result[DESCRIPTOR] = _encode(descriptor)
    return result
